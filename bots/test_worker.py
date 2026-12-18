"""Run the real worker against a local HTTP/WebSocket server, without AI calls."""
import asyncio
import os
import unittest
from unittest.mock import patch

import ambient_bots as bots
from aiohttp import web
from aiohttp.test_utils import TestServer


class Worker(unittest.IsolatedAsyncioTestCase):
    def test_stream_order_and_invalid_pixels(self):
        board = bytearray(2)
        for event in [(0, 0, 6), (1, 0, 3), (0, 0, 4)]:
            bots.apply_event(board, event)
        self.assertEqual(list(board), [4, 3])
        for event in [(10, 0, 0, 1), (0, 0, 32), (-1, 0, 1), (True, 0, 1)]:
            with self.assertRaises(ValueError):
                bots.apply_event(board, event)

    async def test_mirror_keeps_updates_during_snapshot(self):
        ready = asyncio.Event()
        board = bytearray(512 * 512)
        stream_open = asyncio.Event()
        sent = asyncio.Event()
        requested = asyncio.Event()

        async def stream(request):
            self.assertEqual(request.query.get("stream"), "1")
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            stream_open.set()
            await requested.wait()
            await ws.send_json([[0, 0, 3], [0, 0, 7]])
            sent.set()
            async for _ in ws:
                pass
            return ws

        async def canvas(request):
            self.assertTrue(stream_open.is_set())
            self.assertEqual(request.headers.get("Cache-Control"), "no-cache")
            requested.set()
            await sent.wait()
            return web.Response(body=bytes([2]) * len(board))

        app = web.Application()
        app.add_routes([web.get("/api/canvas", canvas), web.get("/ws/pixels", stream)])
        async with TestServer(app) as server:
            async with bots.aiohttp.ClientSession(base_url=server.make_url("/")) as client:
                worker = asyncio.create_task(bots.mirror(client, board, ready))
                try:
                    async with asyncio.timeout(3):
                        await ready.wait()
                        while board[0] != 7:
                            await asyncio.sleep(.01)
                    self.assertEqual(board[1], 2)
                finally:
                    worker.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await worker

    async def test_unreachable_address_does_not_hide_visitors(self):
        async def metrics(request):
            return web.Response(text=f"lanes_http_connections {count}\n")

        app = web.Application()
        app.router.add_get("/metrics", metrics)
        async with TestServer(app, host="127.0.0.1") as server:
            addresses = [(0, 0, 0, "", (ip, server.port)) for ip in ("::1", "127.0.0.1")]
            url = server.make_url("/")
            with patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=addresses) as lookup:
                count = 2
                self.assertEqual(await bots.scrape_connections(url, ""), 1)
                count = 1
                self.assertEqual(await bots.scrape_connections(url, ""), 0)
                lookup.return_value = addresses[:1]
                self.assertIsNone(await bots.scrape_connections(url, ""))

    async def test_bad_metrics_are_not_a_visitor_count(self):
        async def metrics(request):
            if request.headers.get("Authorization") != "Bearer test":
                return web.Response(status=403)
            return web.Response(text="lanes_http_connections_refused_total 99\n")

        app = web.Application()
        app.router.add_get("/metrics", metrics)
        async with TestServer(app) as server:
            for token in ("", "test"):
                self.assertIsNone(await bots.scrape_connections(server.make_url("/"), token))

    async def test_wake_after_idle_with_busy_pool(self):
        visitors = 1
        sockets = set()
        writing, closed, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sessions = []

        writes = set()
        paintings = {}
        placements = {}
        second_turn = asyncio.Event()

        async def info(request):
            sockets.add(request.transport)
            # A transient stats failure must not disconnect any painter.
            if request.path == "/api/stats":
                return web.Response(status=503)
            return web.json_response({"remaining_ms": 0})

        async def metrics(request):
            live = sum(not s.is_closing() for s in sockets)
            return web.Response(text=f"lanes_http_connections {visitors + live + 1}\n")

        async def canvas(request):
            sockets.add(request.transport)
            return web.Response(body=bytes(512 * 512), headers={"x-pixelpage-cursor": "0"})

        async def stream(request):
            sockets.add(request.transport)
            self.assertEqual(request.query.get("stream"), "1")
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            sessions.append(request.headers["X-Forwarded-For"])
            async for _ in ws:
                pass
            closed.set()
            return ws

        async def pixel(request):
            sockets.add(request.transport)
            actor = request.headers["X-Forwarded-For"]
            row = (await request.json())["y"]
            self.assertEqual(paintings.setdefault(actor, row), row)
            if release.is_set():
                placements.setdefault(actor, []).append(loop.time())
                if len(placements[actor]) == 2:
                    second_turn.set()
            writes.add(actor)
            if len(writes) == 12:
                writing.set()
            await release.wait()
            return web.json_response({"event_id": 1, "cooldown_ms": 5000})

        app = web.Application()
        app.add_routes([web.get("/api/cooldown", info), web.get("/api/stats", info),
                        web.get("/metrics", metrics), web.get("/api/canvas", canvas),
                        web.get("/ws/pixels", stream), web.post("/api/pixels", pixel)])
        async with TestServer(app) as server:
            env = {"PIXELPAGE_INTERNAL_URL": str(server.make_url("/")), "BOT_TARGET": "12",
                   "BOT_RAMP_S": "0.2", "BOT_IDLE_GRACE_S": "0", "BOT_COOLDOWN_S": "0.01"}
            loop = asyncio.get_running_loop()
            addresses = [(0, 0, 0, "", (ip, server.port)) for ip in ("::1", "127.0.0.1")]
            env["OPENAI_API_KEY"] = "test"
            env["ART_LIBRARY_PATH"] = ":memory:"
            mural = bots.Faction("test", 0, 0, 12, 1, [(x, 0, 3) for x in range(12)], bytes([3])*12)
            entry = bots.Artwork(bots.Artist("test", "nature", "", "", "", ""), "test", 0, 0, 12, 1)
            # One generated painting and eleven cached designs, one row per owner.
            env["MAX_AI_MURALS_ACTIVE"] = "1"
            library = bots.Library(":memory:")
            self.addCleanup(library.db.close)
            for color in range(5, 16):
                library.save(entry, bytes([color])*12, 0)

            def position(row, painter, snapshot, occupied):
                return [(x, row["id"], 3) for x in range(12)]

            with (patch.dict(os.environ, env, clear=True),
                  patch.object(bots, "Library", return_value=library),
                  patch.object(bots, "position_copy", side_effect=position),
                  patch.object(bots, "generate_ai_mural_sync", return_value=(mural, "", entry)),
                  patch.object(loop, "add_signal_handler"),
                  patch.object(loop, "getaddrinfo", return_value=addresses)):
                worker = asyncio.create_task(bots.run())
                try:
                    await asyncio.wait_for(writing.wait(), 5)
                    self.assertEqual(set(paintings.values()), set(range(12)))
                    self.assertEqual(len(sessions), 13)  # one shared plan plus twelve participant streams
                    visitors = 0
                    await asyncio.wait_for(closed.wait(), 6)
                    release.set()
                    writes.clear()
                    writing.clear()
                    visitors = 1
                    await asyncio.wait_for(writing.wait(), 6)
                    self.assertEqual(len(sessions), 26)
                    self.assertTrue(writes.issubset(set(sessions[13:])))
                    await asyncio.wait_for(second_turn.wait(), 8)
                    for times in placements.values():
                        if len(times) > 1:
                            self.assertGreaterEqual(times[1] - times[0], 5)
                finally:
                    release.set()
                    worker.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await worker

    async def test_overload_pauses_join_and_rechecks_after_sleep(self):
        from participants import Admissions
        gate = Admissions(.01)
        with patch("participants.time", monotonic=lambda: now):
            now = 10
            await gate.join()
            gate.overload()
            self.assertEqual(gate.next_at, 15)
            now = 15
            await gate.join()
            self.assertAlmostEqual(gate.next_at, 15.08)
            now = 41
            await gate.join()
            self.assertAlmostEqual(gate.next_at, 41.01)
