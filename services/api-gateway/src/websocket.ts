import { WebSocketServer, WebSocket } from "ws";
import { IncomingMessage, Server } from "http";
import { verifyTokenFromRequest, verifyAccessToken } from "./auth";
import client from "prom-client";
import { Coalescer, deliveryClass } from "./wsDelivery";

// Prometheus metrics
const wsConnectionsGauge = new client.Gauge({
  name: "gateway_ws_connections_active",
  help: "Active WebSocket connections",
});

const wsEventsForwarded = new client.Counter({
  name: "gateway_ws_events_forwarded_total",
  help: "Events forwarded to WebSocket clients",
  labelNames: ["topic"],
});

const wsEventsDropped = new client.Counter({
  name: "gateway_ws_events_dropped_total",
  help: "Events not sent to browsers (RC9): not_delivered (no UI consumer) or coalesced (superseded)",
  labelNames: ["reason"],
});

// RC9: snapshots, the clock and batch hints are coalesced to their newest
// envelope and flushed at most once per window.
const COALESCE_MS = parseInt(process.env.WS_COALESCE_MS ?? "1000", 10);
const coalescer = new Coalescer(
  COALESCE_MS,
  (topicKey, event) => deliver(topicKey, event),
  () => wsEventsDropped.inc({ reason: "coalesced" }),
);

interface WsClient {
  ws: WebSocket;
  subscriptions: Set<string>;
  alive: boolean;
  expires: number;
  messages: number;
  windowStart: number;
}

const VALID_TOPICS = new Set([
  "flights",
  "passengers",
  "baggage",
  "weather",
  "incidents",
  "alerts",
  "sim",
  "analysis",
  "costs",
]);

const clients = new Set<WsClient>();
let currentSimTime: string | null = null;
let currentSimMode: string = "REALTIME";

// BULK-mode throttling: suppress high-frequency events, relay only snapshots
const BULK_THROTTLE_MS = 2000; // minimum interval between non-snapshot sends
let lastBulkFanOutAt: number = 0;

// Bootstrap state cache — stores the latest event per topic key
// so newly connected clients get an immediate state snapshot
const latestState: Record<string, object> = {};

export function resetRelay(): void {
  coalescer.clear();
  for (const key of Object.keys(latestState)) delete latestState[key];
  currentSimTime = null;
  currentSimMode = "REALTIME";
  lastBulkFanOutAt = 0;
  for (const client of clients) client.ws.close(1012, "Relay reconnecting");
}

export function setCurrentSimTime(simTime: string): void {
  currentSimTime = simTime;
}

export function getCurrentSimTime(): string | null {
  return currentSimTime;
}

export function setSimMode(mode: string): void {
  currentSimMode = mode;
}

export function getSimMode(): string {
  return currentSimMode;
}

export function cacheLatestEvent(topicKey: string, event: object): void {
  const envelope = event as { event_type?: string; payload?: { terminal?: string } };
  const type = envelope.event_type;
  // RC9: bootstrap only replays what the UI protocol delivers; batch hints
  // carry nothing worth replaying to a new client.
  const cls = deliveryClass(type);
  if (cls === null || cls === "hint") return;
  const key = type === "SecurityQueueUpdated" && ["A", "B", "C"].includes(envelope.payload?.terminal ?? "")
    ? `${topicKey}:security:${envelope.payload!.terminal}`
    : type === "GroundVehicleSnapshot" || type === "BaggageZoneSnapshot" ? `${topicKey}:${type}` : topicKey;
  latestState[key] = event;
}

export function getBootstrapState(): Record<string, object> {
  return { ...latestState };
}

export function fanOut(topicKey: string, event: object): void {
  const eventType = (event as { event_type?: string }).event_type;
  const cls = deliveryClass(eventType);
  if (cls === null) {
    wsEventsDropped.inc({ reason: "not_delivered" });
    return;
  }
  if (cls !== "immediate") {
    coalescer.offer(topicKey, event as Record<string, unknown>, cls);
    return;
  }
  const now = Date.now();

  // In BULK mode, always relay BulkStateSnapshot and alerts immediately
  // but throttle all other events to BULK_THROTTLE_MS intervals
  if (currentSimMode === "BULK") {
    const eventObj = event as Record<string, unknown>;
    const eventType = eventObj.event_type as string | undefined;
    const isBulkSnapshot = ["BulkStateSnapshot", "GroundVehicleSnapshot", "SecurityQueueUpdated", "BaggageZoneSnapshot"].includes(eventType ?? "");
    const isAlert =
      topicKey === "alerts" ||
      (eventType === "IncidentCreated" &&
        (eventObj.payload as Record<string, unknown> | undefined)?.severity ===
          "critical");

    if (!isBulkSnapshot && !isAlert) {
      if (now - lastBulkFanOutAt < BULK_THROTTLE_MS) {
        return; // throttled — drop non-essential event
      }
    }
    lastBulkFanOutAt = now;
  }
  deliver(topicKey, event);
}

