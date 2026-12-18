#!/usr/bin/env python3
"""
Zero-dependency asyncio stress-test harness for PixelPage (Lean on Lanes).

Simulates N concurrent WebSocket viewers on `/ws/pixels` and M concurrent pixel
writers hitting `POST /api/pixels` (with simulated distinct X-Forwarded-For IPs
when testing against a server with PIXELPAGE_TRUSTED_CIDRS enabled, or hot-spot
chunk contention testing).

Usage:
  python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 50 --writers 10 --duration 15
  python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 200 --writers 20 --hotspot
"""

import argparse
import asyncio
import json
import random

from pixel_client import (
    endpoint,
    http_request,
    new_stats,
    post_pixel,
    report,
    ws_viewer,
)


async def pixel_writer(writer_id: int, host: str, port: int, ssl_ctx, origin: str,
                       hotspot: bool, stop_ev: asyncio.Event, stats: dict):
    rng = random.Random(writer_id + 1337)
    seq = 0
    while not stop_ev.is_set():
        seq += 1
        x = rng.randint(0, 15) if hotspot else rng.randint(0, 511)
        y = rng.randint(0, 15) if hotspot else rng.randint(0, 511)
        color = rng.randint(0, 31)
        fake_ip = f"198.51.{(writer_id + seq) % 250}.{(writer_id * 7 + seq) % 250 + 1}"
        body = json.dumps({"x": x, "y": y, "color": color}).encode()
        headers = {"Origin": origin, "Content-Type": "application/json", "X-Forwarded-For": fake_ip}
        await post_pixel(host, port, ssl_ctx, headers, body, stats)
        await asyncio.sleep(0.05)


async def main_async(args):
    host, port, ssl_ctx, origin = endpoint(args.url)

    status, headers, canvas = await http_request(host, port, ssl_ctx, "GET", "/api/canvas", {})
    if status != 200:
        raise SystemExit(f"GET /api/canvas failed with HTTP {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))
    print(f"Connected to {origin} (canvas={len(canvas)} bytes, cursor={cursor})")
    print(f"Launching {args.viewers} WS viewers + {args.writers} writers for {args.duration}s (hotspot={args.hotspot})...")

    stop_ev = asyncio.Event()
    stats = new_stats()

    tasks = []
    for i in range(args.viewers):
        tasks.append(asyncio.create_task(ws_viewer(i, host, port, ssl_ctx, origin, cursor, stop_ev, stats)))
    await asyncio.sleep(0.5)
    for i in range(args.writers):
        tasks.append(asyncio.create_task(pixel_writer(i, host, port, ssl_ctx, origin, args.hotspot, stop_ev, stats)))

    await asyncio.sleep(args.duration)
    stop_ev.set()
    await asyncio.gather(*tasks)

    print("\n=== PixelPage Stress-Test Report ===")
    report(stats, args.viewers, args.duration)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage WebSocket & write stress-test harness")
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--viewers", type=int, default=50)
    p.add_argument("--writers", type=int, default=10)
    p.add_argument("--duration", type=int, default=10)
    p.add_argument("--hotspot", action="store_true", help="Target a single 16x16 chunk to stress SERIALIZABLE retries")
    asyncio.run(main_async(p.parse_args()))
