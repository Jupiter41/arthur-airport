# api-gateway — specification

## Build identity (RC14)

`GET /build` reports immutable build provenance and runtime integrity. `/ready`
checks owner identities as well as operational readiness, and rejects a mixed
revision/shared-contract/configuration deployment. See infra/DOCKER.md for the
cross-service hashing and rollout contract. Diagnostic build endpoints expose
only hashes/revision/service and never credentials or environment contents.

## Effective settings aggregation (RC13)

GET `/api/v1/sim/settings` preserves the orchestrator's requested preferences
and application modes and adds `effective.passenger` / `effective.baggage` from
the respective `/api/v1/flow/configuration` and `/api/v1/baggage/configuration`
owner endpoints. Bounded concurrent reads return owner `sim_time` and `values`;
failed, timed-out or malformed observations return `status: unavailable` with
null values. Orchestrator failure returns 502. The gateway does not apply
preferences or infer effective values. Existing authorization applies.

## Production Raspberry access contract (2026-10-15)

With `PUBLIC_DEPLOYMENT=true`, public `POST /auth/viewer` issues short-lived,
unique viewer JWTs. `/auth/token` requires server-side operator credentials;
neither credentials nor signing keys belong in frontend builds. JWTs use HS256,
validated subject, role, expiry, and unique session ID. Login issuance is limited
by trusted client IP; JSON bodies are capped at 16 KiB.

Every non-read domain request requires operator rank. In public deployments it
also requires an exclusive 120-second controller lease acquired with
`POST /api/v1/control`, renewed with the same call and `X-Control-Lease`, and
released with `DELETE /api/v1/control`. GET returns holder/expiry but never its
secret. A lease belongs to the JWT session, including when accounts are shared.
One domain write may be in flight; conflicts return 409, absent/expired lease
423. A disconnected write keeps the gateway busy for an upstream timeout safety
window. Restart loses leases and requires re-acquisition; run one gateway only.
This transient authorization state is separate from airport state.

Public deployment uses an explicit route allowlist: dashboard observation and
bounded simulation speed/settings/pause/resume, flight hold/release, and incident
commands. New routes are denied until reviewed. Debug/Cypher, reset, model
training, data-source changes, scenario runs, planning, LLM calls, and bulk mode
are unavailable through this deployment. Speed is capped at 10x and daily flights
at 100, with passenger multiplier at most 1; upstream Pydantic validation still
applies. Path encodings, dot segments, and repeated slashes are rejected before
proxying. Read requests are coalesced/cached for two seconds in a bounded cache.

WebSocket upgrades validate same-site Origin and authentication; active sessions
are capped at 64, frames at 4 KiB, message rate at 30/second, and outgoing buffers
at 256 KiB. Slow consumers reconnect and recover the bootstrap snapshot. Expired
JWT sessions disconnect. Public clients never reach raw service WebSockets.
On each WebSocket connection the dashboard also reads `/sim/status` once to
restore authoritative clock speed and pause state, including when no ticks are
being emitted. Subsequent changes arrive through Kafka/WebSocket events.

See `docs/infra/RASPBERRY_PLAN.md` for deployment acceptance criteria.

The gateway uses Node's native fetch for its fixed upstream route table, with a
30-second timeout, 16 in-flight requests, and 512-KiB response limit. Only a
same-origin trailing-slash redirect is followed. Browser credentials never reach
domain services. This replaces http-proxy-middleware, whose glob dependency has
an unresolved denial-of-service advisory at deployment time. Runtime images use
Node 22 LTS; this extends the earlier Node 20 development baseline.

**Language:** Node.js 20+ / TypeScript  
**Framework:** Express 5 + ws (WebSocket)  
**Port:** 3000  
**Responsibility:** Single entry point for all dashboard and external clients. Aggregates REST responses from upstream FastAPI services, fans out real-time events from all Kafka topics to dashboard WebSocket clients, handles auth (stub JWT), and rate-limits requests.

---

## 1. Domain responsibilities

Readiness probes release upstream response bodies after inspecting their status,
including failed probes. Repeated checks must not retain unread fetch streams
and exhaust the gateway's connection resources during service restarts.

Kafka connect/subscribe/run failures retry with a new consumer after one second,
including transient missing partitions during broker recovery. Failed attempts
disconnect before replacement; only one startup attempt runs at a time. A
non-restarting consumer crash also schedules replacement. Shutdown cancels retries.
Readiness requires group membership and recent broker activity; heartbeats keep
a paused simulation ready without inventing a domain message timestamp.

