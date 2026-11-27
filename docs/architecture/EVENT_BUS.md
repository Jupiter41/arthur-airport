# Event bus — Kafka topics & schemas

### SimControlChanged (2026-10-15)

Topic `sim.clock`, producer `sim-orchestrator`, key `control`, standard envelope.
Payload: `{command: initialize|speed|pause|resume|settings, paused: boolean,
speed_multiplier: integer, settings: object}`. Emitted after Neo4j checkpoints an
operator command. Consumers refresh control displays from this event; airport
entity transitions still advance only on `SimClockTick`.

**Project:** Arthur International Airport Digital Twin  
**Broker:** Apache Kafka 3.x  
**Schema format:** JSON (Avro-compatible, Schema Registry optional)

---

## 1. Design principles

- **Every state change produces an event.** No service mutates another service's data directly.
- **Events are facts, not commands.** A topic named `flights.events` carries `FlightStatusChanged` facts — not `UpdateFlight` commands.
- **Topics are domain-scoped.** One topic family per domain. Sub-topics use dot notation.
- **Consumers are idempotent.** Every consumer handles duplicate delivery gracefully (events carry a UUID `event_id`).
- **The simulation clock is a first-class topic.** All services synchronise simulated time from `sim.clock`.

---

## 2. Topic catalogue

| Topic               | Producer                     | Consumers                                                                       | Retention |
| ------------------- | ---------------------------- | ------------------------------------------------------------------------------- | --------- |
| `sim.clock`         | sim-orchestrator             | all services                                                                    | 1h        |
| `flights.events`    | flight-service               | passenger-service, baggage-service, incident-service, cost-service, api-gateway | 7 days    |
| `flights.schedule`  | sim-orchestrator             | flight-service                                                                  | 7 days    |
| `passengers.events` | passenger-service            | flight-service (`BoardingProgress` only), incident-service, analysis-service, api-gateway | 7 days |
| `baggage.events`    | baggage-service              | passenger-service, flight-service, incident-service, analysis-service, api-gateway | 7 days |
| `weather.events`    | weather-service              | flight-service, incident-service, api-gateway                                   | 7 days    |
| `incidents.events`  | incident-service             | flight-service, passenger-service, baggage-service, cost-service, api-gateway   | 30 days   |
| `incidents.alerts`  | incident-service             | api-gateway                                                                     | 30 days   |
| `incidents.inject`  | api-gateway (manual trigger) | incident-service                                                                | 1h        |
| `flights.commands`     | api-gateway, analysis-service | flight-service                                                              | 1h        |
| `passengers.commands`  | api-gateway, analysis-service | passenger-service                                                           | 1h        |
| `baggage.commands`     | api-gateway, analysis-service | baggage-service                                                             | 1h        |
| `incidents.commands`   | api-gateway, analysis-service | incident-service                                                            | 1h        |
| `consumer.failures` | all covered Python consumers | operator/monitoring subscribers | 7d or broker byte bound |
| `cost.events`          | cost-service                 | api-gateway                                                                  | 7 days    |
| `analysis.events`      | analysis-service             | api-gateway                                                                  | 7 days    |
| `sim.watermark`        | flight-, passenger-, baggage-service | sim-orchestrator (`TickProcessed`, `OwnerHeartbeat`, `OwnerStopped`, RC4) | 1h        |

---

## 3. Partition and consumer group strategy

| Topic               | Partitions | Key              | Consumer groups                                           |
| ------------------- | ---------- | ---------------- | --------------------------------------------------------- |
| `sim.clock`         | 1          | —                | all services (broadcast)                                  |
| `flights.events`    | 6          | `flight_id`      | `pax-svc`, `bag-svc`, `inc-svc`, `cost-svc`, `gateway`    |
| `passengers.events` | 6          | `passenger_id`   | `cost-svc`, `gateway`                                     |
| `baggage.events`    | 6          | `baggage_tag`    | `cost-svc`, `gateway`                                     |
| `weather.events`    | 1          | —                | `flight-svc`, `inc-svc`, `gateway`                        |
| `incidents.events`  | 3          | `incident_id`    | `flight-svc`, `pax-svc`, `bag-svc`, `cost-svc`, `gateway` |
| `incidents.alerts`  | 3          | `incident_id`    | `gateway`                                                 |
| `incidents.inject`  | 1          | —                | `inc-svc`                                                 |
| `flights.commands`    | 6          | `flight_id`      | `flight-svc`                                            |
| `passengers.commands` | 3          | `terminal`       | `pax-svc`                                               |
| `baggage.commands`    | 6          | `bag_id`         | `bag-svc`                                               |
| `incidents.commands`  | 3          | `incident_id`    | `inc-svc`                                               |
| `cost.events`         | 3          | `cost_record_id` | `gateway`                                               |
| `analysis.events`     | 1          | entity id / —    | `gateway`                                               |

---

## 4. Event schemas

All events share a common envelope:

```json
{
  "event_id": "uuid-v4",
  "event_type": "FlightStatusChanged",
  "schema_version": "1.0",
  "produced_at": "2024-06-15T14:32:00.000Z",
  "sim_time": "2024-06-15T14:32:00.000Z",
  "producer": "flight-service",
  "payload": { ... }
}
```

---

### 4.1 `sim.clock` — `SimClockTick`

Emitted every simulated minute. All services use this to advance their internal clocks.

```json
{
  "event_type": "SimClockTick",
  "payload": {
    "sim_time": "2024-06-15T14:32:00.000Z",
    "real_time": "2024-06-15T10:15:03.412Z",
    "speed_multiplier": 60,
    "tick_number": 87243,
    "day_of_sim": 3,
    "step_minutes": 1,
    "mode": "REALTIME"
  }
}
```

`mode` is one of `REALTIME` (≤60×), `FAST` (≤600×), or `BULK` (>600×).
`step_minutes` is the number of simulated minutes per tick (usually 1; higher in BULK mode).

---

### 4.2 `flights.events`

#### `FlightStatusChanged`

Emitted whenever a flight transitions between states.

```json
{
  "event_type": "FlightStatusChanged",
  "payload": {
    "flight_id": "uuid",
    "flight_number": "AX412",
    "previous_status": "scheduled",
    "new_status": "delayed",
    "delay_minutes": 45,
    "delay_reason": "inbound_aircraft_late",
    "gate_id": "B07",
    "estimated_time": "2024-06-15T15:17:00.000Z",
    "affected_pax_count": 178
  }
}
```

