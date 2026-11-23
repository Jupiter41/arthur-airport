# Data-flow & event-driven behaviour review

Review date: 2026-11-16 · Reviewed commit: `1e7b16d` (main, clean)
Reviewed stack: `art-ldt-g6-*` compose project. It had been running continuously for about 23 simulated days at 60× (sim day 23–24, 2024-07-07 → 07-08).

> **RC16 closed — 2026-11-23.** Covered Python consumers now use bounded retries,
> durable lossless quarantine, explicit ordered acknowledgements and audited recovery.
> Valid domain/financial facts require repair and retry. Internal recovery APIs,
> readiness, metrics and transport alerts expose blocked work. Crash/replay,
> partition ordering, financial deduplication and concurrent startup checks pass.
> 1,514 unit, 143 integration and 69 independent transaction tests pass with zero skips;
> all eleven immutable images are verified after restart.
> [Closure evidence](docs/validation/rc16-2026-11-23/README.md). RC17–RC20 remain open.

> **RC15 closed — 2026-11-23.** Mandatory gates now execute built owner images,
> require every integration check, and identify snapshot cohorts by committed fact IDs.
> The built-stack gate exposed and fixed a passenger restart bottleneck: covered scans
> are filtered and missing observations recover in bounded atomic batches.
> 1,499 unit, 142 integration and 61 independent transaction tests pass with zero skips;
> gateway/dashboard tests and builds, legacy migration and all eleven image identities pass.
> [Closure evidence](docs/validation/rc15-2026-11-23/README.md). RC17-RC20 remain open.

> **RC14 closed — 2026-11-20.** The original `art-ldt-g6` airport now runs
> eleven immutable, verified images from clean revision `04038a4`, with baked
> shared code/configuration and fail-closed integrity/cohort checks. Of 659,872
> legacy bags, 326,005 IDs were proved from existing links and 333,867 retained
> as unprovable history. No identities were invented. Arrival, transfer, pickup,
> six-hour outage recovery and day-boundary/restart checks pass on that deployment.
> [Closure evidence](docs/validation/rc14-2026-11-20/README.md). RC17-RC20 remain open.

> **RC13 closed — 2026-11-20.** Initial settings derive from airport configuration;
> saved requests and application modes are distinct from effective owner observations.
> Built-image cold start, explicit lane application/replay, durable restart, owner
> outage and future-manifest checks pass.
> [Closure evidence](docs/validation/rc13-2026-11-19/README.md). RC14 and RC15 closures are recorded above.

> **RC11 closed — 2026-11-19.** Late checkpoint commit errors now participate
> in retry/acknowledgement policy, and failed midnight barriers cannot advance
> into an unseeded day. Seven real database/Kafka fault/profile regressions,
> six restart checks and 1,493 unit tests pass. A live six-hour owner outage
> converges to the current clock in 37.47 seconds at 60x without operator resume.
> [Closure evidence](docs/validation/rc11-2026-11-19/README.md). RC16 and RC14 closures are recorded above.

> **RC7 / RC8 / RC12 closed — 2026-11-19.** Real cold start, owner inbound
> transitions, named links/transfers, 23:30/midnight seeding and durable collection
> recovery pass without application workarounds. See [closure evidence](docs/validation/rc7-rc8-2026-11-19/README.md).
> Current gates: 1,490 Python unit tests, 142 integration tests, 50 distinct live
> transaction regressions, gateway/dashboard tests and builds, and Ruff pass.
> Existing-airport rollout and legacy-data disposition remain under RC14.

> **RC1 closed — 2026-11-19.** Terminal missed-connection retention and diverted-arrival
> baggage disposition now meet RC1's closure criteria. See [closure evidence](docs/validation/rc1-2026-11-19/README.md).
> The review remains open for the other findings; deployment verification stays under RC14.

> **Historical closure revalidation — 2026-11-17, commit `0ae109a`: DO NOT CLOSE.**
> [Full report and reproducible evidence](docs/validation/data-review-2026-11-17/README.md).
> The current orchestrator fails cold start on its seed-existence Cypher query;
> after a disposable-only correction, inbound `airborne` passenger transitions
> poison the consumer because the repository rejects that status. Reopen RC7/RC8.
> Collection observations remain volatile across acknowledgement/crash and are
> suppressed in BULK; known-bag carousel events can move deplaning passengers.
> RC1 also misses terminal missed connections and diverted-flight bag holds.
> The running airport still has pre-RC7/RC8 owner images with current shared mounts.
> Settings disagree with owner capacities. New RC12–RC20 track the remaining
> findings, including promoted L2/L3/L6/L7/L8.
> Unit/gateway/dashboard checks pass, but the unchanged full-stack startup fails;
> the conditional integration repeat passed 139/142 and the independent-process
> transaction gate passed 34/36, with stale fixtures still requiring correction.
> Earlier “done” notes below are historical implementation claims, not closure.

The question was why data sources and events feel **slow** and are **sometimes wrong**.
Every finding below was checked against the running system (Kafka offsets/latency, Neo4j
PROFILE / `SHOW TRANSACTIONS`, graph queries, checkpoint benchmarks) and traced to the code
that causes it. Findings are grouped by **root cause**, not by symptom, because several visible
problems share one cause.

---

## 0. TL;DR

The original review identified RC1–RC11. Closure revalidation adds RC12–RC20, including
promotion of five unresolved lower-level findings. RC1, RC7, RC8, RC11 and RC12
are closed with 2026-11-19 evidence; RC13 and RC14 are closed with completed
2026-11-20 validation below; RC15 is closed with 2026-11-23 mandatory built-image validation. Previously
completed implementation work is retained, but the review remains open until the new
closure criteria are met. See the [revalidation report](docs/validation/data-review-2026-11-17/README.md).

| #    | Root cause                                                                                                                                                           | Main visible symptom                                                                                                                                               | Severity   | Done?       | Note                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------- | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| RC1 | Live graph/history separation and bounded hot-path queries | Historical graph growth caused 1–2 s owner ticks | 🔴 High | ✅ Closed | Existing bounded-query/archive fixes retained. Terminal missed connections now archive by `missed_connection_at`; diverted-arrival holds receive atomic owner disposition/scan/facts and restart recovery, then indexed age-based archival/purge. [2026-11-19 closure evidence](docs/validation/rc1-2026-11-19/README.md). Deployment remains RC14. |
| RC2  | Each owner rewrites its **whole in-memory state** as one JSON property **every tick**; the baggage one grows without bound (8.6 MB)                                  | baggage-service at 100% CPU, processing about 0.45 ticks/s                                                                                                         | 🔴 High    | ✅ Done     | `inducted_bag_ids` no longer persisted, decode skipped when in sync, double deepcopy removed; checkpoint 8.6 MB → 0.17–2.2 MB, baggage CPU 100% → ~30% (`78a9975`)                                                                                                                                                                                                                                                                                                                                                                                           |
| RC3  | The outbox drains in 100-row round trips, and every bag/passenger transition is published twice (per-entity + batch)                                                 | +0.5–1.3 s before an event reaches Kafka; 340 baggage msgs/s                                                                                                       | 🟠 Medium  | ✅ Done     | Outbox drains 1,000 rows per round trip with delete+read in one query, woken by tick commits; each transition published once (tick hops batch-only, random 2% passenger sampling removed); cost-service unsubscribed from baggage/passenger streams (`dfe4e77`, `9d9e794`)                                                                                                                                                                                                                                                                                   |
| RC4  | The clock is open-loop with no back-pressure. Services read **other domains' live state from the shared Neo4j** instead of the event stream                          | passengers deplane/depart from a polling sweep, up to 64 sim-min late; causality broken                                                                            | 🔴 High    | ✅ Done     | Event-fed FlightView + BoardingProgress replace live cross-domain decision reads; tick watermark (`sim.watermark`) holds the clock on owner lag; reconciliation boot/hourly only; analysis evaluates on a sim-time cadence (`e08a5f9`, `f4981d9`, `97239a5`, `dc79fb3`). Revalidation sampled 9,146 batch transitions with no reconciliation reason; built-image restart coverage is recorded under RC15; poison-message policy remains RC16                                                                                                                                                        |
| RC5  | Passenger flow is a step function (whole flight checked in at T-120 and sent to security at T-45). Boarding isn't gated by flight state                              | 80% of departures delayed ≥30 min ("boarding_incomplete"); 11.5% of pax board **after** their flight left; no-show rate 0.08% instead of 3%                        | 🔴 High    | ✅ Done     | Spec contradiction resolved in favour of §3: per-passenger `show_up_at` (Beta(3,2) over [T-180, T-45]) drives check-in and security; deterministic per-passenger no-show draw at show-up over the whole cohort; check-in/gate/boarding only for flights still `scheduled`/`boarding`/`delayed`; non-boarded passengers → `missed_flight` on departure; default lanes A 8 / B 12 / C 8 (`6c5cd00`). Verified live on a reset stack (see RC5 status)                                                                                                           |
| RC6  | Baggage-system capacity (1,800 bags/h) is less than generated demand (peak 4,900/h), and the departure handler hides the deficit by teleporting bags                 | 27–37% of departing bags are "in_hold" **without ever being screened**                                                                                             | 🔴 High    | ✅ Done     | Checked bags/pax 1.56 → ~0.9 (per-type λ, no one-bag floor); BHS A 1,800 / B 3,000 / C 1,800 per h, sorting 5,400, all from `airport.yaml`; seed-time check peak ≤ 85% of slowest stage; departure short-ships unloaded bags with `BaggageMissedFlight` instead of teleporting them to `in_hold` (`5220472`); three bugs found live fixed in `b35db23`. Verified live on a reset stack                                                                                                                                                                       |
| RC7 | Seeder ownership, links and inbound lifecycle | Historical anonymous arrival bags and phantom airborne passengers | 🔴 High | ✅ Closed | Real startup aggregation and airborne repository fixed; owner tag allocation also fixes a cold-start collision. Fresh full stack crosses 23:30/midnight with all 76 batches accepted, 16,570 named bags, 910 passenger / 848 bag transfers and zero phantom airborne passengers. [Closure evidence](docs/validation/rc7-rc8-2026-11-19/README.md). Deployment remains RC14. |
| RC8 | Missed-trigger recovery and consumer restart convergence | Historical arrival holds stranded; collection lost after ACK or in BULK | 🔴 High | ✅ Closed | Earliest offsets and atomic reconciliation retained. Durable passenger observations survive ACK/process death; startup snapshots cover expired inputs, BULK collection is unsuppressed, and real old arrived-flight holds complete after restart. RC1 retention and RC12 observation dependencies satisfied. [Closure evidence](docs/validation/rc7-rc8-2026-11-19/README.md). |
| RC9  | The gateway forwards the raw firehose to browsers, and the dashboard does no-op store writes per event                                                               | about 450 WS msgs/s per tab; ~280 useless React store updates/s                                                                                                    | 🟠 Medium  | ✅ Done     | Gateway UI delivery policy (`wsDeliveryPolicy.json`): flight/incident/alert facts immediate, clock + snapshots coalesced to the latest per key every 1 s, batch facts as payload-free refetch hints, per-entity facts dropped; dashboard no-op handlers removed, `updateZone` no-op on empty patch, query invalidation throttled to 1/s per key (`3f9d4e5`). Revalidated at ~10.9 domain messages/s and 18.6 KB/s; stale replay is separately open as RC18                                                                                                   |
| RC10 | The gateway builds data-source health itself (hardcoded) instead of the adapters reporting it                                                                        | ADS-B shown as `adsb.lol · active` while `ADSB_ENABLED=false` and 0 aircraft                                                                                       | 🟡 Low–Med | ✅ Done     | Owners report a `SourceHealth` block (enabled, items, wall ingest/error, sim observation); gateway derives `unavailable/disabled/error/stale/active` with a reason and clock-labelled timestamps; new `GET /flights/adsb/source` (`83feb91`). Unit-tested                                                                                                                                                                                                                                                                                                    |
| RC11 | Planner traps, coalesced catch-up and clock checkpoint/day-boundary failures | Historical six-hour owner stall followed by whole-airport auto-pause | 🔴 High | ✅ Closed | Original bounded queries and ≤5-minute transactions retained. Checkpoint results are consumed inside retry policy; failed midnight barriers pause before the new day and retry on resume. Real six-hour partial-crash recovery, 40k-history PROFILE checks, database interruption and moving-clock convergence pass. [2026-11-19 evidence](docs/validation/rc11-2026-11-19/README.md). RC16 poison policy and RC14 rollout remain separate. |
| RC12 | Arrival baggage observation durability and lifecycle guards | Historical volatile collection and premature carousel positioning | 🔴 High | ✅ Closed | Observation/inbox/outbox commit before ACK; early inputs persist independently of passenger creation, claim lifecycle gates location, and owner ticks fence source timestamps. Actual BULK planner → Kafka → passenger ACK/death/restart exits claim. [Closure evidence](docs/validation/rc7-rc8-2026-11-19/README.md). |
| RC13 | Settings defaults and saved preferences diverged from effective owners | Historical lanes 4/3/4 and sorting 1,800/h versus owners 8/12/8 and 5,400/h | 🟠 Medium | ✅ Closed | Config-derived initial preferences; explicit application modes; gateway owner observations fail to unknown on outage. UI uses durable owner lane commands and labels future/configuration-only/stored-only requests. Built-image cold start, restart, replay and future-manifest application pass. [Closure evidence](docs/validation/rc13-2026-11-19/README.md). RC14 rollout remains separate. |
| RC14 | Mixed owner/shared revisions invalidated deployment verification | Historical images differed from checkout and old graph had anonymous bags | 🔴 High | ✅ Closed | Original airport volumes upgraded to eleven immutable images with verified revision/source/artifact/shared/config identity. Proven IDs restored from existing links; unprovable bags/scans retained outside live indexes. Real arrival/transfer/pickup, six-hour outage, next-day and restart checks pass; original operating profile restored. [2026-11-20 evidence](docs/validation/rc14-2026-11-20/README.md). |
| RC15 | Validation coverage and fixtures lagged owner/event contracts | Local subsets missed startup/restart defects and CI skipped required coverage | 🟠 Medium | ✅ Closed | Built-image gates, real startup/airborne repository and ACK/crash/BULK pickup coverage; exact snapshot cohorts; bounded durable bootstrap recovery. 1,499 unit / 142 integration / 61 transactions, zero skips, 11 verified images. [2026-11-23 evidence](docs/validation/rc15-2026-11-23/README.md). |
| RC16 | Consumer failures retry indefinitely without quarantine or recovery policy | Historical valid inbound event stalled passenger-service by 124 sim-minutes | 🔴 High | ✅ Closed | Bounded retries, durable raw-input quarantine, partition barriers, audited retry/rejection, durable alerts and degraded health. Real crash/ACK gaps, malformed and valid-but-rejected facts, stable financial replay, ordered HTTP recovery and concurrent startup pass. [2026-11-23 evidence](docs/validation/rc16-2026-11-23/README.md). |
| RC17 | Financial events are not checked against the simulation clock                                                                                                        | A 2030 event is accepted into CostInbox while the simulation is in 2024                                                                                            | 🟠 Medium  | ❌ Open     | Promoted L3; isolated reproduction in the report; [report](docs/validation/data-review-2026-11-17/README.md)                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| RC18 | Gateway relay treats committed-offset backlog as live observations                                                                                                   | Restart can replay historical facts to browsers despite RC9 coalescing                                                                                             | 🟠 Medium  | ❌ Open     | Promoted L6; source-confirmed, live gateway was not disrupted; [report](docs/validation/data-review-2026-11-17/README.md)                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| RC19 | Weather and incident writes are not atomic with their published facts                                                                                                | Crash between DB commit and publication loses a fact; TTR update/resolve also split                                                                                | 🔴 High    | ❌ Open     | Promoted L7; source-confirmed failure window remains; [report](docs/validation/data-review-2026-11-17/README.md)                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| RC20 | Timestamp parsing discards offsets instead of converting to UTC                                                                                                      | 12:00+02:00 becomes naive 12:00, two hours later than the actual UTC instant                                                                                       | 🟠 Medium  | ❌ Open     | Promoted L8; deterministic FlightView reproduction; [report](docs/validation/data-review-2026-11-17/README.md)                                                                                                                                                                                                                                                                                                                                                                                                                                               |

