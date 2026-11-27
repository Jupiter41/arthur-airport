# Data model — Neo4j graph schema

**Project:** Arthur International Airport Digital Twin  
**Database:** Neo4j 5.x  
**Query language:** Cypher

---

## 1. Design philosophy

The airport is modelled as a directed property graph. Physical objects (planes, passengers, baggage) are **nodes**. Operational relationships between them (assignment, ownership, traversal) are **edges**. State (flight status, passenger location, weather condition) lives as **properties** on nodes and edges.

The graph lets us answer complex operational questions in a single query that would require multi-table joins in a relational model. Examples:

- _"Which passengers are currently airside and whose connecting flight is at risk?"_
- _"What baggage is loaded on a flight that has been held due to a runway incursion?"_
- _"Which gates are blocked because of a cascading delay originating from weather on runway 09L?"_

---

## 2. Node catalogue

### `Airport`

The singleton root node. All terminals, runways, and infrastructure belong to this node.

| Property      | Type     | Description                      |
| ------------- | -------- | -------------------------------- |
| `iata`        | String   | `"ART"`                          |
| `icao`        | String   | `"KART"`                         |
| `name`        | String   | `"Arthur International Airport"` |
| `timezone`    | String   | `"America/Arthur"` (fictional)   |
| `total_gates` | Integer  | 42                               |
| `created_at`  | DateTime | seed timestamp                   |

---

### `Terminal`

One of three terminals (A, B, C).

| Property     | Type    | Description               |
| ------------ | ------- | ------------------------- |
| `id`         | String  | `"T-A"`, `"T-B"`, `"T-C"` |
| `name`       | String  | `"Terminal A"` etc.       |
| `gate_count` | Integer | 14                        |
| `open`       | Boolean | operational status        |

---

### `Gate`

An individual boarding gate. 42 total (A01–A14, B01–B14, C01–C14).

| Property           | Type     | Description                                         |
| ------------------ | -------- | --------------------------------------------------- |
| `id`               | String   | `"A01"` … `"C14"`                                   |
| `terminal_id`      | String   | FK-style reference                                  |
| `status`           | Enum     | `available` · `occupied` · `maintenance` · `closed` |
| `pier`             | String   | `"A"`, `"B"`, `"C"`                                 |
| `jetbridge`        | Boolean  | has jetbridge                                       |
| `last_assigned_at` | DateTime | last flight assignment                              |

---

### `Runway`

One of two runways.

| Property      | Type    | Description                                   |
| ------------- | ------- | --------------------------------------------- |
| `id`          | String  | `"09L"`, `"27R"`, `"09R"`, `"27L"`            |
| `length_m`    | Integer | runway length in metres                       |
| `status`      | Enum    | `open` · `closed` · `restricted` · `incident` |
| `surface`     | String  | `"asphalt"`                                   |
| `ils`         | Boolean | instrument landing system available           |
| `current_use` | Enum    | `landing` · `takeoff` · `idle`                |

---

### `Flight`

A single flight movement (arrival or departure). Each physical flight has two nodes: one for the arrival leg and one for the departure leg.

| Property                | Type     | Description                                                                                                                               |
| ----------------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                    | String   | UUID                                                                                                                                      |
| `flight_number`         | String   | e.g. `"AX412"`                                                                                                                            |
| `airline_code`          | String   | 2-letter fictional IATA code                                                                                                              |
| `direction`             | Enum     | `arrival` · `departure`                                                                                                                   |
| `status`                | Enum     | `scheduled` · `boarding` · `departed` · `airborne` · `approach` · `landed` · `taxiing` · `at_gate` · `delayed` · `cancelled` · `diverted` |
| `aircraft_type`         | String   | e.g. `"B738"`, `"A320"`                                                                                                                   |
| `aircraft_registration` | String   | e.g. `"ART-001"`                                                                                                                          |
| `origin_iata`           | String   | origin airport (fictional)                                                                                                                |
| `destination_iata`      | String   | destination airport (fictional)                                                                                                           |
| `scheduled_time`        | DateTime | original STA/STD                                                                                                                          |
| `estimated_time`        | DateTime | current ETA/ETD (updated dynamically)                                                                                                     |
| `actual_time`           | DateTime | actual ATA/ATD (set on event)                                                                                                             |
| `delay_minutes`         | Integer  | cumulative delay                                                                                                                          |
| `delay_reason`          | String   | free-text reason code                                                                                                                     |
| `pax_count`             | Integer  | booked passenger count                                                                                                                    |
| `seat_capacity`         | Integer  | aircraft seat capacity                                                                                                                    |