#### `FlightGateAssigned`

```json
{
  "event_type": "FlightGateAssigned",
  "payload": {
    "flight_id": "uuid",
    "flight_number": "AX412",
    "previous_gate_id": "B07",
    "new_gate_id": "C12",
    "reason": "cascade_delay_reassignment",
    "effective_at": "2024-06-15T14:35:00.000Z"
  }
}
```

#### `FlightRunwayAssigned`

```json
{
  "event_type": "FlightRunwayAssigned",
  "payload": {
    "flight_id": "uuid",
    "flight_number": "AX412",
    "runway_id": "09L",
    "operation": "landing",
    "scheduled_at": "2024-06-15T15:20:00.000Z"
  }
}
```

#### `FlightCancelled`

```json
{
  "event_type": "FlightCancelled",
  "payload": {
    "flight_id": "uuid",
    "flight_number": "AX412",
    "reason": "severe_weather",
    "affected_pax_count": 178,
    "rebooking_required": true
  }
}
```

---

### 4.3 `passengers.events`

#### `PassengerStatusChanged`

Published per passenger only for transitions applied by a domain event or
command (flight arrival/departure/cancellation, disruption, rebooking). Owner
tick transitions are published **only** inside `PassengerStatusBatchChanged`
(see "Event granularity contract" below); they are never randomly sampled.

```json
{
  "event_type": "PassengerStatusChanged",
  "payload": {
    "passenger_id": "uuid",
    "pnr": "ART7X2",
    "flight_id": "uuid",
    "previous_status": "security_queue",
    "new_status": "airside",
    "location_zone": "security-exit-B",
    "at": "2024-06-15T14:10:00.000Z"
  }
}
```

#### `PassengerAlert`

```json
{
  "event_type": "PassengerAlert",
  "payload": {
    "passenger_id": "uuid",
    "pnr": "ART7X2",
    "alert_type": "gate_change",
    "message": "Your flight AX412 has moved to gate C12.",
    "urgency": "medium",
    "at": "2024-06-15T14:35:00.000Z"
  }
}
```

#### `SecurityCongestionDetected`

```json
{
  "event_type": "SecurityCongestionDetected",
  "payload": {
    "terminal": "B",
    "queue_depth": 103,
    "wait_minutes": 34,
    "consecutive_ticks_over_threshold": 6,
    "effective_throughput_pax_per_hr": 312,
    "slowdown_factor": 0.58,
    "forecast_queue_depth": 67,
    "at": "2024-06-15T14:43:00Z"
  }
}
```

#### `WheelchairDispatched` (1C)

Emitted when a wheelchair is assigned to a SA passenger. `wait_minutes` is the
queue wait between request and dispatch (0 if served immediately).

```json
{
  "event_type": "WheelchairDispatched",
  "payload": {
    "assignment_id": "uuid",
    "passenger_id": "uuid",
    "terminal": "B",
    "flight_id": "uuid",
    "wait_minutes": 0.0,
    "at": "2024-06-15T13:18:00Z"
  }
}
```

#### `WheelchairReturned` (1C)

Emitted when the SA passenger boards (chair freed). `sla_met` is true when
the passenger reached the gate before the configured boarding cutoff (T-15 by
default; ECAC Doc 30 reference).

```json
{
  "event_type": "WheelchairReturned",
  "payload": {
    "assignment_id": "uuid",
    "passenger_id": "uuid",
    "terminal": "B",
    "sla_met": true,
    "at": "2024-06-15T14:55:00Z"
  }
}
```

---

### 4.4 `baggage.events`

#### `BaggageStatusChanged`

Published per bag for every transition applied by a domain event or command,
and, on the owner tick, only for the transitions other domains react to:
`in_hold`, `on_carousel`, `collected`, `short_shipped` (`flagged` travels as
`BaggageFlagged`).
Pipeline-internal tick hops (`inducted`, `screening`, `sorting`, `loaded`) are
published only inside `BaggageStatusBatchChanged`.

```json
{
  "event_type": "BaggageStatusChanged",
  "payload": {
    "baggage_id": "uuid",
    "tag": "0074123456",
    "passenger_id": "uuid",
    "flight_id": "uuid",
    "previous_status": "sorting",
    "new_status": "loaded",
    "scan_zone": "make-up-area-B",
    "at": "2024-06-15T13:55:00.000Z"
  }
}
```

#### `BaggageMissedFlight` (RC6, 2026-11-16)

One fact per departed flight that left bags behind. When `FlightStatusChanged
(departed)` arrives, only `loaded` bags move to `in_hold`; every bag still
`dropped_off` / `inducted` / `screening` / `sorting` becomes `short_shipped`
(its own `BaggageStatusChanged`, `scan_zone: "short-ship"`), is removed from the
conveyor, and is listed here. A bag that is still `dropped_off` when the
induction tick finds its flight already departed is short-shipped the same way.
Bags are never moved to `in_hold` without a `loaded` scan. Staged in the same
transaction as the status writes; idempotent on the input `event_id`.

```json
{
  "event_type": "BaggageMissedFlight",
  "payload": {
    "flight_id": "uuid",
    "count": 3,
    "baggage_ids": ["uuid", "uuid", "uuid"],
    "by_previous_status": {"screening": 2, "dropped_off": 1},
    "at": "2024-06-15T14:05:00.000Z"
  }
}
```

#### `BaggageFlagged`

```json
{
  "event_type": "BaggageFlagged",
  "payload": {
    "baggage_id": "uuid",
    "tag": "0074123456",
    "passenger_id": "uuid",
    "flight_id": "uuid",
    "flag_reason": "dangerous_goods_detected",
    "dg_class": "9",
    "scan_zone": "screening-unit-3",
    "at": "2024-06-15T13:50:00.000Z"
  }
}
```

---

### 4.5 `weather.events`

#### `WeatherStateChanged`

