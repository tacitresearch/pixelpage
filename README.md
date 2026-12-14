# PixelPage

A collaborative **512×512** real-time pixel canvas built on [Lean on Lanes](https://github.com/tacitresearch/lanes) (Lean 4) and packaged for **Railway** — designed as both an instant-access public canvas and a stress test of Lanes' `SERIALIZABLE` transactions, WebSocket delta streaming, multi-layer rate limiting, and formal verification workflow.

## Architecture

- **512×512 canvas (262,144 pixels)** stored as **1,024 chunks of 16×16 pixels** (256 bytes/chunk = 256 KiB total) in a curated 32-color palette. Concurrent writes to different 16×16 regions never conflict under PostgreSQL `SERIALIZABLE`.
- **Snapshot + WebSocket deltas:** `GET /api/canvas` serves the 256 KiB binary snapshot with an `X-PixelPage-Cursor` header; `GET /ws/pixels?after=<id>` streams push-only batched pixel deltas backed by `pixel_events` (`live table`) and PostgreSQL `lanes_announced`.
- **Zero accounts, multi-layer rate limiting:**
  1. Per-core in-memory IP token bucket (`Lanes.RateLimit.Table`) before touching PostgreSQL.
  2. Atomic, kernel-proved per-IP cooldown (`5s` default, IPv4 exact / IPv6 `/64`) enforced inside the `placePixel` `SERIALIZABLE` transaction.
  3. Same-origin CSRF & WebSocket `Origin` enforcement (`LANES_ORIGIN`) and bounded overload admission (`ServerConfig.gate`).

## Formally Verified Properties (`Proofs/`)

- **`PixelPage.validBoard_always`:** Every reachable SQL state (across commands, retention prunes, retries, aborts, and crashes) preserves valid chunk ids (`0..1023`), exact 256-byte chunk payloads with all palette indices `< 32`, and valid event coordinates/colors.
- **`PixelPage.placePixel_commits`:** When an actor's cooldown has elapsed, `placePixel` commits, writes the requested color to the exact chunk byte offset, leaves every other chunk untouched, updates only that actor's cooldown timestamp, and appends the matching `pixel_events` row.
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

## Deploying to Railway

1. Create a Railway project from this repository (uses `Dockerfile` + `railway.toml`).
2. Add a **PostgreSQL** service and link `DATABASE_URL`.
3. Set these environment variables on the web service:
   - `LANES_ORIGIN=https://<your-domain>.up.railway.app`
   - `LANES_LIVE_KEY=<64-hex-char secret from openssl rand -hex 32>`
   - `PGSSLMODE=disable` (Railway's private `postgres.railway.internal` network is WireGuard-encrypted and uses a self-signed cert)
   - `PIXELPAGE_TRUSTED_CIDRS=10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16`
   - `PIXELPAGE_COOLDOWN_MS=5000` (optional; default `5000`)
4. Railway automatically health-checks `/readyz` and injects `$PORT`.

## Stress Testing

```bash
# Run against a local or deployed server (50 WS viewers + 10 writers for 15s)
python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 50 --writers 10 --duration 15

# Single-chunk hot-spot contention test (stresses SERIALIZABLE retries)
python3 scripts/loadtest.py --url http://127.0.0.1:8080 --viewers 100 --writers 20 --hotspot
```
