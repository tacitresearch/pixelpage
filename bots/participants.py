"""One browser-like participant per WebSocket. The server enforces the cooldown."""
import argparse
import asyncio
import json
import random
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from ipaddress import IPv6Address

import aiohttp


def identity(index):
    # Permute each block of addresses to spread adjacent joiners across keys.
    # 28711 is coprime to 62500, so no two actors share an IPv4 address or IPv6 /64.
    block, offset = divmod(index, 62500)
    index = block * 62500 + offset * 28711 % 62500
    if index < 62500:
        return f"10.255.{index // 250}.{index % 250 + 1}"
    return str(IPv6Address((0xfd00 << 112) + ((index - 62500) << 64) + 1))


class Admissions:
    """Stagger new sessions and retries. Give the service time to drain after a refusal."""

    def __init__(self, spacing):
        self.spacing = spacing
        self.next_at = 0
        self.recover_until = 0
        self.lock = asyncio.Lock()

    def overload(self):
        now = time.monotonic()
        self.next_at = max(self.next_at, now + 5)
        self.recover_until = now + 30

    async def join(self):
        async with self.lock:
            while (delay := self.next_at - time.monotonic()) > 0:
                await asyncio.sleep(delay)
            now = time.monotonic()
            self.next_at = now + self.spacing * (8 if now < self.recover_until else 1)


class Results:
    def __init__(self):
        self.connected = self.peak = self.deliveries = self.inflight = 0
        self.errors = Counter()
        self.statuses = Counter()
        self.writers = set()
        self.latencies = Counter()

    def report(self):
        return dict(connected=self.connected, peak=self.peak, deliveries=self.deliveries,
                    in_flight=self.inflight, writers=len(self.writers),
                    statuses=dict(self.statuses), errors=dict(self.errors))


async def participant(client, index, ramp_delay, cooldown, choose, results, admissions=None, placed=None):
    """Subscribe, download the shared canvas, poll stats and place pixels independently of other clients."""
    headers = {"X-Forwarded-For": identity(index)}
    await asyncio.sleep(ramp_delay)
    next_write = 0

    async def interact():
        nonlocal next_write
        next_stats = 0
        while True:
            now = time.monotonic()
            if now >= next_stats:
                # Stats are optional in the browser. A failed poll must not restart
                # a healthy stream and trigger another 256 KiB canvas download.
                try:
                    async with client.get("/api/stats", headers=headers, timeout=4) as res:
                        res.raise_for_status()
                        await res.json()
                except (aiohttp.ClientError, OSError, ValueError):
                    results.errors["stats"] += 1
                next_stats = time.monotonic() + 4
            if now >= next_write:
                pixel = choose()
                if pixel is None:
                    next_write = now + random.uniform(.5, 1.5)
                else:
                    x, y, color = pixel
                    results.inflight += 1
                    delay = cooldown
                    start = time.monotonic()
                    try:
                        async with client.post("/api/pixels", headers=headers, allow_redirects=False,
                                               json={"x": x, "y": y, "color": color}) as response:
                            results.statuses[response.status] += 1
                            if response.status == 200:
                                if placed is not None:
                                    placed(index)
                                event = await response.json()
                                delay = max(delay, event["cooldown_ms"] / 1000 + .25)
                                results.writers.add(index)
                                results.latencies[round((time.monotonic() - start) * 1000)] += 1
                            else:
                                if response.status == 503 and admissions:
                                    admissions.overload()
                                await response.read()
                                delay = max(1, float(response.headers.get("Retry-After", 1)))
                    except (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError):
                        results.errors["placement"] += 1
                    finally:
                        results.inflight -= 1
                        next_write = time.monotonic() + delay + random.uniform(.05, .5)
            await asyncio.sleep(max(0, min(next_write, next_stats) - time.monotonic()))

    async def listen(ws):
        async for message in ws:
            if message.type != aiohttp.WSMsgType.TEXT:
                break
            # The mirror decodes and applies every [x,y,color]. Other sockets
            # count the numeric triples without building thousands of identical lists.
            if not message.data.startswith("["):
                break  # resync
            results.deliveries += message.data.count("[") - 1

    backoff = 2
    while True:
        if admissions:
            await admissions.join()
        started = time.monotonic()
        try:
            async with client.ws_connect("/ws/pixels?stream=1", headers=headers) as ws:
                async with client.get("/api/canvas", headers=headers) as res:
                    res.raise_for_status()
                    if len(await res.read()) != 512 * 512:
                        raise ValueError("truncated snapshot")
                async with client.get("/api/cooldown", headers=headers) as res:
                    res.raise_for_status()
                    remaining = (await res.json())["remaining_ms"]
                    next_write = max(next_write, time.monotonic() + remaining / 1000)
                results.connected += 1
                results.peak = max(results.peak, results.connected)
                tasks = [asyncio.create_task(listen(ws)), asyncio.create_task(interact())]
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    results.errors["stream_closed"] += 1
                finally:
                    results.connected -= 1
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError) as exc:
            results.errors[type(exc).__name__] += 1
            if admissions:
                admissions.overload()
        if time.monotonic() - started > 30:
            backoff = 2
        await asyncio.sleep(random.uniform(backoff / 2, backoff))
        backoff = min(60, backoff * 2)


