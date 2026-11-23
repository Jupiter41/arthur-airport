# RC15 mandatory validation

Completed: 2026-11-23 (Europe/Luxembourg). **RC15 is closed.**

| Required gate | Result | Evidence |
| --- | --- | --- |
| Python unit suite | 1,499 passed, zero skips | [JUnit](unit.xml), [output](unit-results.txt) |
| Fresh built-stack integration | 142 passed, zero skips | [JUnit](integration.xml), [output](integration-results.txt) |
| Independent Neo4j/Kafka transactions | 61 passed, zero skips | [JUnit](transactions.xml), [output](transactions-results.txt) |
| Legacy migration rollback/replay | 1 passed | [JUnit](legacy.xml), [output](legacy-results.txt) |
| Gateway tests and TypeScript | 47 passed; compilation passed | [Tests](gateway-tests.txt), [compiler](gateway-build.txt) |
| Dashboard tests and production build | 117 passed; build passed | [Tests](dashboard-tests.txt), [build](dashboard-build.txt) |
| Ruff | Required scope passed | [Output](lint.txt) |
| Runtime identity after service restarts | 11/11 verified | [Builds](built-images.json), [readiness](final-readiness.json) |

[Machine-readable summary](gate-summary.json). The [15 focused checks](startup-focused.xml)
overlap the complete transaction suite and are not added to its distinct count.

## Changes

The full-stack validator now supplies the actual isolated Neo4j URI to the owner
seed transaction regression. Previously remote CI ran 141 integration tests and
skipped that check, correctly failing the zero-skip gate. The validator now runs
all tests after a failure and records `integration.xml`; CI uploads that report.
Readiness remains a prerequisite rather than a substitute for integration tests.

Transaction workers now execute built owner code and its baked shared/config
files. Only independent test drivers are mounted. The old owner-source overlays
and `/g1-source` import precedence have been removed. The mandatory tests exercise
real startup seed aggregation for empty, incomplete, ready and legacy days, and
the actual passenger repository's inbound `airborne` mutation, inbox deduplication
and atomic outbox fact against Neo4j. They do not mock either failing helper.

The snapshot comparison fixture now identifies this test's committed snapshot
facts by their stable event IDs. Replaying every earlier case from offset zero
mixed snapshots with the same synthetic simulation timestamp across partitions,
which failed the previous remote REALTIME vehicle comparison. The updated fixture
still requires every committed snapshot through Kafka, dispatches the real analysis
consumer, and compares its complete security, baggage and vehicle aggregates with
the graph. A second replay fixture assumed that arrival bags always choose belt 1, while
the owner intentionally selects either terminal-A carousel using its flight hash.
It now asserts the owner-persisted terminal-A belt and verifies that the same bag
remains in that belt after tick replay. Explicit hash seeds exercise both belts.
The [interrupted diagnostic](initial-transactions-results.txt) retains the old
fixed-belt failure. No assertion or production behavior is disabled.

The existing acknowledgement/crash and pickup regressions remain mandatory:
per-bag and BULK-batch consumer ACK followed by process death before a tick;
duplicate replay, rollback, competing observation workers, missing-offset startup
recovery, and actual BULK baggage planning/publication followed by passenger ACK,
restart and claim exit.

## Restart defect found by the built-stack gate

The initial full-stack attempt exposed passenger startup replaying thousands of
arrival scans one transaction at a time. The restart/receipt test timed out, then
passenger-dependent checks failed. This attempt was stopped before accepting any
closure; its [partial integration log](initial-integration-attempt.txt) is retained.
A read-only audit of the preserved graph found 14,890 candidate collected scans,
6,988 linked to an existing passenger observation, with 6,975 already covered by
the observed timestamp. [Database audit](initial-database-audit.txt).

Startup now filters scans already covered by the durable projection, then
recovers missing/advancing scans in transactions of at most 500 inputs. Each batch
holds the owner lock, deduplicates stable inbox IDs, merges the same earliest
collection/latest carousel and observation timestamps, and atomically stages one
stable fact per input. Bootstrap still cannot move a passenger ahead of their
checkpoint. Source scan timestamps remain authoritative.

The real database regression checks that 1,000 covered scans produce no writes;
an injected failure after outbox staging rolls back observation, inbox and runtime
revision; 1,000 missing observations recover in exactly two owner transactions;
repeat startup does nothing; earlier collection and later carousel timestamps
merge correctly without moving a booked passenger. A separate [fresh-database,
single-test run](startup-standalone.xml) also passes: a null initial runtime
revision is treated as zero, so the fixture does not depend on earlier tests. Existing ACK/crash, replay and
BULK pickup regressions execute the changed recovery path too.

## Environment and provenance

A fresh `art-rc15-final` Compose project uses all eleven application images built
by `python3 scripts/docker_storage.py build`, without application source overlays.
The [original `art-ldt-g6` airport](original-airport-preserved.json) keeps all eleven
application images running unchanged. Full-stack services use loopback
ports 18001–18009, gateway 13000, dashboard 15173 and Neo4j 17687. Separate
`art-rc15-g2` infrastructure runs independent owner workers; migration tests use
`art-rc15-legacy` on Bolt 7688. All generated operational records are synthetic;
[effective reference modes](reference-modes.json) retain simulated inputs.

[Image lock](deployment-lock.json) records the clean application build revision
`6fa09921982618b75b4592a533ec7c5f0476823c` and exact image IDs. Later commits change
validation scripts, test drivers and documentation, not application/shared/config
content. [Runtime verification](built-images.json) verifies all eleven images
against the checkout and lock, including every emitted frontend asset's SHA-256.
Local tests use Python 3.12 and Node 24; CI specifies Python 3.11 and Node 20/22.
The normal simulation workload and watermark/backpressure remain enabled.

## Reproduction

Run from the repository root. For a new checkout, build through the storage guard
and substitute the resulting immutable image tags into the two Compose overrides;
the recorded overrides deliberately pin this validation's local images.

```bash
source docs/validation/rc15-2026-11-23/local.env.sh
docker compose up -d --no-build
.venv/bin/python scripts/validate_stack.py --report /tmp/rc15-readiness.json
.venv/bin/python scripts/verify_builds.py --project art-rc15-final \
  --manifest docs/validation/rc15-2026-11-23/deployment-lock.json \
  --revision 6fa09921982618b75b4592a533ec7c5f0476823c \
  --report /tmp/rc15-builds.json

# Independent infra-only project; never point it at an operational airport.
export COMPOSE_PROJECT_NAME=art-rc15-g2
export COMPOSE_FILE=$PWD/docker-compose.yml:$PWD/docs/validation/rc15-2026-11-23/transactions.compose.yml
docker compose up -d --wait neo4j kafka
docker compose run --rm --no-deps kafka-init
G1_DISPOSABLE_STACK=1 REQUIRE_LIVE_STACK=1 \
  .venv/bin/python -m pytest tests/live_transactions -q --junitxml=/tmp/rc15-transactions.xml
```

The required CI jobs are lint, Python units, gateway tests, Node/dashboard builds
and tests, built-image full-stack integration plus immutable cohort verification,
independent domain transactions, and isolated legacy migration transactions.
The local full-stack gate uses the same validator and zero-skip policy as CI.

All isolated validation projects are stopped after verification with their volumes
preserved. The original airport remains running on its existing image IDs. No
application patches, source overlays, forced health responses, skipped checks or
reduced assertions were used to obtain the final gates. The initial failed and
interrupted diagnostics are retained separately and are not counted as passes.
RC16-RC20 remain open; this closes validation coverage and the defects discovered
while running its required gates, not those separate findings.
