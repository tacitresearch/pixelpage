# PixelPage

A collaborative **512×512** real-time pixel canvas built on [Lean on Lanes](https://github.com/tacitresearch/lanes) (Lean 4) and packaged for **Railway** — designed as both an instant-access public canvas and a stress test of Lanes' `SERIALIZABLE` transactions, WebSocket delta streaming, multi-layer rate limiting, and formal verification workflow.

## Architecture

- The board has 262,144 independently keyed pixels. Blank locations need no row. Each update replaces one pixel and records the event and actor cooldown in a single serializable transaction. Concurrent writers can still have serialization conflicts.
- Each process shares anonymous board reads for up to five seconds and stats for one second, including time spent loading. Browsers and the worker mirror bypass sharing for fresh synchronization. A cold read reconstructs the 256 KiB board in keyset pages in one transaction. A large board takes more time to rebuild than the previous chunk layout.
- **Board synchronization** opens `/ws/pixels?stream=1` before fetching `/api/canvas` with `Cache-Control: no-cache`. The browser overlays buffered updates on the 256 KiB snapshot. Ordered frames contain batches of `[x,y,color]` read from the current pixel rows. A resync restarts the handshake. A matching placement acknowledgment can paint immediately on a live board if no intervening update touched that pixel. If the stream stays silent for 1.5 seconds, the browser verifies the pixel against a fresh snapshot. Newer streamed edits take priority.
- The legacy `?after=<id>` stream and `X-PixelPage-Cursor` remain available for diagnostics. IDs identify events but can commit out of order. Do not use them as a reliable resume position.
- **Zero accounts, multi-layer rate limiting:**
  1. Per-core in-memory IP token bucket (`Lanes.RateLimit.Table`) before touching PostgreSQL.
  2. Atomic, kernel-proved per-IP cooldown (`5s` default, IPv4 exact / IPv6 `/64`) enforced inside the `placePixel` `SERIALIZABLE` transaction.
  3. Same-origin CSRF & WebSocket `Origin` enforcement (`LANES_ORIGIN`) and bounded overload admission (`ServerConfig.gate`).

## Formally Verified Properties (`Proofs/`)

- **`PixelPage.validBoard_always`:** Every reachable SQL state (across commands, retention prunes, retries, aborts, and crashes) preserves valid pixel ids (`0..262143`) and palette indices `< 32`, and valid event coordinates/colors.
- **`PixelPage.placePixel_commits`:** When an actor's cooldown has elapsed, `placePixel` commits, writes the requested color to the exact row-major pixel id, leaves every other pixel untouched, updates only that actor's cooldown timestamp, and appends the matching `pixel_events` row.
- **`PixelPage.placePixel_refused_during_cooldown`:** While on cooldown, `placePixel` always aborts with `.cooldown` and commits nothing.
- **`PixelPage.Web.router_enforces_csrf` & `router_routesDisjoint`:** No two routes overlap, and cross-origin mutating requests are rejected before touching the store.

## Local Development

Requires [elan](https://github.com/leanprover/elan) and a C compiler.

```bash
# Run proofs, axiom gate, HTTP/WebSocket loopback tests, model check, and Find.Db search
lake test

# Full verification loop
lake build --wfail && lake exe lanes lint && lake exe lanesReach --app .

# Run locally in memory on http://127.0.0.1:8080
LANES_ORIGIN=http://127.0.0.1:8080 lake exe pixelpage --memory 8080
```

To exercise reconnects, lower-ID overwrites and byte-for-byte convergence with three real clients, install aiohttp and PostgreSQL tools and run the following after building.

```sh
.lake/packages/lanes/scripts/with-postgres python3 scripts/convergence.py
```

## Deploying to Railway

For an existing installation, schedule a maintenance window for `0002_pixels`.
Take and verify a backup, stop every old writer and drain old replicas before starting
the first new process. The migration expands nonzero bytes, then removes the old chunk table.
Verify the canvas before restarting writers. Rolling back requires restoring the backup.
Keep the same cooldowns, event history and sequence. A mixed-version rollout is unsupported.

1. Create a Railway project from this repository (uses `Dockerfile` + `railway.toml`).
2. Add a **PostgreSQL** service and link `DATABASE_URL`.
3. Set these environment variables on the web service:
   - `LANES_ORIGIN=https://<your-domain>.up.railway.app`
   - `LANES_LIVE_KEY=<64-hex-char secret from openssl rand -hex 32>`
   - `PGSSLMODE=disable` (Railway's private `postgres.railway.internal` network is WireGuard-encrypted and uses a self-signed cert)
   - `PIXELPAGE_TRUSTED_CIDRS=10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16`
   - `PIXELPAGE_COOLDOWN_MS=5000` (optional; default `5000`)
   - `PIXELPAGE_CONNECTIONS_MAX=8192` counts active sockets including HTTP and WebSockets. Size it together with the host file descriptor budget.
4. Railway automatically health-checks `/readyz` and injects `$PORT`.

## Stress Testing

See [local measurements and reproduction steps](BENCHMARK.md) for the PostgreSQL participant workload.

```bash
# Run against a local or deployed server (50 WS viewers + 10 writers for 15s)
python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 50 --writers 10 --duration 15

# 16×16 hot-spot contention test (stresses SERIALIZABLE retries)
python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 100 --writers 20 --hotspot
```
