#!/usr/bin/env python3
"""
Collaborative pixel-art bot swarm + WebSocket spectator stress tester for PixelPage.

Draws a vibrant "LANES" pixel-art mural (bold banner, rainbow frame, pixel heart,
star, rocket, and geometric corner quilts) using M concurrent painter bots while N
WebSocket spectator bots verify real-time delta fan-out.

Usage:
  python3 scripts/bots.py --url http://127.0.0.1:8080 --writers 32 --viewers 50
  python3 scripts/bots.py --url https://pixelpage-production.up.railway.app --writers 1 --viewers 25 --max-pixels 5
"""

import argparse
import asyncio
import base64
import json
import os
import random
import ssl
import statistics
import struct
import time
from urllib.parse import urlparse


# 5x7 bitmap font for "LANES"
FONT_5X7 = {
    "L": [
        "10000",
        "10000",
        "10000",
        "10000",
        "10000",
        "10000",
        "11111",
    ],
    "A": [
        "01110",
        "10001",
        "10001",
        "11111",
        "10001",
        "10001",
        "10001",
    ],
    "N": [
        "10001",
        "11001",
        "10101",
        "10011",
        "10001",
        "10001",
        "10001",
    ],
    "E": [
        "11111",
        "10000",
        "10000",
        "11110",
        "10000",
        "10000",
        "11111",
    ],
    "S": [
        "01111",
        "10000",
        "10000",
        "01110",
        "00001",
        "00001",
        "11110",
    ],
}

HEART_9X8 = [
    "011000110",
    "111101111",
    "111111111",
    "111111111",
    "011111110",
    "001111100",
    "000111000",
    "000010000",
]

STAR_9X9 = [
    "000010000",
    "000111000",
    "111111111",
    "011111110",
    "001111100",
    "011101110",
    "110000011",
    "100000001",
    "000000000",
]

ROCKET_7X9 = [
    "0001000",
    "0011100",
    "0112110",
    "0111110",
    "0111110",
    "1111111",
    "1011101",
    "0030300",
    "0003000",
]


