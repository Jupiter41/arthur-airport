# RC17 and RC20 validation

Validation date 2026-11-27, Europe/Paris. RC17 and RC20 are closed.

RC17 establishes a financial acceptance boundary from the committed consumed
simulation clock. Facts up to one simulated day ahead wait in CostPendingInput.
More distant facts and facts before the epoch origin use durable quarantine.
Neither path creates financial effects or a CostInbox acceptance marker.
The one-day skew allowance is an implementation policy chosen for this finding.

Late facts in the epoch remain billable using UTC dates. Pending records retain
the original Kafka source and emit FinancialInputDeferred. Clock advancement
and restart revalidate them. Billing, inbox acceptance and removal of the pending
row commit together. Graph reset clears the financial epoch and snapshot restore
restores it with the financial owner nodes. Ordinary older ticks cannot rewind it.

RC20 introduces a shared parser that converts aware instants to UTC before
choosing the internal naive representation. Legacy naive values represent UTC.
Owner envelope parsing, schedule and startup parsers, FlightView, watermark lag,
retention and financial billing use this convention. Existing aware checkpoint
objects retain their representation. UI clock labels are verified through the
existing parseSimTime helper.

| Gate | Result |
| --- | --- |
| Built-stack integration, latest result per case | 143 passed |
| Full Linux Python suite | 1,536 passed |
| Independent transaction/crash suite | 69 passed |
| Final financial/time compatibility tests | 105 passed |
| Owner envelope offset checks | 16 passed |
| Dashboard suite, including four UTC clock label cases | 121 passed |
| Gateway suite | 48 passed |
| Final runtime source/shared hashes and image manifest | 11/11 match |
| Independent broker/Neo4j financial clock gate | 1 passed |
| Existing RC16 financial lost-ACK recovery | 1 passed |

Focused counts overlap the full suite and each other.

The financial broker gate uses separate processes and real input records. A
2030 event is quarantined while the clock is in 2024, with no ledger effects or
CostInbox acceptance. A late offset-bearing fact is accepted, a near-future fact
waits through restart, and clock catch-up bills it once. Removal and restoration
of the financial graph verifies epoch reset, checkpoint restore and retained
inbox identities. The RC16 regression verifies stable financial records through
an acknowledgement gap and audited recovery.

Regression validation found an unnecessary epoch-origin recomputation for a
large synthetic reporting day. The implementation retains the established
origin. The accounting and rate-rebuild fixtures now use their committed clock. Financial worker
fixtures consume a real clock before their domain inputs. The legacy offset
checkpoint regressions verify UTC calendar-date billing and gate occupancy charges.
Pending recovery also drains more than one 500-record batch after restart.

Images were built through scripts/docker_storage.py with separate validation
project tags. The manifest retains dirty=true and the base Git revision because
the implementation is an uncommitted workspace change. The focused infrastructure
uses Bolt 47687 and Kafka 49092. The built stack uses Bolt 57687, gateway 43000
and owners 48001 through 48009. Independent transaction workers use a separate
infra-only project.

The earlier RC18/RC19 changes are included in the shared workspace and image
cohort. Their evidence remains in their own validation directory.

Integration coverage combines 70 passing cases from the initial final-cohort run
and a 74-case remainder run after correcting the financial-rate fixture. The two
financial-rate cases overlap across the reports. The latest result for every
one of the 143 unique cases passes. integration-latest.xml and
integration-coverage.json retain that selection. The initial failed fixture
result remains in integration-initial.xml for traceability.
