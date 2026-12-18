(() => {
  "use strict";

  const BOARD_W = 512;
  const BOARD_H = 512;

  // Curated 32-color palette (index 0 = white background)
  const PALETTE = [
    "#FFFFFF", "#D4D7D9", "#898D90", "#515252", "#000000", "#6D001A", "#BE0039", "#FF4500",
    "#FFA800", "#FFD635", "#FFF8B8", "#00A368", "#00CC78", "#7EED56", "#00756F", "#009EAA",
    "#00CCC0", "#2450A4", "#3690EA", "#51E9F4", "#493AC1", "#6A5CFF", "#94B3FF", "#811E9F",
    "#B44AC0", "#E4ABFF", "#DE107F", "#FF3881", "#FF99AA", "#6D482F", "#9C6926", "#FFB470"
  ];

  const PALETTE_RGBA = PALETTE.map((hex) => {
    const n = parseInt(hex.slice(1), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 255];
  });

  const canvas = document.getElementById("viewport");
  const ctx = canvas.getContext("2d", { alpha: false });
  const coordsEl = document.getElementById("coords");
  const zoomEl = document.getElementById("zoom");
  const statusDot = document.getElementById("status-dot");
  const statusText = document.getElementById("status-text");
  const cooldownEl = document.getElementById("cooldown");
  const paletteEl = document.getElementById("palette");
  const toastEl = document.getElementById("toast");

  // Offscreen 512x512 backing canvas
  const offscreen = document.createElement("canvas");
  offscreen.width = BOARD_W;
  offscreen.height = BOARD_H;
  const offCtx = offscreen.getContext("2d", { alpha: false });
  const imgData = offCtx.createImageData(BOARD_W, BOARD_H);

  // Camera state: screenX = camX + boardX * scale
  let scale = 2;
  let camX = 0;
  let camY = 0;
  let selectedColor = 4; // black
  let hoverX = -1;
  let hoverY = -1;
  let placing = false;
  let nextAllowedAt = 0;
  let dirty = true;

  let drag = null;
  let framePending = false;
  function redraw() {
    if (!framePending) requestAnimationFrame(render);
    framePending = true;
  }

  let toastTimer = null;
  function showToast(msg, info = false) {
    toastEl.classList.toggle("info", info);
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2600);
  }

  function validPixel(pixel) {
    if (!Array.isArray(pixel) || pixel.length !== 3) return false;
    const [x, y, color] = pixel;
    return Number.isInteger(x) && x >= 0 && x < BOARD_W &&
      Number.isInteger(y) && y >= 0 && y < BOARD_H &&
      Number.isInteger(color) && color >= 0 && color < PALETTE.length;
  }

  function mod(n, m) {
    return ((n % m) + m) % m;
  }

  function getMinScale() {
    return Math.max(window.innerWidth / BOARD_W, window.innerHeight / BOARD_H);
  }

  function wrapCamera() {
    redraw();
    const bw = BOARD_W * scale;
    const bh = BOARD_H * scale;
    camX = -mod(-camX, bw);
    camY = -mod(-camY, bh);
  }

  function resetCamera() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    scale = getMinScale();
    camX = w / 2 - (BOARD_W / 2) * scale;
    camY = h / 2 - (BOARD_H / 2) * scale;
    wrapCamera();
    updateZoomHud();
  }

  function updateZoomHud() {
    zoomEl.textContent = `${scale >= 1 ? scale.toFixed(1).replace(/\.0$/, "") : scale.toFixed(2)}x`;
  }

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = window.innerWidth;
    const h = window.innerHeight;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    zoomAt(1, w / 2, h / 2);
  }

  function screenToBoard(sx, sy) {
    return {
      x: mod(Math.floor((sx - camX) / scale), BOARD_W),
      y: mod(Math.floor((sy - camY) / scale), BOARD_H)
    };
  }

  function zoomAt(factor, sx, sy) {
    const minS = getMinScale();
    const maxS = Math.max(40, minS * 16);
    const nextScale = Math.max(minS, Math.min(maxS, scale * factor));
    const ratio = nextScale / scale;
    camX = sx - (sx - camX) * ratio;
    camY = sy - (sy - camY) * ratio;
    scale = nextScale;
    wrapCamera();
    updateZoomHud();
  }

  function render() {
    framePending = false;
    if (dirty) {
      offCtx.putImageData(imgData, 0, 0);
      dirty = false;
    }

    const w = window.innerWidth;
    const h = window.innerHeight;
    const bw = BOARD_W * scale;
    const bh = BOARD_H * scale;

    ctx.imageSmoothingEnabled = false;
    for (let ty = camY; ty < h; ty += bh) {
      const y0 = Math.floor(ty);
      const y1 = Math.floor(ty + bh);
      for (let tx = camX; tx < w; tx += bw) {
        const x0 = Math.floor(tx);
        const x1 = Math.floor(tx + bw);
        ctx.drawImage(offscreen, x0, y0, x1 - x0, y1 - y0);
      }
    }

    // Pixel grid when zoomed in deeply
    if (scale >= 12) {
      ctx.strokeStyle = "rgba(0,0,0,0.14)";
      ctx.lineWidth = 1;
      const startX = Math.floor(-camX / scale);
      const endX = Math.ceil((w - camX) / scale);
      const startY = Math.floor(-camY / scale);
      const endY = Math.ceil((h - camY) / scale);
      ctx.beginPath();
      for (let x = startX; x <= endX; x++) {
        const px = Math.round(camX + x * scale) + 0.5;
        ctx.moveTo(px, 0);
        ctx.lineTo(px, h);
      }
      for (let y = startY; y <= endY; y++) {
        const py = Math.round(camY + y * scale) + 0.5;
        ctx.moveTo(0, py);
        ctx.lineTo(w, py);
      }
      ctx.stroke();
    }

    // Hover reticle (drawn across wrap boundary if visible)
    if (hoverX >= 0) {
      for (let ty = camY; ty < h; ty += bh) {
        const ry = ty + hoverY * scale;
        if (ry + scale < 0 || ry > h) continue;
        for (let tx = camX; tx < w; tx += bw) {
          const rx = tx + hoverX * scale;
          if (rx + scale < 0 || rx > w) continue;
          ctx.strokeStyle = "rgba(0, 0, 0, 0.85)";
          ctx.lineWidth = 2;
          ctx.strokeRect(rx, ry, scale, scale);
          ctx.strokeStyle = PALETTE[selectedColor];
          ctx.lineWidth = 1;
          ctx.strokeRect(rx, ry, scale, scale);
        }
      }
    }
  }

  // Build 32-color palette UI
  function selectColor(idx) {
    selectedColor = mod(idx, PALETTE.length);
    redraw();
    paletteEl.querySelectorAll(".swatch").forEach((el, i) => {
      el.classList.toggle("selected", i === selectedColor);
    });
  }

  PALETTE.forEach((hex, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "swatch" + (idx === selectedColor ? " selected" : "");
    btn.style.backgroundColor = hex;
    btn.title = `Color ${idx} (${hex})`;
    btn.setAttribute("aria-label", `Select color ${idx}`);
    btn.addEventListener("click", () => selectColor(idx));
    paletteEl.appendChild(btn);
  });

  // Cooldown timer tick
  let cooldownTimer;
  function tickCooldown() {
    clearTimeout(cooldownTimer);
    const rem = nextAllowedAt - Date.now();
    if (placing) {
      cooldownEl.textContent = "Placing…";
      cooldownEl.className = "mono cooldown waiting";
    } else if (rem <= 0) {
      cooldownEl.textContent = "Ready";
      cooldownEl.className = "mono cooldown ready";
    } else {
      cooldownEl.textContent = `Wait ${(rem / 1000).toFixed(1)}s`;
      cooldownEl.className = "mono cooldown waiting";
      cooldownTimer = setTimeout(tickCooldown, Math.min(rem, 100));
    }
  }


  // A successful POST can precede the live update. Never replay a stale POST
  // over another painter. Check just this pixel if the stream stays silent.
  let checking = null;
  let live = false;
  function hasColor(index, color) {
    return PALETTE_RGBA[color].every((value, i) => imgData.data[index * 4 + i] === value);
  }

  async function verifyPixel(check) {
    if (checking !== check) return;
    const { index, color } = check;
    try {
      const pixels = await loadCanvasSnapshot();
      if (checking !== check) return;
      imgData.data.set(PALETTE_RGBA[pixels[index]], index * 4);
      dirty = true;
      redraw();
      if (pixels[index] !== color) showToast("Pixel saved, then changed again", true);
    } catch {
      if (checking === check) showToast("Pixel saved, but the board could not refresh");
    } finally {
      if (checking === check) checking = null;
    }
  }

  async function placePixel(x, y, color) {
    if (placing) {
      showToast("Still placing the previous pixel", true);
      return;
    }
    if (Date.now() < nextAllowedAt) {
      showToast(`Cooldown active (${((nextAllowedAt - Date.now()) / 1000).toFixed(1)}s left)`);
      return;
    }
    placing = true;
    tickCooldown();
    const index = y * BOARD_W + x;
    const same = hasColor(index, color);
    const check = { index, color };
    checking = check;
    try {
      const res = await fetch("/api/pixels", {
        signal: AbortSignal.timeout(15000),
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ x, y, color })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast(same ? "Saved · already that color" : `Pixel saved at (${x}, ${y})`, true);
        if (!hasColor(index, color)) {
          // Only paint a confirmed write if no stream edit or snapshot
          // touched this pixel during the request.
          if (live && checking === check && data.x === x && data.y === y && data.color === color) {
            imgData.data.set(PALETTE_RGBA[color], index * 4);
            dirty = true;
            redraw();
          }
          checking = check;
          setTimeout(() => verifyPixel(check), 1500);
        }
        if (typeof data.cooldown_ms === "number" && data.cooldown_ms > 0) {
          // Small +250ms margin avoids racing server clock/RTT right as "Ready" appears
          nextAllowedAt = Date.now() + data.cooldown_ms + 250;
        }
      } else if (res.status === 429) {
        const hdrSec = parseInt(res.headers.get("retry-after") || "", 10);
        const waitMs = typeof data.retry_after_ms === "number"
          ? data.retry_after_ms
          : (!Number.isNaN(hdrSec) && hdrSec > 0 ? hdrSec * 1000 : 1000);
        nextAllowedAt = Math.max(nextAllowedAt, Date.now() + waitMs + 150);
        const label = typeof data.retry_after_ms === "number" ? "Cooldown" : "Rate limited";
        showToast(`${label}: wait ${(waitMs / 1000).toFixed(1)}s`);
      } else {
        showToast(data.message || `Error ${res.status}`);
      }
    } catch (_) {
      showToast("Connection lost · could not confirm placement");
    } finally {
      placing = false;
      tickCooldown();
    }
  }

  async function loadCanvasSnapshot() {
    const res = await fetch("/api/canvas", { cache: "no-store", headers: { "Cache-Control": "no-cache" },
      signal: AbortSignal.timeout(10000) });
    if (!res.ok) throw new Error("Canvas unavailable");
    const pixels = new Uint8Array(await res.arrayBuffer());
    if (pixels.length !== BOARD_W * BOARD_H || pixels.some(c => c >= PALETTE.length)) {
      throw new Error("Invalid snapshot");
    }
    return pixels;
  }

  async function loadCooldown() {
    try {
      const res = await fetch("/api/cooldown", { signal: AbortSignal.timeout(5000) });
      if (!res.ok) return;
      const data = await res.json();
      if (typeof data.remaining_ms === "number" && data.remaining_ms > 0) {
        nextAllowedAt = Math.max(nextAllowedAt, Date.now() + data.remaining_ms + 250);
        tickCooldown();
      }
    } catch (_) {}
  }

  function setStatus(state, label) {
    statusDot.className = "status-dot" + (state ? " " + state : "");
    statusText.textContent = label;
  }

  let backoff = 500;
  function retry() {
    setStatus("error", "Reconnecting...");
    setTimeout(connect, backoff * (0.5 + Math.random() / 2));
    backoff = Math.min(10000, backoff * 2);
  }

  // Subscribe before requesting a fresh board. Keep at most one update per
  // coordinate until the snapshot arrives, including updates to color zero.
  function connect() {
    setStatus("", "Connecting...");
    try {
      let pending = new Map();
      const protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(`${protocol}//${location.host}/ws/pixels?stream=1`);
      let timer = setTimeout(() => socket.close(), 10000);
      async function stats() {
        try {
          const res = await fetch("/api/stats", { cache: "no-store", signal: AbortSignal.timeout(4000) });
          if (res.ok) {
            const { active_users } = await res.json();
            if (socket.readyState === WebSocket.OPEN && Number.isInteger(active_users)) {
              setStatus("live", `${Math.max(1, active_users).toLocaleString()} active`);
            }
          }
        } catch { /* Stats are optional while the stream is live. */ }
        if (socket.readyState === WebSocket.OPEN) timer = setTimeout(stats, 4000);
      }
      socket.onopen = async () => {
        clearTimeout(timer);
        try {
          const pixels = await loadCanvasSnapshot();
          if (socket.readyState !== WebSocket.OPEN) return;
          for (const [index, color] of pending) pixels[index] = color;
          live = true;
          if (placing || (checking && pixels[checking.index] === checking.color)) checking = null;
          pending = null;
          for (let i = 0; i < pixels.length; i++) {
            imgData.data.set(PALETTE_RGBA[pixels[i]], i * 4);
          }
          dirty = true;
          redraw();
          backoff = 500;
          setStatus("live", "Live");
          stats();
        } catch {
          if (socket.readyState === WebSocket.OPEN) socket.close();
        }
      };
      socket.onmessage = (event) => {
        try {
          const batch = JSON.parse(event.data);
          if (Array.isArray(batch) && batch.every(validPixel)) {
            for (const [x, y, color] of batch) {
              const index = y * BOARD_W + x;
              if (checking?.index === index) checking = null;
              if (pending) pending.set(index, color);
              else imgData.data.set(PALETTE_RGBA[color], index * 4);
            }
            if (!pending) {
              dirty = true;
              redraw();
            }
            return;
          }
        } catch { /* Recover a malformed batch like a resync request. */ }
        socket.onmessage = null;
        socket.close();
      };
      socket.onclose = () => {
        live = false;
        clearTimeout(timer);
        socket.onmessage = null;
        retry();
      };
    } catch {
      retry();
    }
  }

  // Pointer & wheel interactions
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || drag || !e.isPrimary) return;
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, camX, camY, moved: false };
    canvas.setPointerCapture(e.pointerId);
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!e.isPrimary) return;
    if (drag && drag.id === e.pointerId) {
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      if (drag.moved || Math.abs(dx) > 4 || Math.abs(dy) > 4) {
        drag.moved = true;
        canvas.classList.add("panning");
        camX = drag.camX + dx;
        camY = drag.camY + dy;
        wrapCamera();
      }
    }
    ({ x: hoverX, y: hoverY } = screenToBoard(e.clientX, e.clientY));
    coordsEl.textContent = `(${hoverX}, ${hoverY})`;
    redraw();
  });

  function finishDrag(e) {
    if (drag?.id !== e.pointerId) return;
    const click = !drag.moved && e.type === "pointerup";
    drag = null;
    canvas.classList.remove("panning");
    if (click) {
      const { x, y } = screenToBoard(e.clientX, e.clientY);
      placePixel(x, y, selectedColor);
    }
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(type, finishDrag);
  }
  canvas.addEventListener("pointerleave", () => {
    hoverX = hoverY = -1;
    coordsEl.textContent = "(-, -)";
    redraw();
  });

  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
    zoomAt(factor, e.clientX, e.clientY);
  }, { passive: false });

  document.getElementById("btn-zoom-in").addEventListener("click", () => {
    zoomAt(1.35, window.innerWidth / 2, window.innerHeight / 2);
  });
  document.getElementById("btn-zoom-out").addEventListener("click", () => {
    zoomAt(1 / 1.35, window.innerWidth / 2, window.innerHeight / 2);
  });
  document.getElementById("btn-reset").addEventListener("click", resetCamera);

  window.addEventListener("keydown", (e) => {
    if (e.key === "+" || e.key === "=") zoomAt(1.25, window.innerWidth / 2, window.innerHeight / 2);
    else if (e.key === "-") zoomAt(1 / 1.25, window.innerWidth / 2, window.innerHeight / 2);
    else if (e.key === "0") resetCamera();
    else if (e.key === "[") selectColor(selectedColor - 1);
    else if (e.key === "]") selectColor(selectedColor + 1);
  });

  window.addEventListener("resize", resize);

  // Boot
  resetCamera();
  resize();
  loadCooldown();
  connect();
})();