```json
{
  "event_type": "WeatherStateChanged",
  "payload": {
    "weather_id": "uuid",
    "previous_category": "VMC",
    "new_category": "IMC",
    "visibility_m": 800,
    "wind_direction": 270,
    "wind_speed_kt": 28,
    "wind_gust_kt": 42,
    "ceiling_ft": 500,
    "temperature_c": 4.2,
    "phenomena": ["TS", "RA"],
    "runway_impact": "reduced_rate",
    "recommended_arrival_rate": 18,
    "recommended_departure_rate": 16,
    "at": "2024-06-15T14:28:00.000Z"
  }
}
```

#### `METARIssued`

Full METAR string for developer / dashboard display.

```json
{
  "event_type": "METARIssued",
  "payload": {
    "raw": "KART 151428Z 27028G42KT 8000 TS RA BKN015 OVC050 04/02 Q1002",
    "at": "2024-06-15T14:28:00.000Z"
  }
}
```

---

### 4.6 `incidents.events`

#### `IncidentCreated`

```json
{
  "event_type": "IncidentCreated",
  "payload": {
    "incident_id": "uuid",
    "type": "runway_incursion",
    "severity": "critical",
    "trigger": "probabilistic",
    "title": "Runway incursion — 09L",
    "description": "Vehicle detected on active runway 09L during approach sequence.",
    "location": "runway-09L",
    "affected_entity_ids": ["flight-uuid-1", "flight-uuid-2"],
    "protocol": "RUNWAY_STOP",
    "started_at": "2024-06-15T14:30:00.000Z"
  }
}
```

#### `IncidentStatusChanged`

```json
{
  "event_type": "IncidentStatusChanged",
  "payload": {
    "incident_id": "uuid",
    "previous_status": "active",
    "new_status": "contained",
    "update_note": "Vehicle removed, runway inspection underway.",
    "at": "2024-06-15T14:38:00.000Z"
  }
}
```

#### `IncidentCascaded`

Emitted when an incident spawns a child incident/effect.

```json
{
  "event_type": "IncidentCascaded",
  "payload": {
    "parent_incident_id": "uuid",
    "child_incident_id": "uuid",
    "cascade_type": "runway_closure_causes_holding_stack",
    "description": "Runway 09L closure has caused 7 aircraft to enter holding pattern.",
    "affected_entity_ids": ["flight-uuid-1", "..."],
    "at": "2024-06-15T14:31:00.000Z"
  }
}
```

---

### 4.7 `incidents.alerts`

#### `IncidentAlert`

Pushed to dashboards as real-time notifications.

```json
{
  "event_type": "IncidentAlert",
  "payload": {
    "incident_id": "uuid",
    "severity": "critical",
    "title": "CRITICAL — Runway incursion on 09L",
    "short_message": "All departures from 09L suspended. Go-around issued to AX412.",
    "affected_zones": ["runway-09L", "gate-B07", "gate-B09"],
    "dashboard_color": "red",
    "sound_alert": true,
    "at": "2024-06-15T14:30:00.000Z"
  }
}
```

---

### 4.8 `incidents.inject` — manual trigger input

Sent by the API gateway (from the dashboard) to manually fire a hazardous event.

```json
{
  "event_type": "InjectIncident",
  "payload": {
    "type": "baggage_fire",
    "severity": "high",
    "location": "make-up-area-B",
    "trigger": "manual",
    "requested_by": "operator-dashboard",
    "at": "2024-06-15T14:45:00.000Z"
  }
}
```

---

### 4.8b `flights.commands` — operator/agent command input

**Commands, not facts.** Unlike every other topic in this catalogue, `flights.commands` carries
*imperatives* ("do this"), not facts ("this happened"). It is the intent channel: the API gateway
(operator actions from the dashboard) and the analysis-service (autonomous/approved recommendations)
publish commands here; **flight-service is the sole consumer and the sole authority** that decides
whether to execute them. Executing a command still produces the normal facts on `flights.events`
(`FlightStatusChanged` for a hold, `FlightGateAssigned` for a gate reassignment) — so downstream
services never consume commands, only the resulting facts. This preserves the "services react to
facts" rule while giving a single, auditable place for human/agent intent.

Command envelope (distinct from the fact envelope — keyed on `command_type`, not `event_type`):

```json
{
  "command_type": "HoldFlight",
  "command_id": "b1c2d3e4-...",
  "issued_by": "operator-dashboard",
  "issued_at": "2024-06-15T14:45:00.000Z",
  "payload": { "flight_id": "AR1234-...", "reason": "gate_conflict", "duration_min": 20 }
}
```

- `command_id` (UUID) is required and used for **idempotency** — flight-service dedupes on it exactly
  like `event_id`, so an at-least-once redelivery executes once.
- `issued_by` / `issued_at` are audit metadata. `issued_at` is wall-clock; the executor stamps the
  resulting fact with the current `sim_time` from `sim.clock` (commands do not carry sim time).
- Commands are validated by flight-service and may be **rejected** (bad payload, unknown flight, or a
  precondition failure — e.g. a hold is only accepted from `boarding` / `scheduled` / `approach`).
  A rejected command produces no fact.

Supported commands:

| `command_type` | payload fields                                  | Effect on accept                                         |
| -------------- | ----------------------------------------------- | -------------------------------------------------------- |
| `HoldFlight`   | `flight_id`, `reason`, `duration_min`           | Flight → `delayed`; emits `FlightStatusChanged`          |
| `ReassignGate` | `flight_id`, `gate_id`                          | Re-links `ASSIGNED_TO`; emits `FlightGateAssigned`       |

`HoldFlight.duration_min` also accepts the legacy key `expected_duration_minutes` (the REST
`HoldRequest` field name).

---

### 4.8c `analysis.events` — analysis-service facts

Facts emitted by the analysis-service as it detects bottlenecks, generates recommendations, and
runs autonomous mode. All are facts ("this happened / this was proposed"), consumed only by the API
gateway for dashboard fan-out. Event types on this topic:

| `event_type`              | Emitted when                                                        | Key           |
| ------------------------- | ------------------------------------------------------------------- | ------------- |
| `BottleneckDetected`      | A new bottleneck crosses a detection threshold                      | bottleneck id |
| `BottleneckResolved`      | A previously-detected bottleneck clears                             | bottleneck id |
| `RecommendationGenerated` | A recommendation is produced for an active bottleneck               | rec id        |
| `ActionProposed`          | A proposal is enqueued for human approval or auto-approved (A9)     | proposal id   |
| `AutonomousActionApplied` | An action was applied (auto, operator "Apply", or approved proposal)| action id     |
| `AnomalyDetected`         | The anomaly detector flags a deviation from baseline                | `anomaly`     |
| `NarrationGenerated`      | A narration line is produced                                        | `narration`   |

