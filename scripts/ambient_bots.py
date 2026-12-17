#!/usr/bin/env python3
"""
Adaptive 1,000-bot ambient artist swarm for PixelPage.

Designed to run as a lightweight companion worker inside the same Railway project,
talking to `pixelpage` over Railway's private network ($0 egress).

Behavior:
  - Polls `GET /metrics` (with Bearer token) every 2s to read `lanes_http_connections`.
  - Computes estimated real human connections = max(0, total_connections - worker_connections).
  - When 0 real humans are connected for > IDLE_GRACE_S (default 20s):
      sleeps completely (0 writes/sec, ~0% CPU, minimal Railway cost).
  - When >= 1 real human is connected:
      scales active bots smoothly to `max(0, TARGET_BOTS - real_humans)` (default 1,000 bots).
  - Each bot uses its own synthetic private IP (`10.255.x.y` via `X-Forwarded-For`) and strictly
    obeys the real 5-second per-IP cooldown through `POST /api/pixels` (zero backend bypasses).
  - Bots are organized into coordinated artist squads (pixel-art sprites, concentric rings,
    spirals, Mondrian color blocks, rainbow waves, and toroidal snakes) so the board looks
    genuinely alive and artistic rather than random noise.
"""

import asyncio
import json
import math
import os
import random
import re
import signal
import sys
import time
from urllib.parse import urlparse

BOARD_W = 512
BOARD_H = 512

# Palette indices matching assets/app.js (0=white, 4=black, 6=crimson, 7=orange, 8=amber,
# 9=gold, 11=emerald, 12=green, 15=teal, 17=cobalt, 18=azure, 19=cyan, 20=indigo, 21=violet,
# 23=purple, 26=magenta, 27=pink, 29=brown)
VIBRANT = [6, 7, 8, 9, 11, 12, 15, 16, 17, 18, 19, 20, 21, 23, 24, 26, 27]
PASTELS = [10, 13, 19, 22, 25, 28, 31]

# Crisp retro pixel-art stamps (drawn at 2x scale around the canvas)
SPRITES = [
    # Heart
    (
        [
            ".XX.XX.",
            "XXXXXXX",
            "XXXXXXX",
            ".XXXXX.",
            "..XXX..",
            "...X...",
        ],
        6,
    ),
    # Space invader
    (
        [
            "..X...X..",
            "...X.X...",
            "..XXXXX..",
            ".XX.X.XX.",
            "XXXXXXXXX",
            "X.XXXXX.X",
            "X.X...X.X",
            "...X.X...",
        ],
        21,
    ),
    # Star
    (
        [
            "...X...",
            "...X...",
            "XXXXXXX",
            ".XXXXX.",
            "..XXX..",
            ".XX.XX.",
            "X.....X",
        ],
        9,
    ),
    # Crown
    (
        [
            "X..X..X",
            "X.XXX.X",
            "XXXXXXX",
            "XXXXXXX",
            ".XXXXX.",
        ],
        8,
    ),
    # Smiley
    (
        [
            ".XXXXX.",
            "X.....X",
            "X.X.X.X",
            "X.....X",
            "X.X.X.X",
            "X..X..X",
            ".XXXXX.",
        ],
        18,
    ),
    # Diamond
    (
        [
            "...X...",
            "..XXX..",
            ".XXXXX.",
            "XXXXXXX",
            ".XXXXX.",
            "..XXX..",
            "...X...",
        ],
        16,
    ),
]


