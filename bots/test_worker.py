"""Run the real worker against a local HTTP/WebSocket server, without AI calls."""
import asyncio
import os
import unittest
from unittest.mock import patch

import ambient_bots as bots
from aiohttp import web
from aiohttp.test_utils import TestServer


class Worker(unittest.IsolatedAsyncioTestCase):
    def test_late_response_and_unordered_batch(self):
        board, versions = bytearray(2), [0, 0]
        for event in [(10, 0, 0, 6), (8, 1, 0, 3), (9, 0, 0, 4)]:
            bots.apply_event(board, versions, event)
        self.assertEqual(list(board), [6, 3])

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

        async def metrics(request):
            live = sum(not s.is_closing() for s in sockets)
            return web.Response(text=f"lanes_http_connections {visitors + live + 1}\n")

        async def canvas(request):
            sockets.add(request.transport)
            return web.Response(body=bytes(512 * 512), headers={"x-pixelpage-cursor": "0"})

        async def stream(request):
            sockets.add(request.transport)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            sessions.append(request.query["after"])
            async for _ in ws:
                pass
            closed.set()
            return ws

        async def pixel(request):
            sockets.add(request.transport)
            if len(sessions) > 1 or len(sockets) >= 3:
                writing.set()
            await release.wait()
            return web.json_response({"event_id": 1})

        app = web.Application()
        app.add_routes([web.get("/metrics", metrics), web.get("/api/canvas", canvas),
                        web.get("/ws/pixels", stream), web.post("/api/pixels", pixel)])
        async with TestServer(app) as server:
            env = {"PIXELPAGE_INTERNAL_URL": str(server.make_url("/")), "BOT_TARGET": "12",
                   "BOT_POOL_SIZE": "2", "BOT_IDLE_GRACE_S": "0", "BOT_COOLDOWN_S": "0.01"}
            loop = asyncio.get_running_loop()
            addresses = [(0, 0, 0, "", (ip, server.port)) for ip in ("::1", "127.0.0.1")]
            with (patch.dict(os.environ, env, clear=True),
                  patch.object(loop, "add_signal_handler"),
                  patch.object(loop, "getaddrinfo", return_value=addresses)):
                worker = asyncio.create_task(bots.run())
                try:
                    await asyncio.wait_for(writing.wait(), 5)
                    visitors = 0
                    await asyncio.wait_for(closed.wait(), 6)
                    release.set()
                    writing.clear()
                    visitors = 1
                    await asyncio.wait_for(writing.wait(), 6)
                    self.assertEqual(sessions, ["0", "0"])
                finally:
                    release.set()
                    worker.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await worker
