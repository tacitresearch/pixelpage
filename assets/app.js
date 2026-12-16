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
  let cursor = 0;
  let nextAllowedAt = 0;
  let dirty = true;

  // Pointer/pan state
  let isDragging = false;
  let dragMoved = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let dragCamX = 0;
  let dragCamY = 0;

  let toastTimer = null;
  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2600);
  }

  function setPixelLocal(x, y, colorIdx) {
    if (x < 0 || x >= BOARD_W || y < 0 || y >= BOARD_H) return;
    const rgba = PALETTE_RGBA[colorIdx & 31] || PALETTE_RGBA[0];
    const i = (y * BOARD_W + x) * 4;
    imgData.data[i] = rgba[0];
    imgData.data[i + 1] = rgba[1];
    imgData.data[i + 2] = rgba[2];
    imgData.data[i + 3] = 255;
    dirty = true;
  }

  function applyFullBoard(bytes) {
    const data = imgData.data;
    const len = Math.min(bytes.length, BOARD_W * BOARD_H);
    for (let p = 0; p < len; p++) {
      const rgba = PALETTE_RGBA[bytes[p] & 31] || PALETTE_RGBA[0];
      const i = p * 4;
      data[i] = rgba[0];
      data[i + 1] = rgba[1];
      data[i + 2] = rgba[2];
      data[i + 3] = 255;
    }
    dirty = true;
  }

  function resetCamera() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    const fit = Math.min((w - 64) / BOARD_W, (h - 180) / BOARD_H);
    scale = Math.max(0.75, Math.min(4, fit));
    camX = (w - BOARD_W * scale) / 2;
    camY = (h - BOARD_H * scale) / 2 - 16;
    updateZoomHud();
  }

  function updateZoomHud() {
    zoomEl.textContent = `${scale >= 1 ? scale.toFixed(1).replace(/\.0$/, "") : scale.toFixed(2)}x`;
  }

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function screenToBoard(sx, sy) {
    return {
      x: Math.floor((sx - camX) / scale),
      y: Math.floor((sy - camY) / scale)
    };
  }

  function zoomAt(factor, sx, sy) {
    const nextScale = Math.max(0.5, Math.min(40, scale * factor));
    const ratio = nextScale / scale;
    camX = sx - (sx - camX) * ratio;
    camY = sy - (sy - camY) * ratio;
    scale = nextScale;
    updateZoomHud();
  }

  function render() {
    if (dirty) {
      offCtx.putImageData(imgData, 0, 0);
      dirty = false;
    }

    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.fillStyle = "#141414";
    ctx.fillRect(0, 0, w, h);

    // Subtle elevation + hairline frame behind board
    const bx = Math.round(camX);
    const by = Math.round(camY);
    const bw = Math.round(BOARD_W * scale);
    const bh = Math.round(BOARD_H * scale);

    ctx.save();
    ctx.shadowColor = "rgba(0, 0, 0, 0.55)";
    ctx.shadowBlur = 24;
    ctx.shadowOffsetY = 8;
    ctx.fillStyle = "#2a2a2a";
    ctx.fillRect(bx - 1, by - 1, bw + 2, bh + 2);
    ctx.restore();

    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(offscreen, bx, by, bw, bh);

    // Pixel grid when zoomed in deeply
    if (scale >= 12) {
      ctx.strokeStyle = "rgba(0,0,0,0.14)";
      ctx.lineWidth = 1;
      const startX = Math.max(0, Math.floor(-camX / scale));
      const endX = Math.min(BOARD_W, Math.ceil((w - camX) / scale));
      const startY = Math.max(0, Math.floor(-camY / scale));
      const endY = Math.min(BOARD_H, Math.ceil((h - camY) / scale));
      ctx.beginPath();
      for (let x = startX; x <= endX; x++) {
        const px = Math.round(camX + x * scale) + 0.5;
        ctx.moveTo(px, Math.max(0, by));
        ctx.lineTo(px, Math.min(h, by + bh));
      }
      for (let y = startY; y <= endY; y++) {
        const py = Math.round(camY + y * scale) + 0.5;
        ctx.moveTo(Math.max(0, bx), py);
        ctx.lineTo(Math.min(w, bx + bw), py);
      }
      ctx.stroke();
    }

    // Hover reticle
    if (hoverX >= 0 && hoverX < BOARD_W && hoverY >= 0 && hoverY < BOARD_H) {
      const rx = camX + hoverX * scale;
      const ry = camY + hoverY * scale;
      ctx.strokeStyle = "rgba(0, 0, 0, 0.85)";
      ctx.lineWidth = 2;
      ctx.strokeRect(rx, ry, scale, scale);
      ctx.strokeStyle = PALETTE[selectedColor];
      ctx.lineWidth = 1;
      ctx.strokeRect(rx, ry, scale, scale);
    }

    requestAnimationFrame(render);
  }

  // Build 32-color palette UI
  function selectColor(idx) {
    selectedColor = ((idx % PALETTE.length) + PALETTE.length) % PALETTE.length;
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
  function tickCooldown() {
    const rem = nextAllowedAt - Date.now();
    if (rem <= 0) {
      cooldownEl.textContent = "Ready";
      cooldownEl.className = "mono cooldown ready";
    } else {
      cooldownEl.textContent = `Wait ${(rem / 1000).toFixed(1)}s`;
      cooldownEl.className = "mono cooldown waiting";
    }
  }
  setInterval(tickCooldown, 100);

  async function placePixel(x, y, color) {
    if (Date.now() < nextAllowedAt) {
      showToast(`Cooldown active (${((nextAllowedAt - Date.now()) / 1000).toFixed(1)}s left)`);
      return;
    }
    try {
      const res = await fetch("/api/pixels", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ x, y, color })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        setPixelLocal(x, y, color);
        if (typeof data.cooldown_ms === "number" && data.cooldown_ms > 0) {
          nextAllowedAt = Date.now() + data.cooldown_ms;
        }
        tickCooldown();
      } else if (res.status === 429) {
        const waitMs = typeof data.retry_after_ms === "number" ? data.retry_after_ms : 1000;
        nextAllowedAt = Math.max(nextAllowedAt, Date.now() + waitMs);
        tickCooldown();
        showToast(`Cooldown: wait ${(waitMs / 1000).toFixed(1)}s`);
      } else {
        showToast(data.message || `Error ${res.status}`);
      }
    } catch (_) {
      showToast("Network error placing pixel");
    }
  }

  async function loadCanvasSnapshot() {
    const res = await fetch("/api/canvas");
    if (!res.ok) throw new Error(`Canvas fetch failed: ${res.status}`);
    const curHdr = res.headers.get("x-pixelpage-cursor");
    if (curHdr !== null) {
      const parsed = parseInt(curHdr, 10);
      if (!Number.isNaN(parsed)) cursor = parsed;
    }
    const buf = new Uint8Array(await res.arrayBuffer());
    applyFullBoard(buf);
  }

  async function loadCooldown() {
    try {
      const res = await fetch("/api/cooldown");
      if (!res.ok) return;
      const data = await res.json();
      if (typeof data.remaining_ms === "number" && data.remaining_ms > 0) {
        nextAllowedAt = Date.now() + data.remaining_ms;
        tickCooldown();
      }
    } catch (_) {}
  }

  // WebSocket live delta stream
  let ws = null;
  let wsBackoff = 500;

  function setStatus(state, label) {
    statusDot.className = "status-dot" + (state ? " " + state : "");
    statusText.textContent = label;
  }

  function connectWs() {
    if (ws) {
      ws.onclose = null;
      try { ws.close(); } catch (_) {}
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/pixels?after=${cursor}`;
    setStatus("", "Connecting...");
    ws = new WebSocket(url);

    ws.onopen = () => {
      wsBackoff = 500;
      setStatus("live", "Live");
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg && msg.resync) {
          loadCanvasSnapshot().catch(() => {});
          return;
        }
        if (Array.isArray(msg)) {
          for (const item of msg) {
            if (Array.isArray(item) && item.length >= 4) {
              const [id, x, y, color] = item;
              if (id > cursor) cursor = id;
              setPixelLocal(x, y, color);
            }
          }
        }
      } catch (_) {}
    };

    ws.onclose = (ev) => {
      setStatus("error", "Reconnecting...");
      const delay = wsBackoff;
      wsBackoff = Math.min(10000, Math.round(wsBackoff * 1.7));
      if (ev && ev.code === 1012) {
        setTimeout(() => {
          loadCanvasSnapshot().catch(() => {}).finally(connectWs);
        }, delay);
      } else {
        setTimeout(connectWs, delay);
      }
    };

    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  }

  // Pointer & wheel interactions
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    isDragging = true;
    dragMoved = false;
    dragStartX = e.clientX;
    dragStartY = e.clientY;
    dragCamX = camX;
    dragCamY = camY;
    canvas.setPointerCapture(e.pointerId);
  });

  canvas.addEventListener("pointermove", (e) => {
    const pos = screenToBoard(e.clientX, e.clientY);
    hoverX = pos.x;
    hoverY = pos.y;
    if (hoverX >= 0 && hoverX < BOARD_W && hoverY >= 0 && hoverY < BOARD_H) {
      coordsEl.textContent = `(${hoverX}, ${hoverY})`;
    } else {
      coordsEl.textContent = "(-, -)";
    }

    if (isDragging) {
      const dx = e.clientX - dragStartX;
      const dy = e.clientY - dragStartY;
      if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
        dragMoved = true;
        canvas.classList.add("panning");
      }
      if (dragMoved) {
        camX = dragCamX + dx;
        camY = dragCamY + dy;
      }
    }
  });

  canvas.addEventListener("pointerup", (e) => {
    if (!isDragging) return;
    isDragging = false;
    canvas.classList.remove("panning");
    if (!dragMoved) {
      const pos = screenToBoard(e.clientX, e.clientY);
      if (pos.x >= 0 && pos.x < BOARD_W && pos.y >= 0 && pos.y < BOARD_H) {
        placePixel(pos.x, pos.y, selectedColor);
      }
    }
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
  resize();
  resetCamera();
  requestAnimationFrame(render);

  loadCanvasSnapshot()
    .then(() => {
      loadCooldown();
      connectWs();
    })
    .catch(() => {
      setStatus("error", "Offline");
      showToast("Failed to load canvas");
    });
})();