---

### `Passenger`

| Property               | Type     | Description                                                                                                              |
| ---------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------ |
| `id`                   | String   | UUID                                                                                                                     |
| `name`                 | String   | generated fake name                                                                                                      |
| `pnr`                  | String   | booking reference (6-char fake)                                                                                          |
| `nationality`          | String   | ISO 3166-1 alpha-2                                                                                                       |
| `status`               | Enum     | `booked` · `checked_in` · `security_queue` · `airside` · `at_gate` · `boarded` · `airborne` · `deplaning` · `customs` · `baggage_claim` · `departed_airport` · `missed_flight` (terminal: flight departed before boarding, RC5) · `missed_connection` · `disrupted` |
| `location_zone`        | String   | current zone: `"check-in"`, `"security"`, `"gate-B07"`, etc.                                                             |
| `seat`                 | String   | e.g. `"23A"`                                                                                                             |
| `special_assistance`   | Boolean  | requires assistance                                                                                                      |
| `connection`           | Boolean  | arrival passenger with an onward departure (connections are modelled on the inbound leg)                                 |
| `connection_flight_id` | String   | onward departure `Flight.id`, set at seed time iff `connection=true`                                                     |
| `inbound_flight_id`    | String   | connecting passengers after transfer: the arrival they came from (`ON_FLIGHT` then points to the onward flight)          |
| `transfer_at`          | DateTime | when the passenger transferred airside to the onward flight                                                               |
| `show_up_at`           | DateTime | departures: airport arrival time `T-180 + 135·Beta(3,2)` min, drawn at seed time (RC5)                                     |
| `checked_in_at`        | DateTime |                                                                                                                          |
| `boarded_at`           | DateTime |                                                                                                                          |
| `missed_flight_at`     | DateTime | set when the flight departed before the passenger boarded (RC5)                                                          |

---

### `Baggage`

`ReviewBaggage` is derived membership for status `flagged` or review status
`pending`. The owner maintains it in each status/flag transaction; its ID index
and count-store total support bounded review pages. `review-v1` in
`BaggageIndexMigration` records the indexed, bounded legacy backfill.

`UnscannedBaggage` is an auxiliary label on bags whose `last_scan_at` is null.
It supplies a count-store total and an ID index; scan writes remove it atomically
with their timestamp update. It is reconstructible metadata, not a separate
domain state. `BaggageIndexMigration {id:'unscanned-v1', ready:true}` records the
completed legacy backfill, whose label writes commit in batches of at most 1,000.