- Proxy and aggregate REST requests to upstream services
- Subscribe to all Kafka topics and maintain a WebSocket fan-out to connected clients
- Issue and validate stub JWT tokens
- Apply rate limiting per client
- Provide a unified OpenAPI spec aggregating all upstream endpoints
- Serve the `/api/v1/airport` aggregate endpoint (combines status from all services)
- Forward manual incident injection requests to `incidents.inject`

---

## 2. Architecture

```
Dashboard client (React)
    │
    ├── REST (HTTP)  ──► Express router
    │                       │
    │                       ├── /flights/**   ──► flight-service:8001
    │                       ├── /passengers/**──► passenger-service:8002
    │                       ├── /baggage/**   ──► baggage-service:8003
    │                       ├── /weather/**   ──► weather-service:8004
    │                       ├── /incidents/** ──► incident-service:8005
    │                       ├── /sim/**       ──► sim-orchestrator:8006
    │                       └── /airport      ──► aggregated (parallel fetch)
    │
    └── WebSocket    ──► WS server
                            │
                            └── Kafka consumer group (all topics)
                                    ├── flights.events
                                    ├── passengers.events
                                    ├── baggage.events
                                    ├── weather.events
                                    ├── incidents.events
                                    └── incidents.alerts
```

---

## 3. Authentication

### Token issuance

```
POST /auth/token
Body: { "client_id": "dashboard", "secret": "art-dev-secret" }
Response: { "token": "<JWT>", "expires_in": 86400 }
```

The JWT payload:
```json
{
  "sub": "dashboard",
  "role": "operator",
  "iat": 1718462400,
  "exp": 1718548800
}
```

Secret is configured via `JWT_SECRET` env var. In development mode (`NODE_ENV=development`), any client_id is accepted with any secret.

### Token validation middleware

All routes except `/health`, `/ready`, and `/auth/token` require `Authorization: Bearer <token>`. Invalid or expired tokens return `401`.

---

## 4. REST API

The gateway exposes all upstream endpoints under `/api/v1/` with the same paths as the upstream services. It adds:

#### `GET /api/v1/airport`
Aggregate snapshot of the entire airport state. Fetches data from all services in parallel.

Response `200`:
```json
{
  "sim_time": "2024-06-15T14:32:00Z",
  "airport": {
    "iata": "ART",
    "icao": "KART",
    "name": "Arthur International Airport"
  },
  "simulation": {
    "running": true,
    "speed_multiplier": 60,
    "day_number": 1
  },
  "weather": {
    "category": "IMC",
    "visibility_m": 2800,
    "wind_speed_kt": 28,
    "runway_impact": "reduced_rate",
    "metar_raw": "KART 151428Z 27028G42KT 2800 TS RA BKN009 Q1002"
  },
  "flights": {
    "total_today": 420,
    "active": 87,
    "delayed": 12,
    "cancelled": 1,
    "airborne": 34
  },
  "passengers": {
    "in_airport": 4218,
    "security_queued": 187,
    "connections_at_risk": 7
  },
  "baggage": {
    "in_system": 1842,
    "flagged": 3,
    "system_failures": 0
  },
  "incidents": {
    "active": 1,
    "highest_severity": "critical",
    "latest": {
      "type": "runway_incursion",
      "title": "Runway incursion — 09L",
      "started_at": "2024-06-15T14:30:00Z"
    }
  }
}
```

---

#### `GET /api/v1/health/services`
Health of all upstream services.

Response `200`:
```json
{
  "gateway": "ok",
  "flight_service": "ok",
  "passenger_service": "ok",
  "baggage_service": "ok",
  "weather_service": "ok",
  "incident_service": "ok",
  "sim_orchestrator": "ok",
  "neo4j": "ok",
  "kafka": "ok"
}
```

---

## 5. WebSocket fan-out

Live operational projections (2026-11-14): `GroundVehicleSnapshot`,
`SecurityQueueUpdated` and `BaggageZoneSnapshot` must bypass BULK display
throttling, like `BulkStateSnapshot`. Preserve their original event envelopes.
Bootstrap retains the latest snapshot per event type and, for security, per
terminal; unrelated later events cannot evict those snapshots. This is relay
and bounded recovery caching only; no domain decisions are made in the gateway.

### Connection

```
WS ws://localhost:3000/ws
Headers: Authorization: Bearer <token>
```

