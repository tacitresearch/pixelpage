#!/usr/bin/env python3
"""
Quantitative contention & WebSocket fan-out benchmark suite for PixelPage (Lean on Lanes).

Measures:
  - Spread writes (1,024 chunks) vs. 4-chunk territory war vs. 1-chunk hot-spot contention
  - PostgreSQL SERIALIZABLE conflict rate & retry amplification via Lanes `/metrics`
  - WebSocket `Http.Endpoint.ws` fan-out scaling (0, 25, 100, 250 concurrent viewers)
  - End-to-end delta delivery latency (HTTP 200 commit -> WS frame receipt)
  - Server RSS memory usage

Outputs both a human-readable summary table and JSON (`--json-out`).
"""

import argparse
import asyncio
import base64
import json
import os
import random
import re
import statistics
import struct
import time
from urllib.parse import urlparse


async def http_request(host: str, port: int, method: str, path: str, headers: dict, body: bytes = b""):
    reader, writer = await asyncio.open_connection(host, port)
    try:
        hdr_lines = [f"{method} {path} HTTP/1.1", f"Host: {host}:{port}", "Connection: close"]
        for k, v in headers.items():
            hdr_lines.append(f"{k}: {v}")
        if body:
            hdr_lines.append(f"Content-Length: {len(body)}")
        writer.write(("\r\n".join(hdr_lines) + "\r\n\r\n").encode() + body)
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


def parse_prometheus_metrics(text: str) -> dict:
    """Sum key Lanes store counters across labels."""
    totals = {
        "store_calls": 0,
        "store_attempts": 0,
        "store_conflicts": 0,
        "ended_ok": 0,
        "ended_abort": 0,
        "ended_conflict": 0,
        "ended_failed": 0,
        "place_calls": 0,
        "place_attempts": 0,
        "place_conflicts": 0,
    }
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r'^([a-zA-Z0-9_]+)(?:\{([^}]*)\})?\s+([0-9eE.+-]+)$', line)
        if not m:
            continue
        name, labels_str, val_str = m.groups()
        val = int(float(val_str))
        labels = dict(re.findall(r'([a-zA-Z0-9_]+)="([^"]*)"', labels_str or ""))
        kind = labels.get("kind", "")
        if name == "lanes_store_calls_total":
            totals["store_calls"] += val
            if "placePixel" in kind:
                totals["place_calls"] += val
        elif name == "lanes_store_attempts_total":
            totals["store_attempts"] += val
            if "placePixel" in kind:
                totals["place_attempts"] += val
        elif name == "lanes_store_conflicts_total":
            totals["store_conflicts"] += val
            if "placePixel" in kind:
                totals["place_conflicts"] += val
        elif name == "lanes_store_calls_ended_total":
            outcome = labels.get("outcome", "")
            if outcome == "ok":
                totals["ended_ok"] += val
            elif outcome == "abort":
                totals["ended_abort"] += val
            elif outcome == "conflict":
                totals["ended_conflict"] += val
            elif outcome in ("failed", "unknown"):
                totals["ended_failed"] += val
    return totals


def get_rss_mb(pid: int | None) -> float | None:
    if not pid:
        return None
    try:
        with open(f"/proc/{pid}/status", "r") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 1)
    except Exception:
        return None
    return None


async def scrape_metrics(host: str, port: int) -> dict:
    status, _, body = await http_request(host, port, "GET", "/metrics", {})
    if status != 200:
        return {}
    return parse_prometheus_metrics(body.decode(errors="replace"))