| Property             | Type     | Description                                                                                                                                |
| -------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`                 | String   | UUID                                                                                                                                       |
| `tag`                | String   | 10-digit barcode e.g. `"0074123456"`                                                                                                       |
| `weight_kg`          | Float    |                                                                                                                                            |
| `status`             | Enum     | `dropped_off` · `inducted` · `screening` · `sorting` · `loaded` · `in_hold` · `arrived` · `on_carousel` · `collected` · `lost` · `flagged` · `offloaded` · `held_for_review` · `short_shipped` (terminal: not loaded when its flight departed, RC6) |
| `is_dangerous_goods` | Boolean  | DG flag                                                                                                                                    |
| `dg_class`           | String   | IATA DG class if flagged                                                                                                                   |
| `carousel`           | Integer  | arrival carousel number (1–6)                                                                                                              |
| `transfer_flight_id` | String   | transfer bags of connecting passengers: the onward departure the bag is re-linked to (`LOADED_ON`) when its inbound reaches the gate      |
| `inbound_flight_id`  | String   | transfer bags after re-linking: the arrival they came in on                                                                                |
| `last_scan_zone`     | String   | last RFID/barcode scan location                                                                                                            |
| `last_scan_at`       | DateTime |                                                                                                                                            |

---

### `WeatherState`

A snapshot of current weather conditions at KART. One active node at any time; history retained as a chain.

| Property         | Type         | Description                                          |
| ---------------- | ------------ | ---------------------------------------------------- |
| `id`             | String       | UUID                                                 |
| `timestamp`      | DateTime     | when this state became active                        |
| `category`       | Enum         | `CAVOK` · `VMC` · `IMC` · `LIFR`                     |
| `visibility_m`   | Integer      | visibility in metres                                 |
| `wind_direction` | Integer      | degrees                                              |
| `wind_speed_kt`  | Integer      | knots                                                |
| `wind_gust_kt`   | Integer      | gusts (0 if none)                                    |
| `ceiling_ft`     | Integer      | cloud ceiling in feet                                |
| `temperature_c`  | Float        |                                                      |
| `dew_point_c`    | Float        |                                                      |
| `qnh_hpa`        | Integer      | altimeter setting                                    |
| `phenomena`      | List[String] | e.g. `["TS", "FG", "SN"]`                            |
| `runway_impact`  | Enum         | `none` · `reduced_rate` · `single_runway` · `closed` |

---

### `Incident`

| Property              | Type         | Description                                                                                   |
| --------------------- | ------------ | --------------------------------------------------------------------------------------------- |
| `id`                  | String       | UUID                                                                                          |
| `type`                | Enum         | `runway_incursion` · `baggage_fire` · `security_breach` · `severe_weather` · `system_failure` |
| `severity`            | Enum         | `low` · `medium` · `high` · `critical`                                                        |
| `status`              | Enum         | `active` · `contained` · `resolved` · `escalated`                                             |
| `trigger`             | Enum         | `manual` · `probabilistic`                                                                    |
| `title`               | String       | short human-readable label                                                                    |
| `description`         | String       |                                                                                               |
| `location`            | String       | zone/gate/runway where incident occurred                                                      |
| `started_at`          | DateTime     |                                                                                               |
| `resolved_at`         | DateTime     | null if active                                                                                |
| `affected_entity_ids` | List[String] | IDs of impacted flights/gates/etc.                                                            |
| `cascade_events`      | List[String] | IDs of child incidents/alerts spawned                                                         |
| `protocol`            | String       | emergency protocol triggered                                                                  |

---

### `CostRecord`

G2 accounting policy (`airport-v1`): revenue records belong to the airport;
expense records in `staffing`, `incident_direct` and `incident_response` belong
to the airport. Other expense categories belong to airlines/handling agents.
Ownership is derived on read, including for legacy records. Fee expense/revenue
pairs represent separate parties and never cancel in airport operating profit.
`CostRuntime.document.accounting_policy` versions rebuilt cached projections;
migration commits a `FinancialAccountingUpdated` outbox event. Stored ledger
amounts remain unchanged.

One record per cost or revenue event. Written by cost-service.

| Property      | Type          | Description                                                                                                                                                                                                |
| ------------- | ------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`          | String (UUID) | unique                                                                                                                                                                                                     |
| `category`    | Enum          | `landing_fee`, `gate_fee`, `passenger_fee`, `eu261_compensation`, `crew_overtime`, `holding_fuel`, `ground_handling`, `incident_direct`, `incident_response`, `staffing`, `retail_revenue`, `slot_revenue` |
| `amount_eur`  | Float         | cost or revenue amount (always positive)                                                                                                                                                                   |
| `currency`    | String        | `"EUR"`                                                                                                                                                                                                    |
| `sim_time`    | String (ISO)  | when the cost was incurred                                                                                                                                                                                 |
| `sim_day`     | Integer       | day number in simulation                                                                                                                                                                                   |
| `description` | String        | human-readable label                                                                                                                                                                                       |
| `is_revenue`  | Boolean       | true for revenue records                                                                                                                                                                                   |

---

### `CarbonRecord`

One record per CO₂ emission event. Written by cost-service (1A — Carbon Footprint Tracker).
Source attribution per ICAO Carbon Calculator + ACI Airport Carbon Accreditation methodology.

| Property      | Type          | Description                                    |
| ------------- | ------------- | ---------------------------------------------- |
| `id`          | String (UUID) | unique                                         |
| `source`      | Enum          | `flight`, `apu`, `terminal`, `ground_vehicle`  |
| `co2_kg`      | Float         | emissions in kilograms (always positive)       |
| `sim_time`    | String (ISO)  | when the emission was incurred                 |
| `sim_day`     | Integer       | day number in simulation                       |
| `description` | String        | human-readable label                           |
| `flight_id`   | String        | linked flight UUID, empty for terminal sources |

---

### `WheelchairResource`

Per-terminal pool of wheelchairs serving SA passengers (1C — Accessibility).

| Property          | Type         | Description                      |
| ----------------- | ------------ | -------------------------------- |
| `terminal`        | String       | terminal letter (A/B/C) — unique |
| `total_count`     | Integer      | configured pool size             |
| `available_count` | Integer      | currently available units        |
| `updated_at`      | String (ISO) | last sync time                   |

### `WheelchairAssignment`

One record per SA passenger lifecycle (request → dispatch → at_gate → return).