**`ActionProposed` (A9).** The autonomous engine no longer silently applies or silently drops
candidate actions — every candidate becomes a **Proposal** routed through the approval queue.
Safety-guarded actions (`ground_delay_program`, `rebook_passengers`) and any that need a human are
enqueued `pending`; confident, unguarded, non-blocked actions are auto-approved and executed. Both
paths emit `ActionProposed` so the dashboard can show the queue and the audit trail.

```json
{
  "event_type": "ActionProposed",
  "producer": "analysis-service",
  "payload": {
    "id": "prop-a1b2c3d4e5f6",
    "action_type": "ground_delay_program",
    "description": "Impose a 15-min ground delay program on arrivals",
    "parameters": { "delay_minutes": 15 },
    "confidence_score": 0.91,
    "proposed_by": "autonomous",
    "proposed_at": "2024-06-15T14:45:00.000Z",
    "recommendation_id": "rec-...",
    "bottleneck_id": "bn-...",
    "status": "pending",
    "requires_human": true
  }
}
```

When an operator approves a proposal that targets a **concrete flight**, the analysis-service maps it
to a `flights.commands` command (`HoldFlight` / `ReassignGate`, see §4.8b) and publishes it there —
aggregate/terminal-level proposals carry no concrete `flight_id` and are recorded as facts only.

---

### 4.8d `passengers.commands` — passenger-service command input

Same envelope contract as `flights.commands` (§4.8b): keyed on `command_type`; `command_id` for
idempotency; `issued_by`/`issued_at` audit metadata; no `sim_time` — passenger-service uses the
current clock when executing.

**Supported commands**

| `command_type`     | Required payload fields          | Effect |
|--------------------|----------------------------------|--------|
| `OpenSecurityLane` | `terminal` (A/B/C), `lanes_open` (1–20) | Sets the number of open lanes at the named terminal checkpoint immediately; next drain tick reflects the new capacity. |

**Rejection semantics:** unknown `command_type`, missing/invalid `terminal`, non-positive or out-of-range `lanes_open`, or no clock tick yet received → rejected, no side effect, counter incremented.

**Example:**
```json
{
  "command_type": "OpenSecurityLane",
  "command_id": "cmd-...",
  "issued_by": "operator",
  "issued_at": "2024-06-15T14:50:00.000Z",
  "payload": {
    "terminal": "B",
    "lanes_open": 6
  }
}
```

---

### 4.8e `baggage.commands` — baggage-service command input

Same envelope contract as `flights.commands` (§4.8b).

**Supported commands**

| `command_type`   | Required payload fields                      | Effect |
|------------------|----------------------------------------------|--------|
| `RedirectBaggage` | `bag_id`, `target_flight_id` (must differ) | Re-assigns the `LOADED_ON` relationship in Neo4j to the target flight, removes the bag from its current conveyor zone, updates `last_scan_zone` to `"redirected"`, and emits `BaggageStatusChanged`. |

**Rejection semantics:** unknown `command_type`, missing/empty `bag_id` or `target_flight_id`, `bag_id == target_flight_id`, bag not found in Neo4j, target flight not found in Neo4j → rejected, no side effect.

**Example:**
```json
{
  "command_type": "RedirectBaggage",
  "command_id": "cmd-...",
  "issued_by": "operator",
  "issued_at": "2024-06-15T14:52:00.000Z",
  "payload": {
    "bag_id": "bag-uuid-...",
    "target_flight_id": "flight-uuid-..."
  }
}
```

---

### 4.8f `incidents.commands` — incident-service command input

Same envelope contract as `flights.commands` (§4.8b): keyed on `command_type`;
`command_id` for idempotency; incident-service is the sole consumer and authority.
Executing a command runs the **existing** `contain`/`resolve` lifecycle — so the
usual `IncidentStatusChanged` fact still flows on `incidents.events` — and
incident-service additionally emits a `CommandExecuted`/`CommandRejected` receipt
on `incidents.events` keyed on `command_id` (durable `CommandReceipt` node;
redelivery re-emits the receipt without re-mutating).

**Supported commands**

| `command_type`    | Required payload fields | Effect on accept |
|-------------------|-------------------------|------------------|
| `ContainIncident` | `incident_id`, `note?`  | Moves an `active` incident to `contained`; emits `IncidentStatusChanged`. |
| `ResolveIncident` | `incident_id`, `note?`  | Resolves an `active`/`contained` incident (and its children); emits `IncidentStatusChanged`. Already-resolved is an idempotent success. |

**Rejection semantics:** unknown `command_type`, non-object payload,
missing/empty `incident_id`, non-string `note`, incident not found, illegal
transition (e.g. contain when not `active`), or no clock tick yet → rejected, no
status-change fact, `incident_commands_total{outcome="rejected"}` incremented; a
`CommandRejected` receipt carries the reason.

**Example:**
```json
{
  "command_type": "ContainIncident",
  "command_id": "cmd-...",
  "issued_by": "operator",
  "issued_at": "2024-06-15T14:52:00.000Z",
  "payload": {
    "incident_id": "inc-uuid-...",
    "note": "protocol activated"
  }
}
```

---

### 4.9 `BulkStateSnapshot` (emitted on originating topic)

In BULK mode (speed > 600×), individual per-entity events are suppressed. Instead,
each service emits a `BulkStateSnapshot` on its own topic every 60 sim-minutes.
The snapshot summarises aggregate state.

Emitted on: `flights.events`, `passengers.events`, `baggage.events`

```json
{
  "event_type": "BulkStateSnapshot",
  "producer": "flight-service",
  "payload": {
    "service": "flight-service",
    "summary": {
      "by_status": {
        "at_gate": 120,
        "boarding": 8,
        "scheduled": 45
      },
      "active_turnarounds": 12,
      "held_flights": 2,
      "affected_runways": ["09L"],
      "affected_gates": ["B07"]
    }
  }
}
```

The `summary` structure varies per service:

- **flight-service**: `by_status`, `active_turnarounds`, `held_flights`, `affected_runways`, `affected_gates`
- **passenger-service**: `by_status` (status → count map)
- **baggage-service**: `by_stage` (pipeline stage → count map)