class KeepAlivePool:
    """Small bounded pool of HTTP/1.1 keep-alive connections so we know our exact connection count."""

    def __init__(self, host: str, port: int, size: int):
        self.host = host
        self.port = port
        self.size = size
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=size)
        self._open_count = 0
        self._lock = asyncio.Lock()
        for _ in range(size):
            self._queue.put_nowait(None)

    @property
    def open_connections(self) -> int:
        return self._open_count

    async def _connect(self):
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=5.0
        )
        self._open_count += 1
        return (reader, writer)

    async def _close(self, conn):
        if conn is None:
            return
        _, writer = conn
        self._open_count = max(0, self._open_count - 1)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

    async def close_all(self):
        conns = []
        while not self._queue.empty():
            c = self._queue.get_nowait()
            conns.append(c)
        for c in conns:
            await self._close(c)
        for _ in range(self.size):
            self._queue.put_nowait(None)

    async def request(self, method: str, path: str, headers: dict, body: bytes = b""):
        conn = await self._queue.get()
        try:
            for attempt in range(2):
                if conn is None:
                    conn = await self._connect()
                reader, writer = conn
                try:
                    lines = [
                        f"{method} {path} HTTP/1.1",
                        f"Host: {self.host}:{self.port}",
                        "Connection: keep-alive",
                    ]
                    for k, v in headers.items():
                        lines.append(f"{k}: {v}")
                    if body:
                        lines.append(f"Content-Length: {len(body)}")
                    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
                    await writer.drain()

                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
                    status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
                    parts = status_line.split(" ", 2)
                    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                    resp_hdrs = {}
                    for line in head.split(b"\r\n")[1:]:
                        if b":" in line:
                            k, v = line.split(b":", 1)
                            resp_hdrs[k.decode(errors="replace").strip().lower()] = v.decode(
                                errors="replace"
                            ).strip()
                    clen = int(resp_hdrs.get("content-length", "0"))
                    payload = await asyncio.wait_for(reader.readexactly(clen), timeout=5.0) if clen > 0 else b""
                    if resp_hdrs.get("connection", "").lower() == "close":
                        await self._close(conn)
                        conn = None
                    return status, payload
                except Exception:
                    await self._close(conn)
                    conn = None
                    if attempt == 1:
                        raise
            return 0, b""
        finally:
            self._queue.put_nowait(conn)