| Property             | Type                 | Description                                        |
| -------------------- | -------------------- | -------------------------------------------------- |
| `id`                 | String (UUID)        | unique                                             |
| `passenger_id`       | String               | SA passenger uuid                                  |
| `terminal`           | String               | terminal letter                                    |
| `flight_id`          | String \| null       | linked flight uuid                                 |
| `scheduled_dep_iso`  | String (ISO) \| null | flight scheduled departure                         |
| `requested_at`       | String (ISO)         | check-in time                                      |
| `dispatched_at`      | String (ISO) \| null | when a chair was assigned                          |
| `arrived_at_gate_at` | String (ISO) \| null | when SA pax reached the gate                       |
| `released_at`        | String (ISO) \| null | when boarded / chair freed                         |
| `queued_position`    | Integer              | queue position at request (0 = served immediately) |
| `sla_met`            | Boolean \| null      | true if reached gate ≥ T-cutoff                    |

---

## 3. Relationship catalogue

| Relationship       | From → To                        | Properties                                       | Description                        |
| ------------------ | -------------------------------- | ------------------------------------------------ | ---------------------------------- |
| `HAS_TERMINAL`     | Airport → Terminal               | —                                                | airport owns terminal              |
| `HAS_GATE`         | Terminal → Gate                  | —                                                | terminal owns gate                 |
| `HAS_RUNWAY`       | Airport → Runway                 | —                                                | airport owns runway                |
| `ASSIGNED_TO`      | Flight → Gate                    | `assigned_at: DateTime`                          | flight assigned to gate            |
| `USES_RUNWAY`      | Flight → Runway                  | `operation: "landing"/"takeoff"`, `at: DateTime` | runway usage event                 |
| `ON_FLIGHT`        | Passenger → Flight               | `seat: String`, `boarded_at: DateTime`           | passenger booked on flight         |
| `CARRIES`          | Passenger → Baggage              | `checked_in_at: DateTime`                        | passenger owns baggage             |
| `LOADED_ON`        | Baggage → Flight                 | `loaded_at: DateTime`                            | baggage in flight hold             |
| `AFFECTS`          | Incident → Flight                | `impact: String`                                 | incident impacts flight            |
| `AFFECTS`          | Incident → Gate                  | `impact: String`                                 | incident impacts gate              |
| `AFFECTS`          | Incident → Runway                | `impact: String`                                 | incident impacts runway            |
| `SPAWNED`          | Incident → Incident              | `reason: String`, `at: DateTime`                 | cascade: parent spawned child      |
| `CURRENT_WEATHER`  | Airport → WeatherState           | —                                                | active weather snapshot            |
| `PREVIOUS_WEATHER` | WeatherState → WeatherState      | —                                                | weather history chain              |
| `FOR_FLIGHT`       | CostRecord → Flight              | —                                                | cost linked to a specific flight   |
| `FOR_TERMINAL`     | CostRecord → Terminal            | —                                                | cost linked to a terminal          |
| `CAUSED_BY`        | CostRecord → Incident            | —                                                | cost caused by an incident         |
| `FOR_DAY`          | CostRecord → Airport             | `day: Integer`                                   | daily cost rollup                  |
| `FOR_FLIGHT`       | CarbonRecord → Flight            | —                                                | carbon emission linked to a flight |
| `FOR_TERMINAL`     | CarbonRecord → Terminal          | —                                                | terminal energy emission           |
| `FOR_DAY`          | CarbonRecord → Airport           | `day: Integer`                                   | daily carbon rollup                |
| `FOR_PASSENGER`    | WheelchairAssignment → Passenger | —                                                | SA assignment for a passenger      |

---

## 4. Key Cypher query patterns

### Find all at-risk connecting passengers

```cypher
MATCH (p:Passenger {connection: true})-[:ON_FLIGHT]->(f:Flight)
WHERE f.status IN ['delayed', 'cancelled']
  AND f.delay_minutes > 30
MATCH (p)-[:ON_FLIGHT]->(cf:Flight {id: p.connection_flight_id})
RETURN p.name, p.pnr, f.flight_number AS delayed_flight,
       cf.flight_number AS connection, f.delay_minutes AS delay
ORDER BY f.delay_minutes DESC
```

### Find all baggage on a delayed or cancelled flight

```cypher
MATCH (b:Baggage)-[:LOADED_ON]->(f:Flight)
WHERE f.status IN ['delayed', 'cancelled']
RETURN b.tag, b.status, f.flight_number, f.delay_minutes
```

### Find cascade chain from an incident

```cypher
MATCH path = (i:Incident {id: $incident_id})-[:SPAWNED*1..5]->(child:Incident)
RETURN path
```

### Find all flights affected by current weather

