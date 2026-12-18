"""After lake build, run .lake/packages/lanes/scripts/with-postgres python3 scripts/convergence.py.

Requires aiohttp and psql. Each observer subscribes before reading its snapshot.
Any resync or premature close fails the test rather than hiding drift with a reload.
"""
import asyncio
from contextlib import AsyncExitStack
from itertools import count
import os
import secrets
import socket
import subprocess

import aiohttp


async def snapshot(client):
    async with client.get("/api/canvas", headers={"Cache-Control": "no-cache"}) as response:
        data = await response.read()
        if len(data) != 512 * 512 or max(data) >= 32:
            raise AssertionError("invalid canvas")
        return bytearray(data)


async def compare(ws, board, expected):
    # Consume queued frames, including any stale overwrite after first matching.
    while True:
        try:
            batch = await ws.receive_json(timeout=.5 if board == expected else 5)
        except asyncio.TimeoutError:
            if board == expected:
                return
            mismatches = sum(a != b for a, b in zip(board, expected))
            raise AssertionError(f"{mismatches} pixels differ after quiescence") from None
        if not isinstance(batch, list):
            raise AssertionError(f"stream interrupted: {batch!r}")
        for x, y, color in batch:
            if not (0 <= x < 512 and 0 <= y < 512 and 0 <= color < 32):
                raise AssertionError("invalid update")
            board[y * 512 + x] = color


async def exercise(origin):
    async with AsyncExitStack() as stack:
        async def client():
            return await stack.enter_async_context(aiohttp.ClientSession(
                base_url=origin, headers={"Origin": origin}, raise_for_status=True))

        reader = await client()
        actors = count(1)
        expected = bytearray(512 * 512)

        async def subscribe():
            ws = await stack.enter_async_context(reader.ws_connect("/ws/pixels?stream=1"))
            return ws, await snapshot(reader)

        async def paint(writer, x, y, color):
            headers = {"X-Forwarded-For": f"10.0.0.{next(actors)}"}
            async with writer.post("/api/pixels", headers=headers,
                                   json=dict(x=x, y=y, color=color)) as response:
                expected[y * 512 + x] = color
                return (await response.json())["event_id"]

        # Force multiple ID allocation lanes, then write via the first connection.
        writers = [await client() for _ in range(32)]
        high = max([await paint(w, 5, 6, 1) for w in writers])
        observers = [await subscribe() for _ in range(3)]
        await observers.pop()[0].close()
        for _ in range(64):
            low = await paint(writers[0], 5, 6, 2)
            if low < high:
                break
            high = low
        else:
            raise AssertionError("fixture never exercised a lower ID after a higher ID")
        await paint(writers[1], 0, 0, 31)
        observers.append(await subscribe())
        await paint(writers[2], 511, 511, 30)
        for i in range(32):
            await paint(writers[i], 7, 8, i)
        if await snapshot(reader) != expected:
            raise AssertionError("database snapshot differs from acknowledged writes")
        await asyncio.gather(*(compare(ws, board, expected) for ws, board in observers))
        print(f"All 262144 bytes match on three streams after {high} → {low} and reconnect")


async def slow_canvas(origin, db):
    """Keep one refresh pending past the old one-second waiter expiry."""
    with subprocess.Popen(["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", db],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as lock:
        try:
            lock.stdin.write("BEGIN; LOCK TABLE pixels IN ACCESS EXCLUSIVE MODE; SELECT 1;\n")
            lock.stdin.flush()
            if await asyncio.wait_for(asyncio.to_thread(lock.stdout.readline), 5) != "1\n":
                raise RuntimeError("could not lock disposable board")
            async with aiohttp.ClientSession(base_url=origin, raise_for_status=True) as client:
                async def read():
                    async with client.get("/api/canvas") as response:
                        if await response.read() != bytes(512 * 512):
                            raise AssertionError("unexpected initial board")

                async with asyncio.TaskGroup() as readers:
                    for _ in range(32):
                        readers.create_task(read())
                    await asyncio.sleep(1.4)
                    lock.stdin.write("COMMIT;\n")
                    lock.stdin.flush()
            print("All 32 readers received the full board after a slow refresh")
        finally:
            lock.stdin.close()


async def main():
    host, port = os.environ["LANES_POSTGRES"].rsplit(":", 1)
    if host != "127.0.0.1" or not port.isdecimal():
        raise ValueError("use scripts/with-postgres on loopback")
    db = f"postgresql://lanes_trust@{host}:{port}/lanes_test"
    query = "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()"
    if subprocess.check_output(["psql", "-XAt", db, "-c", query], timeout=5).strip() != b"0":
        raise ValueError("expected an empty fixture")
    with socket.socket() as sock:
        sock.bind((host, 0))
        port = sock.getsockname()[1]
    origin = f"http://{host}:{port}"
    env = dict(PATH=os.environ["PATH"], DATABASE_URL=db, LANES_HOST=host, LANES_ORIGIN=origin,
               LANES_LIVE_KEY=secrets.token_hex(32), PIXELPAGE_TRUSTED_CIDRS="127.0.0.1/32")
    server = subprocess.Popen([".lake/build/bin/pixelpage", str(port)], env=env)
    try:
        async with aiohttp.ClientSession() as client:
            while server.poll() is None:
                try:
                    async with client.get(origin + "/readyz") as response:
                        if response.status == 200:
                            break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(.1)
            else:
                raise RuntimeError("server exited during startup")
        await slow_canvas(origin, db)
        await exercise(origin)
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 45))