async def benchmark(args, shard):
    """Exercise a disposable local Pixelpage instance with disjoint actor identities."""
    results = Results()
    ids = range(shard, args.people, args.processes)
    origin = f"http://127.0.0.1:{args.port}"
    rng = random.Random(shard)

    def choose():
        side = 16 if args.hotspot else 512
        return rng.randrange(side), rng.randrange(side), rng.randrange(32)

    connector = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(base_url=origin, connector=connector, headers={"Origin": origin},
                                     timeout=aiohttp.ClientTimeout(total=30)) as client:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(participant(client, i, args.ramp * i / args.people, 0,
                                                   choose, results)) for i in ids]
            await asyncio.sleep(args.ramp)
            before = results.statuses[200]
            minimum = results.connected
            start = time.monotonic()
            lag = 0
            while (left := start + args.duration - time.monotonic()) > 0:
                deadline = min(start + args.duration, time.monotonic() + 1)
                await asyncio.sleep(min(1, left))
                lag = max(lag, time.monotonic() - deadline)
                minimum = min(minimum, results.connected)
            elapsed = time.monotonic() - start
            report = results.report()
            report.update(minimum=minimum, steady_writes=results.statuses[200] - before,
                          lag_ms=round(lag * 1000), elapsed=elapsed, latencies=results.latencies.copy())
            for task in tasks:
                task.cancel()
    return report


def run_shard(args, shard):
    return asyncio.run(benchmark(args, shard))


def summarize(reports):
    totals = {key: sum(r[key] for r in reports) for key in
              ("connected", "minimum", "writers", "deliveries", "in_flight", "steady_writes")}
    for key in ("statuses", "errors", "latencies"):
        totals[key] = sum((Counter(r[key]) for r in reports), Counter())
    totals["max_loop_lag_ms"] = max(r["lag_ms"] for r in reports)
    totals["steady_writes_per_second"] = round(sum(r["steady_writes"] / r["elapsed"] for r in reports), 2)
    histogram = totals.pop("latencies")
    for p in (50, 95, 99):
        seen = 0
        for ms, n in sorted(histogram.items()):
            seen += n
            if seen >= histogram.total() * p / 100:
                totals[f"p{p}_ms"] = ms
                break
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Benchmark a disposable local Pixelpage board")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--people", type=int, required=True)
    parser.add_argument("--ramp", type=float, default=30)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--processes", type=int, default=1)
    parser.add_argument("--hotspot", action="store_true")
    args = parser.parse_args()
    if not (1 <= args.processes <= args.people and args.ramp >= 0 and args.duration > 0):
        parser.error("invalid process count, population or timing")
    with ProcessPoolExecutor(max_workers=args.processes) as pool:
        reports = list(pool.map(run_shard, [args] * args.processes, range(args.processes)))
    report = summarize(reports)
    print(json.dumps({**vars(args), **report}), flush=True)
    if report["connected"] != args.people or report["writers"] != args.people:
        raise SystemExit("Not every participant connected and wrote successfully")