```cypher
MATCH (a:Airport)-[:CURRENT_WEATHER]->(w:WeatherState)
WHERE w.runway_impact <> 'none'
MATCH (f:Flight)-[:USES_RUNWAY]->(r:Runway)
WHERE f.status IN ['scheduled', 'boarding', 'approach']
RETURN f.flight_number, f.status, f.estimated_time, w.category, w.runway_impact
ORDER BY f.estimated_time ASC
```

### Get full passenger journey

```cypher
MATCH (p:Passenger {pnr: $pnr})
MATCH (p)-[r:ON_FLIGHT]->(f:Flight)
MATCH (f)-[:ASSIGNED_TO]->(g:Gate)
OPTIONAL MATCH (p)-[:CARRIES]->(b:Baggage)
RETURN p, f, g, collect(b) AS baggage
```

---

## 5. Index and constraint definitions

```cypher
// Uniqueness constraints
CREATE CONSTRAINT flight_id IF NOT EXISTS FOR (f:Flight) REQUIRE f.id IS UNIQUE;
CREATE CONSTRAINT passenger_id IF NOT EXISTS FOR (p:Passenger) REQUIRE p.id IS UNIQUE;
CREATE CONSTRAINT baggage_tag IF NOT EXISTS FOR (b:Baggage) REQUIRE b.tag IS UNIQUE;
CREATE CONSTRAINT gate_id IF NOT EXISTS FOR (g:Gate) REQUIRE g.id IS UNIQUE;
CREATE CONSTRAINT runway_id IF NOT EXISTS FOR (r:Runway) REQUIRE r.id IS UNIQUE;
CREATE CONSTRAINT incident_id IF NOT EXISTS FOR (i:Incident) REQUIRE i.id IS UNIQUE;
CREATE CONSTRAINT cost_record_id IF NOT EXISTS FOR (c:CostRecord) REQUIRE c.id IS UNIQUE;
CREATE CONSTRAINT carbon_record_id IF NOT EXISTS FOR (c:CarbonRecord) REQUIRE c.id IS UNIQUE;
CREATE CONSTRAINT wheelchair_resource_terminal IF NOT EXISTS FOR (w:WheelchairResource) REQUIRE w.terminal IS UNIQUE;
CREATE CONSTRAINT wheelchair_assignment_id IF NOT EXISTS FOR (a:WheelchairAssignment) REQUIRE a.id IS UNIQUE;

// Lookup indexes
CREATE INDEX flight_number IF NOT EXISTS FOR (f:Flight) ON (f.flight_number);
CREATE INDEX flight_status IF NOT EXISTS FOR (f:Flight) ON (f.status);
CREATE INDEX flight_scheduled IF NOT EXISTS FOR (f:Flight) ON (f.scheduled_time);
CREATE INDEX flight_direction IF NOT EXISTS FOR (f:Flight) ON (f.direction);
CREATE INDEX passenger_pnr IF NOT EXISTS FOR (p:Passenger) ON (p.pnr);
CREATE INDEX passenger_status IF NOT EXISTS FOR (p:Passenger) ON (p.status);
CREATE INDEX passenger_location IF NOT EXISTS FOR (p:Passenger) ON (p.location_zone);
CREATE INDEX passenger_flight IF NOT EXISTS FOR (p:Passenger) ON (p.flight_id);
CREATE INDEX baggage_status IF NOT EXISTS FOR (b:Baggage) ON (b.status);
CREATE INDEX incident_type IF NOT EXISTS FOR (i:Incident) ON (i.type);
CREATE INDEX incident_status IF NOT EXISTS FOR (i:Incident) ON (i.status);
CREATE INDEX cost_record_category IF NOT EXISTS FOR (c:CostRecord) ON (c.category);
CREATE INDEX cost_record_sim_day IF NOT EXISTS FOR (c:CostRecord) ON (c.sim_day);
CREATE INDEX carbon_record_source IF NOT EXISTS FOR (c:CarbonRecord) ON (c.source);
CREATE INDEX carbon_record_sim_day IF NOT EXISTS FOR (c:CarbonRecord) ON (c.sim_day);
CREATE INDEX wheelchair_assignment_terminal IF NOT EXISTS FOR (a:WheelchairAssignment) ON (a.terminal);
CREATE INDEX wheelchair_assignment_requested IF NOT EXISTS FOR (a:WheelchairAssignment) ON (a.requested_at);
```

---

## 6. SpacetimeDB alternative model (optional)

If SpacetimeDB is used as the real-time entity layer, the above nodes map to **tables** and relationships map to **foreign keys**. The key difference is that SpacetimeDB tables support **client subscriptions** natively — dashboards subscribe to a SQL-like filter and receive push updates automatically without Kafka fan-out.

