"""Shared standard-library client for Pixelpage's local test scripts."""

import asyncio
import base64
import json
import os
import ssl
import statistics
import struct
import time
from urllib.parse import urlparse


def endpoint(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Expected an HTTP or HTTPS URL")
    tls = ssl.create_default_context() if parsed.scheme == "https" else None
    return parsed.hostname, parsed.port or (443 if tls else 80), tls, f"{parsed.scheme}://{parsed.netloc}"


def authority(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


async def http_request(*args):
    return await asyncio.wait_for(_request(*args), 10)


async def _request(host: str, port: int, ssl_ctx, method: str, path: str, headers: dict, body: bytes = b""):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ssl_ctx), 5)
    try:
        hdr_lines = [
            f"{method} {path} HTTP/1.1",
            f"Host: {authority(host, port)}",
            "Connection: close",
        ]
        for k, v in headers.items():
            hdr_lines.append(f"{k}: {v}")
        if body:
            hdr_lines.append(f"Content-Length: {len(body)}")
        req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode() + body
        writer.write(req)
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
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
            await asyncio.wait_for(writer.wait_closed(), 1)
        except Exception:
            pass


async def ws_viewer(viewer_id: int, host: str, port: int, ssl_ctx, origin: str, cursor: int,
                    stop_ev: asyncio.Event, stats: dict, spoof_ip=True, deliveries=None):
    key = base64.b64encode(os.urandom(16)).decode()
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ssl_ctx), 5)
    except (asyncio.TimeoutError, OSError):
        stats["ws_connect_err"] += 1
        return
    try:
        viewer_ip = f"203.0.113.{(viewer_id % 250) + 1}"
        extra = f"X-Forwarded-For: {viewer_ip}\r\n" if spoof_ip else ""
        req = (
            f"GET /ws/pixels?after={cursor} HTTP/1.1\r\n"
            f"Host: {authority(host, port)}\r\n"
            f"Origin: {origin}\r\n"
            f"{extra}"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
        writer.write(req)
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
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
                length = struct.unpack("!H", await asyncio.wait_for(reader.readexactly(2), 5))[0]
            elif length == 127:
                length = struct.unpack("!Q", await asyncio.wait_for(reader.readexactly(8), 5))[0]
            if length > 4 * 1024 * 1024:
                raise ValueError("Frame too large")
            payload = await asyncio.wait_for(reader.readexactly(length), 5)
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
                now = time.perf_counter()
                batch = json.loads(payload)
                if isinstance(batch, list):
                    stats["ws_deltas"] += len(batch)
                    if deliveries is not None and len(deliveries) < 20000:
                        deliveries.extend((item[0], now) for item in batch[:20000-len(deliveries)])
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError, asyncio.LimitOverrunError):
        stats["ws_read_err"] += 1
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 1)
        except Exception:
            pass


def new_stats():
    return {
        "ws_connected": 0,
        "ws_connect_err": 0,
        "ws_read_err": 0,
        "ws_frames": 0,
        "ws_deltas": 0,
        "write_err": 0,
        "statuses": {},
        "latencies_ms": [],
    }


async def post_pixel(host, port, tls, headers, body, stats, commit_times=None):
    start = time.perf_counter()
    try:
        status, _, data = await http_request(host, port, tls, "POST", "/api/pixels", headers, body)
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        stats["write_err"] += 1
        return
    end = time.perf_counter()
    stats["latencies_ms"].append((end - start) * 1000)
    stats["statuses"][status] = stats["statuses"].get(status, 0) + 1
    if status == 200 and commit_times is not None:
        commit_times[json.loads(data)["event_id"]] = end


def report(stats, viewers, elapsed):
    lats = sorted(stats["latencies_ms"])
    print(f"WS viewers connected : {stats['ws_connected']} / {viewers} (connect_err={stats['ws_connect_err']}, read_err={stats['ws_read_err']})")
    print(f"WS frames received   : {stats['ws_frames']} ({stats['ws_deltas']} pixel deltas delivered)")
    print(f"Write HTTP statuses  : {stats['statuses']} (net_err={stats['write_err']})")
    if lats:
        p50 = statistics.median(lats)
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        p99 = lats[min(len(lats) - 1, int(len(lats) * 0.99))]
        print(f"Write latency (ms)   : p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}  max={lats[-1]:.1f}")
        print(f"Write throughput     : {len(lats) / max(elapsed, 0.001):.1f} req/s")
