# Durable consumer failure and recovery (RC16)

This contract supersedes the old retry/log-and-skip and per-topic DLQ examples.
It applies to flight, passenger (including its command group), baggage, weather,
incident, cost and analysis Python consumers. The gateway's live relay (RC18)
and optional orchestrator network overlay are separate read-only projections.

## Delivery and ordering

Production adapters always configure the durable policy. Unconfigured manual
helper callers fail closed after three attempts; they cannot retry forever or
acknowledge a failure without storage.

All covered consumers disable automatic commits and commit explicit safe offsets
per partition, once per batch. A failed input is never acknowledged before its
complete raw broker record and quarantine alert have committed to Neo4j. Losing
the database prevents acknowledgement and fails the consumer/readiness closed.
A crash before offset commit redelivers the same input; quarantine identity is
stable by consumer group/topic/partition/offset, with a content hash collision
check. Original event/command IDs, bytes (including non-UTF8), key, headers and
broker timestamp are retained. There is no automatic quarantine deletion.

Malformed JSON/envelopes are quarantined immediately. Handler contract rejections
(ValueError, including validation errors) are deterministic failures. Other
exceptions receive three attempts with bounded exponential transport backoff
(0.1 and 0.2 seconds); exhaustion is quarantined rather than retried forever.
Storage drivers retain their own bounded transaction retry semantics.

Quarantine blocks that partition, not the polling loop. Already fetched later
records are not acknowledged: seek/pause puts them back at the first unsafe
position. Other partitions continue. Simulation clock advancement is held while
a fact consumer has an unresolved failure, so missing facts cannot be overtaken
by the owner's clock. Commands awaiting their initial clock are paused without
being classified as failed. Existing flow-owner tick coalescing remains; cost
retains every tick and analysis retains its ordered clock-offset fencing plus
one evaluation per batch. Malformed records cannot disappear in coalescing.

## Audited operator recovery

Internal service endpoints (not exposed by the public gateway) list/get failures
and request recovery: `GET /internal/consumer-failures`,
`GET /internal/consumer-failures/{id}`, and
`POST /internal/consumer-failures/{id}/actions`.
An action requires a nonempty actor/reason and accepts a stable request ID.
These are trusted local operator endpoints, consistent with direct owner APIs;
the actor is an audit label, not an authenticated identity claim.

`retry` replays the retained original input through the owning dispatcher after
a code/dependency/data repair. It preserves broker position and input identity.
After success, a durable recovery fact releases the partition. Crash after owner
commit but before recovery completion repeats the same identity; existing owner
inbox/checkpoint/receipt guards provide their documented idempotency. RC19's
weather/incident domain-write/publication atomicity limits are not redefined.
Analysis evaluation failures retain their source record and phase; retry resumes
evaluation without reapplying an already accepted projection input.

Only a **malformed envelope** can be explicitly `reject`ed, with actor/reason and
a retained rejection fact. Structurally valid domain and financial inputs cannot
be discarded through this operation: handler rejections require repair/retry.
No automated financial/domain fact skipping, payload replacement or offset reset
is provided. Failed retries remain quarantined and need another explicit action.
Unrelated healthy partitions progress; ordered work behind the barrier resumes
only after an audited resolution. Topic recreation/reset requires an explicit
new consumer group/epoch; a different record at a retained position fails closed.

## Storage, alerts and health

`ConsumerFailure` records and `ConsumerFailureAction` requests/results are durable,
owned by their consumer group. Each state change stages a `ConsumerFailureOutbox`
record in the same transaction. An independent publisher drains only its group's
outbox to `consumer.failures`, with broker acknowledgements and stable event IDs.
A crash across publication/deletion can duplicate an alert, never erase it.
The topic has one partition and ordinary bounded Kafka retention; Neo4j retains
failure bytes/audit history independently of Kafka retention.

Events are `ConsumerInputQuarantined`, `ConsumerRecoveryRequested`,
`ConsumerInputRecovered`, `ConsumerInputRejected`, and `ConsumerRetryFailed`.
Their envelope identifies the service and original group/topic/partition/offset;
source `sim_time` is retained when parseable and is **null when no valid source
timestamp can be extracted**.
These are transport/administrative facts, not domain transitions. Wall time is
used only for transport backoff, inspection timestamps and alert production.
No source simulation timestamp is invented.

`/health` retains liveness and reports consumer failure counts/blocked partitions.
`/ready` returns 503 while quarantine, pending recovery or undelivered failure
alerts remain, including after a process restart. The internal API reads durable
state; consumer health snapshots refresh at least once per polling second.
`consumer_quarantined_inputs` and `consumer_failure_alerts_pending` gauges expose
bounded consumer-group labels. The wired Prometheus rules raise critical
`ConsumerInputQuarantined` after five seconds, and warn on alert delivery stalled
for one minute. Database errors cannot be reported as healthy. Recovery is available while
readiness is degraded; liveness does not restart-loop an unresolved input.

## Local operator examples

```bash
python scripts/consumer_failures.py --url http://localhost:8002 list
python scripts/consumer_failures.py --url http://localhost:8002 show FAILURE_ID
python scripts/consumer_failures.py --url http://localhost:8002 retry FAILURE_ID \
  --actor local-operator --reason "Dependency restored; replay original input"
# Only structurally malformed envelopes support reject, with the same audit requirements.
```

Shared schema initialization uses Neo4j managed writes so simultaneous owner
starts retry transient schema-lock conflicts before receiving any Kafka inputs.
The exact equivalent-schema creation race is retried at most three times; other
client errors fail closed.
The live gate tests six independent initializers against an absent failure schema.