```rust
// Example SpacetimeDB table definition (Rust reducer)
#[spacetimedb(table)]
pub struct Flight {
    #[primarykey]
    pub id: String,
    pub flight_number: String,
    pub status: String,
    pub gate_id: Option<String>,
    pub delay_minutes: i32,
    pub estimated_time: Timestamp,
}
```

The SpacetimeDB path is documented as an option but the reference implementation uses Neo4j.


## Real LDT persistence additions (2026-10-17)

| Node | Owner | Identity / stored state |
|---|---|---|
| `ActionProposal` | analysis-service | unique `id`; JSON `document` includes decision, dispatch, receipt status and actor metadata |
| `CommandReceipt` | command's owning service | unique `id` = command ID; `event_type`, JSON `payload` for replay |
| `SecurityCheckpoint` | passenger-service | unique `terminal`; `lanes_open`, `updated_at` in simulation time |
| `PlanningScenario` | planning-service | unique `id`; complete JSON `document` including progress and resolved seed |
| `PlanningResult` | planning-service | unique `id` = scenario ID; JSON `document` containing KPIs and financials |
| `RecommendationLog` | planning-service | unique `id`; JSON `document` containing prediction/application/measurement, `outcome_source` and `attribution` (G8) |
| `ModelTrainingRun` | planning-service | unique `id` (`planning-ml`); JSON `document` with dataset path/SHA-256, status, attempt count and results (G7) |
| `TrainingRun` | analysis-service | unique `id`, indexed `status`; JSON `document` (seed, checkpoint dir, actual progress, attempts), `lease_token`, `lease_until`, `created_ms` (G7) |
| `PlanningEvent` | planning-service | unique event `id`; JSON event `document`, removed only after broker confirmation |

Planning associations currently use IDs inside documents. The optional relationship
projection documented in the planning spec is reserved. All these records leave
operational Flight/Passenger/Baggage ownership unchanged.

Flight manual hold properties are `manual_hold_reason`, `manual_hold_duration`
and `manual_held_at`. They are committed with the delayed flight state and cleared
when the flight leaves `delayed`; the flight cache reloads active holds on restart.


### Baggage projection aggregate (2026-10-17)

Baggage-service owns `BaggageProjection` with unique `id` (`latest`) and JSON
`document` containing the complete zone summary and simulation timestamp.
Analysis reads it without writing it. New WeatherState records also persist
the recommended arrival/departure rates for faithful projection recovery.


### Coordinated analysis actions (A24, 2026-10-18)

Analysis owns `AnalysisRuntime` with unique `id = actions`. Its write-locked
`revision` serializes short proposal transactions; `clock`, `clock_partition` and
`clock_offset` hold the last validated consumed simulation tick and broker fence.
`ActionProposal` retains its complete JSON `document` and additionally stores
`status`, hashed `target_key` (bottleneck/action/parameters) and `recommendation_id`
for duplicate suppression. Documents include revision and dispatch-attempt count.

`AnalysisOutbox` has unique `id`, `revision`, `position`, `topic`, `key` and JSON
`document` for a committed event/command envelope. A composite revision/position
index orders pending publication. Lifecycle/proposal writes and these entries are
one transaction; the publisher removes entries only after broker confirmation.
No domain-owner node is written by analysis. Stored event IDs and proposal-based
command IDs provide stable at-least-once delivery identities.

### Security observation recovery (updated 2026-11-13)

Passenger-service owns `SecurityCheckpoint`, unique on `terminal` (`A`, `B`, `C`).
Its public observations include `queue_depth`, `lanes_open`, `wait_minutes`,
`sa_queue_depth`, `frozen` and simulation timestamp `at`. Observations commit
with `PassengerRuntime` and outbox facts. Legacy `SecurityProjection` documents
are retained; new writers and analysis use the checkpoint observations. Queue
membership and service progress remain in the versioned owner runtime document.

`GroundVehicle` nodes mirror the full flight-owned fleet with identity, status,
position, dispatch/arrival timestamps and `at`, in the same transaction as the
flight runtime and fleet snapshot fact. Analysis owns versioned
`AnalysisRuntime {id: 'discovery'}` containing its graph inputs, broker clock
offset, stable bottleneck/recommendation identities and threshold timers. Its
replacement and all discovery facts share the analysis transaction/outbox.

### Durable decision history (2026-11-14)