### Validation on fresh stacks (2026-11-17)

RC1–RC6 and RC9–RC11 were re-validated end to end on `down -v` stacks (default settings,
60×), across the day-1 cold start, the 23:30 seeding, the day-2 archival window, a forced
purge batch and a 90 s passenger-service outage. The run found five problems, all fixed:

| Finding (live)                                                                                                                                                                                                                                                                                                           | Fix                                                                                                                                                                          | Commit    |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| **RC5 cold start still flooded security**: the first passenger tick ran before `FlightsScheduled` reached the FlightView, so the warm start placed 0 passengers and check-in then released ~4,000 overdue ones at once. 23 of 31 early departures `boarding_incomplete`, 13% `missed_flight`, terminal A security 51 min | Warm start runs on the first early tick whose FlightView knows a departure (once per process, marked done post-commit)                                                       | `2a0f4ee` |
| **RC6 cold start short-shipped bags**: every departing bag started `dropped_off`; ~6,600 were inducted in the first hour and the 05:00–08:59 departures short-shipped 2,513 bags (36–74%)                                                                                                                                | Baggage warm start: bags whose passenger's show-up + check-in + free-flow BHS time has passed are placed `loaded` with a full induction→screening→sorting→make-up scan trail | `0e839c8` |
| **RC4/RC1 analysis re-projection stalled everyone**: each evaluation read 91k bags (13 MB: next-day `dropped_off` + in-hold) and every finished flight, ~9 s back-to-back, with 3–8 s global tick stalls at 21:43 / 22:13                                                                                                | Projection reads only targetable bags (in the BHS / on a belt: 145 rows, 39 ms) and flights of the last 12 sim-h                                                             | `2900d46` |
| **Analysis ranking deep-copied the world**: 10 recommendations × 60 simulated minutes deep-copied ~470 flights each minute, 2.4 s per evaluation even with 0 bottlenecks                                                                                                                                                 | Action-free effect ticks copy only the security queues (same results)                                                                                                        | `c772032` |
| **RC2 flight checkpoint grew**: `FlightRuntime` reached 1.06 MB; `crew_delay_drawn` / `ctot_assigned` / `diversion_drawn` kept every flight id ever drawn                                                                                                                                                                | Markers kept only for active flights (60 / 18 / 13 entries after the fix)                                                                                                    | `4003137` |

Measured after the fixes:

| RC   | Check                       | Result                                                                                                                                                                                              |
| ---- | --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| RC1  | archival on day 2 / purge   | 37.7k pax, 35.7k bags, 149k scan events archived; archivable backlog ≈ one pass of inflow. One forced purge batch: 1,000 bags + 3,000 scan events and 1,000 pax deleted, `EntitiesPurged` delivered |
| RC1  | resources at the day-1 peak | Neo4j 35% CPU; passenger tick avg 215 ms (p95 538), baggage 93 ms                                                                                                                                   |
| RC2  | checkpoints                 | baggage 0.08–0.38 MB, passenger 0.05–0.37 MB, flight ≈1.07 MB, bounded by the fleet (turnaround plans 223 aircraft, vehicle pool)                                                                   |
| RC3  | tick→broker                 | p50 0.13–0.40 s, p95 ≤ 0.62 s for every fact type; outboxes 0–5 rows; per-bag facts only `in_hold`/`on_carousel`/`collected` + event-driven `arrived`                                               |
| RC4  | causality                   | 0 reconciliation transitions in 150 s of daytime traffic (was 48%); 64,921 boarded passengers left with their flight (lag 0 min, none before it); all owners within 1 tick of the clock             |
| RC4  | back-pressure               | passenger-service stopped 90 s: clock held 534 iterations while it lagged, resumed once it went stale (30 s), backlog of 70 sim-min replayed in < 10 s after restart, 0 errors                      |
| RC5  | two days, 420 departures    | avg delay 2.2 min, 9 ≥ 30 min (2%), 15 `boarding_incomplete` (3.6%), 0 boarded after departure, 0.65% `missed_flight`, 3.1% no-show; security queues 0 at 09:30                                     |
| RC6  | holds                       | 29,734 bags in holds, 0 without a screening scan; 0 short-shipped from 05:00 on day 1 after the warm-start fix; induction across all three terminals                                                |
| RC9  | one dashboard tab           | 12–13 msg/s, ~18 KB/s (was ~450 msg/s)                                                                                                                                                              |
| RC10 | `/api/v1/data-sources`      | ADS-B `disabled · disabled by configuration`; weather, flights-sim, passengers, baggage `active · fresh`                                                                                            |
| RC11 | Planner traps, coalesced catch-up and clock checkpoint/day-boundary failures | Historical six-hour owner stall followed by whole-airport auto-pause | 🔴 High | ✅ Closed | Original bounded queries and ≤5-minute transactions retained. Checkpoint results are consumed inside retry policy; failed midnight barriers pause before the new day and retry on resume. Real six-hour partial-crash recovery, 40k-history PROFILE checks, database interruption and moving-clock convergence pass. [2026-11-19 evidence](docs/validation/rc11-2026-11-19/README.md). RC16 poison policy and RC14 rollout remain separate. |

Observations from that run, fixed afterwards (2026-11-17, verified on the running stack):

| Observation                                                                                                                                                                                                     | Fix                                                                                                                                                                                                                                               | Commit    |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| Neo4j discarded and recompiled cached plans in bursts while the graph grew (~1,500 discards/h, `NodesAllCardinality` divergence ≈ 0.5 over the decayed 0.75 threshold)                                          | `dbms.cypher.statistics_divergence_threshold` 0.9, `min_replan_interval` 60 s; empty→populated changes still replan. After the restart: 8 discards in 3 min (all cold-start selectivity), was ~25/min                                             | `e59e79a` |
| Slowest passenger phase: the connection check read every live-status `connection=true` passenger (each not-yet-landed arrival of the day + next-day booked, ~13k rows, 0.2–0.65 s; >0.5 s in 118 of 348 runs/h) | Reads only connecting passengers of arrival flights within −3 h/+4 h (FlightView ids): 16 ms for 30 flights; phase avg 398 → 112 ms live                                                                                                          | `bf5b95a` |
| **Connection monitoring was dead**: the seeder always wrote `connection_flight_id = None`, so no passenger ever got a risk level or a connection alert, and analysis connection clusters never matched          | Connections live on the inbound leg: a connecting arrival passenger gets one of the 6 earliest same-day departures 80–240 min later; departure passengers are not flagged                                                                         | `56140ae` |
| At an owner crash the clock was held until the owner turned stale (`WATERMARK_STALE_S` = 30 s)                                                                                                                  | Owners send `OwnerHeartbeat` every 2 s from a thread and `OwnerStopped` on shutdown; missing beats for 7 s ⇒ down. Live `docker kill` of passenger-service: clock held 1 s at the lag limit, owner stale after 7.5 s, backlog replayed on restart | `6903e68` |
| `equipment_failure_drawn` was keyed by aircraft: one equipment-failure draw per aircraft for the whole simulation                                                                                               | Keyed by turnaround (arrival flight id), markers kept only for planned turnarounds                                                                                                                                                                | `c45fca6` |
| `CostRecorded` was the largest UI stream left (≈3.5 msg/s, `immediate`)                                                                                                                                         | `latest` class: newest envelope at most once per `WS_COALESCE_MS` (≤ 1 msg/s); the UI only refetches the cost summary                                                                                                                             | `e71c24b` |

Follow-up (same day): connecting passengers now **transfer**. At the end of deplaning a
connecting passenger whose onward flight is still open is re-linked `ON_FLIGHT` to it
(`inbound_flight_id` / `transfer_at` kept), goes `airside` with a 10-min transfer dwell and
follows the departure flow (gate, boarding, `missed_flight`); one whose onward flight has gone
becomes `missed_connection` with an alert. The seeder only assigns onward flights with free
seats and adds transfers to their `pax_count`. Live check (251 connecting passengers on 8
inbounds): 248 transferred and boarded their onward flight (e.g. transfer 16:27 → gate 16:45 →
boarded 17:00 for a 17:35 departure), every passenger kept exactly one `ON_FLIGHT`; 3
special-assistance passengers were declared missed by the risk rule (≈ 64 min left < MCT +
2.5× walking).

Bags follow (same day): a connecting passenger's checked bags are seeded as **transfer bags**
(`in_hold` on the inbound, `CARRIES` from the passenger, `transfer_flight_id`); anonymous arrival
bags are drawn for the other passengers only. When the inbound reaches the gate, baggage-service
re-links each transfer bag whose onward flight is open to that flight and puts it back in the BHS
(`dropped_off` at `transfer-{T}`), in the same transaction as the belt bags; induction, screening,
sorting, make-up, the hold and short-shipping then apply unchanged. Transfer bags raised the
seeded BHS peak by ~13%: terminal A went over the 85% headroom on one of three generated days and
the live day-6 seeding warned for terminal B (08:00 peak 2,366 local + 453 transfer bags = 2,819 >
2,550), so induction and screening went from 1,800 to 2,100 items/h for A/C and from 3,000 to
3,400 for B (no violation over seven generated days, nor for live day 6). Live check (263
transfer bags on 7 inbounds): 262 flew in their onward flight's hold with their passenger, 1
was flagged at screening, none short-shipped or on a carousel; e.g. transfer-C 17:42 → make-up
17:45 → onward hold 19:05.

### Fixes applied (2026-11-16)

**Round 1** (commit `78a9975`):

