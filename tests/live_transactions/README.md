# G1 live transaction gate

This suite requires **an empty, disposable Compose project with only Neo4j and
Kafka running**. Do not point it at a development simulation. It refuses foreign
flight data and resets its synthetic fixtures and owner runtime/outbox records
between cases. Missing infrastructure fails; strict CI forbids skipped checks.

```bash
python scripts/docker_storage.py build flight-service passenger-service baggage-service analysis-service sim-orchestrator
docker compose up -d --wait neo4j kafka
docker compose run --rm --no-deps kafka-init
G1_DISPOSABLE_STACK=1 REQUIRE_LIVE_STACK=1 \
  python -m pytest tests/live_transactions -q --tb=short --junitxml=g1-transactions.xml
docker compose down -v
```

Use `COMPOSE_PROJECT_NAME` and `COMPOSE_FILE` to select an isolated project and
port overrides when another stack is already running. The test harness inherits
them for every independent owner process. Worker containers execute the built owner code and baked shared/config files.
Only the test driver is mounted read-only; application source overlays are forbidden
in this gate. Rebuild the owner images through the storage guard after code changes.

Coverage for flight, passenger and baggage owners, plus analysis discovery:

- actual domain/outbox/checkpoint writes followed by rollback or abrupt process exit;
- process exit after commit, then a new worker replaying the same tick;
- competing independent tick and command processes, plus concurrent live ticks/lane commands;
- command mutation/receipt/fact rollback and redelivery;
- broker failure retention, then real Kafka delivery with stable IDs across an ack/delete gap, using the production batch publisher;
- real Kafka input replay through owner dispatch and acknowledged consumer polling;
- flight gate assignment, turnaround, vehicle, fuel and BULK summary facts;
- reconciliation of newer incident/arrival projections when the tick is a replay.
- independent discovery rollback, abrupt exits, restart before evaluation, replica contention and stable identities;
- accepted clock rewinds, stale-offset fencing, late owner observations and empty graph replacement;
- actual unsampled owner snapshots through Kafka in REALTIME/BULK, including security assistance/freeze and full fleet counts;
- owner checkpoint restoration before the first new tick, including cross-terminal baggage transit and turnaround/vehicle progress.

The separate `domain-transactions` CI job runs this suite. The existing
`full-stack` job continues to require every application service and all REST,
event-chain, financial, planning and resilience integration tests.

## RC1 lifecycle gate

`test_rc1_retention.py` uses independent owner processes and actual Neo4j
transactions for terminal missed connections and diverted arrival holds. It can
run on the disposable G1 stack above or a Neo4j-only project with cached owner
runtime images and current sources mounted by the harness. It checks rollback,
startup FlightView recovery beyond the time window, idempotent restarts, strict
archive/purge age boundaries, identity links, scans and atomic outbox facts.
As with the other G1 tests, never target an operational airport database.
See [recorded RC1 validation](../../docs/validation/rc1-2026-11-19/README.md).

## RC11 clock and backlog gate

`test_rc11_resilience.py` also needs the sim-orchestrator runtime image. CI builds
it explicitly alongside the three owners and analysis worker. The tests use
independent processes for six-hour bounded catch-up, partial-write rollback and
process death, uncertain clock commit acknowledgements, real midnight callback
retry and PROFILE checks with 40,000 history entities. See the
[RC11 validation record](../../docs/validation/rc11-2026-11-19/README.md).

## RC15 validation contract

`test_rc15_contracts.py` executes the real seed-existence query and the inbound
`airborne` repository mutation against built service images. Its startup recovery
case covers 1,000 already observed scans, rollback after staging facts, recovery
of 1,000 missing observations in two bounded transactions, repeat startup and
source timestamp/lifecycle fencing. Run it with the same disposable G1 setup.

Owner snapshot comparisons identify the current test's committed facts by their
stable event IDs. Earlier cases deliberately reuse simulation timestamps; Kafka
partition arrival order cannot identify the current fixture's observation cohort.
All expected facts must pass through the broker and production consumer before
comparing complete owner graph aggregates.