Analysis owns `DecisionRecord`, unique on `id` (stable bottleneck ID), with
`detected_at`, JSON `bottleneck`, JSON `recommendations`, `ranked_at` and
`resolved_at`. Discovery updates it alongside its runtime and outbox facts.
`ActionProposal.document` additionally retains immutable `decision_context`
(bottleneck, selected recommendation, ranked alternatives, financial summary,
capture time), lifecycle `history` and the validated `owner_receipt`.
These commit with the existing proposal/outbox transaction; domain ownership
does not change. Restart reads these records from Neo4j. Legacy missing context
and receipts remain explicitly unavailable.


### Lifecycle retention (RC1, 2026-11-16)

The live labels hold **current** operational state only. Each owner runs a
background sweep (`services/_common/retention.py`), off the tick path, in
transactions of at most `RETENTION_BATCH` rows:

| Live label | Finished when | Archive label | Owner |
| ---------- | ------------- | ------------- | ----- |
| `Passenger` | `status = 'departed_airport'` and `departed_airport_at` (or terminal `missed_flight` / `missed_connection` and its `<status>_at`) older than `RETENTION_ARCHIVE_AFTER_H` (24 sim-h) | `PassengerArchive` | passenger-service |
| `Baggage` | `status IN ['collected', 'short_shipped', 'diverted']`, or `status = 'in_hold'` with `LOADED_ON` a departure flight; `last_scan_at` older than 24 sim-h | `BaggageArchive` | baggage-service |
| `ScanEvent` | its bag is archived | `ScanEventArchive` | baggage-service |

- Archival swaps the label (and drops the derived `UnscannedBaggage` /
  `ReviewBaggage` memberships) and sets `archived_at` (owner sim time).
  Properties and relationships are kept, so per-flight counts that traverse
  `ON_FLIGHT` / `LOADED_ON` without a label (flight-service list/detail) still
  include them. Live queries, live indexes and the `Baggage.tag` / `Passenger.id`
  uniqueness constraints no longer see archived nodes; single-entity REST lookups
  return 404 for them.
- `in_hold` bags of an **arrival** flight stay live until an owner disposition, even
  when stale (RC8). Consumed diversion changes them to terminal `diverted` and
  starts the 24-sim-hour archive age at the owner observation scan.
- Archives are `DETACH DELETE`d `RETENTION_PURGE_AFTER_H` (168 sim-h) after
  `archived_at`; a bag's archived scan trail is deleted with it.
- Inbox markers (`FlightInbox`, `PassengerInbox`, `BaggageInbox`, `CostInbox`)
  carry `seen_at` (Neo4j `timestamp()`, wall ms, set when first written; legacy
  markers are stamped once at startup) and are deleted after `INBOX_RETENTION_H`
  (168 wall-h, the Kafka topic retention): no redelivery can be older.
- Every archive/purge transaction stages an `EntitiesArchived` /
  `EntitiesPurged` fact (EVENT_BUS.md) with its mutation.

Indexes added for the sweeps:

```cypher
CREATE INDEX baggage_status_scan IF NOT EXISTS FOR (b:Baggage) ON (b.status, b.last_scan_at, b.id);
CREATE INDEX baggage_archive_at IF NOT EXISTS FOR (b:BaggageArchive) ON (b.archived_at);
CREATE INDEX baggage_archive_id IF NOT EXISTS FOR (b:BaggageArchive) ON (b.id);
CREATE INDEX passenger_departed_at IF NOT EXISTS FOR (p:Passenger) ON (p.departed_airport_at);
CREATE INDEX passenger_missed_flight_at IF NOT EXISTS FOR (p:Passenger) ON (p.missed_flight_at);
CREATE INDEX passenger_missed_connection_at IF NOT EXISTS FOR (p:Passenger) ON (p.missed_connection_at);
CREATE INDEX passenger_archive_at IF NOT EXISTS FOR (p:PassengerArchive) ON (p.archived_at);
CREATE INDEX passenger_archive_id IF NOT EXISTS FOR (p:PassengerArchive) ON (p.id);
CREATE INDEX flightinbox_seen_at IF NOT EXISTS FOR (i:FlightInbox) ON (i.seen_at);
CREATE INDEX passengerinbox_seen_at IF NOT EXISTS FOR (i:PassengerInbox) ON (i.seen_at);
CREATE INDEX baggageinbox_seen_at IF NOT EXISTS FOR (i:BaggageInbox) ON (i.seen_at);
CREATE INDEX costinbox_seen_at IF NOT EXISTS FOR (c:CostInbox) ON (c.seen_at);
```


### Seed command storage (RC7, 2026-11-17)

