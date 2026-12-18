// Exercise the actual browser entry point using deterministic sockets, requests and frames.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("assets/app.js", "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));

function browser(fetch) {
  const timers = new Map(), frames = [], sockets = [], elements = {};
  const data = new Uint8ClampedArray(512 * 512 * 4);
  const noop = () => {};
  const context = { createImageData: () => ({ data }), putImageData: noop,
    setTransform: noop, drawImage: noop, strokeRect: noop };
  function element() {
    return { style: {}, classList: { add: noop, remove: noop, toggle: noop },
      setAttribute: noop, appendChild: noop, setPointerCapture: noop,
      getContext: () => context, addEventListener(type, fn) { this[type] = fn; } };
  }
  class WebSocket {
    static OPEN = 1;
    constructor(url) {
      this.url = url;
      sockets.push(this);
      queueMicrotask(() => { this.readyState = 1; this.onopen(); });
    }
    sendBatch(batch) { this.onmessage({ data: JSON.stringify(batch) }); }
    close() { this.readyState = 3; this.onclose(); }
  }
  vm.runInNewContext(source, {
    fetch, WebSocket, AbortSignal,
    window: { innerWidth: 512, innerHeight: 512, addEventListener: noop },
    location: { protocol: "https:", host: "example.test" },
    document: { getElementById: id => elements[id] ??= element(), createElement: element },
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout: fn => timers.delete(fn),
    requestAnimationFrame: fn => frames.push(fn)
  });
  function click(type) {
    elements.viewport[type]({ type, isPrimary: true, button: 0, pointerId: 2, clientX: 0, clientY: 0 });
  }
  return { timers, frames, sockets, data, click, elements };
}

function snapshot(color = 0) {
  return new Response(new Uint8Array(512 * 512).fill(color));
}

async function retry(app) {
  assert.equal(app.timers.size, 1);
  const [fn] = app.timers.keys();
  app.timers.delete(fn);
  fn();
  await flush();
}

test("retry a failed boot and invalid snapshots, then reconnect once on resync", async () => {
  const responses = [new Response(null, { status: 503 }), new Response(new Uint8Array(1)),
    snapshot(32), snapshot(), snapshot(6)];
  const app = browser(path => path === "/api/canvas" ? responses.shift() : Response.json({}));
  await flush();
  for (let i = 0; i < 3; i++) {
    assert.equal(app.sockets[i].readyState, 3);
    await retry(app);
  }
  const ws = app.sockets[3];
  assert.match(ws.url, /stream=1$/);
  ws.sendBatch({ resync: true });
  assert.equal(ws.onmessage, null);
  await retry(app);
  assert.equal(app.sockets.length, 5);
  assert.deepEqual([...app.data.slice(0, 4)], [190, 0, 57, 255]);
  assert.equal(app.frames.length, 1);
  app.frames.shift()();
  assert.equal(app.frames.length, 0);
});

test("subscribe before the snapshot and apply the latest buffered color per pixel", async () => {
  let finish, options;
  const app = browser((path, opts) => {
    if (path !== "/api/canvas") return Response.json({});
    options = opts;
    return new Promise(resolve => { finish = resolve; });
  });
  assert.equal(options, undefined);
  await flush();
  assert.equal(options.cache, "no-store");
  assert.equal(options.headers["Cache-Control"], "no-cache");
  const [ws] = app.sockets;
  ws.sendBatch([[0, 0, 6], [511, 511, 4]]);
  ws.sendBatch([[0, 0, 0]]);
  finish(snapshot(6));
  await flush();
  assert.deepEqual([...app.data.slice(0, 8)], [255, 255, 255, 255, 190, 0, 57, 255]);
  assert.deepEqual([...app.data.slice(-4)], [0, 0, 0, 255]);
});

test("late snapshot from a closed socket cannot overwrite the replacement", async () => {
  let finish;
  const app = browser(path => {
    if (path !== "/api/canvas") return Response.json({});
    if (finish) return snapshot(4);
    return new Promise(resolve => { finish = resolve; });
  });
  await flush();
  app.sockets[0].sendBatch({resync: true});
  await retry(app);
  finish(snapshot(6));
  await flush();
  assert.deepEqual([...app.data.slice(0, 4)], [0, 0, 0, 255]);
  assert.equal(app.timers.size, 1);
});

test("cancelled drags and double clicks do not paint twice, late writes cannot undo newer pixels", async () => {
  let finish, writes = 0;
  const app = browser(path => {
    if (path === "/api/canvas") return snapshot();
    if (path !== "/api/pixels") return Response.json({});
    writes++;
    return new Promise(resolve => { finish = resolve; });
  });
  await flush();
  for (const type of ["pointerdown", "pointercancel", "pointerup"]) app.click(type);
  assert.equal(writes, 0);
  for (const type of ["pointerdown", "pointerup", "pointerdown", "pointerup"]) app.click(type);
  assert.equal(writes, 1);
  assert.equal(app.elements.cooldown.textContent, "Placing…");
  assert.match(app.elements.toast.textContent, /previous pixel/);
  app.sockets[0].sendBatch([[0, 0, 0], [1, 0, 4], [0, 0, 6]]);
  finish(Response.json({ event_id: 7, x: 0, y: 0, color: 4, cooldown_ms: 5000 }));
  await flush();
  assert.deepEqual([...app.data.slice(0, 8)], [190, 0, 57, 255, 0, 0, 0, 255]);
  assert.match(app.elements.cooldown.textContent, /Wait/);
  app.click("pointerdown");
  app.click("pointerup");
  assert.equal(writes, 1);
});