### CostRecorded

Topic: `cost.events`  
Producer: cost-service  
Triggered: whenever a CostRecord is written to Neo4j

```json
{
  "event_id": "uuid",
  "event_type": "CostRecorded",
  "schema_version": "1.0",
  "produced_at": "2024-06-15T14:32:00Z",
  "sim_time": "2024-06-15T14:32:00Z",
  "producer": "cost-service",
  "payload": {
    "cost_record_id": "uuid",
    "category": "eu261_compensation",
    "amount_eur": 18600.0,
    "is_revenue": false,
    "flight_id": "uuid | null",
    "incident_id": "uuid | null",
    "description": "EU261 — 31 pax × €600 (long-haul, delay 240min)",
    "sim_time": "2024-06-15T14:32:00Z",
    "sim_day": 1
  }
}
```

### CarbonRecorded

Topic: `cost.events`  
Producer: cost-service (1A — Carbon Footprint Tracker)  
Triggered: whenever a CarbonRecord is written to Neo4j (flight departure, terminal energy tick, ground vehicle turnaround)

```json
{
  "event_id": "uuid",
  "event_type": "CarbonRecorded",
  "schema_version": "1.0",
  "produced_at": "2024-06-15T14:32:00Z",
  "sim_time": "2024-06-15T14:32:00Z",
  "producer": "cost-service",
  "payload": {
    "carbon_record_id": "uuid",
    "source": "flight",
    "co2_kg": 18421.5,
    "flight_id": "uuid | null",
    "description": "Flight emissions — AX204 (180 pax × 1450 km)",
    "sim_time": "2024-06-15T14:32:00Z",
    "sim_day": 1
  }
}
```

`source` is one of: `flight` (Scope 3, ICAO methodology), `apu` (Scope 1, ICAO Doc 9889 reference burn rates), `terminal` (Scope 2, ACI energy benchmarks × EU grid intensity), `ground_vehicle` (Scope 1, GSE per turnaround).

---

## 5. Durable consumer quarantine (RC16)

The [consumer recovery contract](CONSUMER_RECOVERY.md) supersedes the old,
unimplemented per-topic DLQ example. `consumer.failures` (one partition) carries
transactional quarantine, recovery-request, recovery, rejection and failed-retry
alerts. Each retains original consumer group/topic/partition/offset and input
identity. Alert `sim_time` is the parseable original timestamp, or null for
malformed input; these transport facts never invent domain simulation time.
Original bytes and operator audit remain in Neo4j beyond broker retention.

---

## 6. Schema evolution rules

1. **Additive changes only** — new optional fields may be added to any payload without a version bump.
2. **Breaking changes** — removing or renaming fields requires a `schema_version` increment and a migration period where both versions are consumed.
3. **Consumers must ignore unknown fields** — all consumers use lenient deserialization (no strict schema enforcement in MVP).


## Real LDT execution and planning corrections (2026-10-17)

Commands are published only to the owning domain's `*.commands` topic. Manual,
automatic and human-approved analysis actions use the same concrete mapping.
A broker acknowledgement proves dispatch; it does not prove execution.

Owning services publish `CommandExecuted` or `CommandRejected` on their existing
`flights.events`, `passengers.events` or `baggage.events` topic, with payload
`{command_id, command_type, reason}`. `reason` is null on success. Receipts use
the owner's current simulation clock. Receipt records are stored in Neo4j;
redelivery re-emits the saved result without repeating the operation. A crash
between a domain write and receipt persistence is closed for flight, passenger
and baggage owners by their transactional outbox boundaries (G1/A43); this is not an exactly-once guarantee.

`SecurityLanesChanged` on `passengers.events` carries `terminal`, `lanes_open`
and `previous_lanes_open`. Passenger-service persists each lane override in
`SecurityCheckpoint` and restores it before processing ticks.

Analysis proposals progress through `pending → approved → dispatched → executed`
or `failed`, with `pending → rejected` as the rejection path. Neo4j stores
`ActionProposal` documents; the in-process queue and confirmed action log are
rebuilt on startup. Proposals retain the same ID as their command on retry.
Only owner receipts cause `AutonomousActionApplied`; dispatch emits
`ActionDispatched`, failure emits `ActionExecutionFailed`, and human decisions
emit `ActionApproved` / `ActionRejected`. Unsupported actions are advisory.

`planning.events` (planning-service producer, one partition, record ID key,
7-day retention) carries `PlanningScenarioUpdated`, `PlanningScenarioDeleted`,
`PlanningResultUpdated`, and `RecommendationLogUpdated/Deleted`. The standard
envelope contains a payload with `record_id`, `kind`, `status`, `progress_pct`.
Records and their outbox events commit in one Neo4j transaction. The outbox is
retained until broker confirmation; retries retain `event_id`. Isolated planning
uses epoch `2026-01-01T00:00:00+00:00` as simulation time. These events describe
planning lifecycle changes, never live operational mutations. There is currently
no operational consumer; planning pages continue reading their REST API.


`SecurityQueueUpdated` is an unsampled aggregate on `passengers.events` with
`terminal`, `queue_depth`, `lanes_open`, `wait_minutes`, `sa_queue_depth`,
`frozen` and `at`. Passenger-service publishes it on every REALTIME and BULK tick. Analysis uses
these measured snapshots to detect and resolve observed congestion. It does
not invent forecast confidence from an observed wait. This also avoids trying
to reconstruct exact queue counts from sampled per-passenger events.


### Baggage aggregate projection (2026-10-17)

`BaggageZoneSnapshot` on `baggage.events`, key `zones`, is published every REALTIME
and BULK tick. Payload: `{zones: [{zone_id, items, status,
throughput_per_hour, utilisation_pct}], at}`. It is unsampled even when per-bag
events are suppressed. Baggage-service persists the latest payload before send
in `BaggageProjection {id: 'latest', document}` for analysis restart recovery.
Snapshots replace zone counts; replay does not increment occupancy. Older
snapshot times are ignored. Projection, checkpoint and fact commit atomically
through the owner outbox.

### Atomic financial accounting (2026-10-18)

