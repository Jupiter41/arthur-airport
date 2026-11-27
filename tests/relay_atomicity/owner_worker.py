"""Isolated owner process. Faults live exclusively in this validation worker."""
# ruff: noqa: E402 -- select one owner before importing its same-named modules
import asyncio
import json
import os
from pathlib import Path
import sys

from confluent_kafka import Consumer, TopicPartition

owner, phase = sys.argv[1:3]
root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "services" / f"{owner}-service"), str(root / "services")]

from _common import outbox
from _common.consumer_failures import BrokerInput, current_input
from db import neo4j
from kafka import consumer, producer


async def main() -> None:
    await neo4j.init_neo4j()
    await neo4j.create_constraints_and_indexes()
    await consumer.initialize_runtime()
    if phase.startswith("deliver"):
        producer.init_kafka_producer()
        if phase == "deliver-before-ack":
            real = producer._producer

            class InterruptedProducer:
                def produce(self, **kwargs):
                    # Send real bytes, then die before the publisher observes its ACK.
                    kwargs["callback"] = lambda error, message: None
                    real.produce(**kwargs)

                def poll(self, timeout):
                    assert real.flush(10) == 0
                    os._exit(43)

            producer._producer = InterruptedProducer()
        await outbox.publish_pending(owner.title() + "Outbox", neo4j.get_driver,
                                     producer.publish_confirmed,
                                     publish_batch_confirmed=producer.publish_batch_confirmed)
        await neo4j.close_neo4j()
        return

    topic, offset, group = sys.argv[3:]
    client = Consumer({"bootstrap.servers": os.environ["KAFKA_BROKERS"],
                       "group.id": group, "enable.auto.commit": False})
    part = TopicPartition(topic, 0)
    committed = client.committed([part], timeout=10)[0].offset
    client.assign([TopicPartition(topic, 0, int(offset) if committed < 0 else committed)])
    message = client.poll(15)
    assert message and not message.error() and message.offset() == int(offset)
    current_input.set(BrokerInput.capture(message))
    if phase in {"rollback", "before-commit"}:
        original = outbox.stage_outbox

        async def interrupt(*args):
            await original(*args)
            if phase == "before-commit":
                os._exit(41)
            raise ValueError("test rollback after staging facts")

        if owner == "incident":
            from services import incident_runtime
            incident_runtime.stage_outbox = interrupt
        else:
            outbox.stage_outbox = interrupt

    try:
        await consumer._dispatch(json.loads(message.value()))
    except ValueError as exc:
        if phase != "rollback" or str(exc) != "test rollback after staging facts":
            raise
    else:
        assert phase != "rollback"
        if phase == "after-commit":
            os._exit(42)
        client.commit(message=message, asynchronous=False)
    client.close()
    await neo4j.close_neo4j()


if __name__ == "__main__":
    asyncio.run(main())