/** Flush pending coalesced envelopes now (tests, shutdown). */
export function flushCoalesced(): void {
  coalescer.flush();
}

function deliver(topicKey: string, event: object): void {
  const payload = JSON.stringify(event);

  for (const client of clients) {
    if (
      client.subscriptions.has(topicKey) &&
      client.ws.readyState === WebSocket.OPEN
    ) {
      if (client.ws.bufferedAmount > 256 * 1024) {
        client.ws.terminate();
        continue;
      }
      client.ws.send(payload);
      wsEventsForwarded.inc({ topic: topicKey });
    }
  }
}

export function setupWebSocket(server: Server): WebSocketServer {
  const wss = new WebSocketServer({
    server,
    path: "/ws",
    maxPayload: 4096,
    perMessageDeflate: false,
    verifyClient: (
      info: { req: IncomingMessage },
      callback: (result: boolean, code?: number, message?: string) => void,
    ) => {
      const origin = info.req.headers.origin;
      const validOrigin = process.env.PUBLIC_DEPLOYMENT !== "true" ||
        origin === process.env.PUBLIC_ORIGIN;
      const valid = validOrigin && clients.size < 64 && verifyTokenFromRequest(info.req);
      if (!valid) {
        callback(false, 401, "Unauthorized");
      } else {
        callback(true);
      }
    },
  });

  wss.on("connection", (ws: WebSocket, req: IncomingMessage) => {
    const token = req.headers.authorization?.replace(/^Bearer /, "") ||
      new URL(req.url ?? "/ws", "http://localhost").searchParams.get("token") || "";
    const claims = verifyAccessToken(token);
    const client: WsClient = {
      ws,
      subscriptions: new Set(),
      alive: true,
      expires: (claims.exp ?? (Date.now() / 1000 + 3600)) * 1000,
      messages: 0,
      windowStart: Date.now(),
    };
    clients.add(client);
    wsConnectionsGauge.set(clients.size);

    // Send initial snapshot with bootstrap state
    ws.send(
      JSON.stringify({
        type: "snapshot",
        sim_time: currentSimTime,
        mode: currentSimMode,
        bootstrap: getBootstrapState(),
      }),
    );

    ws.on("message", (raw: Buffer) => {
      if (Date.now() - client.windowStart > 1000) {
        client.windowStart = Date.now(); client.messages = 0;
      }
      if (++client.messages > 30) { ws.close(1008, "Message rate exceeded"); return; }
      try {
        const msg = JSON.parse(raw.toString());

        if (msg.action === "subscribe" && Array.isArray(msg.topics)) {
          for (const t of msg.topics) {
            if (typeof t === "string" && VALID_TOPICS.has(t)) {
              client.subscriptions.add(t);
            }
          }
          ws.send(
            JSON.stringify({
              type: "subscribed",
              topics: Array.from(client.subscriptions),
            }),
          );
        }

        if (msg.action === "unsubscribe" && Array.isArray(msg.topics)) {
          for (const t of msg.topics) {
            client.subscriptions.delete(t);
          }
          ws.send(
            JSON.stringify({
              type: "subscribed",
              topics: Array.from(client.subscriptions),
            }),
          );
        }

        if (msg.type === "pong") {
          client.alive = true;
        }
      } catch {
        // Ignore malformed frames
      }
    });

    ws.on("pong", () => {
      client.alive = true;
    });

    ws.on("close", () => {
      clients.delete(client);
      wsConnectionsGauge.set(clients.size);
    });

    ws.on("error", () => {
      clients.delete(client);
      wsConnectionsGauge.set(clients.size);
    });
  });

  // Heartbeat every 15 real seconds
  const heartbeatMs = parseInt(
    process.env.WS_HEARTBEAT_INTERVAL_MS ?? "15000",
    10,
  );

  const heartbeatInterval = setInterval(() => {
    for (const client of clients) {
      if (!client.alive || client.expires <= Date.now() || client.ws.bufferedAmount > 256 * 1024) {
        client.ws.terminate();
        clients.delete(client);
        wsConnectionsGauge.set(clients.size);
        continue;
      }

      client.alive = false;
      if (client.ws.readyState === WebSocket.OPEN) {
        // Send application-level ping
        client.ws.send(
          JSON.stringify({ type: "ping", sim_time: currentSimTime }),
        );
        // Also send WebSocket protocol-level ping
        client.ws.ping();
      }
    }
  }, heartbeatMs);

  // Clean up on server close
  wss.on("close", () => {
    clearInterval(heartbeatInterval);
  });
  return wss;
}
