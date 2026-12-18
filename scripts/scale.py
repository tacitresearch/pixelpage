"""Run bots/participants.py against one disposable, loopback-only PostgreSQL server.

Run under Lanes scripts/with-postgres. Requires aiohttp and psql. Use a fresh
cluster per run. The participant command exits nonzero on incomplete runs.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

SAMPLE = """
SELECT count(*) FILTER (WHERE state = 'idle in transaction'),
       round(1000 * extract(epoch FROM max(clock_timestamp()-xact_start))),
       (SELECT count(*) FROM pg_locks WHERE mode = 'SIReadLock'),
       current_setting('max_pred_locks_per_transaction')
FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()
"""


def run(args):
    host, port = os.environ["LANES_POSTGRES"].rsplit(":", 1)
    if host != "127.0.0.1" or not port.isdecimal():
        raise ValueError("use scripts/with-postgres on loopback")
    db = f"postgresql://lanes_trust@127.0.0.1:{int(port)}/lanes_test"

    def sql(query):
        return subprocess.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", db, "-c", query],
                                       text=True, timeout=5).strip()

    if sql("SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()") != "0":
        raise ValueError("expected a fresh fixture")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = dict(PATH=os.environ["PATH"], DATABASE_URL=db, LANES_ORIGIN=origin,
               LANES_LIVE_KEY=secrets.token_hex(32), PIXELPAGE_TRUSTED_CIDRS="127.0.0.1/32",
               PIXELPAGE_DB_POOL_MAX=str(args.pool), PIXELPAGE_CONNECTIONS_MAX=str(args.connections))
    server = subprocess.Popen([args.binary, str(port)], env=env, stdout=sys.stderr)
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("server exited during startup")
            try:
                with urlopen(origin + "/readyz", timeout=1):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise TimeoutError("server startup")
        if args.prefill:
            # Seed the migrated fixture before opening any streams or measuring load.
            sql("INSERT INTO pixels (id, color) SELECT i, 1 + i % 31 FROM generate_series(0, 262143) AS ids(i)")
            sql("ANALYZE pixels")
            if sql("SELECT count(*) FROM pixels") != "262144":
                raise RuntimeError("incomplete board prefill")
            print(json.dumps({"prefilled_pixels": 262144}), flush=True)
        command = [sys.executable, "bots/participants.py", "--port", str(port),
                   "--people", str(args.people), "--ramp", str(args.ramp),
                   "--duration", str(args.duration), "--processes", str(args.processes)]
        if args.hotspot:
            command.append("--hotspot")
        peaks = [0] * 4
        deadline = time.monotonic() + args.ramp + args.duration + 60
        missed = 0
        with subprocess.Popen(command, start_new_session=True) as load:
            try:
                while load.poll() is None:
                    if time.monotonic() > deadline:
                        raise TimeoutError("load generator")
                    try:
                        sample = [int(v or 0) for v in sql(SAMPLE).split("|")]
                        peaks = list(map(max, peaks, sample))
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                        missed += 1
                    time.sleep(.5)
            finally:
                if load.poll() is None:
                    os.killpg(load.pid, signal.SIGTERM)
        if missed:
            print(json.dumps({"missed_database_samples": missed}))
        print(json.dumps(dict(zip(["peak_idle_transactions", "oldest_ms", "peak_si_read_locks",
                                   "max_pred_locks_per_transaction"], peaks))))
        with urlopen(origin + "/metrics", timeout=10) as response:
            args.metrics.write_bytes(response.read())
        return load.returncode
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default=".lake/build/bin/pixelpage")
    parser.add_argument("--metrics", type=Path, required=True)
    parser.add_argument("--people", type=int, required=True)
    parser.add_argument("--pool", type=int, default=24)
    parser.add_argument("--connections", type=int, default=8192)
    parser.add_argument("--processes", type=int, default=5)
    parser.add_argument("--ramp", type=float, default=36)
    parser.add_argument("--duration", type=float, default=15)
    parser.add_argument("--prefill", action="store_true",
                        help="Seed all 512×512 pixel rows before starting participants.")
    parser.add_argument("--hotspot", action="store_true")
    sys.exit(run(parser.parse_args()))
