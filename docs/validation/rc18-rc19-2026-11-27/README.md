# RC18 and RC19 validation

Validation date 2026-11-27, Europe/Paris. RC18 and RC19 are closed.

RC18 uses a unique Kafka consumer group per relay attempt at latest offsets.
Automatic commits and KafkaJS runtime restarts are disabled. Relay loss clears
coalesced frames and cached observations and reconnects browser clients.
The dashboard refreshes active owner queries after resubscription and discards
frames queued on the disconnected socket.

RC19 reuses the shared owner transaction scope and acknowledged outbox. Weather
ticks persist their chain, runtime checkpoint and envelopes together. Incident
inputs and REST mutations serialize on a runtime record and commit graph writes,
inbox markers, command receipts, alerts, protocols and delayed cascades together.
TTR changes emit IncidentTTRChanged. Resolution cancels pending descendants and
releases child protocols in the same transaction.

| Check | Result |
| --- | --- |
| Fresh built-stack integration | 143 passed |
| Linux Python unit suite | 1,514 passed |
| Gateway tests | 48 passed |
| Gateway TypeScript build | Passed |
| Linux dashboard tests | 117 passed |
| Dashboard production build | Passed |
| Ruff for shared code, both owners and new validation | Passed |
| Isolated Kafka/Neo4j crash and relay regression | 4 passed |

The relay test retains 25 historical updates behind a committed group offset,
restarts the compiled gateway and observes a current update. Historical IDs
appear in neither WebSocket events nor bootstrap frames.

Independent owner processes exit before commit, after commit before input ACK,
and after real broker delivery before the publisher observes acknowledgement.
Rollback leaves graph/checkpoint/outbox unchanged. Input replay preserves the
committed facts. Delivery replay preserves event IDs, complete envelopes, topics
and keys. Incident coverage also includes command receipts, cascading resolution
and cancellation of delayed descendants across restart.

The focused tests run against isolated infrastructure on ports 47687 and 49092.
The built stack uses a fresh database on 57687, gateway 43000 and owner ports
48001 through 48009. Images were built with the repository storage guard.
The image manifest records the base revision and dirty source flag because the
implementation is an uncommitted workspace change.

Windows diagnostics exposed locale-sensitive dashboard expectations and Windows
training-checkpoint file locking. The full dashboard suite and Python suite
pass in Linux. The dashboard build passes in the normal writable workspace.

Reproduce the focused gate with the repository virtual environment and a
compiled gateway. Set RC1819_DISPOSABLE=1, start the isolated infrastructure
with tests/relay_atomicity/infra.compose.yml, initialize its Kafka topics, then
run python -m pytest tests/relay_atomicity -q. CI includes this gate.
