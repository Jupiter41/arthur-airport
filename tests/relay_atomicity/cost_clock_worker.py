# ruff: noqa: E402
"""Run the financial acceptance boundary in an independent process."""
import asyncio
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "services/cost-service"), str(root / "services")]

from confluent_kafka import Consumer, TopicPartition
from _common.consumer_failures import BrokerInput
from _common.durable_consumer import FailurePolicy
from db import neo4j
from kafka import consumer
from services import ledger


async def main():
    args = json.load(sys.stdin)
    from _common import neo4j_client
    await neo4j_client.init_driver()
    await neo4j.create_constraints_and_indexes()
    await ledger.initialize()
    policy = FailurePolicy(args["group"], "cost-service", neo4j.get_driver)
    await policy.initialize()
    from _common.consumer_failures import policies
    policies["cost-service"] = policy
    if args.get("drain"):
        await consumer.drain_pending()
    else:
        client = Consumer({"bootstrap.servers": args["broker"], "group.id": args["group"],
                           "enable.auto.commit": False})
        client.assign([TopicPartition(args["topic"], 0, args["offset"])])
        message = client.poll(15)
        assert message and not message.error()
        source = BrokerInput.capture(message)
        error, attempts = await policy.attempt(source, lambda: consumer.process_envelope(source.decode()), lambda: True)
        if error:
            await policy.quarantine(source, error, attempts)
        client.commit(message=message, asynchronous=False)
        client.close()
    await neo4j_client.close_driver()


asyncio.run(main())
