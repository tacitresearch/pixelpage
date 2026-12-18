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
import json
import random
import time

from pixel_client import (
    endpoint,
    http_request,
    new_stats,
    post_pixel,
    report,
    ws_viewer,
)

# 5x7 bitmap font for "LANES"
FONT_5X7 = {
    "L": ['10000', '10000', '10000', '10000', '10000', '10000', '11111'],
    "A": ['01110', '10001', '10001', '11111', '10001', '10001', '10001'],
    "N": ['10001', '11001', '10101', '10011', '10001', '10001', '10001'],
    "E": ['11111', '10000', '10000', '11110', '10000', '10000', '11111'],
    "S": ['01111', '10000', '10000', '01110', '00001', '00001', '11110'],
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

    def draw_sprite(sprite, ox, oy, sc, color_map):
        for r, row in enumerate(sprite):
            for c_i, ch in enumerate(row):
                if ch in color_map:
                    col = color_map[ch]
                    for dy in range(sc):
                        for dx in range(sc):
                            put(ox + c_i * sc + dx, oy + r * sc + dy, col)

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
        draw_sprite(glyph, gx + 2, start_y + 2, scale, {"1": 17})
        draw_sprite(glyph, gx, start_y, scale, {"1": fg})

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


async def painter_worker(wid: int, pixels, host: str, port: int, ssl_ctx,
                         origin: str, spoof_ip: bool, stats: dict):
    for seq, (x, y, color) in enumerate(pixels, 1):
        headers = {"Origin": origin, "Content-Type": "application/json"}
        if spoof_ip:
            # Distinct simulated user IP per pixel so the bot swarm simulates thousands of users
            b2 = (wid * 13 + seq // 250) % 250
            b3 = (wid * 37 + seq) % 250 + 1
            headers["X-Forwarded-For"] = f"198.51.{b2}.{b3}"
        body = json.dumps({"x": x, "y": y, "color": color}).encode()
        await post_pixel(host, port, ssl_ctx, headers, body, stats)


async def main_async(args):
    host, port, ssl_ctx, origin = endpoint(args.url)

    status, headers, canvas = await http_request(host, port, ssl_ctx, "GET", "/api/canvas", {})
    if status != 200:
        raise SystemExit(f"GET /api/canvas failed: HTTP {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))

    pixels = build_mural_pixels()
    if args.max_pixels > 0:
        pixels = pixels[: args.max_pixels]

    print(f"Target: {origin} (canvas={len(canvas)} bytes, cursor={cursor})")
    print(f"Painting {len(pixels)} mural pixels with {args.writers} bot painters + {args.viewers} WS spectators...")

    # Each painter takes the next pixel before its first await.
    remaining = iter(pixels)
    stop_ev = asyncio.Event()
    stats = new_stats()

    spectators = [
        asyncio.create_task(ws_viewer(i, host, port, ssl_ctx, origin, cursor, stop_ev, stats, args.spoof_ip))
        for i in range(args.viewers)
    ]
    await asyncio.sleep(0.5)

    t0 = time.perf_counter()
    painters = [
        asyncio.create_task(painter_worker(i, remaining, host, port, ssl_ctx, origin, args.spoof_ip, stats))
        for i in range(args.writers)
    ]
    await asyncio.gather(*painters)
    elapsed = time.perf_counter() - t0
    await asyncio.sleep(0.8)  # let final WS delta frames flush
    stop_ev.set()
    await asyncio.gather(*spectators)

    print("\n=== PixelPage Bot Swarm Report ===")
    print(f"Elapsed              : {elapsed:.2f}s")
    report(stats, args.viewers, elapsed)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage pixel-art bot swarm & WS stress tester")
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--writers", type=int, default=24)
    p.add_argument("--viewers", type=int, default=40)
    p.add_argument("--max-pixels", type=int, default=0, help="0 = paint entire mural")
    p.add_argument("--spoof-ip", action="store_true", default=True, help="Send distinct X-Forwarded-For per simulated bot")
    p.add_argument("--no-spoof-ip", dest="spoof_ip", action="store_false")
    asyncio.run(main_async(p.parse_args()))