On connect, the server sends a snapshot frame:
```json
{
  "type": "snapshot",
  "sim_time": "2024-06-15T14:32:00Z",
  "active_incidents": 1,
  "flights_active": 87,
  "weather_category": "IMC"
}
```

### Topic subscriptions

Clients declare which event types they want to receive:

```json
{
  "action": "subscribe",
  "topics": ["flights", "incidents", "weather"]
}
```

Valid topic keys: `flights`, `passengers`, `baggage`, `weather`, `incidents`, `alerts`

Subscribing to `alerts` receives only `IncidentAlert` events — a high-priority feed suitable for the notification panel.

### Event forwarding — UI delivery policy (RC9, 2026-11-16)

The WebSocket stream is a UI protocol, not a Kafka mirror. Every event type has
one delivery class in `services/api-gateway/src/wsDeliveryPolicy.json`; anything not
listed is **dropped** at the gateway (`gateway_ws_events_dropped_total{reason="not_delivered"}`).
The dashboard's handler registry must cover exactly the delivered types (a
dashboard test cross-checks the file).

| Class | Event types | Delivery |
|---|---|---|
| `immediate` | flight status / gate / cancel / divert / CTOT, weather, incident created / status / cascaded / alert, `BaggageFlagged`, fuel warnings, ground-vehicle dispatch / return, autonomous actions, `SimControlChanged` | Envelope relayed verbatim, as before |
| `latest` | `SimClockTick`, `GroundVehicleSnapshot`, `BaggageZoneSnapshot`, `SecurityQueueUpdated` (per terminal), `CostRecorded` (the UI only refetches the cost summary; ~3.5 ledger facts/s became ≤ 1 msg/s) | Coalesced: only the newest envelope per key is sent, at most once per `WS_COALESCE_MS` (default 1000 ms) |
| `hint` | `PassengerStatusBatchChanged`, `BaggageStatusBatchChanged` | Coalesced like `latest`, and the payload is replaced by `{"hint": true, "coalesced": n}` — the UI only uses them to refetch, and batches carry thousands of rows |
| (not listed) | per-entity `BaggageStatusChanged`, `PassengerStatusChanged`, `BoardingProgress`, `BaggageMissedFlight`, `BulkStateSnapshot` (no UI consumer), retention facts, … | Dropped (`gateway_ws_events_dropped_total{reason="not_delivered"}`); replaced envelopes count as `reason="coalesced"` |

The bootstrap cache only keeps envelopes the policy delivers. BULK-mode
throttling still applies to `immediate` events (snapshots and alerts bypass it).
The raw stream remains available in Kafka UI; the dashboard's Kafka inspector
shows the UI stream.

### Heartbeat

The server sends a `ping` frame every 15 real seconds:
```json
{ "type": "ping", "sim_time": "..." }
```

Clients that do not respond with a `pong` within 5 seconds are disconnected.

### Reconnection

Clients should implement exponential backoff reconnection. On reconnect, they will receive a new `snapshot` frame to re-sync state.

---

## 5a. Data-source status — `GET /api/v1/data-sources` (RC10, 2026-11-16)

The gateway **derives** each source's status from what its owner reports; it never
asserts health itself (no hardcoded `active`, no request-time `last_updated`).

**Owner contract.** Each owner's source endpoint returns a `health` block built by
`_common.data_sources.SourceHealth`:

```json
{"enabled": true, "items": 412,
 "last_ingest_at": "2026-11-16T18:02:11Z",      "last_ingest_clock": "wall",
 "last_observation_at": "2024-06-15T09:00:00", "last_observation_clock": "sim",
 "last_error": null, "last_error_at": null,     "last_error_clock": "wall"}
```

`last_ingest_at` / `last_error_at` are wall-clock observability stamps (when the
owner last received data / failed); `last_observation_at` is the simulation time
the data describes. Owner endpoints: weather `GET /weather/source`, passengers
`GET /passengers/source`, ADS-B `GET /flights/adsb/source` (new; `enabled` mirrors
`ADSB_ENABLED`, `items` is the aircraft count, errors are poll failures).

**Derived status**, first match wins:

| Status | When |
|---|---|
| `unavailable` | the owner endpoint did not answer |
| `disabled` | `health.enabled` is false (e.g. `ADSB_ENABLED=false`) |
| `error` | `last_error_at` is newer than `last_ingest_at` (or there was never an ingest) |
| `stale` | no data yet, or the observation is older than the source's limit: weather 90 sim-min behind the gateway's sim clock, baggage/passenger owner clocks 10 sim-min behind, ADS-B ingest 5 wall-min old |
| `active` | otherwise |