def build_mural_pixels() -> list[tuple[int, int, int]]:
    """Generate a list of (x, y, color_idx) forming a crisp pixel-art mural."""
    px: dict[tuple[int, int], int] = {}

    def put(x: int, y: int, c: int):
        if 0 <= x < 512 and 0 <= y < 512:
            px[(x, y)] = c

    # 1. Vibrant rainbow border frame (2px thick around x: 118..393, y: 150..353)
    rainbow = [6, 7, 8, 9, 12, 16, 18, 21, 24, 27]
    for t in range(2):
        x0, x1 = 118 + t, 393 - t
        y0, y1 = 150 + t, 353 - t
        for x in range(x0, x1 + 1):
            c = rainbow[(x // 10) % len(rainbow)]
            put(x, y0, c)
            put(x, y1, c)
        for y in range(y0, y1 + 1):
            c = rainbow[(y // 10) % len(rainbow)]
            put(x0, y, c)
            put(x1, y, c)

    # 3. Bold "LANES" pixel banner (scale 6x) with drop shadow
    word = "LANES"
    letter_colors = [19, 16, 12, 9, 27]  # cyan, teal, green, yellow, hot pink
    scale = 6
    start_x = 166
    start_y = 186
    for idx, ch in enumerate(word):
        glyph = FONT_5X7[ch]
        gx = start_x + idx * (6 * scale)
        fg = letter_colors[idx % len(letter_colors)]
        for row_i, row in enumerate(glyph):
            for col_i, bit in enumerate(row):
                if bit == "1":
                    for dy in range(scale):
                        for dx in range(scale):
                            # Drop shadow offset (+2, +2)
                            put(gx + col_i * scale + dx + 2, start_y + row_i * scale + dy + 2, 17)
        for row_i, row in enumerate(glyph):
            for col_i, bit in enumerate(row):
                if bit == "1":
                    for dy in range(scale):
                        for dx in range(scale):
                            put(gx + col_i * scale + dx, start_y + row_i * scale + dy, fg)

    # 4. Pixel icons beneath "LANES" (heart, star, rocket) at 4x scale
    def draw_sprite(sprite, ox, oy, sc, color_map):
        for r, row in enumerate(sprite):
            for c_i, ch in enumerate(row):
                if ch in color_map:
                    col = color_map[ch]
                    for dy in range(sc):
                        for dx in range(sc):
                            put(ox + c_i * sc + dx, oy + r * sc + dy, col)

    draw_sprite(HEART_9X8, 168, 278, 4, {"1": 6})
    draw_sprite(STAR_9X9, 238, 276, 4, {"1": 9})
    draw_sprite(ROCKET_7X9, 312, 276, 4, {"1": 0, "2": 18, "3": 7})

    # 5. Four geometric corner badges (48x48 quilt squares)
    corners = [(24, 24, 18, 19), (440, 24, 24, 25), (24, 440, 12, 13), (440, 440, 7, 9)]
    for cx, cy, c1, c2 in corners:
        for y in range(48):
            for x in range(48):
                d = max(abs(x - 24), abs(y - 24))
                if d % 6 < 3:
                    put(cx + x, cy + y, c1 if (x + y) % 2 == 0 else c2)

    items = [(x, y, c) for (x, y), c in px.items()]
    random.Random(42).shuffle(items)
    return items


async def http_request(host: str, port: int, ssl_ctx, method: str, path: str, headers: dict, body: bytes = b""):
    reader, writer = await asyncio.open_connection(host, port, ssl=ssl_ctx)
    try:
        hdr_lines = [f"{method} {path} HTTP/1.1", f"Host: {host}" + (f":{port}" if port not in (80, 443) else ""), "Connection: close"]
        for k, v in headers.items():
            hdr_lines.append(f"{k}: {v}")
        if body:
            hdr_lines.append(f"Content-Length: {len(body)}")
        writer.write(("\r\n".join(hdr_lines) + "\r\n\r\n").encode() + body)
        await writer.drain()
        raw = await reader.read()
        head, _, payload = raw.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        resp_headers = {}
        for line in head.split(b"\r\n")[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                resp_headers[k.decode(errors="replace").strip().lower()] = v.decode(errors="replace").strip()
        return status, resp_headers, payload
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def ws_spectator(vid: int, host: str, port: int, ssl_ctx, origin: str, cursor: int,
                       spoof_ip: bool, stop_ev: asyncio.Event, stats: dict):
    key = base64.b64encode(os.urandom(16)).decode()
    try:
        reader, writer = await asyncio.open_connection(host, port, ssl=ssl_ctx)
    except Exception:
        stats["ws_connect_err"] += 1
        return
    try:
        host_hdr = host if port in (80, 443) else f"{host}:{port}"
        extra = f"X-Forwarded-For: 203.0.113.{(vid % 250) + 1}\r\n" if spoof_ip else ""
        req = (
            f"GET /ws/pixels?after={cursor} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            f"Origin: {origin}\r\n"
            f"{extra}"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
        writer.write(req)
        await writer.drain()
        head = await reader.readuntil(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.1 101"):
            stats["ws_connect_err"] += 1
            return
        stats["ws_connected"] += 1
        while not stop_ev.is_set():
            try:
                hdr = await asyncio.wait_for(reader.readexactly(2), timeout=0.4)
            except asyncio.TimeoutError:
                continue
            except asyncio.IncompleteReadError:
                break
            b0, b1 = hdr[0], hdr[1]
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await reader.readexactly(8))[0]
            payload = await reader.readexactly(length) if length else b""
            if opcode == 0x8:
                break
            elif opcode == 0x9:
                mask = os.urandom(4)
                masked = bytes(payload[i] ^ mask[i % 4] for i in range(len(payload)))
                writer.write(bytes([0x8A, 0x80 | len(payload)]) + mask + masked)
                await writer.drain()
            elif opcode == 0x1:
                stats["ws_frames"] += 1
                try:
                    batch = json.loads(payload.decode())
                    if isinstance(batch, list):
                        stats["ws_deltas"] += len(batch)
                except Exception:
                    pass
    except Exception:
        stats["ws_read_err"] += 1
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def painter_worker(wid: int, queue: asyncio.Queue, host: str, port: int, ssl_ctx,
                         origin: str, spoof_ip: bool, stats: dict):
    seq = 0
    while True:
        try:
            x, y, color = queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        seq += 1
        headers = {"Origin": origin, "Content-Type": "application/json"}
        if spoof_ip:
            # Distinct simulated user IP per pixel so the bot swarm simulates thousands of users
            b2 = (wid * 13 + seq // 250) % 250
            b3 = (wid * 37 + seq) % 250 + 1
            headers["X-Forwarded-For"] = f"198.51.{b2}.{b3}"
        body = json.dumps({"x": x, "y": y, "color": color}).encode()
        t0 = time.perf_counter()
        try:
            status, _, _ = await http_request(host, port, ssl_ctx, "POST", "/api/pixels", headers, body)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            stats["latencies_ms"].append(dt_ms)
            stats["statuses"][status] = stats["statuses"].get(status, 0) + 1
        except Exception:
            stats["write_err"] += 1
        finally:
            queue.task_done()


async def main_async(args):
    parsed = urlparse(args.url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    ssl_ctx = ssl.create_default_context() if parsed.scheme == "https" else None

    status, headers, canvas = await http_request(host, port, ssl_ctx, "GET", "/api/canvas", {})
    if status != 200:
        raise SystemExit(f"GET /api/canvas failed: HTTP {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))

    pixels = build_mural_pixels()
    if args.max_pixels > 0:
        pixels = pixels[: args.max_pixels]

    print(f"Target: {origin} (canvas={len(canvas)} bytes, cursor={cursor})")
    print(f"Painting {len(pixels)} mural pixels with {args.writers} bot painters + {args.viewers} WS spectators...")

    queue: asyncio.Queue = asyncio.Queue()
    for p in pixels:
        queue.put_nowait(p)

    stop_ev = asyncio.Event()
    stats = {
        "ws_connected": 0,
        "ws_connect_err": 0,
        "ws_read_err": 0,
        "ws_frames": 0,
        "ws_deltas": 0,
        "write_err": 0,
        "statuses": {},
        "latencies_ms": [],
    }

    spectators = [
        asyncio.create_task(ws_spectator(i, host, port, ssl_ctx, origin, cursor, args.spoof_ip, stop_ev, stats))
        for i in range(args.viewers)
    ]
    await asyncio.sleep(0.5)

    t0 = time.perf_counter()
    painters = [
        asyncio.create_task(painter_worker(i, queue, host, port, ssl_ctx, origin, args.spoof_ip, stats))
        for i in range(args.writers)
    ]
    await asyncio.gather(*painters)
    elapsed = time.perf_counter() - t0
    await asyncio.sleep(0.8)  # let final WS delta frames flush
    stop_ev.set()
    await asyncio.gather(*spectators, return_exceptions=True)

    lats = sorted(stats["latencies_ms"])
    print("\n=== PixelPage Bot Swarm Report ===")
    print(f"Elapsed              : {elapsed:.2f}s")
    print(f"WS spectators        : {stats['ws_connected']} / {args.viewers} (connect_err={stats['ws_connect_err']}, read_err={stats['ws_read_err']})")
    print(f"WS frames / deltas   : {stats['ws_frames']} frames ({stats['ws_deltas']} pixel deltas delivered)")
    print(f"Write HTTP statuses  : {stats['statuses']} (net_err={stats['write_err']})")
    if lats:
        p50 = statistics.median(lats)
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        p99 = lats[min(len(lats) - 1, int(len(lats) * 0.99))]
        print(f"Write latency (ms)   : p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}  max={lats[-1]:.1f}")
        print(f"Write throughput     : {len(lats) / max(elapsed, 0.001):.1f} req/s")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage pixel-art bot swarm & WS stress tester")
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--writers", type=int, default=24)
    p.add_argument("--viewers", type=int, default=40)
    p.add_argument("--max-pixels", type=int, default=0, help="0 = paint entire mural")
    p.add_argument("--spoof-ip", action="store_true", default=True, help="Send distinct X-Forwarded-For per simulated bot")
    p.add_argument("--no-spoof-ip", dest="spoof_ip", action="store_false")
    asyncio.run(main_async(p.parse_args()))
