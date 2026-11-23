"""Transport-only in-memory fixtures; production durable policy remains enabled."""
from types import SimpleNamespace

from _common.consumer_failures import policies
from _common.durable_consumer import FailurePolicy
from tests.unit.test_consumer_failure_policy import Store


def memory_policy(monkeypatch, consumer):
    def factory(group, service, driver):
        policy = FailurePolicy(group, service, driver, store=Store())
        # Unit fixtures have no Kafka; live gates verify the actual alert publisher.
        async def publish(stop):
            await stop.wait()
        policy.publish = publish
        policies.pop(group, None)
        return policy
    monkeypatch.setattr(consumer, "FailurePolicy", factory)


class BrokerMetadata:
    def assignment(self):
        return [SimpleNamespace(topic=topic, partition=p) for topic in
                ["sim.clock", "passengers.commands", "baggage.commands", "passengers.events", "flights.events"]
                for p in [0, 1]]

    def pause(self, points):
        self.paused = getattr(self, "paused", set()) | {(p.topic, p.partition) for p in points}

    def resume(self, points):
        self.paused = getattr(self, "paused", set()) - {(p.topic, p.partition) for p in points}
    def seek(self, point): pass