| Change                                                                                                                                                                                                                                     | Where                                                                          | Addresses  |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------ | ---------- |
| `inducted_bag_ids` removed from the persisted checkpoint (kept as a per-tick copy, rebuilt from `Baggage.status`, so it's bounded to bags still on the belt). Legacy checkpoints still restore via a new `SnapshotCodec(retired_fields=…)` | `baggage-service/kafka/consumer.py`, `_common/checkpoint.py`                   | RC2        |
| `run_tick` decodes the stored checkpoint only when the in-memory `last_tick_sim_time` differs from the committed one                                                                                                                       | `_common/transaction_scope.py`                                                 | RC2        |
| Second `deepcopy(conveyor)` skipped inside `run_tick` (the candidate is already a disposable copy)                                                                                                                                         | `baggage-service/kafka/consumer.py`                                            | RC2        |
| Baggage by-status gauge every 60 ticks (`BAGGAGE_STATUS_GAUGE_INTERVAL_TICKS`). The passenger gauge reads the existing 15 s flow projection instead of querying inside the tick                                                            | baggage / passenger consumers, `passenger-service/services/flow_projection.py` | RC1        |
| Induction query starts from in-window departures in live states, with per-flight expansion (`CALL {}`): **2.6M → 46k db hits**                                                                                                             | `baggage-service/db/neo4j.py`                                                  | RC1        |
| Reconciliation query pinned to per-passenger expansion (`CALL {}`): the old plan held about 1.5M rows in a hash join, **713 MiB → negligible**                                                                                             | `passenger-service/db/neo4j.py`                                                | RC1 / RC11 |
| Coalesced clock gaps replayed as ≤5-min owner ticks (`catch_up_times`, `CATCH_UP_MAX_STEP_MIN`)                                                                                                                                            | `_common/transaction_scope.py`, baggage / passenger consumers                  | RC11       |

**Round 2** (closing the three items left open by round 1):

| Change                                                                                                                                                                                                                                 | Where                                                     | Addresses  |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- | ---------- |
| Clock checkpoint retries `TransientError` / `ServiceUnavailable` / `SessionExpired` with 0.2 → 2 s backoff, and pauses only after the retries fail                                                                                     | `sim-orchestrator/services/runtime_state.py`              | RC11       |
| Next-day seeding runs as a background task at 23:30. A new `on_day_start` clock callback waits for it at midnight only if it hasn't finished (it only can be late at very high speeds), and reseeds inline if it failed                | `sim-orchestrator/services/clock.py`, `main.py`           | RC11       |
| Neo4j heap 1G → 2G (transaction pool 0.7 → 1.4 GiB) and page cache 512M → 2G, both env-overridable (`NEO4J_HEAP_MAX`, `NEO4J_PAGECACHE`)                                                                                               | `docker-compose.yml`, `docs/infra/DOCKER.md`              | RC1 / RC11 |
| Baggage `_prepare_tick` re-reads the full pipeline only after a checkpoint restore, plus every 60 ticks as a safety net. Event handlers already keep the conveyor in sync                                                              | `baggage-service/kafka/consumer.py`, `TickScope.restored` | RC1        |
| Passenger FSM reads bounded to rows the rule can act on: booked ≤ T-120, checked_in ≤ T-45, airside ≤ gate-open, and deplaning/customs/claim by their own due timestamps (`get_passengers_by_status(due_field=…)`, whitelisted fields) | `passenger-service/db/neo4j.py`, `kafka/consumer.py`      | RC1        |
| Lean security-queue reconcile (3 columns, no Flight/Gate expansion)                                                                                                                                                                    | `passenger-service`                                       | RC1        |
| Connection check seeks the status index instead of label-scanning every passenger for `connection: true` (no index exists): **4.0M → 665 db hits, 1.5 s → 2 ms** (same result set, checked atomically)                                 | `passenger-service/db/neo4j.py`                           | RC1        |
| Arrival bags on a carousel already mapped for their flight skip the per-bag flight read and write. The tick places later passengers                                                                                                    | `passenger-service/kafka/consumer.py`                     | RC3        |
| Tick observability: `service_tick_processing_seconds` (the existing P6-3 profiler, now wired in) and a new `service_tick_phase_seconds{phase}` covering passenger FSM phases and event handlers                                        | `_common/_profiler.py`, baggage / passenger consumers     | –          |

Unit suite: 1340 → **1352 passing**, with a test for each behaviour above.

**Measured live** on the `art-ldt-g6` stack at daytime load (≈44k baggage events per 2 min, the
same as the 08:00 peak), using the default 2G/2G Neo4j settings:

| Metric                                               |                                   Before |                                                           After |
| ---------------------------------------------------- | ---------------------------------------: | --------------------------------------------------------------: |
| Baggage checkpoint size                              |                         8.6 MB (growing) | 2.2 MB at peak / 0.17 MB at night, no longer grows with history |
| Baggage CPU                                          |                                   99.96% |                                                            ≈30% |
| Passenger CPU                                        |                                      85% |                                                            ≈22% |
| Neo4j CPU                                            |                                  81–144% |                                                        **≈46%** |
| Passenger tick (avg)                                 |               1,025 ms (budget 1,000 ms) |                                                      **319 ms** |
| Clock ticks processed by passenger / emitted (2 min) |           97 / 117 (coalescing, lag 3–7) |              **120 / 116**, consumer lag 1 (the tick in flight) |
| BaggageStatusChanged tick→produce p50 / p95          |                            2.92 / 4.03 s |                                               **0.17 / 1.08 s** |
| PassengerStatusChanged tick→produce p50 / p95        |                            2.83 / 4.84 s |                                               **0.67 / 1.01 s** |
| Clock across 23:30 seeding                           | ~20 s stall (41 of 60 ticks that minute) |                                       worst tick gap **1.19 s** |
| Passenger 6 sim-h backlog after the RC11 stall       |               never recovered (OOM loop) |                               replayed in bounded steps, 0 OOMs |

What's left after outbox delivery is the fixed 0.5–0.7 s produce→broker wait (RC3 outbox polling).
Round 3 below closes it, together with RC1 retention. RC4–RC10 are model and contract changes,
still open as described below.

**Round 3** (closing RC1 and RC3):

| Change                                                                                                                                                                                                                                                                                                                                                                                         | Where                                                              | Addresses                                                              |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ | ---------------------------------------------------------------------- |
| Outbox drain: 1,000-row batches (`OUTBOX_BATCH_SIZE`), acked rows deleted in the same query as the next read, loop woken by `outbox.notify()` after each tick commit (250 ms settle window) instead of a 1 s idle sleep; `linger.ms=10`                                                                                                                                                        | `_common/outbox.py`, `transaction_scope.py`, `kafka_runtime.py`    | RC3                                                                    |
| One granularity per transition: baggage tick hops (`inducted/screening/sorting/loaded`) travel only in `BaggageStatusBatchChanged` (now with `previous_status`, `flight_id`); per-bag facts kept for `in_hold/on_carousel/collected`. Passenger tick transitions batch-only; random 2% sampling and duplicate reconciliation facts removed (reason moved onto the batch group) — also fixes L1 | baggage / passenger consumers, `EVENT_BUS.md` granularity contract | RC3, L1                                                                |
| analysis-service follows `BaggageStatusBatchChanged` for per-bag targets                                                                                                                                                                                                                                                                                                                       | `analysis-service`                                                 | RC3                                                                    |
| cost-service no longer subscribes to `baggage.events` / `passengers.events`, and filters `event_type` before validation                                                                                                                                                                                                                                                                        | `cost-service/kafka/consumer.py`                                   | RC3                                                                    |
| Lifecycle retention, off the tick path: `Passenger`/`Baggage`/`ScanEvent` → `*Archive` labels 24 sim-h after `departed_airport` / `collected` / departed `in_hold`; `DETACH DELETE` 168 sim-h later; each batch stages `EntitiesArchived`/`EntitiesPurged`. Stale arrival `in_hold` bags (RC8) stay live, skipped by a keyset cursor                                                           | `_common/retention.py`, `*/services/retention.py`, `DATA_MODEL.md` | RC1                                                                    |
| Inbox markers stamped with `seen_at` (Neo4j wall ms), legacy markers backfilled once, pruned after `INBOX_RETENTION_H=168`                                                                                                                                                                                                                                                                     | `_common/outbox.py`, cost ledger, flight/passenger/baggage/cost    | RC1, L5                                                                |
| analysis drops archived and collected bags from `baggage_targets`                                                                                                                                                                                                                                                                                                                              | `analysis-service/services/state.py`                               | L4 ✅ (round 3: archived/collected bags leave targets and the rebuild) |
| flight-service per-flight pax/bag counts traverse `ON_FLIGHT`/`LOADED_ON` without labels, so archived history still counts                                                                                                                                                                                                                                                                     | `flight-service/db/neo4j.py`                                       | RC1                                                                    |

Found while deploying round 3: the first `in_hold` sweep used an `OR` keyset predicate that
Neo4j planned as a union + sort over 1.39M bags (5.7M db hits, ~6 s/batch), and every archive
transaction queued behind the tick on the owner revision lock. Ticks hit their 1 s budget during
the backlog drain. Fixed in `8e1c160`: two hinted, index-ordered seeks (10k db hits, 16 ms),
retention facts at a fixed revision 0 (no lock), pacing with pause ≥ batch duration.

Unit suite: 1352 → **1374 passing**.

**Measured live** on `art-ldt-g6` (default 2G/2G Neo4j), _while_ the one-time retention backlog
(≈2.6M bags, 1.9M passengers, 9.7M scan events) was being archived:

| Metric                                              |                                  Before round 3 |                                                                                               After round 3 |
| --------------------------------------------------- | ----------------------------------------------: | ----------------------------------------------------------------------------------------------------------: |
| Outbox backlog (baggage / passenger rows)           |                              1,047–1,735 / ≈350 |                                                                                            **0–211 / 0–13** |
| `baggage.events` rate                               |              ≈342 msg/s (05:30 sim, early ramp) |                                                         **≈199 msg/s at the 12:30 peak**, 11 msg/s at night |
| `BaggageStatusBatchChanged` tick→broker p50 / p95   |                (n/a, behind the per-bag stream) |                                                                                 **0.29–0.46 / 0.89–0.98 s** |
| `PassengerStatusBatchChanged` tick→broker p50 / p95 |                                           (n/a) |                                                                                 **0.56–0.77 / 1.06–1.14 s** |
| Per-passenger facts per tick                        |    random 2% sample + reconciliation duplicates |                                                                            none (batch only, deterministic) |
| Live `Passenger` / `Baggage` / `ScanEvent` nodes    | 2.00M / 2.72M / 9.70M, growing ≈80k pax/sim-day | draining toward ≈1 sim-day of history (0.79M / 0.6M collected / 0.9M in_hold still to go at the last check) |
| Tick avg (passenger / baggage), mid-drain at night  |                                               – |                                                                          **513 / 251 ms** (budget 1,000 ms) |

Per-entity `BaggageStatusChanged` / `PassengerStatusChanged` now come only from event-driven paths
(whole-flight departure/arrival cohorts) and the three public baggage tick transitions. Their
tick→broker time (≈0.9–2 s) includes the upstream `FlightStatusChanged` hop.

**Backlog drain (one-time).** At the default pacing (`RETENTION_MAX_BATCHES_PER_PASS=50`, pause ≥
batch time), each owner archives ≈17k rows/min per task. At 60× sim speed new rows become
eligible at ≈1 sim-hour per wall minute (≈5–7k/min), so the backlog drains at a net ≈10k/min and
takes about 1.5 h on this 23-day graph. Steady state runs well inside capacity. During the
drain, ticks run close to budget at daytime peak. Restart analysis-service once the drain is
done: its rebuild loaded the 1.5M finished `in_hold` bags into memory (L4) before they were
archived, which leaves its loop CPU-bound and unhealthy until that restart.

**New finding after the round-3 restart (open, RC4 family):** analysis-service still cannot keep
up with its input. Its consumer lag _grew_ from 749k to 770k messages in 90 s after the post-drain
restart. The cause is `projection_store.evaluate()`. For **every consumer batch** (≤5,000
messages) it re-reads the whole operational projection from Neo4j, including every non-collected
`Baggage` row (128k after retention, ≈1.6M before), JSON-round-trips and sorts all rows, and
hashes them to detect changes. This is CPU-bound on the event loop, so `/health` intermittently
takes up to 80 s. Before retention the same read allocated 341 MiB and hit
`MemoryPoolOutOfMemoryError`. Retention cut its size ~12×, but the fix is to evaluate from the
event-fed state (or on a sim-time cadence) instead of re-projecting the graph per batch, which is
RC4's "event-fed projections" item.

**Optional, needs your decision:** the services run the pure-Python Neo4j driver.
`neo4j-rust-ext==6.2.0.0` (official Neo4j package, matching the pinned `neo4j==6.2.0`) speeds up
record decoding, which is now the main per-row cost (~0.1 ms/row). It is not installed.

**New finding while measuring:** connecting passengers have no `connection_flight_id` property
(Neo4j reports the property key as unknown), so `get_connecting_passengers` never resolves the
onward flight. Connection-risk evaluation runs without connection times or gates. This is the same
family as RC7 (the seeder omits cross-domain links). New owner-applied manifests
now persist this field and preserve transfer bag routing; legacy manifests are not regenerated.

---

## 1. Method & live measurements

All probes were read-only against the running stack. Scripts ran inside the existing service
containers, using their own `confluent_kafka` / `neo4j` drivers and throw-away consumer groups
(`review-<uuid>`, `auto.offset.reset=latest`, no commits).

### 1.1 Topic throughput (30 s window)

| Topic                |    msgs/s | Share                                               |
| -------------------- | --------: | --------------------------------------------------- |
| `baggage.events`     | **337.6** | 75% of all domain traffic (7.9 M messages retained) |
| `passengers.events`  |      93.4 | 21%                                                 |
| `cost.events`        |       8.5 |                                                     |
| `flights.events`     |       5.5 |                                                     |
| `sim.clock`          |       1.1 | 1 tick/s = 1 sim-min/s at 60×                       |
| `__consumer_offsets` |     102.3 | commit traffic from manual per-batch commits        |

### 1.2 Clock-tick → event latency (60 s window, every topic)

`tick→produce` = envelope `produced_at` minus the `produced_at` of the SimClockTick with the same
`sim_time`. `produce→broker` = Kafka log timestamp minus envelope `produced_at`, i.e. time spent
waiting in the outbox.

| Event                  |  n/min | tick→produce p50 / p95 / max | produce→broker p50 / max |
| ---------------------- | -----: | ---------------------------- | ------------------------ |
| BaggageStatusChanged   | 17,475 | **2.92 / 4.03 / 4.28 s**     | **1.32 / 2.17 s**        |
| PassengerStatusChanged |  4,133 | **2.83 / 4.84 / 5.71 s**     | 0.78 / 3.53 s            |
| SecurityQueueUpdated   |     99 | 1.41 / 4.98 / 5.30 s         | 0.73 / 1.08 s            |
| CostRecorded           |    251 | 0.72 / 1.40 / 1.54 s         | 0.57 / 1.06 s            |
| FlightStatusChanged    |    114 | 0.22 / 0.32 / 0.34 s         | 0.49 / 1.15 s            |
| IncidentAlert          |      3 | 0.09 s                       | 0.00 s (direct produce)  |

**Reading:** flight-service keeps pace with the clock (≈0.25 s). Baggage and passenger
services run **3–5 ticks behind**. At 60× that is 3–5 simulated minutes, plus another
0.5–1.3 s in the outbox. A UI showing the clock at 11:31 is showing baggage state from about 11:27.

### 1.3 Resource saturation

| Container         |        CPU | Note                                                                                                                  |
| ----------------- | ---------: | --------------------------------------------------------------------------------------------------------------------- |
| baggage-service   | **99.96%** | One Python event loop pinned to one core                                                                              |
| passenger-service |        85% |                                                                                                                       |
| neo4j             |        81% | page cache 512 MB vs 5.7 GB store; **11 GB** of transaction logs, a 270 MB segment rotated about every 30 s (≈9 MB/s) |

### 1.4 Where Neo4j time goes (40 s `SHOW TRANSACTIONS` sampling, 1,765 samples)

| Total time | Calls | Client    | Query                                                                                             |
| ---------: | ----: | --------- | ------------------------------------------------------------------------------------------------- |
| **25.1 s** |    18 | baggage   | `MATCH (b:Baggage) USING INDEX … RETURN b.status, count(b)` (Prometheus gauge, every tick)        |
|     15.7 s |    18 | baggage   | `MATCH (b:Baggage {status:'dropped_off'})-[:LOADED_ON]->(f) …` (induction candidates, every tick) |
|     14.1 s |    25 | passenger | `MATCH (p:Passenger {status:$status})-[:ON_FLIGHT]->(f) …`                                        |
|     11.6 s |     7 | baggage   | `SET s.document = $document` on `BaggageOutboxSeq` (8.6 MB checkpoint write)                      |
|     11.5 s |    25 | passenger | `get_passengers_by_status(... flight_statuses ...)`                                               |
|      9.8 s |    17 | baggage   | `get_baggage_in_pipeline` (`_prepare_tick`, every tick)                                           |
|      8.4 s |     8 | passenger | `MATCH (p:Passenger) … RETURN p.status, count(p)` (status-count gauge)                            |

In 40 s the baggage service completed only **18 ticks**, about 0.45 ticks/s against a 1 tick/s
clock. The remaining ticks are coalesced by `run_consumer_loop` ("keep only the latest tick").

---

## 2. Findings by root cause

<a id="rc1"></a>

### RC1 — Live graph = full history, and per-tick queries scan it 🔴

> **Status: ✅ Closed (2026-11-19).** The original bounded queries, gauge throttling
> and archive/purge fixes remain. B5's two omissions are resolved: terminal
> `missed_connection` passengers archive by their indexed owner transition time;
> diverted-arrival held bags become terminal `diverted` through an atomic owner
> status/scan/inbox/outbox transaction. Both diversion fact types, startup/hourly
> recovery, old out-of-window holds, late seeding and BULK are covered.
> Archive/purge keeps the existing 24/168-sim-hour policy and atomic lifecycle facts.
> [Evidence and reproduction](docs/validation/rc1-2026-11-19/README.md): 1,477 unit
> tests and two independent-process real-Neo4j lifecycle regressions pass; Ruff passes.
> The latter cover rollback, restart, strict age cutoffs, preserved links, archived
> scan trails and actual scan deletion on purge. No application workarounds.
> RC8's remaining collection/replay work and RC14 deployment checks stay open.
> Historical B5 measurements remain in the [2026-11-17 report](docs/validation/data-review-2026-11-17/README.md).

**Evidence**

- Graph contents: `ScanEvent` 7.88 M, `Baggage` 2.15 M (1.22 M `in_hold` + 0.91 M `collected`;
  about 16k actually in the system), `Passenger` 1.58 M (1.58 M `departed_airport`),
  `CostInbox` 345k, `CostRecord` 370k.
- `get_baggage_counts_by_status()` ([baggage-service/db/neo4j.py:593](services/baggage-service/db/neo4j.py:593))
  costs **2,146,757 db hits** per call (one per bag ever created), ~480 ms idle and 1.4 s
  under contention. It runs every tick (`gauge_interval = 1` outside BULK,
  [consumer.py:679](services/baggage-service/kafka/consumer.py:679)).
- The passenger equivalent `get_status_counts()` scans 1.58 M nodes (max 2.5 s observed) every 5 ticks.
- `get_dropped_off_baggage_for_departures()` ([db/neo4j.py:679](services/baggage-service/db/neo4j.py:679))
  has **no time window**. It returns all 7,430 dropped-off bags (≈113k db hits) every tick, and
  Python then drops everything more than 90 min out
  ([consumer.py:793](services/baggage-service/kafka/consumer.py:793)).
- Neo4j page cache is 512 MB for a 5.7 GB store, so full-index scans miss the cache.

**Root cause.** Nothing ever leaves the operational graph. Finished entities (`in_hold` bags on
arrived flights, `collected`, `departed_airport` passengers, every `ScanEvent`, every inbox
marker) stay in the same label and status indexes the hot path queries. The design assumes
"Neo4j = current state" (CLAUDE.md rule 3), but the graph is in practice an append-only history
store. Per-tick cost therefore grows **linearly with simulated days**, and that is why the system
"gets slower" the longer it runs.

**Fix direction**

1. Add a lifecycle/retention step. Move finished entities to an archive label (`:BaggageArchive`,
   `:PassengerArchive`) or delete them once they are N sim-hours past their flight, and stream the
   history to analysis (a Kafka topic or Parquet) if needed.
2. Never compute gauges with `count()` over a label. Keep counters incrementally from the
   transitions the tick already computes (`plan.status_changes`), or run the query once a minute.
3. Bound `get_dropped_off_baggage_for_departures` by `f.estimated_time <= $now + 90 min`
   (the `Flight(scheduled_time)` index already exists).
4. Prune `*Inbox` nodes older than the Kafka retention (168 h). Past that, no redelivery can
   arrive, so dedup markers are dead weight.

---

<a id="rc2"></a>

### RC2 — Whole-state checkpoint serialized, copied and rewritten every tick 🔴

**Evidence** (benchmark inside the baggage container against the live checkpoint)

| Checkpoint         |                                Size |   read | decode | deepcopy | encode |
| ------------------ | ----------------------------------: | -----: | -----: | -------: | -----: |
| `BaggageOutboxSeq` | **8.64 MB** (6.9 MB 20 min earlier) | 125 ms | 125 ms |   120 ms | 236 ms |
| `FlightRuntime`    |  1.0 MB (`turnaround_plans` 1.0 MB) |      – |      – |        – |      – |
| `PassengerRuntime` |    0.51 MB (0.18 MB 25 min earlier) |  73 ms |   3 ms |     3 ms |   9 ms |

- 5.8 MB of the baggage checkpoint is `inducted_bag_ids`: **144,588 IDs**, never pruned. Entries
  are only added ([consumer.py:584](services/baggage-service/kafka/consumer.py:584),
  [:672](services/baggage-service/kafka/consumer.py:672)). The set is only cleared on a cold
  rebuild, which never runs once a checkpoint exists
  ([consumer.py:105-109](services/baggage-service/kafka/consumer.py:105)).
- Per tick, `run_tick()` ([\_common/transaction_scope.py:84](services/_common/transaction_scope.py:84)):
  1. reads the checkpoint inside the tx,
  2. deep-copies every codec field,
  3. **decodes the stored document again over the copy**, even though the in-memory state is
     already identical,
  4. `_advance_tick` deep-copies the conveyor a second time as a rollback snapshot
     ([consumer.py:646](services/baggage-service/kafka/consumer.py:646)),
  5. encodes everything back,
  6. writes ~8.6 MB as one property.

  That is about 600 ms of pure CPU per tick, plus ≈9 MB/s of Neo4j transaction log.

- `_prepare_tick` also re-queries the whole pipeline (`get_baggage_in_pipeline`) every tick.

**Root cause.** The A41 "per-tick atomicity" design snapshots **everything** the consumer
holds, including caches that can be derived from Neo4j (`inducted_bag_ids` duplicates
`Baggage.status`; dropped-off bags are found by status anyway). It does that synchronously on
the single event loop. Cost scales with state size, not with the size of the tick's change.

**Fix direction**

- Drop `inducted_bag_ids` from the checkpoint. The persisted `status` is the guard. Or bound it to
  bags whose flight hasn't departed.
- Only restore from the stored document when the in-memory `last_tick_sim_time` doesn't match the
  stored one (first tick after a restart or a lost transaction). In steady state, skip the decode.
- Store the conveyor as a compact per-zone list of IDs, or rebuild it from `Baggage.current_zone`,
  instead of a pickled-style object graph. Write it every N ticks, not every tick. Owner facts are
  already idempotent through stable event IDs.
- Replace the second `deepcopy(conveyor)` with the candidate copy `run_tick` already makes.

---

<a id="rc3"></a>

### RC3 — Outbox delivery and duplicated publication 🟠

> **Status: ✅ done** (`dfe4e77`, `9d9e794`). Batching, single-query delete+read, wake-up,
> one granularity per transition and the cost-service unsubscription are implemented. See
> "Round 3" above and EVENT_BUS.md "Event granularity contract".

**Evidence**

- `publish_pending()` ([\_common/outbox.py:146](services/_common/outbox.py:146)) runs this loop:
  read up to 100 rows ordered by `(revision, position)`, produce them, **block until the broker
  acks** (`publish_confirmed_batch` polls until all callbacks fire), then delete them in a separate
  session. Each loop is three Neo4j round trips plus an `acks=all` round trip. When the outbox is
  empty it sleeps `poll_interval_s=1.0` before looking again.
- One baggage tick stages 600–700 facts, which takes ≥7 loops to drain. The live `BaggageOutbox`
  backlog oscillated between **1,047 and 1,735 rows**, giving 1.3 s median / 2.2 s max outbox delay.
- Every bag transition is emitted **twice**: as a per-bag `BaggageStatusChanged` and inside
  `BaggageStatusBatchChanged` ([consumer.py:534-541](services/baggage-service/kafka/consumer.py:534)).
  Passengers do the same (`PassengerStatusChanged` + `PassengerStatusBatchChanged`). No backend
  service consumes the batch events. Only the dashboard uses them, as an "invalidate" hint.
- The per-bag stream (17.5k/min) goes to consumers that drop almost all of it:
  - `passenger-service` only handles `on_carousel` and `collected` (about a third).
  - `cost-service` subscribes to `baggage.events` and `passengers.events`, Pydantic-validates
    every message, and uses none of it.
  - The dashboard turns each one into a no-op store write (RC9).

**Root cause.** The outbox treats delivery as a polling, ack-per-batch job, with a fixed small
batch and an idle sleep. Event design never decided _which_ granularity is the contract, so both
granularities are published to everyone.

**Fix direction**

- Raise the batch to about 1,000, pipeline produce with `linger.ms`, and delete IDs in the same
  call as the next read.
- Wake the outbox loop with an `asyncio.Event` set after each tick commit, instead of a 1 s sleep.
- Pick **one** contract per domain. Keep per-entity facts for transitions others actually react to
  (`on_carousel`, `collected`, `in_hold`, `flagged`). Move pipeline-internal hops
  (`inducted → screening → sorting → loaded`) to the batch/audit topic, or drop them.
- Remove `baggage.events` / `passengers.events` from cost-service's subscription. Filter by
  `event_type` before JSON-schema validation.

---

<a id="rc4"></a>

### RC4 — Open-loop clock + cross-domain reads of the shared graph ⇒ causality violations 🔴

> **Status: ✅ done** (`e08a5f9`, `f4981d9`, `97239a5`, `dc79fb3`). See OVERVIEW.md ADR-007.
> Verified live after deploy: both FlightViews bootstrapped 970 flights; all three owners report
> `TickProcessed` within 1 tick of the clock (`/api/v1/sim/status` → `watermarks`); analysis is
> responsive again (health 1.7 ms, 22% CPU) and its old 1.4M backlog is shrinking (−1.3k / 90 s,
> slowly). **Not yet measured:** the share of `departed_airport` produced by reconciliation at
> daytime load (sim was at night during deploy). Still out of scope: the seeder writing other
> domains' nodes (RC7), and analysis re-reading the graph, now 1× per 5 sim-min.

**Evidence**

- In a 150 s window, **749 of 1,566 `departed_airport` transitions** (48%) were produced by the
  reconciliation sweep (`reconciliation_reason = "persisted_flight_state"`), not by the
  `FlightStatusChanged(departed)` handler. They arrived **1–64 sim-min after the departure**
  (median 7) and 7.5 s later in real time. Earlier, 262 of 627 `airborne → deplaning` transitions
  were also reconciliation-driven.
- Several services read Neo4j labels owned by another service:

  | Reader            | Reads                                                                     |
  | ----------------- | ------------------------------------------------------------------------- |
  | flight-service    | `Passenger` ×5 (`get_boarded_percentage` decides departure), `Baggage` ×3 |
  | passenger-service | `Flight` ×4 (every FSM query joins `f.status`)                            |
  | baggage-service   | `Flight` ×4, `Passenger` ×8                                               |
  | sim-orchestrator  | writes `Flight`, `Passenger`, `Baggage` directly                          |

**Root cause.** Two mechanisms combine.

1. **The clock never waits.** [`run_clock_loop`](services/sim-orchestrator/services/clock.py:199)
   emits on a fixed wall-clock cadence. A consumer that can't keep up (RC1/RC2) silently processes
   coalesced ticks (`delta_minutes` 2–3) and lags 3–5 sim-min. Nothing measures or bounds that lag:
   no watermark, no back-pressure, no "slowest owner" gate.
2. **Each service reads other domains' _current_ graph state instead of the events it has
   consumed so far.** A lagging passenger tick at sim T−3 queries `Flight.status` as written by
   flight-service at T, which is ahead of the passenger consumer's position in `flights.events`.
   Results:
   - reconciliation "steals" transitions before their event arrives, and stamps them with the
     lagging tick's sim time, which can be _before_ the flight event that caused them;
   - the event handler then finds no eligible passengers;
   - flight-service decides departure from Passenger nodes that are 3–5 sim-min stale.

   CLAUDE.md rule 1 forbids direct HTTP between services. Direct reads of another owner's Neo4j
   nodes are the same coupling through a different channel.

**Fix direction**

- Each consumer should make decisions only from the events it has consumed (its own projection),
  or from its own nodes. Example: passenger-service keeps a `flight_id → status` projection from
  `flights.events`. Flight-service gets boarding progress from a `BoardingProgress` /
  `PassengerStatusBatchChanged` event, not by counting Passenger nodes.
- Add a **tick watermark**: each owner publishes `TickProcessed(sim_time)`, and the orchestrator
  holds the next tick while the slowest owner is more than K ticks behind (or reports it as a
  first-class metric). That turns silent coarsening into visible back-pressure.
- Keep reconciliation as a restart-recovery path only (e.g. first N ticks after boot, or
  hourly). Never let it race the primary event path.

---

<a id="rc5"></a>

### RC5 — Passenger flow model produces impossible timelines 🔴

> **Status: ✅ done** (`6c5cd00`), verified live 2026-11-16 on a `down -v` reset stack
> (sim day 1, 60×). Steady state, departures scheduled from 11:00 (19 flights, 3,033 pax):
> average delay 0.5 min, 0 ≥ 30 min, 0 `boarding_incomplete` (was 80%), no-shows 2.4%,
> `missed_flight` 0.6%, 0 passengers boarded after departure; a flight's cohort reaches
> security over ~110 min / ~77 distinct minutes (was 1 minute); security waits 0–5 min.
> **Cold-start transient — fixed in code, not yet re-measured live:** a fresh sim starts at
> 06:00 with 4,108 passengers whose `show_up_at` is already past. They were released on the
> first tick on top of the block-wise `_warm_start_departures`, so terminal A/B security
> waits reached 68–89 min for the first ~3 sim-hours (security_congestion incidents,
> `boarding_incomplete` on ~1/3 of 09–10 h departures). The warm start now places each due
> passenger where their own free-flow timeline puts them at the start time (checked in, in a
> lane for 5 min, airside with remaining dwell, at the gate, or boarded at 10 pax/min in
> gate-arrival order; no-shows drawn as usual), committed with the first tick instead of the
> old direct `bulk_update_status` writes that published no facts (passenger SPEC "Warm start
> on a fresh simulation"). On a synthetic 60-flight start, fewer than 10% of due passengers
> land in security.
>
> All four fix directions:
> (1) the SPEC now follows §3 — each departing passenger's `show_up_at` is drawn at seed time
> (Beta(3,2) over [T-180, T-45], mean ≈ T-99) and releases them into check-in, then security
> 10 min later or at check-in close; records seeded earlier derive the same curve from their
> ID. (2) Check-in, gate and boarding only act on flights still `scheduled`/`boarding`/`delayed`;
> the bulk-board of departed flights is gone, and `FlightStatusChanged(departed)` (or
> reconciliation) moves everyone not boarded to the terminal `missed_flight`
> (`passengers_missed_flight_total`). (3) The 95% threshold already used `BoardingProgress`
> (RC4); its `total` now excludes no-shows. (4) The no-show draw is one deterministic hash per
> passenger at show-up, over the full booked cohort.
> Offline check over generated days: a 180-pax flight now reaches security over >90 distinct
> minutes instead of one; with the spread cohort, terminal B (~60% of peak departures) still
> built a 30–40 min queue at 8 lanes, so B now opens 12 by default (A/C stay at 8).
> **Deploy note:** lanes persisted on `SecurityCheckpoint` win over the new default, so an
> existing stack keeps B at 8 until an operator opens more lanes (or the checkpoint is reset).
> Out of scope: the boot-time `_warm_start_departures` still places near-departure cohorts as a
> block on a fresh sim (first tick only).

**Evidence** (graph, departures of 2024-07-07)

- Departure delay distribution: 0 min ×22, 1–14 ×16, 15–29 ×34, **30–59 ×113, 60+ ×31**.
  `delay_reason`: `boarding_incomplete` ×358 (avg 34.8 min), against 13 CTOT and 10 crew.
- Per-flight timelines (minutes relative to scheduled departure):

  | Flight | delay | security entry p50 / p95 | airside p95 | at_gate p95 | boarded p95 |
  | ------ | ----: | ------------------------ | ----------: | ----------: | ----------: |
  | KL187  |    88 | −45 / −45                |         +66 |        +130 |        +131 |
  | AF328  |    90 | −44 / −42                |        +131 |        +136 |        +137 |
  | BA815  |    30 | −44 / −43                |         +42 |         +47 |         +49 |

  The whole flight enters security in the same minute.

- Of 33,904 passengers on 195 departed flights:
  - **3,903 (11.5%) boarded after their flight's `actual_time`**;
  - 1,615 cleared security after departure;
  - 3,592 reached the gate after departure.
- Effective no-show share: **0.08%** (max 1.6%), against `noshow_rate = 0.03`.

**Root cause**

1. **Step-function release.** `_advance_booked_to_checkin`
   ([consumer.py:1082](services/passenger-service/kafka/consumer.py:1082)) checks in a flight's
   _entire_ cohort in the first tick after T-120. `_advance_checkin_to_security`
   ([consumer.py:1178](services/passenger-service/kafka/consumer.py:1178)) sends the entire cohort
   to security at T-45, capped only by a global 80 pax/min. Security drains at
   `lanes × 180 pax/h` (≈12 pax/min per terminal), so every flight dumps 150–260 pax into a queue
   that clears 12/min. The passenger SPEC contradicts itself: §3 specifies a
   `Beta(3,2)` show-up distribution over `[T-180, T-45]`, while the §2 transition table says
   "Batched — all pax on flight move together". The code follows the table.
2. **Boarding isn't gated by the aircraft.** `_advance_boarding` explicitly bulk-boards everyone
   still `at_gate` when the flight is already `departed / airborne / taxiing`
   ([consumer.py:1525-1527](services/passenger-service/kafka/consumer.py:1525)).
   `FORWARD_FLIGHT_STATUSES` keeps moving airside passengers to the gate of a departed flight.
   There is no `missed_flight` outcome, so passengers board an aircraft that has left, and the
   reconciliation sweep later moves them to `departed_airport` (RC4).
3. **The 95% departure threshold depends on RC4 and RC5.** Flight-service departs when
   `boarded / total ≥ 0.95` ([state_machine.py:152](services/flight-service/services/state_machine.py:152)),
   read from Passenger nodes. With queues from (1), the 95% is rarely reached by T-0, so most
   flights fall through to the 30/60/90-min "grace" rules.
4. **The no-show draw runs on a partial cohort.** It fires once per flight, on the first tick any
   passenger of that flight is `at_gate` and boarding is eligible, and it samples only
   `pax_group`: the handful already at the gate. Then it marks the flight as drawn
   ([consumer.py:1487-1522](services/passenger-service/kafka/consumer.py:1487)).

**Fix direction**

- Implement the §3 arrival distribution: give each passenger a show-up time drawn at seed time,
  and let check-in and security transitions fire per passenger. Fix the contradictory SPEC row
  first (rule 6).
- On `FlightStatusChanged(departed)`, move non-boarded passengers to `missed_flight` (or
  `rebooking`). Don't board them afterwards.
- Draw no-shows over the full booked cohort at check-in close, not over whoever is at the gate.
- Make flight-service's boarding gate use a passenger-owned `BoardingProgress` fact (see RC4).

---

<a id="rc6"></a>

### RC6 — Baggage system under-dimensioned; deficit masked by teleport-to-hold 🔴

> **Status: ✅ done** (`5220472`, `b35db23`), verified live 2026-11-16 on a `down -v` reset
> stack: on all departed flights 12,479 bags `in_hold`, 0 short-shipped, 0 `in_hold` without a
> screening scan (was 27–37%), flagged bags left in review; induction split A 4,730 / B 6,048 /
> C 3,830 (all three terminals); no BHS sizing warning at seed (0.908 bags/pax). The first
> live run found three bugs, fixed in `b35db23`: `get_flight_baggage` ignored its status filter
> (pre-existing), short-shipped bags in cross-terminal transit came back as `loaded`
> (pre-existing hole, also for offloads), and on a cold start the RC4 FlightView had no gate
> topology so every bag was inducted at terminal A (now derived from the gate ID).
>
> Both fix directions:
> (1) Re-dimensioned both sides, in one place (`config/airport.yaml` `operations.baggage`):
> checked bags/pax ~ Poisson(λ by flight type: 0.6 domestic … 1.1 long-haul) with no one-bag
> floor (the floor alone had pushed the mean from 1.2 to 1.56), so ~0.9 bags/pax; BHS
> induction/screening per terminal A 1,800 · B 3,000 · C 1,800 per h, sorting 5,400 per h.
> Over generated days peak hourly bags are ≈1,300 (A/C) / ≈2,000 (B) / ≈3,450 (airport),
> all ≤ 85% of the slowest stage. `_common/bhs_capacity.py` checks this at every seeded day
> (`sim_bhs_capacity_violations_total`) and a unit test runs it over generated days (and
> confirms it flags the old 600/300/1,800 sizing). (2) No teleport: at departure only `loaded`
> bags go to `in_hold`; anything still `dropped_off`/`inducted`/`screening`/`sorting` becomes
> the terminal `short_shipped`, with one `BaggageMissedFlight` fact per flight in the same
> transaction and the `baggage_short_shipped_total` KPI. Already seeded days keep their old
> bag volume until they roll off.

**Evidence**

- Departing bags whose trail contains a `loaded` scan / never had a `screening` scan:

  | Day        |   bags | % loaded | % **never screened** |
  | ---------- | -----: | -------: | -------------------: |
  | 2024-07-05 | 54,628 |    64.5% |                29.0% |
  | 2024-07-06 | 52,394 |    64.3% |                27.4% |
  | 2024-07-07 | 51,374 |    51.0% |                36.9% |

- Live stream (90 s, partly during an induction-A outage): `in_hold` transitions came from
  `loaded` 2,797, `inducted` 2,005, `screening` 430, `sorting` 210.
- Demand vs capacity. Departing bags per hour on 2024-07-07 peak at **4,906 (08h)** and
  4,624 (17h). Capacity from `ZONE_THROUGHPUT`
  ([conveyor.py:61](services/baggage-service/services/conveyor.py:61)) is
  induction 3×600 = 1,800/h, screening 6×300 = 1,800/h, sorting 1,800/h. Peak demand is
  **≈2.7× capacity**, and even the 18-hour operating average (~2,860/h) is above it.
- Live projection: `induction-A` 4,304 items, `induction-B` 2,911, `induction-C` 1,923, all at
  100% utilisation.

**Root cause.** Two specs were never sized against each other:

- `SIMULATION.md` uses Poisson λ = 1.2 bags/pax (about 52k bags/day);
- baggage `SPEC.md §3` sets throughputs that clear at most 1,800/h.

On top of that, induction only starts at T-90, and baggage-service itself runs at ~0.45 ticks/s
(RC2). The backlog is structural. It stays invisible because `_apply_departure_in_hold`
([consumer.py:1005](services/baggage-service/kafka/consumer.py:1005)) moves **every** bag still in
`dropped_off / inducted / screening / sorting` to `in_hold` when the flight departs, as a
documented "fast-track". Unscreened bags are reported as loaded, the `flight_baggage_not_loaded`
cascade fires only sometimes, and the KPIs look fine.

**Fix direction**

- Re-dimension. Either λ ≈ 0.7–0.9 checked bags/pax (closer to real-world averages) or about
  2.5× throughput (more induction points and screening units). Encode the check
  "peak hourly bags ≤ 0.85 × min-stage capacity" as a seed-time assertion or test.
- Replace the teleport with an honest outcome. Bags not `loaded` at departure become
  `short_shipped` / `offloaded`, emit `BaggageMissedFlight`, and never pass through
  `in_hold` unscreened. Count them as a KPI.

---

<a id="rc7"></a>

### RC7 — Seeder writes other domains' data, without links or events 🔴

> **Status: ✅ Closed (2026-11-19).** The real seed-existence aggregation and
> inbound `airborne` owner path are fixed. A fresh full stack crosses daytime
> arrival flow, transfers, 23:30 next-day seeding and midnight with all owner
> batches accepted, complete named bag links and no phantom airborne passengers.
> Cold validation additionally found overlapping provisional barcode ranges;
> the baggage owner now allocates unique final tags atomically with creation.
> Generators remain write-free; owners retain atomic links/creation facts and
> retryable immutable manifests. [Evidence and reproduction](docs/validation/rc7-rc8-2026-11-19/README.md).
> RC12 now supplies durable downstream observations. Existing-airport rollout and
> historical anonymous-data disposition remain RC14; assignments are not invented.
> The original measurements below are historical defect evidence.

**Evidence**

- Arrival bags on 2024-07-07: **39,975, of which 0** have `(:Passenger)-[:CARRIES]->(b)`.
- Arrival passengers' time in `baggage_claim`: p10 = 45, p50 = 46, p90 = 51 min, so all
  **33,335** left on the 45-min timeout. `PassengerRuntime.baggage_collected` is empty (len 0).
- **33,651 passengers are `airborne` on flights whose status is `scheduled`**: arrivals seeded at
  23:30 for the next day, before their flights departed origin. The data-source panel reports
  `airborne: 34,665`.

**Root cause.** `seed_day()` ([sim-orchestrator/services/seeder.py:35](services/sim-orchestrator/services/seeder.py:35))
generates arrival passengers (`generate_passengers(..., initial_status="airborne")`) and arrival
baggage (`generate_arrival_baggage`, by pax count × λ) **independently**, and writes both straight
into Neo4j. Bags have no passenger, so `_on_baggage_status_changed` in passenger-service
(`if new_status == "collected" and passenger_id`,
[consumer.py:2172](services/passenger-service/kafka/consumer.py:2172)) never matches. The
event-driven exit from baggage claim (SPEC: "BaggageStatusChanged (collected) OR timeout") can
never fire. The initial status hard-codes `airborne` regardless of the flight lifecycle. Seeding
emits only `FlightScheduleSeeded`: about 75k Passenger/Baggage creations per day happen without
events (rule 4).

**Fix direction**

- Generate arrival bags from the arrival passengers (one call, shared RNG) and create `CARRIES`.
- Seed arrival passengers as `booked` (or `expected`), and set `airborne` when the flight leaves
  `scheduled` (from `FlightStatusChanged`).
- Longer term, let the owning services create their own entities by consuming
  `FlightScheduleSeeded` (+ a `PassengerManifestSeeded` fact), instead of the orchestrator writing
  their labels.

---

<a id="rc8"></a>

### RC8 — One-shot triggers with no reconciliation; consumers start at `latest` 🔴

> **Status: ✅ Closed (2026-11-19).** Primary owner groups retain `earliest`
> recovery with manual commits and consumed-state reconciliation. Real old
> arrived-flight holds outside the startup window recover through the normal
> atomic arrival path, survive another worker restart and finish collection in
> REALTIME and BULK. RC1 covers diverted-hold disposition and terminal retention.
> RC12 now commits named collection observations before ACK, gates carousel
> placement and uses the same durable contract in all modes. A startup-only
> timestamped bag snapshot rebuilds missing observations after input retention;
> owner tick decisions use the resulting projection and a simulation-time fence.
> [Independent-process evidence](docs/validation/rc7-rc8-2026-11-19/README.md) covers
> actual Kafka ACK followed by process death, duplicate replay, late passenger
> creation, competing replicas, and the actual BULK planner through claim exit.
> The historical deployed 39,969-bag cohort is not claimed remeasured; RC14 owns
> rollout verification. The original measurements below remain historical evidence.

**Evidence**

- **39,969 arrival bags from 2024-06-29** are still `in_hold` on flights with status `arrived`.
  Every other day has 100% `collected`.
- Baggage arrival offload happens only in `_on_flight_status_changed` when
  `new_status == "at_gate" and previous_status in ("taxiing", "landed")`
  ([consumer.py:957](services/baggage-service/kafka/consumer.py:957)).
- `rebuild_from_neo4j` / `_prepare_tick` only restore bags in pipeline states. `in_hold` bags of
  arrived flights are never revisited.
- Every Python consumer is created with `"auto.offset.reset": "latest"`.

**Root cause.** Domain transitions that depend on another domain's event have no recovery path
when that event is missed: service down while it was produced, a new or expired consumer group
(`offsets.retention.minutes=10080`), or a handler that raised and got skipped. Passenger-service
grew a reconciliation sweep (which then caused RC4). Baggage-service has none. One bad day
therefore stays wrong forever, and it inflates RC1's history (these bags count as "in system").

**Fix direction.** Give each cross-domain trigger an idempotent catch-up driven by _consumed_
state, e.g. "arrival flights in my `flight_status` projection that are ≥ at_gate and still have
bags `in_hold`". Run it at startup and hourly. Use `auto.offset.reset=earliest` for owner groups.
The durable inboxes already make replays safe.

---

<a id="rc9"></a>

### RC9 — UI receives the firehose and re-renders for nothing 🟠

> **Status: ✅ done in code** (`3f9d4e5`), not yet re-measured live. All three fix directions:
> the gateway classifies every event type in `services/api-gateway/src/wsDeliveryPolicy.json`
> — `immediate` (flight, incident, alert, weather, cost, control facts, verbatim), `latest`
> (clock and snapshots, newest envelope per key, at most once per `WS_COALESCE_MS` = 1 s) and
> `hint` (`*StatusBatchChanged`, coalesced and sent as `{hint, coalesced}` without their row
> payloads); anything else (per-bag/per-passenger facts, `BoardingProgress`, retention facts) is
> dropped and counted in `gateway_ws_events_dropped_total{reason}`. The dashboard's handler
> registry is pinned to that file by a test; the no-op `updateZone(…, {})` handler is gone and
> `updateZone` returns the same state for an empty patch; `reconcileLiveQueries` throttles each
> key to one invalidation per second, so a burst of `FlightStatusChanged` costs one refetch of
> flights/gates/runways per second instead of three per event. Expected: per-tab traffic from
> ~450 msgs/s to a few per second plus real flight/incident facts.

**Evidence**

- Gateway counters since start: `baggage` **1,110,763** and `passengers` 920,716 events
  forwarded, against 6,307 clock ticks, i.e. about 175 baggage events per tick per tab.
- [`fanOut`](services/api-gateway/src/websocket.ts:80) forwards every event of every subscribed
  topic. Throttling only applies in BULK mode. Each message is `JSON.parse`d, re-`stringify`d and
  sent. Any client whose `bufferedAmount` exceeds 256 KB is `terminate()`d, so a slow tab
  disconnects, reconnects and loses events.
- Dashboard handlers ([useWebSocket.ts](dashboards/art-dashboard/src/hooks/useWebSocket.ts)):
  - `BaggageStatusChanged` calls `useBaggageStore.updateZone(scanZone, {})`. That builds a **new
    `zones` array** (spread of an empty patch) and notifies every subscriber, about 280 times/s,
    with no change.
  - `PassengerStatusChanged` is an explicit no-op.
  - Each `FlightStatusChanged` invalidates `flights`, `gates` and `runways`, i.e. three REST
    refetches. `/api/v1/flights` averages 290 ms on flight-service.

**Root cause.** The gateway relays domain-internal events as a UI protocol. Since the UI already
takes aggregates from REST and the `*Snapshot` / `*BatchChanged` events, ~95% of WS traffic has
no consumer.

**Fix direction**

- Add a server-side allow-list per WS topic (snapshots, batch hints, alerts, flight status) and
  coalesce per ~1 s.
- Remove the `updateZone(…, {})` call, or make it return the same state when the patch is empty.
- Debounce `reconcileLiveQueries` by key over ~1–2 s instead of a microtask.

---

<a id="rc10"></a>

### RC10 — Data-source status is fabricated at the gateway 🟡

> **Status: ✅ done** (`83feb91`). `_common.data_sources.SourceHealth` is the owner contract
> (`enabled`, `items`, `last_ingest_at` wall, `last_observation_at` sim, `last_error(_at)` wall).
> Weather records each hourly evaluation (and an error when historical/live data is missing),
> the ADS-B cache records polls and failures with `enabled = ADSB_ENABLED` behind the new
> `GET /flights/adsb/source`, passengers report the owner's last tick. The gateway derives
> `unavailable | disabled | error | stale | active` (api-gateway SPEC §5a), adds
> `status_reason` and `last_updated_clock`, and reports passenger `total_in_airport` /
> `status_counts` and the real baggage flow-summary fields. The review's cases now read
> ADS-B `disabled` and weather `stale (… sim-min behind the clock)`.

**Evidence** (`GET /api/v1/data-sources`)

- ADS-B: `current_source: "adsb.lol", status: "active"`, with `aircraft_count: 0` and
  `last_update: null`. The container has **`ADSB_ENABLED=false`**.
- Weather: `status: "active"`, `last_updated` = the HTTP request time. The weather state itself is
  `2024-07-07T21:00Z` while the clock is `2024-07-08T09:54`.
- Passengers: `total_passengers: 0`, with `zone_counts` that are actually status counts over all
  history (`departed_airport: 1,578,851`).
- Simulated flights: `last_updated` is a sim time while the others are wall-clock times.

**Root cause.** [`handleDataSources`](services/api-gateway/src/dataSources.ts:39) hardcodes
`status: "active"` and `last_updated: new Date()` whenever the upstream HTTP call succeeds, and
equates "the `/adsb-states` response has a `metadata` key" with "ADS-B active". The
`DataSourceAdapter` protocol ([\_common/data_sources.py](services/_common/data_sources.py)) has
no `enabled`, `last_ingest_at`, `last_error` or `record_count` fields, so no service _can_ report
real freshness.

**Fix direction.** Extend the adapter protocol with
`enabled / last_ingest_at (wall) / last_observation_at (sim) / last_error / items`, expose it from
each owner's `/source` endpoint, and have the gateway derive `active | stale | disabled | error`
from it. Label every timestamp's clock (sim vs wall).

---

<a id="rc11"></a>

### RC11 — Lag turns into a permanent stall: planner traps + coalesced catch-up + clock auto-pause 🔴 (found while deploying the fixes)

> **Status: ✅ Closed (2026-11-19).** Original bounded hot queries, ≤5-minute
> catch-up transactions, transient retries, memory configuration and background
> day seeding remain. The checkpoint now explicitly consumes the auto-commit
> result so late failures cannot be swallowed by session cleanup. Midnight
> barriers now run before the clock enters the new day; failures preserve the
> valid minute/prefix, pause with a control fact and retry on resume.
> [Evidence](docs/validation/rc11-2026-11-19/README.md): 1,493 unit tests, seven
> real Neo4j/Kafka fault/profile checks and six full-stack restart tests pass.
> Both flow owners resume a six-hour backlog in 72 bounded commits after an
> injected partial transaction failure and process death. Recovery/induction
> PROFILE reads take 6/17 DB hits despite 40,000 unrelated history entities.
> A live database interruption and ≥6-hour owner outage recover to the moving
> clock in 37.47 seconds at the normal 60x budget, with all ten services ready
> and zero clock gaps, OOM or automatic-pause markers. A discarded high-speed
> probe is documented, not claimed as a performance certification.
> Generic poison-message policy remains RC16; deployment verification remains
> RC14. The measurements below describe the historical failure chain.

**Evidence.** At 08:27 (real time) the sim **paused itself**: `Clock checkpoint failed;
simulation paused`, caused by `Neo.TransientError.General.MemoryPoolOutOfMemoryError`. By then
passenger-service was **6 sim-hours behind** (checkpoint at 16:54 against a clock at 22:44), and
every one of its tick attempts failed with the same error: _"allocation of an extra 2.0 MiB would
use more than the limit 716.8 MiB"_. `SHOW TRANSACTIONS` showed one passenger transaction at
**713 MiB**, running `get_reconciliation_candidates`.

**Root cause (a chain).**

1. _Planner trap (RC1 again)._ The reconciliation query was written to "bound reads by indexed
   passenger states", but the cost planner chose a `NodeHashJoin` from the **Flight** side. Every
   historical departure is in status `arrived`, so the join expanded about 1.5M passengers into
   memory. The baggage induction query had the same trap (2.6M db hits for 0 rows). As history
   grows, this kind of plan eventually exceeds `dbms.memory.transaction.total.max` (70% of a 1 GB
   heap), and that limit is **shared by every transaction in the database**.
2. _Coalesced catch-up._ A lagging consumer sees only the latest SimClockTick and applies the whole
   gap (here ~350 min) as one owner tick in one transaction. Each failed retry adds more lag, so
   the transaction keeps growing and never fits again: L2's infinite retry turns into a permanent
   stall.
3. _Shared pool → clock pause._ While passenger's transaction holds the pool, the orchestrator's
   tiny clock checkpoint gets `MemoryPoolOutOfMemoryError`. `run_clock_loop`
   ([clock.py](services/sim-orchestrator/services/clock.py)) responds to **any** checkpoint error
   with `pause()`, with no retry for transient errors. The whole airport stops until someone
   resumes it.

**Fixed:** both queries pinned with `CALL {}` subqueries, and catch-up split into ≤5-min ticks.
After redeploy, passenger replayed the 6-hour backlog with zero OOMs, and the sim was resumed via
`POST /api/v1/sim/resume`. In round 2 the clock checkpoint gained a transient-error retry, the
transaction pool was doubled (2G heap), and `seed_day` moved off the tick path (it had cost 19 of
60 ticks at 23:30).

---

<a id="rc12"></a>

### RC12 — Arrival baggage facts bypass durable passenger progress and lifecycle guards 🔴

> **Status: ✅ Closed (2026-11-19).** Passenger-owned observations, inbox and
> outbox facts commit before acknowledgement, even before passenger creation.
> Location writes require actual `baggage_claim`; early observations remain for
> later owner ticks. BULK publishes named public facts and batch replay is
> supported. Source-time fences, startup bootstrap, passenger purge and bounded
> orphan cleanup keep recovery durable and bounded.
> [Closure evidence](docs/validation/rc7-rc8-2026-11-19/README.md): partial-write
> rollback, ACK/process death, replay, competing workers, early inputs, expired
> input bootstrap, production BULK delivery and post-restart claim exits pass.
> Evidence below describes the historical B3/B4/B8 defect.

**Evidence.** Report B3/B4/B8. A production-handler/database reproduction left collection only in memory (checkpoint unchanged), and moved a `deplaning` passenger to `carousel-3`. The production BULK planner writes the collection transition but emits no individual collection fact; passenger-service does not consume the batch.

[Durability and lifecycle reproduction](docs/validation/data-review-2026-11-17/carousel-reproduction.json); [BULK planner reproduction](docs/validation/data-review-2026-11-17/bulk-collection-reproduction.json).

**Root cause.** The bag observation is treated as a volatile flag and an unconditional location command, rather than an owner-applied, durable passenger observation with lifecycle prerequisites. Earliest offsets and baggage sweeps alone cannot repair an already acknowledged passenger observation.

**Closure criteria.** Persist/rebuild collection observations before acknowledging them, gate carousel placement on the passenger lifecycle, and provide a consumed contract in every speed mode. Prove crash-after-ACK recovery, duplicate delivery, bag-before-passenger arrivals and BULK claim exits. RC8 remains open until this observation path and its recovery are verified.

---

<a id="rc13"></a>

### RC13 — Settings describe a different model from the owning services 🟠

> **Status: ✅ Closed — 2026-11-20.** Implementation `69e90b7`;
> [built-image closure evidence](docs/validation/rc13-2026-11-19/README.md).
> The 2026-11-17 observations below are retained as historical evidence.

**Evidence.** Report B6. The settings API and browser show lanes A/B/C = 4/3/4 and sorting = 1,800/h. Owner responses in the same run show 8/12/8 and 5,400/h.

[Settings versus owner observations](docs/validation/data-review-2026-11-17/settings-consistency.json).

**Root cause.** SimSettings retains independent hardcoded defaults after the model was resized in airport.yaml. The exposed settings are not a reliable statement of effective owner configuration.

**Closure criteria.** Derive initial settings from the authoritative configuration and distinguish requested/pending settings from applied owner state. Verify fresh startup, durable restart and settings application against owner observations. The RC5/RC6 operational fixes stay recorded as implemented; this finding tracks the remaining configuration contract.

**Resolution.** Initial lane/sorting/screening preferences derive from shared
airport configuration. GET/PATCH expose saved `requested` values and application
modes; the gateway separately queries effective passenger/baggage configuration.
Owner outages yield null effective values. The UI uses the passenger owner
command for lanes, shows static capacities read-only, and labels future-manifest
and non-executing legacy preferences explicitly.

**Validation.** 1,496 Python tests, 44 gateway tests, 117 dashboard tests, both
TypeScript/production builds and Ruff pass. A fresh built-image airport confirms
8/12/8 lanes and 5,400 bags/hour. Stale saved preferences never replace owner
values; an explicit A=3 command and its stable-ID replay survive restart. Stopping
the baggage owner reports unknown capacity. A saved daily-flight request of 80
creates 80 owner flights for the next day while the existing day remains at 60.
All changed Python owners and compiled gateway JavaScript match the recorded
builds. RC14 rollout and RC15 broader validation closure are recorded above.

---

<a id="rc14"></a>

### RC14 — Mixed owner images and shared-library revisions invalidate deployment verification 🔴

> **Status: ✅ Closed — 2026-11-20.** Final deployed cohort `04038a4`;
> [original-airport rollout evidence](docs/validation/rc14-2026-11-20/README.md).
> The 2026-11-17 observations below are historical.

**Evidence.** Report B7. Thirteen Python files differ between the checkout and four running service images, while shared-library mounts match. The live graph has no SeedDay/SeedBatch; the initial sample still has 20,949 airborne passengers on scheduled arrivals.

[Deployed source fingerprints](docs/validation/data-review-2026-11-17/deployed-source.json); [Existing airport graph](docs/validation/data-review-2026-11-17/live-probe-2.json).

**Root cause.** A shared-library update can become live without the matching service image. Readiness tests connectivity, not a coherent build identity, so a healthy older airport can be mistaken for validation of the new implementation.

**Closure criteria.** After RC7/RC12 are fixed, roll out a coherent revision and expose/verify build identity per service and shared contract. Repeat arrival, transfer, recovery and day-boundary checks on that deployment. Record an explicit disposition for legacy anonymous bags; do not fabricate missing passenger identities.


**Resolution.** All eleven application images bake shared code/configuration,
expose revision/content identity and use immutable tags with an image-ID lock.
Readiness and the rollout verifier reject stale artifacts, changed contracts and
mixed revisions. The original airport volumes were retained and the durable
clock restored. A stopped-graph snapshot remains available. Baggage-service
backfilled 326,005 identities only from unique existing passenger links and
quarantined 333,867 unprovable bags with their history/status/scans preserved.
The migration is bounded, outbox-atomic and restart-idempotent; quarantined
barcodes remain reserved. No missing passenger identity was fabricated.

**Validation.** All eleven deployed identities and frontend artifacts verify.
Actual stale-shared, mixed-revision and changed compiled-JSON probes fail
readiness and recover after exact restoration. A six-hour flow-owner outage
recovers against the moving clock in 371.43 seconds. On the next day, real Kafka
owner seed facts identify 60 flights, 9,523 passengers and 8,422 correctly linked
bags, including 805 passenger transfers and 714 transfer bags. There are 1,803
claim exits before 45 minutes and no phantom airborne arrivals. All 1,896
collected-passenger observations survive restart with the exact paused clock.
The original 420-flight/day, 60x running profile is restored. Local gates: 1,498
Python tests, 47 gateway tests, real migration rollback/replay, builds and Ruff.
CI build stamping/cohort verification and a dedicated migration test job are
wired; broader validation closure is recorded under RC15 below. This closes the original local
airport rollout and does not claim a remote Raspberry deployment.

---

<a id="rc15"></a>

### RC15 — Validation coverage and fixtures lag the owner/event contracts 🟠

> **Status: ✅ Closed — 2026-11-23.**
> [Mandatory gate and restart recovery evidence](docs/validation/rc15-2026-11-23/README.md).
> All eleven clean built images verify; 1,499 unit, 142 integration, 61 independent
> transaction and one migration test pass with zero skips. Gateway/dashboard tests,
> compilation and production build pass. Source overlays are removed from owner
> workers. The live gate supplies the seed-test URI and records its full JUnit result.
> Real startup/airborne mutations, ACK/crash/replay, actual BULK pickup, snapshot
> cohorts and bounded recovery of missing startup observations are mandatory.
>
> **Historical discovery — 2026-11-17.**
> [Full report](docs/validation/data-review-2026-11-17/README.md). No application fix was made during revalidation.

> **2026-11-19 follow-up:** RC7 startup/repository regressions and RC8/RC12
> durability gaps now have real cold-stack and independent-process coverage.
> The stale FlightView/arrival/planning fixtures are repaired; current unit,
> integration and transaction gates are green. [Evidence](docs/validation/rc7-rc8-2026-11-19/README.md).
> This local run uses cached dependency images with current Python sources; the
> built-image CI gate and deployment identity checks are not claimed completed.

**Evidence.** The unit/gateway/dashboard suites pass, yet the unchanged full stack fails startup and the inbound repository transition (RC7). The conditional integration repeat is 139/142; independent-process transactions are 34/36. Three integration failures and two baggage fixtures use stale result/projection assumptions.

[Gate counts and application workarounds](docs/validation/data-review-2026-11-17/gate-summary.json); [Full integration repeat](docs/validation/data-review-2026-11-17/isolated-integration-repeat.xml); [Independent-process gate](docs/validation/data-review-2026-11-17/live-transactions.xml); [Temporary fixture-only diagnostics](docs/validation/data-review-2026-11-17/fixture-diagnostics.json).

**Root cause.** Some seed tests mock the failing startup helper, while transaction/read fixtures bypass the event-fed view or expect an immediate refresh outside the current cadence. Planning expectations omit the default effect_model_version. Green local subsets cannot certify the full lifecycle.

**Closure criteria.** Exercise the real startup helper and airborne repository mutation, update fixtures to the documented owner/event contract and result schema, and obtain green mandatory gates without application or test workarounds. Add acknowledgement/crash and BULK pickup coverage. Fixing fixtures alone does not fix RC7/RC12.

---

<a id="rc16"></a>

### RC16 — Unbounded retries let one poison message freeze a domain 🔴

> **Status: ✅ Closed — 2026-11-23.**
> [Closure evidence](docs/validation/rc16-2026-11-23/README.md);
> [durable recovery contract](docs/architecture/CONSUMER_RECOVERY.md).

**Historical evidence.** Promoted from L2; report L2/B2. Valid generated inbound traffic repeatedly raises the same status validation error, leaving passenger-service 124 sim-minutes behind. The shared loop retries every 100 ms; financial processing also retries indefinitely.

[Repeated deterministic failure](docs/validation/data-review-2026-11-17/passenger-stall.log); [Observed lag and missing passenger progress](docs/validation/data-review-2026-11-17/isolated-kafka.json).

**Historical root cause.** All dispatch failures are treated as indefinitely retryable, with no distinction between transient storage failure and deterministic contract failure, no durable quarantine, and no explicit recovery policy.

**Closure criteria.** Define a durable failure/quarantine and alerting policy that preserves input identity and ordering requirements, retries transient failures, and prevents a deterministic payload from silently freezing later valid work. Verify malformed inputs and valid-but-rejected facts, recovery/replay and observable degraded health. Do not silently drop financial or domain facts.


**Resolution.** All covered Python consumers now commit explicit safe offsets only
after success or durable raw-input quarantine. Deterministic rejection is bounded;
transient dispatch errors receive three attempts. Failed partitions and their
simulation-clock boundary remain ordered while healthy partitions progress.
An audited internal API/CLI retries retained original inputs after repair; only
malformed envelopes may be rejected. Domain/financial facts cannot be discarded.
Quarantine/recovery transitions atomically stage acknowledged transport alerts.
Readiness, health, metrics and wired Prometheus rules expose unresolved inputs.

**Validation.** All mandatory gates pass: 1,514 unit, 143 built-stack integration,
69 independent-process transaction, one legacy migration, gateway/dashboard tests
and builds, lint, 13 monitoring rules and eleven immutable image identities.
The eight new transaction cases prove quarantine crash/ACK gaps, partition
barriers, valid owner/financial retry without duplicate charges, alert ACK gaps,
transient recovery and six concurrent schema initializers. The actual HTTP
recovery test proves command prefix/order, degraded health and audited release.
The original airport remains on its existing images. RC17–RC20 remain open.

---

<a id="rc17"></a>

### RC17 — Financial inputs have no simulation-clock sanity boundary 🟠

> **Status: ❌ Open — added by closure revalidation (2026-11-17).**
> [Full report](docs/validation/data-review-2026-11-17/README.md). No application fix was made during revalidation.

**Evidence.** Promoted from L3; report L3. Financial processing accepted a FlightStatusChanged for an existing synthetic flight stamped 2030-01-01 while the simulation was in 2024, and recorded it in CostInbox.

[Accepted future event](docs/validation/data-review-2026-11-17/future-event-reproduction.json).

**Root cause.** Envelope validation checks datetime syntax, but ledger processing does not validate the event instant against the consumed clock or a defined replay/epoch policy before applying and acknowledging it.

**Closure criteria.** Define clock-relative acceptance, late/replay and simulation-epoch rules; reject or quarantine out-of-policy inputs before financial effects/inbox acceptance. Verify the future case, legitimate delayed facts, clock recovery and reset/restore without using wall time for business decisions.

---

<a id="rc18"></a>

### RC18 — Gateway replay has no distinction from live delivery 🟠

> **Status: ❌ Open — added by closure revalidation (2026-11-17).**
> [Full report](docs/validation/data-review-2026-11-17/README.md). No application fix was made during revalidation.

**Evidence.** Promoted from L6; report L6. The gateway retains the fixed api-gateway consumer group and committed offsets, then relays eligible facts without an age/replay fence. RC9 coalescing reduces volume but cannot establish freshness.

**Root cause.** A live browser relay reuses durable consumer backlog semantics without bootstrapping/fencing the backlog as historical. Source inspection confirms the failure window; this revalidation did not disrupt the existing gateway to reproduce it.

**Closure criteria.** Specify live relay versus historical replay behavior. Use a fresh live subscription or explicit replay fencing plus authoritative bootstrap as appropriate. Disconnect/restart the isolated gateway behind a backlog and prove historical facts cannot regress the live UI, while current updates still arrive.

---

<a id="rc19"></a>

### RC19 — Weather and incident mutations are not atomic with their facts 🔴

> **Status: ❌ Open — added by closure revalidation (2026-11-17).**
> [Full report](docs/validation/data-review-2026-11-17/README.md). No application fix was made during revalidation.

**Evidence.** Promoted from L7; report L7. Weather persists the state before direct publication. Incident lifecycle mutates the graph before invoking its publication callback. TTR decrement and resolution are separate writes. The paths remain source-confirmed; no crash was injected into the existing airport.

**Root cause.** The database commit and Kafka publication have no shared durable owner transaction/outbox boundary, so a failure between them can leave committed state with no deliverable fact.

**Closure criteria.** Commit domain changes, input dedup/checkpoint and outbox facts together in the owning service, including incident resolution/TTR consequences. Prove rollback and process exits before commit, after commit and before broker acknowledgement, then replay through the real broker with stable fact identities.

---

<a id="rc20"></a>

### RC20 — Timestamp parsing drops offsets instead of normalizing UTC 🟠

> **Status: ❌ Open — added by closure revalidation (2026-11-17).**
> [Full report](docs/validation/data-review-2026-11-17/README.md). No application fix was made during revalidation.

**Evidence.** Promoted from L8; report L8. FlightView.\_iso maps 2024-06-15T12:00:00+02:00 to naive 12:00 instead of 10:00 UTC. Aware datetime inputs are also made naive without UTC conversion. Ordinary UTC/Z traffic hides the defect.

[Offset normalization reproduction](docs/validation/data-review-2026-11-17/time-normalization.json).

**Root cause.** Removing tzinfo or splitting an offset changes the represented instant. Lexical/time comparisons can then order facts and schedule transitions at the wrong simulation time.

**Closure criteria.** Normalize accepted aware timestamps to UTC before choosing the internal naive/aware representation, and state the convention for naive inputs. Verify equivalent Z, positive/negative offset and aware-datetime values across envelope parsing, FlightView, replay ordering and UI clock labels.

---

## 3. Lower-severity findings

L2/L3/L6/L7/L8 are now tracked as RC16–RC20 above. Their rows retain the
original evidence for history; they are not separate duplicate tickets.

| #                                                         | Finding                                                                                                                                                                                                           | Evidence / location                                                                                                                                                                | Why it matters                                                                                                                                                           |
| --------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| L1 ✅ (round 3: tick transitions batch-only, no sampling) | `PassengerStatusChanged` is **randomly** sampled at 2% during _every_ tick, REALTIME included (`set_tick_batch_mode(True)` each tick). Reconciliation events are never sampled                                    | [passenger-service/kafka/producer.py:22,50](services/passenger-service/kafka/producer.py:50)                                                                                       | The per-passenger stream is non-deterministic across replays and dominated by reconciliation artefacts (766 of 1,336 sampled events). Any consumer counting it is biased |
| L2 → [RC16](#rc16) (closed; historical evidence)                                 | Poison messages block a consumer forever: `run_consumer_loop(manual_commit=True)` retries a failing dispatch every 100 ms without limit. Cost-service does the same every 1 s                                     | [\_common/kafka_runtime.py:219](services/_common/kafka_runtime.py:219), [cost-service/kafka/consumer.py:136](services/cost-service/kafka/consumer.py:136)                          | One bad payload freezes a whole domain. There's no DLQ or skip-after-N                                                                                                   |
| L3 → [RC17](#rc17) (open)                                 | No sim-time sanity check on inputs: cost-service accepted and inboxed two events with `sim_time = 2026-01-01T12:00:00Z` (18 months ahead of the clock)                                                            | `CostInbox` ids `266c7026…`, `83591c45…`                                                                                                                                           | Test or foreign traffic on the live bus is accepted silently                                                                                                             |
| L4 ✅ (bounded projection/cache; revalidated 2026-11-17) | analysis-service rebuild loads every bag not `delivered/collected` (≈1.22 M `in_hold`) into `baggage_targets`. The dict grows per event and is deep-copied for every what-if                                      | [analysis-service/db/neo4j.py:172](services/analysis-service/db/neo4j.py:172), [whatif.py:129](services/analysis-service/services/whatif.py:129)                                   | Memory and what-if latency grow with history (RC1)                                                                                                                       |
| L5 ✅ (round 3: inbox markers pruned after 168 h)         | Inbox markers (`CostInbox` 345k, one per SimClockTick, plus a `FinancialEventProcessed` fact per tick) are never pruned                                                                                           | `cost-service` ledger                                                                                                                                                              | Unbounded growth, Kafka noise                                                                                                                                            |
| L6 → [RC18](#rc18) (open)                                 | Gateway uses a fixed consumer group `api-gateway` with committed offsets: after a restart it replays the backlog to clients as if live. Stale group `api-gateway-ui-verification` sits about 450k messages behind | [api-gateway/src/kafka.ts:70](services/api-gateway/src/kafka.ts:70)                                                                                                                | Bursts of stale events into the UI after a restart. A live relay should use a per-instance group at `latest`, or no group                                                |
| L7 → [RC19](#rc19) (open)                                 | Weather and incident events are produced directly, not through the outbox, so a DB write and its event aren't atomic. In `tick_ttr` the TTR update and the resolve are separate writes                            | [weather-service/kafka/producer.py](services/weather-service/kafka/producer.py), [incident-service/services/lifecycle.py:291](services/incident-service/services/lifecycle.py:291) | Self-healing in practice (observed a transient `active, ttr_remaining=0`), but breaks the "every state change ⇒ event" guarantee under crash                             |
| L8 → [RC20](#rc20) (open)                                 | Mixed timestamp conventions: weather uses `…Z` (aware), most owners use naive ISO. The gateway mixes wall and sim clocks in one field                                                                             | weather `/current`, data-sources payload                                                                                                                                           | A recurring source of UI-side "wrong time" bugs (cf. commit `d77f0eb`)                                                                                                   |
| L9 ⚠️ (sizing raised; checkpoint/log capacity caveat remains) | Neo4j sizing: 512 MB page cache vs 5.7 GB store, 1 GB heap; tx-log retention `"2 days 2G"` while 11 GB is retained                                                                                                | neo4j container config                                                                                                                                                             | Amplifies RC1/RC2. Worth fixing only after them                                                                                                                          |

---

## 4. How the root causes chain together

```
RC1 history in hot indexes ─┐
                            ├─► baggage/passenger tick > 1 s ─► coalesced ticks, 3-5 sim-min lag ─┐
RC2 8.6 MB checkpoint/tick ─┘                                                                     │
RC3 outbox round-trips + double publish ─► +0.5-1.3 s per event, 340 msg/s firehose ─► RC9 UI     │
                                                                                                  ▼
RC4 cross-domain live-graph reads + open-loop clock ─► reconciliation races events, stale boarding %
RC5 step-function pax release ─► security waves ─► <95 % boarded ─► "boarding_incomplete" delays,
                                                   pax board departed aircraft
RC6 bags demand 2.7× BHS capacity ─► backlog ─► teleport to hold (unscreened "loaded" bags)
RC7 seeder w/o links ─► arrival "collected" never fires, phantom "airborne" pax
RC8 no catch-up path ─► one missed event = permanently wrong entities (feeds RC1)
RC10 fabricated source health ─► "active" sources that are disabled/stale
```

## 5. Current order of work and closure dependencies

The original performance fixes are retained. The closure revalidation changes the
remaining order of work; see the [report](docs/validation/data-review-2026-11-17/README.md).

1. **RC16 — complete (2026-11-23):** bounded retries, durable quarantine and
   audited ordered recovery pass all mandatory gates. RC7 startup, inbound
   mutation and end-to-end regression work is complete (2026-11-19).
2. **RC12 + RC8 — complete (2026-11-19):** durable observations, lifecycle
   guards and acknowledgement/crash, late-input, BULK and replay checks pass.
3. **RC1 — complete (2026-11-19):** terminal retention, diverted-flight
   disposition and restart/age-based regressions are green; see closure evidence.
4. **RC17–RC20:** financial clock sanity, UI replay semantics, weather/incident
   atomicity and UTC normalization. RC13 effective-settings reconciliation is
   complete (2026-11-20); see its built-image closure evidence.
5. **RC15 — complete (2026-11-23):** mandatory built-image gates, real startup/repository
   and ACK/crash/BULK coverage pass without application workarounds.
6. **RC14 — complete (2026-11-20):** coherent original-airport rollout, explicit
   legacy disposition, arrival/transfer/pickup, outage recovery and day-boundary
   restart checks pass. The original operator profile is restored. Close
   remaining RC17-RC20 findings against their
   individual evidence and closure criteria, or explicitly record accepted
   exclusions as remaining risks rather than “fixed”.

## 6. Reproducing the measurements

- Topic rates: `kafka-run-class kafka.tools.GetOffsetShell --time -1` twice, 30 s apart.
- Latency: a throw-away consumer on all topics. Map `sim_time → SimClockTick.produced_at`, then
  compare each event's `produced_at` with the Kafka message timestamp.
- Hot queries: sample `SHOW TRANSACTIONS YIELD clientAddress, currentQuery, elapsedTime` every
  20 ms for 40 s and aggregate by client IP and query prefix.
- Checkpoint cost: inside the owner container, read `s.document`, then time `codec.restore`,
  `deepcopy` of `codec.fields`, and `codec.dump`.
- Correctness: the Cypher in each finding, run against the live graph (all read-only).