Cost-service commits its financial/carbon records, relationships, calculation
checkpoint, `CostInbox` input identity and `CostOutbox` facts together in Neo4j.
`CostRecorded` and `CarbonRecorded` retain their existing payload fields; records
also retain `source_event_id` for audit. `FinancialEventProcessed` carries
`source_event_id`, source `event_type`, `sim_day`, `cost_record_ids` and
`carbon_record_ids`, including changes that only update a gate/staffing checkpoint.
All three use `cost.events` and the source simulation clock. The publisher retains
outbox entries until a broker acknowledgement, reusing each immutable `event_id`
on retry. Delivery is at least once; consumers must deduplicate event IDs.
Input offsets are committed only after the fetched batch has been processed.
Missing source IDs use the broker topic/partition/offset identity. The wider
domain-command transaction gaps remain open; this contract applies to cost-service.

### Durable planning execution (2026-10-18)

Lease-backed claims/recovery publish existing `PlanningScenarioUpdated` facts
with status/progress. Scenario documents and status polls include `attempt_count`. A durable pending
record is the queue entry; a worker commits a claim and seed before computing.
Progress writes check a current fencing token. `PlanningResultUpdated` and the
completed `PlanningScenarioUpdated` outbox entries commit with their records in
one transaction. Lease renewal is scheduling metadata; simulation steps continue
to use their configured dates/seeds. Graceful release publishes pending status;
after a hard exit an expired claim can be recovered with the same seed/config.
This restarts the attempt rather than restoring partially aggregated runs.

### Versioned financial rates (2026-10-18)

`CostRatesUpdated` on `cost.events` carries `{rates, version}`: the complete
committed table and its SHA-256 canonical JSON identity. The cost owner commits
the table in `CostRuntime` and this outbox entry under the same lock as financial
inputs. Events use the latest consumed simulation clock, or the fixed synthetic
epoch `2026-01-01T00:00:00Z` before the first tick. Existing charges are not repriced.
New `CostRecorded`/`CarbonRecorded` payloads and stored records additionally carry
`rates_version`. Rates persist across restart and are consistent across replicas.
Planning's first claim reads and persists the full rate snapshot/version; recovered
attempts and replay children retain it, and completed results expose the version.
The normal outbox acknowledgement/replay contract applies. Planning does not need
a service HTTP call or a new rate-event consumer to acquire the committed snapshot.


## Analysis proposal transactions and delivery (A24)

`ActionProposal` lifecycle transitions commit in the same Neo4j transaction as
`AnalysisOutbox` entries for `ActionProposed`, `ActionApproved`, `ActionRejected`,
`ActionDispatched`, `ActionExecutionFailed`, `AutonomousActionApplied` and any
canonical domain command. An analysis-owned `AnalysisRuntime` write lock
serializes decisions/retries across replicas; it never mutates owner entities.
The outbox publisher waits for broker acknowledgment before deleting each entry.
Delivery is at least once: retries retain the stored event envelope/event ID;
command retries retain `command_id = proposal.id`. Owner idempotency is required.
`dispatched` means durably queued, while only matching owner topic/type receipts
confirm execution. Five-simulation-minute receipt retries advance the attempt
count/timestamp atomically. A stale approval or duplicate/contradictory receipt
cannot overwrite a terminal decision. No command is published inside a retriable
Neo4j transaction callback.

`AnalysisRuntime` also stores the latest validated consumed `sim.clock` tick and
its partition-zero broker offset. Offsets fence stale clock writers after
reassignment; REST decisions read that shared simulation time. Analysis commits
consumer offsets after durable input handling and proposal evaluation succeed.
New consumer groups replay retained inputs from the earliest offset. Other
analysis projections/bottleneck discovery, epochs, training recovery and domain
owner mutation/receipt/outbox atomicity remain separate roadmap gaps.

### LDT continuation corrections (2026-10-29)

`CostSignalSnapshot` is an outbox fact on `cost.events`, keyed by `cost-signal`,
every fifth consumed simulation tick. It carries `eu261_exposure`, `holding_fuel`,
`ground_handling`, `total_cost_eur`, `at`, `sim_day`, `rates_version` and
`source_event_id`. Values include the tick's committed charges from the selected
day. It shares ledger/inbox/checkpoint atomicity and acknowledged outbox delivery;
publication never occurs inside a retriable Neo4j transaction callback.

`ActionOutcomeMeasured` is an outbox fact on `analysis.events`, keyed by proposal
ID. Its payload is the proposal document with `actual_outcome` and
`outcome_measured_at`. It commits with the outcome write; retries retain its event
ID, and an already measured proposal creates no new fact. Since A58 the outcome
also carries `attribution` (treated vs untreated change, counterfactual, method,
`calibration_eligible`, `causal_claim: false`). Observational attribution is not
a randomised causal estimate.

`RecommendationOutcomeMeasured` is a planning outbox fact on `planning.events`,
keyed by recommendation ID, committed with the automatic measurement. Payload:
`recommendation_id`, `predicted_saving_eur`, `actual_saving_eur`,
`prediction_error_eur`, `attribution_method`, `calibration_eligible`, `sim_day`;
`sim_time` is the measuring simulation time.

`GroundDelayProgram` on `flights.commands` takes `flight_ids`,
`stagger_minutes` and optional `reason`. Duplicate IDs are held once; only
scheduled/boarding departures are eligible. The duration applies uniformly to
eligible flights; staggered slot allocation is not implemented. Empty/ineligible
batches reject. `RebookPassengers` remains a recognized legacy command but
receives a rejection until replacement itinerary/capacity validation exists.
Analysis leaves rebooking advisory rather than emitting this command.

`SecurityQueueUpdated` is unsampled in REALTIME and BULK. Its validated payload
includes `terminal`, `queue_depth`, `lanes_open`, `wait_minutes`, `sa_queue_depth`,
`frozen` and `at`. Passenger-service persists the observation on
`SecurityCheckpoint` with its tick checkpoint and outbox facts. Analysis compares
source timestamps in UTC and leaves missing legacy observations unmeasured.
`SecurityProjection` documents are retained as legacy metadata, no longer written.

`GroundVehicleSnapshot` on `ground.events` carries the complete `vehicles` array
and simulation timestamp `at`. It replaces analysis fleet counts by vehicle ID,
including empty fleets, with stale timestamp rejection. Flight-service commits
the public fleet graph, tick progress and unsampled outbox snapshot together in
both REALTIME and BULK. Individual dispatch/return facts cannot increment a fleet
already reconstructed from authoritative snapshots. A newer-offset clock rewind
clears observation guards and threshold timers; older clock offsets stay fenced.