Each source carries `status_reason`, `last_updated` and `last_updated_clock`
(`"sim"`, `"wall"` or `null`) so the UI never mixes clocks. Passenger details report
`total_in_airport` and `status_counts` (status counts, not zones); baggage details
report `total_in_system`, `by_status` and the owner's `sim_time`. Static reference
sources (OurAirports infrastructure, incident calibration profiles) report
`active` with `last_updated: null`.

## 6. Rate limiting

| Tier | Limit | Window |
|---|---|---|
| Default (all clients) | 200 requests | 60 seconds |
| `/api/v1/airport` aggregate | 10 requests | 60 seconds |
| `/sim/reset` | 1 request | 300 seconds |
| `/incidents/inject` | 5 requests | 60 seconds |

Rate limit headers returned on every response:
```
X-RateLimit-Limit: 200
X-RateLimit-Remaining: 187
X-RateLimit-Reset: 1718462460
```

Exceeded limits return `429 Too Many Requests`.

---

## 7. Upstream proxy configuration

| Upstream | Base URL | Timeout | Retry |
|---|---|---|---|
| flight-service | `http://flight-service:8001/api/v1` | 5s | 2× on 502/503 |
| passenger-service | `http://passenger-service:8002/api/v1` | 5s | 2× |
| baggage-service | `http://baggage-service:8003/api/v1` | 5s | 2× |
| weather-service | `http://weather-service:8004/api/v1` | 3s | 2× |
| incident-service | `http://incident-service:8005/api/v1` | 5s | 2× |
| sim-orchestrator | `http://sim-orchestrator:8006/api/v1` | 10s | 1× |

If an upstream service is unavailable, the gateway returns a partial response with the unavailable service's fields set to `null` and adds a `degraded_services` array to the response body.

---

## 8. Configuration

| Env variable | Default | Description |
|---|---|---|
| `PORT` | `3000` | Gateway listen port |
| `JWT_SECRET` | `art-digital-twin-dev` | JWT signing secret |
| `JWT_EXPIRES_IN` | `86400` | Token TTL in seconds |
| `KAFKA_BROKERS` | `kafka:9092` | |
| `KAFKA_GROUP_ID` | `api-gateway` | Prefix for the unique live consumer group |
| `FLIGHT_SERVICE_URL` | `http://flight-service:8001` | |
| `PASSENGER_SERVICE_URL` | `http://passenger-service:8002` | |
| `BAGGAGE_SERVICE_URL` | `http://baggage-service:8003` | |
| `WEATHER_SERVICE_URL` | `http://weather-service:8004` | |
| `INCIDENT_SERVICE_URL` | `http://incident-service:8005` | |
| `SIM_ORCHESTRATOR_URL` | `http://sim-orchestrator:8006` | |
| `WS_HEARTBEAT_INTERVAL_MS` | `15000` | |
| `NODE_ENV` | `development` | |
| `LOG_LEVEL` | `info` | |

---

## 9. Health & observability

### Endpoints

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness (always `200 ok` if process is alive) |
| `GET /ready` | Readiness: Kafka connected and fresh; all nine upstream `/ready` checks pass |
| `GET /metrics` | Prometheus (prom-client) |

### Key Prometheus metrics

| Metric | Type | Description |
|---|---|---|
| `gateway_requests_total` | Counter | All HTTP requests by method, path, status |
| `gateway_request_duration_ms` | Histogram | Response time by upstream |
| `gateway_ws_connections_active` | Gauge | Active WebSocket connections |
| `gateway_ws_events_forwarded_total` | Counter | Events forwarded by topic |
| `gateway_ws_events_dropped_total` | Counter | Events not sent to browsers, by `reason` (`not_delivered`, `coalesced`) — RC9 |
| `gateway_upstream_errors_total` | Counter | Upstream errors by service |
| `gateway_rate_limit_hits_total` | Counter | Rate limit rejections |

### Live relay restart (RC18)

Each Kafka consumer attempt uses a unique group at the latest partition offsets.
`KAFKA_GROUP_ID` supplies its prefix. The relay commits no offsets. A consumer
crash starts a fresh subscription. On loss of the subscription the gateway
discards pending coalesced frames and bootstrap observations and reconnects
clients. REST supplies owner state across the gap. Only records appended after
the new subscription starts feed the live stream. Historical playback belongs
to a separate consumer.