test("reconnect after a dropped socket and recover from malformed deltas", async () => {
  const app = browser(path => path === "/api/canvas" ? snapshot() : Response.json({ active_users: 7 }));
  await flush();
  assert.equal(app.elements["status-text"].textContent, "7 active");
  app.sockets[0].close();
  assert.equal(app.elements["status-text"].textContent, "Reconnecting...");
  for (const invalid of [[512, 0, 4], [12, 0, 0, 4], [0, 0, 32], null]) {
    await retry(app);
    const ws = app.sockets.at(-1);
    assert.match(ws.url, /stream=1$/);
    ws.sendBatch([[0, 0, 6], invalid]);
    assert.equal(ws.readyState, 3);
    assert.deepEqual([...app.data.slice(0, 4)], [255, 255, 255, 255]);
    assert.equal(app.timers.size, 1);
  }
});

test("a saved pixel missing from the stream is recovered without retrying the write", async () => {
  let reads = 0, writes = 0;
  const app = browser(path => {
    if (path === "/api/canvas") return snapshot(reads++ ? 4 : 0);
    if (path === "/api/pixels") { writes++; return Response.json({ x: 0, y: 0, color: 4 }); }
    return Response.json({});
  });
  await flush();
  app.click("pointerdown");
  app.click("pointerup");
  await flush();
  assert.match(app.elements.toast.textContent, /Pixel saved at/);
  assert.equal(reads, 1);
  assert.deepEqual([...app.data.slice(0, 4)], [0, 0, 0, 255]);
  const [check] = [...app.timers].find(([, ms]) => ms === 1500);
  await check();
  assert.equal(writes, 1);
  assert.equal(reads, 2);
  assert.deepEqual([...app.data.slice(0, 8)], [0, 0, 0, 255, 255, 255, 255, 255]);
});

test("live edits win over a verification snapshot in flight", async () => {
  let finish, reads = 0;
  const app = browser(path => {
    if (path !== "/api/canvas") return Response.json({});
    if (!reads++) return snapshot();
    return new Promise(resolve => { finish = resolve; });
  });
  await flush();
  app.click("pointerdown");
  app.click("pointerup");
  await flush();
  const [check] = [...app.timers].find(([, ms]) => ms === 1500);
  const done = check();
  app.sockets[0].sendBatch([[0, 0, 6]]);
  finish(snapshot(4));
  await done;
  assert.deepEqual([...app.data.slice(0, 4)], [190, 0, 57, 255]);
});

test("same-color placements and failed requests give feedback and release the button", async () => {
  const replies = [Response.json({}), new Response(null, { status: 503 })];
  const app = browser(path => {
    if (path === "/api/canvas") return snapshot(4);
    return path === "/api/pixels" ? replies.shift() : Response.json({});
  });
  await flush();
  for (const message of [/already that color/, /503/]) {
    app.click("pointerdown");
    app.click("pointerup");
    await flush();
    assert.match(app.elements.toast.textContent, message);
    assert.equal(app.elements.cooldown.textContent, "Ready");
    assert.ok(![...app.timers.values()].includes(1500));
  }
});

test("confirmation during reconnect waits for the fresh board and does not replay a write", async () => {
  let writes = 0, reads = 0;
  const app = browser(path => {
    if (path === "/api/canvas") return snapshot(reads++ ? 4 : 0);
    if (path === "/api/pixels") {
      writes++;
      return Response.json({ x: 0, y: 0, color: 4 });
    }
    return Response.json({});
  });
  await flush();
  app.sockets[0].sendBatch({ resync: true });
  const [connect] = app.timers.keys();
  app.click("pointerdown");
  app.click("pointerup");
  await flush();
  assert.deepEqual([...app.data.slice(0, 4)], [255, 255, 255, 255]);
  connect();
  await flush();
  assert.deepEqual([...app.data.slice(0, 4)], [0, 0, 0, 255]);
  const [check] = [...app.timers].find(([, ms]) => ms === 1500);
  await check();
  assert.equal(writes, 1);
  assert.equal(reads, 2);
});

test("a live update after an immediate confirmation cancels verification", async () => {
  let reads = 0;
  const app = browser(path => {
    if (path === "/api/canvas") { reads++; return snapshot(); }
    if (path === "/api/pixels") return Response.json({ x: 0, y: 0, color: 4 });
    return Response.json({});
  });
  await flush();
  app.click("pointerdown");
  app.click("pointerup");
  await flush();
  assert.deepEqual([...app.data.slice(0, 4)], [0, 0, 0, 255]);
  app.sockets[0].sendBatch([[0, 0, 6]]);
  const [check] = [...app.timers].find(([, ms]) => ms === 1500);
  await check();
  assert.equal(reads, 1);
  assert.deepEqual([...app.data.slice(0, 4)], [190, 0, 57, 255]);
});
