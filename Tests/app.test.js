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

function snapshot(id, size = 512 * 512) {
  return new Response(new Uint8Array(size), { headers: { "x-pixelpage-cursor": String(id) } });
}

test("retry a failed boot and truncated snapshot, then reconnect once on resync", async () => {
  const responses = [new Response(null, { status: 503 }), snapshot(2, 1), snapshot(3), snapshot(6)];
  const app = browser(path => path === "/api/canvas" ? responses.shift() : Response.json({}));
  await flush();
  function retry() {
    assert.equal(app.timers.size, 1);
    const [fn] = app.timers.keys();
    app.timers.delete(fn);
    return fn();
  }
  await retry();
  assert.equal(app.sockets.length, 0);
  await retry();
  const [ws] = app.sockets;
  assert.match(ws.url, /after=3$/);
  ws.sendBatch({ resync: true });
  assert.equal(ws.onmessage, null);
  await retry();
  assert.match(app.sockets[1].url, /after=6$/);
  assert.equal(app.frames.length, 1);
  app.frames.shift()();
  assert.equal(app.frames.length, 0);
});

test("cancelled drags and double clicks do not paint twice, late writes cannot undo newer pixels", async () => {
  let finish, writes = 0;
  const app = browser(path => {
    if (path === "/api/canvas") return snapshot(2);
    if (path !== "/api/pixels") return Response.json({});
    writes++;
    return new Promise(resolve => { finish = resolve; });
  });
  await flush();
  for (const type of ["pointerdown", "pointercancel", "pointerup"]) app.click(type);
  assert.equal(writes, 0);
  for (const type of ["pointerdown", "pointerup", "pointerdown", "pointerup"]) app.click(type);
  assert.equal(writes, 1);
  app.sockets[0].sendBatch([[8, 0, 0, 6], [5, 1, 0, 4], [4, 0, 0, 0]]);
  finish(Response.json({ event_id: 7, cooldown_ms: 5000 }));
  await flush();
  assert.deepEqual([...app.data.slice(0, 8)], [190, 0, 57, 255, 0, 0, 0, 255]);
  assert.match(app.elements.cooldown.textContent, /Wait/);
  app.click("pointerdown");
  app.click("pointerup");
  assert.equal(writes, 1);
});

test("reconnect after a dropped socket and recover from malformed deltas", async () => {
  let cursor = 10;
  const app = browser(path => path === "/api/canvas" ? snapshot(cursor++) : Response.json({ active_users: 7 }));
  await flush();
  assert.equal(app.elements["status-text"].textContent, "7 active");
  app.sockets[0].close();
  assert.equal(app.elements["status-text"].textContent, "Reconnecting...");
  assert.equal(app.timers.size, 1);
  const [retry] = app.timers.keys();
  app.timers.delete(retry);
  await retry();
  await flush();
  assert.match(app.sockets[1].url, /after=11$/);
  app.sockets[1].sendBatch([[12, 512, 0, 4]]);
  assert.equal(app.sockets[1].readyState, 3);
  assert.equal(app.timers.size, 1);
});
