# RC16 durable consumer recovery validation

Completed: 2026-11-23 (Europe/Luxembourg). **RC16 is closed.**

| Required gate | Result | Evidence |
| --- | --- | --- |
| Python unit suite | 1,514 passed, zero skips | [JUnit](unit.xml), [output](unit-results.txt) |
| Fresh built-stack integration | 143 passed, zero skips | [JUnit](integration.xml), [output](integration-results.txt) |
| Independent Neo4j/Kafka transactions | 69 passed, zero skips | [JUnit](transactions.xml), [output](transactions-results.txt) |
| Legacy migration rollback/replay | 1 passed | [JUnit](legacy.xml), [output](legacy-results.txt) |
| Gateway tests and TypeScript | 47 passed; compilation passed | [Tests](gateway-tests.txt), [compiler](gateway-build.txt) |
| Dashboard tests and production build | 117 passed; build passed | [Tests](dashboard-tests.txt), [build](dashboard-build.txt) |
| Ruff | Required scope passed | [Output](lint.txt) |
| Prometheus rule validation | 13 rules passed | [Output](prometheus.txt) |
| Runtime identity after service restarts | 11/11 verified | [Builds](built-images.json), [readiness](final-readiness.json) |
| Six independent shared-schema initializers | Passed | [JUnit](schema-concurrency.xml), [output](schema-concurrency-results.txt) |

[Machine-readable gate summary](gate-summary.json).

## Implemented contract

The [consumer recovery contract](../../architecture/CONSUMER_RECOVERY.md) applies
bounded retries, durable raw-input quarantine and explicit per-partition safe
acknowledgements to flight, passenger (including its command group), baggage,
weather, incident, cost and analysis. A failed record blocks its partition;
healthy partitions continue. Fact barriers hold simulation-clock advancement.
Valid commands before a malformed input still execute first, including commands
that must await an initial simulation tick. Tick coalescing preserves malformed
inputs and final control/pause ticks; cost retains every tick.

Neo4j retains source bytes, key, headers, timestamp, original IDs and broker
coordinates before ACK. Stable identities detect conflicting reuse of a source
position. Audited retry/rejection requests, results and transport alert outbox
records commit together. Alerts use stable event IDs and broker acknowledgements.
Only malformed envelopes can be rejected; valid domain and financial inputs
require repair/retry. The trusted internal owner API and operator CLI expose
recovery. Degraded health, readiness, metrics and Prometheus rules make unresolved
inputs and delayed alerts observable, including after process restart.

## Real failure and recovery checks

Eight new independent-process transaction cases exercise real Neo4j transactions,
Kafka partitions/committed offsets and built passenger/cost owners. They cover
process death during quarantine, after quarantine before ACK, after ACK, and after
owner replay before recovery completion. Original malformed bytes/key/headers
survive; later work stays blocked while another partition progresses. Failed
retry stays open; audited rejection releases malformed input; valid owner facts
cannot be discarded. Financial replay retains the original cost-record IDs and
creates no duplicate charge. Transient failures recover within the retry budget.
Alert rollback and broker-ACK/delete crashes retain/redeliver stable alert IDs.

The full-stack regression uses the normal background alert publisher and actual
internal HTTP API. It sends a valid command, malformed non-UTF8 bytes, then a
second valid command to one partition. The first receipt commits; the second
cannot overtake the quarantine. The test checks retained raw bytes, readiness
503, degraded health, the quarantine gauge, failed retry, audited rejection,
readiness recovery, subsequent command receipt and idempotent action replay.
The focused HTTP/schema runs overlap the mandatory suites and are not added to
their distinct counts.

## Concurrent initialization defect found by validation

The first fresh startup exposed simultaneous consumer initialization of shared
Neo4j schema. Managed write transactions retry transient schema-lock conflicts.
The new six-process regression then exposed an equivalent-index creation race
that Neo4j reports as a client error despite `IF NOT EXISTS`; the
[failed diagnostic](initial-schema-race.txt) is retained. Initialization now
reissues only that exact error at most three times, so the subsequent check sees
the committed schema. Other client errors fail closed. The final
[concurrent initialization regression](schema-concurrency.xml) passes against an
absent shared failure schema.

## Environment and provenance

The fresh `art-rc16-certified` stack uses all eleven application images built
through `python3 scripts/docker_storage.py build`, without application source
overlays. The [deployment lock](deployment-lock.json) records clean application
revision `1ea920c0ad22424566be6b66df0e5c721dd2101e` and exact image IDs. Subsequent
commits change validation evidence and documentation only. Full-stack services
use loopback ports 28001–28009, gateway 23000, dashboard 25173 and Bolt 57687.
Separate `art-rc16-g1` infrastructure runs independent owner workers on Bolt
47687; `art-rc16-legacy` uses Bolt 7688. The
[original airport inventory](original-airport-preserved.txt) retains its existing
RC14 images. All [effective reference inputs](reference-modes.json) are simulated.
Local checks use Python 3.12 and Node 24; CI specifies Python 3.11 and Node 20/22.

## Reproduction

Run from the repository root. A new checkout must build through the storage guard
and substitute its resulting immutable image tags in the overrides. The recorded
overrides pin the local validation cohort.

```bash
source docs/validation/rc16-2026-11-23/local.env.sh
docker compose up -d --no-build
.venv/bin/python scripts/validate_stack.py --report /tmp/rc16-readiness.json
.venv/bin/python scripts/verify_builds.py --project art-rc16-certified \
  --manifest docs/validation/rc16-2026-11-23/deployment-lock.json \
  --revision 1ea920c0ad22424566be6b66df0e5c721dd2101e \
  --report /tmp/rc16-builds.json

# Independent infra-only project; never target an operational airport.
export COMPOSE_PROJECT_NAME=art-rc16-g1
export COMPOSE_FILE=$PWD/docker-compose.yml:$PWD/docs/validation/rc16-2026-11-23/transactions.compose.yml
docker compose up -d --wait neo4j kafka
docker compose run --rm --no-deps kafka-init
G1_DISPOSABLE_STACK=1 REQUIRE_LIVE_STACK=1 \
  .venv/bin/python -m pytest tests/live_transactions -q --junitxml=/tmp/rc16-transactions.xml
```

RC17–RC20 remain separate findings. In particular, RC16 does not claim new
weather/incident domain-write/publication atomicity, financial clock sanity or
UI relay replay semantics. Valid inputs stay available for explicit repair and
retry; quarantining is not permission to discard domain or financial facts.

All isolated validation projects are stopped with their volumes preserved. The
original airport remains running on its existing images. No application source
overlays, skipped checks, forced readiness responses or reduced assertions were
used to obtain the final gates. Failed diagnostics are retained separately and
are not counted as passes.