class ArtDirector:
    """Generates coordinated pixel-art coordinates for 1,000 ambient bots."""

    def __init__(self):
        self.rng = random.Random(42)
        self.epoch = 0
        self.last_rotate = time.monotonic()
        self._init_patterns()

    def _init_patterns(self):
        self.epoch += 1
        r = self.rng
        # 12 pixel-art sprites placed around the board (including near center 256,256)
        self.sprite_pixels = []
        centers = [
            (256, 256), (200, 220), (312, 220), (200, 296), (312, 296),
            (128, 128), (384, 128), (128, 384), (384, 384),
            (256, 120), (256, 392), (96, 256), (416, 256),
        ]
        for idx, (cx, cy) in enumerate(centers):
            grid, base_color = SPRITES[(idx + self.epoch) % len(SPRITES)]
            color = VIBRANT[(base_color + self.epoch * 3 + idx) % len(VIBRANT)]
            scale = 2
            ox = cx - (len(grid[0]) * scale) // 2 + r.randint(-12, 12)
            oy = cy - (len(grid) * scale) // 2 + r.randint(-12, 12)
            for gy, row in enumerate(grid):
                for gx, ch in enumerate(row):
                    c = color if ch == "X" else 0
                    for dy in range(scale):
                        for dx in range(scale):
                            self.sprite_pixels.append(((ox + gx * scale + dx) % BOARD_W, (oy + gy * scale + dy) % BOARD_H, c))

        # Concentric mandala centers
        self.mandalas = [
            (r.randint(64, 448), r.randint(64, 448), r.randint(18, 42), [VIBRANT[r.randrange(len(VIBRANT))] for _ in range(4)])
            for _ in range(5)
        ]

        # Mondrian color-blocked rectangles
        self.blocks = [
            (r.randint(0, 511), r.randint(0, 511), r.randint(16, 44), r.randint(16, 44), VIBRANT[r.randrange(len(VIBRANT))])
            for _ in range(8)
        ]

        # Spiral centers
        self.spirals = [
            (r.randint(64, 448), r.randint(64, 448), VIBRANT[r.randrange(len(VIBRANT))], r.uniform(0, 6.28))
            for _ in range(6)
        ]

        # Roving toroidal snakes (100 snakes shared by snake-squad bots)
        self.snakes = [
            [r.randint(0, 511), r.randint(0, 511), r.choice([(1, 0), (-1, 0), (0, 1), (0, -1)]), VIBRANT[i % len(VIBRANT)]]
            for i in range(100)
        ]

    def maybe_rotate(self):
        now = time.monotonic()
        if now - self.last_rotate > 75.0:
            self.last_rotate = now
            self._init_patterns()

    def next_pixel(self, bot_id: int, step: int) -> tuple[int, int, int]:
        squad = bot_id % 6
        if squad == 0 and self.sprite_pixels:
            # Sprite builders
            idx = (bot_id * 17 + step * 7) % len(self.sprite_pixels)
            return self.sprite_pixels[idx]
        elif squad == 1:
            # Concentric mandalas
            cx, cy, max_r, cols = self.mandalas[bot_id % len(self.mandalas)]
            ring = (step + bot_id) % max_r
            angle = ((bot_id * 0.37 + step * 0.19) % (2.0 * math.pi))
            x = int(round(cx + ring * math.cos(angle))) % BOARD_W
            y = int(round(cy + ring * math.sin(angle))) % BOARD_H
            return x, y, cols[(ring // 4) % len(cols)]
        elif squad == 2:
            # Mondrian blocks with crisp black borders
            bx, by, bw, bh, col = self.blocks[bot_id % len(self.blocks)]
            lx = (bot_id * 13 + step * 5) % bw
            ly = (bot_id * 7 + step * 3) % bh
            is_border = lx == 0 or ly == 0 or lx == bw - 1 or ly == bh - 1
            return (bx + lx) % BOARD_W, (by + ly) % BOARD_H, (4 if is_border else col)
        elif squad == 3:
            # Spirals
            cx, cy, col, phase = self.spirals[bot_id % len(self.spirals)]
            t = ((bot_id * 0.23 + step * 0.14) % 18.0)
            r = 2.2 * t
            x = int(round(cx + r * math.cos(t + phase))) % BOARD_W
            y = int(round(cy + r * math.sin(t + phase))) % BOARD_H
            return x, y, col
        elif squad == 4:
            # Toroidal roving snakes (wrap smoothly across 511 -> 0!)
            sn = self.snakes[bot_id % len(self.snakes)]
            if step % 9 == 0:
                sn[2] = random.choice([(1, 0), (-1, 0), (0, 1), (0, -1)])
            if step % 45 == 0:
                sn[3] = random.choice(VIBRANT)
            sn[0] = (sn[0] + sn[2][0]) % BOARD_W
            sn[1] = (sn[1] + sn[2][1]) % BOARD_H
            return sn[0], sn[1], sn[3]
        else:
            # Rainbow sine wave ribbons across the full width
            band = (bot_id % 4)
            base_y = (band * 128 + 64 + self.epoch * 23) % BOARD_H
            x = (bot_id * 11 + step * 3) % BOARD_W
            wave_y = int(round(base_y + 22 * math.sin(x * 0.045 + band))) % BOARD_H
            thickness = (step % 5) - 2
            col = VIBRANT[(x // 16 + band + self.epoch) % len(VIBRANT)]
            return x, (wave_y + thickness) % BOARD_H, col


async def scrape_connections(host: str, port: int, token: str) -> int | None:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=3.0)
        try:
            hdrs = [
                "GET /metrics HTTP/1.1",
                f"Host: {host}:{port}",
                "Connection: close",
            ]
            if token:
                hdrs.append(f"Authorization: Bearer {token}")
            writer.write(("\r\n".join(hdrs) + "\r\n\r\n").encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(65536), timeout=3.0)
            text = raw.decode(errors="replace")
            if not text.startswith("HTTP/1.1 200"):
                return None
            m = re.search(r"^lanes_http_connections\s+(\d+)", text, re.MULTILINE)
            return int(m.group(1)) if m else None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
    except Exception:
        return None


async def run():
    target_url = os.environ.get("PIXELPAGE_INTERNAL_URL", "http://pixelpage.railway.internal:8080")
    origin = os.environ.get("PIXELPAGE_ORIGIN", "https://pixelpage-production.up.railway.app")
    metrics_token = os.environ.get("PIXELPAGE_METRICS_TOKEN", "")
    target_bots = int(os.environ.get("BOT_TARGET", "1000"))
    cooldown_s = float(os.environ.get("BOT_COOLDOWN_S", "5.3"))
    idle_grace_s = float(os.environ.get("BOT_IDLE_GRACE_S", "20.0"))
    pool_size = int(os.environ.get("BOT_POOL_SIZE", "16"))
    always_on = os.environ.get("BOT_ALWAYS_ON", "0") == "1"

    parsed = urlparse(target_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    pool = KeepAlivePool(host, port, pool_size)
    art = ArtDirector()

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    state = {
        "active_bots": target_bots if always_on else 0,
        "real_humans": 0,
        "last_human_seen": 0.0,
        "ok_200": 0,
        "err_429": 0,
        "err_503": 0,
        "err_other": 0,
    }

    print(
        f"[ambient_bots] starting: target={target_url} origin={origin} "
        f"bots={target_bots} cooldown={cooldown_s}s pool={pool_size} always_on={always_on}",
        flush=True,
    )

    async def monitor_loop():
        last_log = 0.0
        while not stop_ev.is_set():
            if always_on:
                state["active_bots"] = target_bots
            else:
                total_conns = await scrape_connections(host, port, metrics_token)
                if total_conns is not None:
                    # Subtract our own keep-alive pool connections + 1 for the /metrics scrape itself
                    own = pool.open_connections + 1
                    humans = max(0, total_conns - own)
                    state["real_humans"] = humans
                    now = time.monotonic()
                    if humans > 0:
                        state["last_human_seen"] = now
                        state["active_bots"] = max(0, target_bots - humans)
                    elif now - state["last_human_seen"] > idle_grace_s:
                        if state["active_bots"] > 0:
                            state["active_bots"] = 0
                            await pool.close_all()
            art.maybe_rotate()
            now = time.monotonic()
            if now - last_log >= 15.0:
                last_log = now
                print(
                    f"[ambient_bots] humans={state['real_humans']} active_bots={state['active_bots']} "
                    f"pool_open={pool.open_connections} 200={state['ok_200']} "
                    f"429={state['err_429']} 503={state['err_503']} err={state['err_other']}",
                    flush=True,
                )
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

    async def bot_worker(bot_id: int):
        rng = random.Random(bot_id * 7919 + 17)
        ip = f"10.255.{(bot_id // 250) % 250}.{(bot_id % 250) + 1}"
        headers = {
            "Origin": origin,
            "Content-Type": "application/json",
            "X-Forwarded-For": ip,
        }
        step = 0
        # Spread initial wakeups smoothly across one cooldown window
        await asyncio.sleep(rng.uniform(0.0, cooldown_s))
        while not stop_ev.is_set():
            if bot_id >= state["active_bots"]:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue
            x, y, color = art.next_pixel(bot_id, step)
            step += 1
            body = json.dumps({"x": x, "y": y, "color": color}).encode()
            try:
                st, _ = await pool.request("POST", "/api/pixels", headers, body)
                if st == 200:
                    state["ok_200"] += 1
                    wait_s = rng.uniform(cooldown_s, cooldown_s + 1.5)
                elif st == 429:
                    state["err_429"] += 1
                    wait_s = rng.uniform(cooldown_s + 0.5, cooldown_s + 2.0)
                elif st == 503:
                    state["err_503"] += 1
                    wait_s = rng.uniform(1.0, 3.0)
                else:
                    state["err_other"] += 1
                    wait_s = rng.uniform(2.0, 5.0)
            except Exception:
                state["err_other"] += 1
                wait_s = rng.uniform(2.0, 5.0)
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    tasks = [asyncio.create_task(monitor_loop())]
    tasks.extend(asyncio.create_task(bot_worker(i)) for i in range(target_bots))
    await stop_ev.wait()
    await asyncio.gather(*tasks, return_exceptions=True)
    await pool.close_all()


if __name__ == "__main__":
    asyncio.run(run())
