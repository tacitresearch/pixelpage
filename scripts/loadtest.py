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
import base64
import json
import os
import random
import statistics
import struct
import time
from urllib.parse import urlparse


async def http_request(host: str, port: int, ssl_ctx, method: str, path: str, headers: dict, body: bytes = b""):
    reader, writer = await asyncio.open_connection(host, port, ssl=ssl_ctx)
    try:
        hdr_lines = [
            f"{method} {path} HTTP/1.1",
            f"Host: {host}" + (f":{port}" if port not in (80, 443) else ""),
            "Connection: close",
        ]
        for k, v in headers.items():
            hdr_lines.append(f"{k}: {v}")
        if body:
            hdr_lines.append(f"Content-Length: {len(body)}")
        req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode() + body
        writer.write(req)
        await writer.drain()
        head = await reader.readuntil(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        resp_headers = {}
        for line in head.split(b"\r\n")[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                resp_headers[k.decode(errors="replace").strip().lower()] = v.decode(errors="replace").strip()
        if "content-length" in resp_headers:
            payload = await reader.readexactly(int(resp_headers["content-length"]))
        else:
            payload = await reader.read()
        return status, resp_headers, payload
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def ws_viewer(viewer_id: int, host: str, port: int, ssl_ctx, origin: str, cursor: int,
                    stop_ev: asyncio.Event, stats: dict):
    key = base64.b64encode(os.urandom(16)).decode()
    try:
        reader, writer = await asyncio.open_connection(host, port, ssl=ssl_ctx)
    except Exception:
        stats["ws_connect_err"] += 1
        return
    try:
        viewer_ip = f"203.0.113.{(viewer_id % 250) + 1}"
        req = (
            f"GET /ws/pixels?after={cursor} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Origin: {origin}\r\n"
            f"X-Forwarded-For: {viewer_ip}\r\n"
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
                hdr = await asyncio.wait_for(reader.readexactly(2), timeout=0.5)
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
            if opcode == 0x8:  # close
                break
            elif opcode == 0x9:  # ping -> pong (masked per RFC 6455 client rule)
                mask = os.urandom(4)
                masked = bytes(payload[i] ^ mask[i % 4] for i in range(len(payload)))
                pong = bytes([0x8A, 0x80 | len(payload)]) + mask + masked
                writer.write(pong)
                await writer.drain()
            elif opcode == 0x1:  # text delta batch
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
        t0 = time.perf_counter()
        try:
            status, _, _ = await http_request(
                host, port, ssl_ctx, "POST", "/api/pixels",
                {"Origin": origin, "Content-Type": "application/json", "X-Forwarded-For": fake_ip},
                body,
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            stats["latencies_ms"].append(dt_ms)
            stats["statuses"][status] = stats["statuses"].get(status, 0) + 1
        except Exception:
            stats["write_err"] += 1
        await asyncio.sleep(0.05)


async def main_async(args):
    parsed = urlparse(args.url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    ssl_ctx = True if parsed.scheme == "https" else None

    status, headers, canvas = await http_request(host, port, ssl_ctx, "GET", "/api/canvas", {})
    if status != 200:
        raise SystemExit(f"GET /api/canvas failed with HTTP {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))
    print(f"Connected to {origin} (canvas={len(canvas)} bytes, cursor={cursor})")
    print(f"Launching {args.viewers} WS viewers + {args.writers} writers for {args.duration}s (hotspot={args.hotspot})...")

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

    tasks = []
    for i in range(args.viewers):
        tasks.append(asyncio.create_task(ws_viewer(i, host, port, ssl_ctx, origin, cursor, stop_ev, stats)))
    await asyncio.sleep(0.5)
    for i in range(args.writers):
        tasks.append(asyncio.create_task(pixel_writer(i, host, port, ssl_ctx, origin, args.hotspot, stop_ev, stats)))

    await asyncio.sleep(args.duration)
    stop_ev.set()
    await asyncio.gather(*tasks, return_exceptions=True)

    lats = sorted(stats["latencies_ms"])
    print("\n=== PixelPage Stress-Test Report ===")
    print(f"WS viewers connected : {stats['ws_connected']} / {args.viewers} (connect_err={stats['ws_connect_err']}, read_err={stats['ws_read_err']})")
    print(f"WS frames received   : {stats['ws_frames']} ({stats['ws_deltas']} pixel deltas delivered)")
    print(f"Write HTTP statuses  : {stats['statuses']} (net_err={stats['write_err']})")
    if lats:
        p50 = statistics.median(lats)
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        p99 = lats[min(len(lats) - 1, int(len(lats) * 0.99))]
        print(f"Write latency (ms)   : p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}  max={lats[-1]:.1f}")
        print(f"Write throughput     : {len(lats) / args.duration:.1f} req/s")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage WebSocket & write stress-test harness")
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--viewers", type=int, default=50)
    p.add_argument("--writers", type=int, default=10)
    p.add_argument("--duration", type=int, default=10)
    p.add_argument("--hotspot", action="store_true", help="Target a single 16x16 chunk to stress SERIALIZABLE retries")
    asyncio.run(main_async(p.parse_args()))