async def ws_viewer(vid: int, host: str, port: int, origin: str, cursor: int,
                    stop_ev: asyncio.Event, commit_times: dict, stats: dict):
    key = base64.b64encode(os.urandom(16)).decode()
    try:
        reader, writer = await asyncio.open_connection(host, port)
    except Exception:
        stats["ws_connect_err"] += 1
        return
    try:
        ip = f"203.0.{10 + (vid // 250)}.{(vid % 250) + 1}"
        req = (
            f"GET /ws/pixels?after={cursor} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Origin: {origin}\r\n"
            f"X-Forwarded-For: {ip}\r\n"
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
                hdr = await asyncio.wait_for(reader.readexactly(2), timeout=0.3)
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
            now = time.perf_counter()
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
                        for item in batch:
                            eid = item[0]
                            t_commit = commit_times.get(eid)
                            if t_commit is not None and len(stats["fanout_ms"]) < 20000:
                                stats["fanout_ms"].append(max(0.0, (now - t_commit) * 1000.0))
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


async def writer_worker(wid: int, host: str, port: int, origin: str, max_coord: int,
                        stop_ev: asyncio.Event, commit_times: dict, stats: dict):
    rng = random.Random(wid * 997 + 42)
    seq = 0
    while not stop_ev.is_set():
        seq += 1
        x = rng.randint(0, max_coord)
        y = rng.randint(0, max_coord)
        color = rng.randint(0, 31)
        b2 = (wid * 7 + (seq // 250)) % 250
        b3 = (wid * 19 + seq) % 250 + 1
        ip = f"198.51.{b2}.{b3}"
        body = json.dumps({"x": x, "y": y, "color": color}).encode()
        t0 = time.perf_counter()
        try:
            status, _, payload = await http_request(
                host, port, "POST", "/api/pixels",
                {"Origin": origin, "Content-Type": "application/json", "X-Forwarded-For": ip},
                body,
            )
            t1 = time.perf_counter()
            stats["latencies_ms"].append((t1 - t0) * 1000.0)
            stats["statuses"][status] = stats["statuses"].get(status, 0) + 1
            if status == 200:
                try:
                    eid = json.loads(payload.decode()).get("event_id")
                    if eid is not None:
                        commit_times[eid] = t1
                except Exception:
                    pass
        except Exception:
            stats["write_err"] += 1


async def run_scenario(name: str, host: str, port: int, origin: str, pid: int | None,
                       writers: int, viewers: int, max_coord: int, duration: int) -> dict:
    status, headers, _ = await http_request(host, port, "GET", "/api/canvas", {})
    if status != 200:
        raise RuntimeError(f"GET /api/canvas failed with {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))

    m_before = await scrape_metrics(host, port)
    stop_ev = asyncio.Event()
    commit_times: dict[int, float] = {}
    stats = {
        "ws_connected": 0,
        "ws_connect_err": 0,
        "ws_read_err": 0,
        "ws_frames": 0,
        "ws_deltas": 0,
        "write_err": 0,
        "statuses": {},
        "latencies_ms": [],
        "fanout_ms": [],
    }

    viewer_tasks = [
        asyncio.create_task(ws_viewer(i, host, port, origin, cursor, stop_ev, commit_times, stats))
        for i in range(viewers)
    ]
    if viewers > 0:
        await asyncio.sleep(min(2.0, 0.3 + viewers * 0.005))

    t_start = time.perf_counter()
    writer_tasks = [
        asyncio.create_task(writer_worker(i, host, port, origin, max_coord, stop_ev, commit_times, stats))
        for i in range(writers)
    ]
    await asyncio.sleep(duration)
    stop_ev.set()
    await asyncio.gather(*writer_tasks, return_exceptions=True)
    elapsed = time.perf_counter() - t_start
    await asyncio.sleep(0.4)
    await asyncio.gather(*viewer_tasks, return_exceptions=True)

    m_after = await scrape_metrics(host, port)
    m_delta = {k: m_after.get(k, 0) - m_before.get(k, 0) for k in m_after}

    lats = sorted(stats["latencies_ms"])
    fan = sorted(stats["fanout_ms"])
    ok_200 = stats["statuses"].get(200, 0)
    place_calls = max(1, m_delta.get("place_calls", 0))
    place_attempts = m_delta.get("place_attempts", 0)
    place_conflicts = m_delta.get("place_conflicts", 0)

    result = {
        "name": name,
        "writers": writers,
        "viewers": viewers,
        "chunks_targeted": ((max_coord // 16) + 1) ** 2,
        "duration_s": round(elapsed, 2),
        "writes_200": ok_200,
        "statuses": stats["statuses"],
        "write_err": stats["write_err"],
        "throughput_rps": round(ok_200 / max(elapsed, 0.001), 1),
        "p50_ms": round(statistics.median(lats), 1) if lats else 0.0,
        "p95_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 1) if lats else 0.0,
        "p99_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.99))], 1) if lats else 0.0,
        "ws_connected": stats["ws_connected"],
        "ws_connect_err": stats["ws_connect_err"],
        "ws_deltas": stats["ws_deltas"],
        "fanout_p50_ms": round(statistics.median(fan), 1) if fan else None,
        "fanout_p95_ms": round(fan[min(len(fan) - 1, int(len(fan) * 0.95))], 1) if fan else None,
        "pg_place_calls": m_delta.get("place_calls", 0),
        "pg_place_attempts": place_attempts,
        "pg_place_conflicts": place_conflicts,
        "retry_factor": round(place_attempts / place_calls, 2) if m_delta.get("place_calls", 0) else 1.0,
        "exhausted_conflicts": m_delta.get("ended_conflict", 0),
        "total_store_calls": m_delta.get("store_calls", 0),
        "rss_mb": get_rss_mb(pid),
    }
    print(
        f"[{name}] {result['throughput_rps']:6.1f} wr/s | p50={result['p50_ms']:5.1f}ms p99={result['p99_ms']:6.1f}ms | "
        f"conflicts={place_conflicts} ({result['retry_factor']:.2f}x attempts, exhausted={result['exhausted_conflicts']}) | "
        f"WS={result['ws_connected']}/{viewers} fanout_p50={result['fanout_p50_ms']}ms | RSS={result['rss_mb']}MB",
        flush=True,
    )
    return result


async def main_async(args):
    parsed = urlparse(args.url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8080
    origin = f"{parsed.scheme}://{parsed.netloc}"

    scenarios = [
        ("S1: Spread (1024 chunks, 0 WS)", 32, 0, 511, args.duration),
        ("S2: Territory War (4 chunks, 0 WS)", 32, 0, 31, args.duration),
        ("S3: Hot-Spot (1 chunk, 0 WS)", 32, 0, 15, args.duration),
        ("S4: Spread + 25 WS Viewers", 16, 25, 511, args.duration),
        ("S5: Spread + 100 WS Viewers", 16, 100, 511, args.duration),
        ("S6: Spread + 250 WS Viewers", 16, 250, 511, args.duration),
    ]

    results = []
    for name, writers, viewers, max_coord, dur in scenarios:
        res = await run_scenario(name, host, port, origin, args.pid, writers, viewers, max_coord, dur)
        results.append(res)
        await asyncio.sleep(1.0)

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(results, f, indent=2)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage PostgreSQL contention & WS fan-out benchmark")
    p.add_argument("--url", default="http://127.0.0.1:18090")
    p.add_argument("--pid", type=int, default=None, help="PID of pixelpage server for RSS tracking")
    p.add_argument("--duration", type=int, default=8, help="Seconds per scenario")
    p.add_argument("--json-out", default="", help="Optional path to write JSON results")
    asyncio.run(main_async(p.parse_args()))
