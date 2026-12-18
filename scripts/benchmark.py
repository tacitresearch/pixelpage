#!/usr/bin/env python3
"""
Quantitative contention & WebSocket fan-out benchmark suite for PixelPage (Lean on Lanes).

Measures:
  - Spread writes (512×512) vs. 32×32 territory war vs. 16×16 hot-spot contention
  - PostgreSQL SERIALIZABLE conflict rate & retry amplification via Lanes `/metrics`
  - WebSocket `Http.Endpoint.ws` fan-out scaling (0, 25, 100, 250 concurrent viewers)
  - End-to-end delta delivery latency (HTTP 200 commit -> WS frame receipt)
  - Server RSS memory usage

Outputs both a human-readable summary table and JSON (`--json-out`).
"""

import argparse
import asyncio
import json
import random
import re
import statistics
import time

from pixel_client import endpoint, http_request, new_stats, post_pixel, ws_viewer


def parse_prometheus_metrics(text: str) -> dict:
    """Sum key Lanes store counters across labels."""
    totals = dict.fromkeys(("store_calls", "place_calls", "place_attempts", "place_conflicts", "ended_conflict"), 0)
    for line in text.splitlines():
        match = re.fullmatch(r'lanes_store_(calls|attempts|conflicts|calls_ended)_total(?:\{(.*)\})?\s+([0-9eE.+-]+)', line.strip())
        if not match:
            continue
        metric, labels, raw = match.groups()
        value = int(float(raw))
        labels = dict(re.findall(r'(\w+)="([^"]*)"', labels or ""))
        if metric == "calls_ended":
            if labels.get("outcome") == "conflict":
                totals["ended_conflict"] += value
        else:
            if metric == "calls":
                totals["store_calls"] += value
            if "placePixel" in labels.get("kind", ""):
                totals[f"place_{metric}"] += value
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


async def scrape_metrics(host: str, port: int, ssl_ctx) -> dict:
    status, _, body = await http_request(host, port, ssl_ctx, "GET", "/metrics", {})
    if status != 200:
        return {}
    return parse_prometheus_metrics(body.decode(errors="replace"))


async def writer_worker(wid: int, host: str, port: int, ssl_ctx, origin: str, max_coord: int,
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
        headers = {"Origin": origin, "Content-Type": "application/json", "X-Forwarded-For": ip}
        await post_pixel(host, port, ssl_ctx, headers, body, stats, commit_times)


async def run_scenario(name: str, host: str, port: int, ssl_ctx, origin: str, pid: int | None,
                       writers: int, viewers: int, max_coord: int, duration: int) -> dict:
    status, headers, _ = await http_request(host, port, ssl_ctx, "GET", "/api/canvas", {})
    if status != 200:
        raise RuntimeError(f"GET /api/canvas failed with {status}")
    cursor = int(headers.get("x-pixelpage-cursor", "0"))

    m_before = await scrape_metrics(host, port, ssl_ctx)
    stop_ev = asyncio.Event()
    commit_times: dict[int, float] = {}
    stats = new_stats()
    deliveries = []

    viewer_tasks = [
        asyncio.create_task(ws_viewer(i, host, port, ssl_ctx, origin, cursor, stop_ev, stats, deliveries=deliveries))
        for i in range(viewers)
    ]
    if viewers > 0:
        await asyncio.sleep(min(2.0, 0.3 + viewers * 0.005))

    t_start = time.perf_counter()
    writer_tasks = [
        asyncio.create_task(writer_worker(i, host, port, ssl_ctx, origin, max_coord, stop_ev, commit_times, stats))
        for i in range(writers)
    ]
    await asyncio.sleep(duration)
    stop_ev.set()
    await asyncio.gather(*writer_tasks)
    elapsed = time.perf_counter() - t_start
    await asyncio.gather(*viewer_tasks)

    m_after = await scrape_metrics(host, port, ssl_ctx)
    m_delta = {k: m_after[k] - m_before[k] for k in m_before.keys() & m_after.keys()}
    if not m_delta:
        print("Store metrics unavailable. Skipping database counters.")

    lats = sorted(stats["latencies_ms"])
    # A broadcast can beat the POST acknowledgment. It had zero remaining delivery delay.
    fan = sorted(max(0, (received - commit_times[eid]) * 1000)
                 for eid, received in deliveries if eid in commit_times)
    ok_200 = stats["statuses"].get(200, 0)
    place_calls = max(1, m_delta.get("place_calls", 0))
    place_attempts = m_delta.get("place_attempts", 0)
    place_conflicts = m_delta.get("place_conflicts", 0)

    result = {
        "name": name,
        "writers": writers,
        "viewers": viewers,
        "chunks_targeted": ((max_coord // 16) + 1) ** 2,  # legacy 16×16 comparison grid
        "pixels_targeted": (max_coord + 1) ** 2,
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
        "ws_read_err": stats["ws_read_err"],
        "metrics_available": bool(m_delta),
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
    delay = f"{result['fanout_p50_ms']}ms" if fan else "n/a"
    rss = f"{result['rss_mb']}MB" if result['rss_mb'] is not None else "n/a"
    print(
        f"[{name}] {result['throughput_rps']:6.1f} wr/s | p50={result['p50_ms']:5.1f}ms p99={result['p99_ms']:6.1f}ms | "
        f"conflicts={place_conflicts} ({result['retry_factor']:.2f}x attempts, exhausted={result['exhausted_conflicts']}) | "
        f"WS={result['ws_connected']}/{viewers} fanout_p50={delay} | RSS={rss}",
        flush=True,
    )
    return result


async def main_async(args):
    host, port, ssl_ctx, origin = endpoint(args.url)

    scenarios = [
        ("S1: Spread (512×512, 0 WS)", 32, 0, 511, args.duration),
        ("S2: Territory War (32×32, 0 WS)", 32, 0, 31, args.duration),
        ("S3: Hot-Spot (16×16, 0 WS)", 32, 0, 15, args.duration),
        ("S4: Spread + 25 WS Viewers", 16, 25, 511, args.duration),
        ("S5: Spread + 100 WS Viewers", 16, 100, 511, args.duration),
        ("S6: Spread + 250 WS Viewers", 16, 250, 511, args.duration),
    ]

    results = []
    for name, writers, viewers, max_coord, dur in scenarios:
        res = await run_scenario(name, host, port, ssl_ctx, origin, args.pid, writers, viewers, max_coord, dur)
        results.append(res)
        await asyncio.sleep(1.0)

    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PixelPage PostgreSQL contention & WS fan-out benchmark")
    p.add_argument("--url", default="http://127.0.0.1:18090")
    p.add_argument("--pid", type=int, default=None, help="PID of pixelpage server for RSS tracking")
    p.add_argument("--duration", type=int, default=8, help="Seconds per scenario")
    p.add_argument("--json-out", default="", help="Optional path to write JSON results")
    args = p.parse_args()
    results = asyncio.run(main_async(args))
    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(results, f, indent=2)