### G1 unsampled transition batches

`PassengerStatusBatchChanged` (`passengers.events`) contains `status_groups`
(`ids`, `status`, `zone`, optional `reconciliation_reason`), `dwell_items`
(`[passenger_id, minutes]`), `location_updates`, `risk_updates` and `transfers`
(`passenger_id`, `inbound_flight_id`, `onward_flight_id`: the passenger's `ON_FLIGHT`
moved to the onward flight; the same tick's `status_groups` move them `airside`).
`BaggageStatusBatchChanged` (`baggage.events`) contains `status_changes` (`id`,
`status`, `zone`, `previous_status`, `flight_id`), `flags` and `loaded_rows`.
Both use the standard envelope and tick `sim_time`, are staged atomically with
all corresponding writes/checkpoint, and remain unsampled in BULK mode.
Delivery is at-least-once with stable outbox event IDs.

#### Event granularity contract (RC3, 2026-11-16)

Each transition is published **once**, at one granularity:

| Domain    | Owner tick transitions                                    | Event/command-driven transitions |
| --------- | --------------------------------------------------------- | -------------------------------- |
| passenger | `PassengerStatusBatchChanged` only                         | `PassengerStatusChanged` per passenger |
| baggage   | `BaggageStatusBatchChanged` (all) + `BaggageStatusChanged` per bag for `in_hold` / `on_carousel` / `collected` / `short_shipped` only | `BaggageStatusChanged` per bag |

Consumers needing every baggage hop (analysis-service) read the batch. BULK
mode additionally suppresses the per-entity events; batches are never
suppressed. cost-service does not subscribe to `passengers.events` or
`baggage.events`, and filters on `event_type` before schema validation.

#### Outbox delivery

Owner outboxes enqueue bounded batches (`OUTBOX_BATCH_SIZE`, default 1000) in
`(revision, position)` order and retain every row until all broker callbacks
for that batch confirm delivery. One Neo4j query deletes the previously acked
batch and reads the next one. An idle loop sleeps until the owner's tick commit
wakes it (or 1 s elapses), so a committed tick is delivered without a polling
wait. Producers use `linger.ms` (`KAFKA_LINGER_MS`, default 10) to coalesce a
batch into few produce requests.
A partial acknowledgement failure retains the whole batch for stable-ID replay.
Idempotent producer sessions preserve partition ordering through broker retries;
process restarts still give at-least-once delivery, not exactly once.

Transition-audit packets contain at most 500 entity IDs/updates per envelope.
Cohorts in `status_groups[].ids` split by member count. All packets from one
batch share `batch_id`, with zero-based `part` and total `part_count` for audit
reassembly. Every part is staged with the domain transaction; no members are
sampled away to satisfy the broker's message-size limit.

### Airport accounting policy (G2, 2026-11-13)

`FinancialAccountingUpdated` on `cost.events` carries
`{accounting_policy: "airport-v1"}`. A legacy checkpoint migration rebuilds cached
financial projections from unchanged ledger records and commits its version,
checkpoint and this outbox fact together under the cost owner lock. It uses the
latest consumed simulation clock or the fixed synthetic epoch before a tick.
The publisher uses the `financial-rates` key, retains the fact until broker ack,
and retries the same event ID. `CostSignalSnapshot.total_cost_eur` now means
airport expense; holding fuel, handling and compensation signals remain airline
exposure, not airport profit. Planning results expose `accounting_policy`;
missing policy metadata is read as `legacy-mixed`, requiring a rerun for new
financial semantics. Rate snapshot/version behavior is unchanged.

### Passenger recovery provenance (2026-11-16)

Owner tick reconciliation sets `reconciliation_reason: persisted_flight_state`
on its `PassengerStatusBatchChanged.status_groups[]` entry (RC3: no per-passenger
event). `PassengerStatusChanged.payload.reconciliation_reason` stays optional for
compatibility. The envelope `sim_time` is the recovery observation, not a
reconstructed historical boarding time.


### Retention facts (RC1, 2026-11-16)

RC1 completion (2026-11-19): terminal `missed_connection` passengers and
`diverted` bags follow this archive/purge contract. Diverted-arrival held bags
first emit `BaggageStatusChanged` (`in_hold` → `diverted`,
`scan_zone=diverted-aircraft`) with passenger/flight identity and owner sim time,
including recovery and BULK. This does not imply local collection.


Lifecycle retention (DATA_MODEL.md "Lifecycle retention") is a state change of
the owner's graph, so each archive/purge transaction stages one fact with it,
on the owner's topic (`passengers.events` / `baggage.events`):

```json
{
  "event_type": "EntitiesArchived",
  "payload": {"entity": "Baggage", "ids": ["uuid", "..."], "count": 2,
              "archive_before": "2024-07-07T12:00:00"}
}
```

```json
{
  "event_type": "EntitiesPurged",
  "payload": {"entity": "Passenger", "count": 1000, "purge_before": "2024-07-01T12:00:00"}
}
```

`entity` is `Passenger` or `Baggage`; `ids` holds at most `RETENTION_BATCH`
(1000) ids. `sim_time` is the owner clock at the sweep. analysis-service drops
archived bags from its per-bag targets on `EntitiesArchived`. Inbox-marker
pruning publishes nothing: markers are transport metadata, not domain state.


### Event-fed projections (RC4, 2026-11-16)

See OVERVIEW.md ADR-007. New and extended contracts:

**`FlightStatusChanged`** (and `FlightCTOTAssigned`) additionally carry the flight record
fields after the change: `scheduled_time`, `estimated_time`, `actual_time`, `flight_type`,
`pax_count`, `origin_iata`, `aircraft_registration` (naive ISO times). `FlightCTOTAssigned`
also carries the resulting `delay_minutes`.

**`FlightsScheduled`** (`flights.events`, producer flight-service). Published when
flight-service consumes `FlightScheduleSeeded`, from its own `Flight` nodes, in chunks of
250, deduped on the seeding event:

```json
{
  "event_type": "FlightsScheduled",
  "payload": {"sim_day": 3, "part": 0, "part_count": 4, "flights": [
    {"id": "uuid", "flight_number": "AX412", "direction": "departure", "status": "scheduled",
     "scheduled_time": "2024-06-18T06:05:00", "estimated_time": "2024-06-18T06:05:00",
     "actual_time": null, "delay_minutes": 0, "gate_id": "B07", "flight_type": "domestic",
     "pax_count": 162, "destination_iata": "XYZ", "origin_iata": "ART",
     "aircraft_registration": "ART-001"}]}
}
```

**`BoardingProgress`** (`passengers.events`, producer passenger-service). Staged with every
passenger tick for each departure in `boarding` per its FlightView. Never suppressed in BULK
mode. flight-service keeps the newest entry per flight; with none yet, the boarded share is
0 (positioning flights with `pax_count = 0` still count as fully boarded). `total` counts the
flight's passengers minus no-shows (`departed_airport` in zone `no-show`, RC5).

```json
{"event_type": "BoardingProgress",
 "payload": {"flights": [{"flight_id": "uuid", "boarded": 140, "total": 162}]}}
```

**`TickProcessed`** (`sim.watermark`, retention 1 h, producers flight-, passenger-,
baggage-service, consumer sim-orchestrator). Produced directly after each committed owner
tick (a lost watermark is superseded by the next one):

```json
{"event_type": "TickProcessed", "payload": {"owner": "passenger-service", "sim_time": "2024-06-18T06:05:00"}}
```

**`OwnerHeartbeat`** / **`OwnerStopped`** (`sim.watermark`, same producers and consumer).
Liveness only, never progress: each owner sends `OwnerHeartbeat` every
`WATERMARK_HEARTBEAT_S` wall seconds (default 2) from a background thread once it has
published a first watermark, and `OwnerStopped` when its producer closes. `sim_time` repeats
the owner's last watermark and is ignored by the clock. A stopped owner, or one silent for
`WATERMARK_HEARTBEAT_STALE_S` seconds (default 7) after beating, stops holding the clock.

```json
{"event_type": "OwnerHeartbeat", "payload": {"owner": "passenger-service", "sim_time": "2024-06-18T06:05:00"}}
```

flight-service subscribes to `passengers.events` for `BoardingProgress` only and drops every
other passenger fact before validation.


### Owner-applied seeding and recovery (RC7 / RC8, 2026-11-17)

This supersedes the legacy direct-write seeding instructions above. The
orchestrator generates complete manifests without writing Flight, Passenger or
Baggage nodes. It atomically stores a SeedDay and bounded SeedBatch requests
(owner, immutable JSON rows, simulation timestamp), then publishes a
FlightScheduleSeeded notification on flights.schedule. Each owner alone applies
its batches: domain creation, identity relationships, durable acceptance and
batch creation facts commit with its transactional outbox. Seed batches wait
until referenced identities exist, so independently starting owners cannot
silently drop links. Startup and each clock tick retry pending owner requests;
a lost notification or publication crash does not lose a manifest. A SeedDay
marker, rather than a partially created timetable, fences repeat generation.
Existing legacy days are preserved, without inventing historical passengers.

Arrival bags are generated per named passenger, including local arrivals, and
always carry passenger_id and optional transfer_flight_id. Arrival passengers
start booked; consumed inbound airborne/approach/landed/taxiing facts advance
them to airborne, and at_gate/arrived/completed facts to deplaning. The arrival
flight enters airborne at ETA minus its synthetic flight duration.

Owner consumer groups start at earliest when no valid offset exists; committed
offsets remain authoritative. Reconciliation uses consumed FlightView state,
never another owner's mutable graph state. Arrival baggage recovery runs on
startup ticks and hourly, includes old in_hold bags even outside the normal
flight-view history window, and calls the same atomic offload path as the fact
handler. New bags created after a flight fact are picked up by recovery. Facts
for recovery transitions remain durable in BULK mode.

Seed notifications contain `seed_day_id`, `sim_day`, `sim_date`, `total_flights`
and `flight_ids`. Durable SeedBatch rows use chunks of at most 500 entities.
Owners publish `FlightsScheduled {flights, seed_batch_id}`,
`PassengersSeeded {passengers, seed_batch_id}` and
`BaggageSeeded {baggage, seed_batch_id}` through their normal domain outboxes.
Batch IDs and fact IDs are stable across replay; accepted batches never overwrite entities.

### Durable claim observations (RC8 / RC12, 2026-11-19)

`PassengerBaggageObserved` on `passengers.events` carries `passenger_id`,
`flight_id`, `status` (`on_carousel`/`collected`), `scan_zone`, `observed_at`
and `location_updates` (only actual baggage-claim moves). It commits with the
passenger-owned observation and inbox. Stable input-derived IDs deduplicate
replay. Baggage's per-bag carousel/collection facts are unsuppressed in BULK;
batch rows also carry passenger identity. Startup snapshot recovery uses source
scan time, and arrival decisions fence observations at their owner tick time.

`PassengerBaggageObservationsPurged` on `passengers.events` carries bounded
`ids`, `count`, and `purge_before`, atomically with removal of orphan observations
older than the configured sim-time purge age. Live/archive passenger observations
remain protected; normal passenger archive purge removes its own observation.


### BaggageIdentityDisposition (RC14)

Topic: `baggage.events`; producer: `baggage-service`. Standard envelope at the
owner's persisted simulation checkpoint. Payload contains `migration`,
`linked_ids` and `quarantined_ids` for one bounded legacy classification batch.
The bag/scan label changes, proven identity backfills, counters and outbox fact
commit together. It neither claims collection nor fabricates passenger links.
The owner migration is restart-idempotent. This audit fact is retained on Kafka;
it is not a per-entity dashboard stream or a financial baggage transition.

### Incident countdown observation (RC19)

`IncidentTTRChanged` on `incidents.events` is keyed by incident ID. Its payload
contains `incident_id` and integer `ttr_remaining` in simulated minutes. A
countdown that expires stages zero and its resolution facts in one transaction.

### Simulation timestamp convention (RC20)

Naive timestamps represent UTC. Convert aware instants to UTC before choosing
the internal naive representation. Browser simulation clocks interpret naive
timestamps as UTC and display UTC labels. Preserve offsets when parsing.

FinancialInputDeferred on cost.events carries source_event_id and the input's
sim_time. It signals durable waiting for a consumed clock, with no billing effect.
