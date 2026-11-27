// Exercise the compiled gateway, real Kafka group offsets and its browser WebSocket.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { spawn } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");
const { Kafka, logLevel } = require("kafkajs");
const WebSocket = require("ws");

async function main() {
  assert.equal(process.env.RC1819_DISPOSABLE, "1");
  const broker = process.env.KAFKA_BROKERS;
  assert.equal(broker, "127.0.0.1:49092");
  const groupId = "rc18-" + randomUUID();
  const kafka = new Kafka({ clientId: "relay-verification", brokers: [broker], logLevel: logLevel.ERROR });
  const admin = kafka.admin();
  const producer = kafka.producer();
  const topic = "flights.events";
  const url = "http://127.0.0.1:43018";
  const history = new Set();
  let gateway, socket;
  let received = [];

  async function waitFor(check, description) {
    const until = Date.now() + 20000;
    while (Date.now() < until) {
      if (await check()) return;
      await delay(100);
    }
    throw Error("Timed out waiting for " + description);
  }
  async function publish(id) {
    const fact = { event_type: "FlightStatusChanged", event_id: id, sim_time: "2024-07-01T12:00:00",
                   payload: { flight_id: "RC18", new_status: history.has(id) ? "scheduled" : "airborne" } };
    await producer.send({ topic, messages: [{ partition: 0, value: JSON.stringify(fact) }] });
  }
  async function start() {
    received = [];
    gateway = spawn(process.execPath, ["dist/index.js"], {
      env: { ...process.env, PORT: "43018", KAFKA_GROUP_ID: groupId, NODE_ENV: "development" },
      stdio: ["ignore", "ignore", "inherit"],
    });
    let token;
    await waitFor(async () => {
      assert.equal(gateway.exitCode, null);
      try {
        const response = await fetch(url + "/auth/token", { method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ client_id: "dashboard", secret: "art-dev-secret" }) });
        token = (await response.json()).token;
        return !!token;
      } catch { return false; }
    }, "gateway startup");
    socket = new WebSocket(url.replace("http:", "ws:") + "/ws?token=" + token);
    socket.on("message", raw => received.push(JSON.parse(raw)));
    await once(socket, "open");
    socket.send(JSON.stringify({ action: "subscribe", topics: ["flights"] }));
    await waitFor(() => received.some(event => event.type === "subscribed"), "subscription");
    await waitFor(async () => {
      const groups = (await admin.listGroups()).groups.filter(g => g.groupId.startsWith(groupId));
      const states = await admin.describeGroups(groups.map(g => g.groupId));
      return states.groups.some(g => g.state === "Stable" && g.members.length);
    }, "relay group membership");
  }
  async function stop() {
    if (socket) socket.terminate();
    if (gateway && gateway.exitCode === null && gateway.signalCode === null) {
      const exit = once(gateway, "exit");
      gateway.kill();
      await exit;
    }
  }
  async function observeLive() {
    const id = randomUUID();
    await waitFor(async () => {
      if (received.some(event => event.event_id === id)) return true;
      await publish(id);
      return false;
    }, "current flight update");
  }

  await admin.connect();
  await producer.connect();
  try {
    await start();
    await observeLive();
    await stop();
    const [{ high }] = (await admin.fetchTopicOffsets(topic)).filter(p => p.partition === 0);
    await admin.setOffsets({ groupId, topic, partitions: [{ partition: 0, offset: high }] });
    for (let i = 0; i < 25; i++) {
      const id = randomUUID();
      history.add(id);
      await publish(id);
    }
    const [committed] = await admin.fetchOffsets({ groupId, topics: [topic] });
    assert.equal(committed.partitions.find(p => p.partition === 0).offset, high);
    await start();
    await observeLive();
    assert(received.some(evt => evt.type === "snapshot"));
    for (const event of received) {
      assert(!history.has(event.event_id));
      for (const cached of Object.values(event.bootstrap || {})) assert(!history.has(cached.event_id));
    }
    console.log("25 retained historical flight updates, 0 delivered or bootstrapped; current update received.");
  } finally {
    await stop();
    await producer.disconnect();
    await admin.disconnect();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