`SeedDay {id: UTC simulation date, ready, lock}` uniquely fences one immutable
day manifest. `SeedBatch {id: date:owner:part, owner, sim_time, pending, document}`
stores up to 500 JSON entity rows. The orchestrator writes these command nodes,
never the domain entities. `(owner, pending)` is indexed; day and batch IDs are
unique. Each owner locks its runtime before the batch, checks referenced
identities, then commits creation, identity links, outbox fact and acceptance in
one transaction. Missing references leave the batch pending. Accepted batches
retain their dedup marker and drop their JSON payload. `SeedDay` and every batch
are stored in one transaction, so a failed generation cannot fence a partial day.

Every new inbound Baggage has `passenger_id` and `flight_id`, a `CARRIES` link,
and optional `transfer_flight_id` matching its Passenger's `connection_flight_id`.
Inbound Passenger starts `booked`, with no departure airport `show_up_at`.
Legacy anonymous bags are not arbitrarily assigned to people. Legacy airborne
passengers on still-scheduled arrivals converge to booked through owner recovery.

### Passenger-owned baggage observations (RC8 / RC12, 2026-11-19)

`PassengerBaggageObservation {id: passenger_id, flight_id, carousel_zone,
carousel_at, collected_at}` is keyed by a unique ID constraint. It may predate
Passenger seeding. Arrival decisions join by passenger identity and compare
source timestamps to the owner tick. Its mutation commits with PassengerInbox
and PassengerOutbox; archive purge removes it with the passenger.

`BaggageTagSequence {id:'global', next, lock}` is owned by baggage-service.
Seed acceptance reserves unique numeric tag ranges with domain creation and
creation facts. Initial migration reads the owner's live/archive tag identities
once; retries and competing acceptances cannot allocate the same range.


## RC14 legacy baggage identity history

Baggage-service owns `LegacyBaggage` and `LegacyScanEvent`. These preserve
unprovable pre-manifest history, properties and relationships outside live and
normal archive labels. `LegacyBaggage` records `legacy_original_label`,
`identity_disposition` (`missing_passenger` or `ambiguous_passenger`), and
`identity_disposition_at` in owner simulation time. It has no invented passenger
ID, status transition or automatic purge. Its barcode remains reserved.
A unique existing passenger identity on CARRIES permits backfill instead;
that bag retains its operational/archive label and gets `existing_link` metadata.

`LegacyBaggageDisposition {id: 'rc14-identity-v1'}` holds durable linked and
quarantined counters and the owner checkpoint time. Its unique ID serializes
migration workers. `LegacyBaggageCandidate` is an indexed, restartable processing
label; it is removed atomically with disposition and the outbox fact. Candidate
marking is a derived-index backfill, not a claimed physical baggage transition.

## Consumer failure recovery (RC16)

`ConsumerFailure` has a unique stable `id` (SHA-256 of group/topic/partition/offset),
`consumer_group`, `service`, source coordinates, original `event_id`/`command_id` strings (also when the envelope is malformed), `raw_sha256`,
`raw_document` (lossless base64 broker value/key/headers/timestamp), `status`,
`category`, `error`, `attempts`, `phase`, optional source `sim_time`, pending
`request_id` and transport timestamps. Open rows are indexed by group/status;
no graph/business entities are modified by quarantine.

`ConsumerFailureAction` has a unique request ID, failure ID, actor/reason, action,
state and result. `ConsumerFailureOutbox` has a unique stable event ID, group
and JSON document. Failure/action changes and their outbox facts commit together.
A consumer-owned `ConsumerFailureRuntime` sequence orders transport facts.
Outbox reads are indexed by group/sequence; each owner drains only its own records.
See [ordered recovery](CONSUMER_RECOVERY.md) for acknowledgement, retry and health
rules. Retained history has no automatic deletion policy.

### Weather and incident owner transactions (RC19)

`WeatherRuntime` and `IncidentRuntime` each have one uniquely keyed `latest`
record. Each writer locks that record and advances its revision in the same
transaction as the domain graph. Weather records its last tick and runtime
document. The incident document retains its clock, alert cache, protocols and
pending cascades. `IncidentInbox` retains input identities for the broker
retention window. Each owner has a uniquely keyed outbox ordered by revision
and position. Its JSON document retains the event envelope, topic and key.

### Deferred financial observations (RC17)

CostPendingInput has a unique id and a simulation-time index. Its document
retains the original financial envelope and source retains the Kafka coordinates
and original raw input. FinancialInputDeferred audits staging in CostOutbox.
A clock catch-up moves the effects into CostRecord/CarbonRecord with CostInbox
and removes the pending row in the same ledger transaction. Rejected pending
inputs use the existing ConsumerFailure recovery path.
