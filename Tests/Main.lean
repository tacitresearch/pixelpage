import Lanes
import Lanes.Testing
import Lanes.Services.Postgres
import PixelPage.Serve
import Tests.Service

/-!
`lake test`: builds the kernel-proved theorems and their axiom gate, runs comprehensive
`Http.Loopback` tests (HTTP, CSRF, chunk boundaries, multi-actor cooldown time advancement,
`TrustedProxyConfig` anti-spoofing, IPv6 `/64` grouping, `RateLimitPolicy` token buckets,
retention prunes, WebSocket delta + `resync`, migrations), runs live `--memory` and optional
PostgreSQL integration suites, and runs the exhaustive model check and `Find.Db` search.
-/

open Lanes PixelPage PixelPage.ServiceTests Std.Async
open Lanes.Testing (text shows page)

def getHome : Http.Request := Web.Routes.home.request () ()
def getFavicon : Http.Request := { method := .get, path := ["favicon.ico"] }
def getCanvas : Http.Request := Web.Routes.canvas.request () ()
def getCooldown : Http.Request := Web.Routes.cooldown.request () ()

def postPixelFrom (x y color : Int64) (peer? : Option Ip.Addr := none)
    (extraHeaders : List (String × String) := []) (arrivedMs : Nat := 0)
    (origin : String := testOrigin) : Http.Request :=
  { Web.Routes.placePixel.request () ()
      ([("origin", origin), ("content-type", "application/json")] ++ extraHeaders) with
    peerAddr := peer?
    arrived_ms := arrivedMs
    body := (toJson ({ x, y, color } : Web.PlaceRequest)).compress.toUTF8 }

def wsUpgradeReq (query : List (String × String) := [("after", "0")])
    (origin : String := testOrigin) : Http.Request :=
  { method := .get
    path := ["ws", "pixels"]
    query := query
    headers :=
      [ ("host", "127.0.0.1")
      , ("origin", origin)
      , ("upgrade", "websocket")
      , ("connection", "Upgrade")
      , ("sec-websocket-key", "dGhlIHNhbXBsZSBub25jZQ==")
      , ("sec-websocket-version", "13") ] }

/-! ## 1. Core HTTP, CSRF, Bounds, Canvas, and WebSocket tests in `Http.Loopback` -/

open Http.Loopback (fetch) in
def loopbackCore : IO (List (String × Bool)) := do
  let lb := Http.Loopback.ofSchema (Web.router config {} testOrigin false)
    (cmdHandler config).run PixelPageDb.empty
  let httpResults := lb.session do
    let home ← fetch getHome
    let fav ← fetch getFavicon
    let initialCanvas ← fetch getCanvas
    let initialCooldown ← fetch getCooldown
    let crossOrigin ← fetch (postPixelReq 5 5 3 "https://evil.example")
    let noOrigin ← fetch { Web.Routes.placePixel.request () () [("content-type", "application/json")] with
      body := (toJson ({ x := 5, y := 5, color := 3 } : Web.PlaceRequest)).compress.toUTF8 }
    let wrongMethod ← fetch { postPixelReq 5 5 3 with method := .delete }
    let badBounds ← fetch (postPixelReq 512 0 1)
    let badNeg ← fetch (postPixelReq (-1) 0 1)
    let badColor ← fetch (postPixelReq 0 0 32)
    let badJson ← fetch { Web.Routes.placePixel.request () ()
      [("origin", testOrigin), ("content-type", "application/json")] with
      body := "not-json".toUTF8 }
    let placed ← fetch (postPixelReq 10 20 7)
    let tooSoon ← fetch (postPixelReq 11 20 8)
    let afterCanvas ← fetch getCanvas
    let afterCooldown ← fetch getCooldown
    let css ← fetch Web.stylesheet.request
    let js ← fetch Web.appScript.request
    let missing ← fetch { method := .get, path := ["nonexistent"] }
    let pixelIdx := 20 * boardWidth + 10
    return [
      ("pixelpage: GET / renders HTML shell with canvas and palette",
        home.status == 200
          && page home (fun p => (p.byId Web.viewportId).isSome && (p.byId Web.paletteId).isSome)
          && home.header? "x-content-type-options" == some "nosniff"),
      ("pixelpage: GET /favicon.ico returns 204", fav.status == 204),
      ("pixelpage: GET /assets/style.css and /assets/app.js serve embedded assets",
        css.status == 200 && js.status == 200 && shows (text js) "PALETTE"),
      ("pixelpage: GET /api/canvas returns 262144-byte blank board with cursor 0",
        initialCanvas.status == 200
          && initialCanvas.header? "content-type" == some "application/octet-stream"
          && initialCanvas.header? "x-pixelpage-cursor" == some "0"
          && initialCanvas.body.size == boardWidth * boardHeight),
      ("pixelpage: GET /api/cooldown reports 0 remaining before first placement",
        initialCooldown.status == 200 && shows (text initialCooldown) "\"remaining_ms\":0"),
      ("pixelpage: cross-origin POST /api/pixels is refused with 403", crossOrigin.status == 403),
      ("pixelpage: missing-origin POST /api/pixels is refused with 403", noOrigin.status == 403),
      ("pixelpage: DELETE /api/pixels returns 405 with Allow header",
        wrongMethod.status == 405 && (wrongMethod.header? "allow").isSome),
      ("pixelpage: out-of-bounds coord (512,0), (-1,0), color 32, and bad JSON return 400",
        badBounds.status == 400 && badNeg.status == 400 && badColor.status == 400 && badJson.status == 400),
      ("pixelpage: valid POST /api/pixels returns 200",
        placed.status == 200 && shows (text placed) "\"x\":10" && shows (text placed) "\"color\":7"),
      ("pixelpage: immediate repeat POST /api/pixels from same IP is refused with 429",
        tooSoon.status == 429 && (tooSoon.header? "retry-after").isSome
          && shows (text tooSoon) "cooldown"),
      ("pixelpage: GET /api/canvas reflects placed pixel (10,20)=7 and updated cursor",
        afterCanvas.status == 200
          && afterCanvas.body.size == boardWidth * boardHeight
          && afterCanvas.body.data[pixelIdx]? == some 7
          && afterCanvas.header? "x-pixelpage-cursor" != some "0"),
      ("pixelpage: GET /api/cooldown reports active cooldown after placement",
        afterCooldown.status == 200 && !shows (text afterCooldown) "\"remaining_ms\":0"),
      ("pixelpage: unknown route returns 404", missing.status == 404),
      ("pixelpage: pinned migrations declare PixelPageDb.schema",
        Testing.migrationsDeclare migrations PixelPageDb.schema) ]

  -- WebSocket upgrade, initial delta batch, cross-origin rejection, and push-only close
  let (lb1, _) := lb.send (postPixelReq 10 20 7)
  let (_, wsBadOrigin) := lb1.connectWs (wsUpgradeReq [("after", "0")] "https://evil.example")
  let (lb2, wsOk) := lb1.connectWs (wsUpgradeReq [("after", "0")] testOrigin)
  let wsDeltaOk := match wsOk with
    | .ok (conn, initMsgs) =>
      let hasDelta := initMsgs.any fun
        | .text s => shows s ",10,20,7]"
        | .binary _ => false
      let (_, conn', _) := conn.send lb2 (.text "hello")
      hasDelta && conn'.closed && conn'.closeCode == some 1003
    | .error _ => false
  -- A stale notification names the key. Only the current row supplies its color.
  let (lb3, stream) := lb1.connectWs (wsUpgradeReq [("stream", "1")] testOrigin)
  let streamOk := match stream with
    | .ok (conn, []) =>
      let key := Db.Change.ofKey pixels.table [.int 10250]
      let old := Db.Change.ofRow pixels.table [.int 10250, .int 4]
      let (_, _, frames, _) := lb3.pollChanges {} {} [conn]
        (.commit (Db.Version.ofCount 1) [old, key])
      let (_, _, lost, _) := lb3.pollChanges {} {} [conn] (.lost (Db.Version.ofCount 2))
      match frames, lost with
      | [[.text update]], [[.text retry]] => update == "[[10,20,7]]" && shows retry "resync"
      | _, _ => false
    | _ => false
  return httpResults ++ [
    ("pixelpage: board stream coalesces duplicate keys, reads current color and fails closed on loss", streamOk),
    ("pixelpage: WebSocket /ws/pixels rejects cross-origin upgrade with 403",
      match wsBadOrigin with | .error r => r.status == 403 | .ok _ => false),
    ("pixelpage: WebSocket /ws/pixels delivers delta batch on connect and closes 1003 on client frame",
      wsDeltaOk) ]

/-! ## 2. Chunk Boundaries, Overwrite Isolation, Cooldown Timing, Proxy/IPv6, Rate Limits, Prune & Resync -/

def loopbackDeep : IO (List (String × Bool)) := do
  -- 2a. Chunk boundary & corner round-trips + overwrite without disturbing neighbors
  let zeroCfg : Config := { cooldownMs := ⟨0, by decide⟩ }
  let corners : List (Int64 × Int64 × Int64) :=
    [ (0, 0, 1), (15, 0, 2), (0, 15, 3), (15, 15, 4),
      (16, 0, 5), (0, 16, 6), (511, 0, 7), (0, 511, 8), (511, 511, 31) ]
  let lb0 := Http.Loopback.ofSchema (Web.router zeroCfg {} testOrigin false)
    (cmdHandler zeroCfg).run PixelPageDb.empty
  let lbCorners := corners.foldl (fun lb (x, y, c) => (lb.send (postPixelFrom x y c)).1) lb0
  -- Overwrite (15, 15) from 4 to 29 and ensure neighbor (14, 15) stays 0 and (15, 0) stays 2
  let (lbOver, _) := lbCorners.send (postPixelFrom 15 15 29)
  let (_, snapResp) := lbOver.send getCanvas
  let cornersOk := snapResp.status == 200
    && snapResp.body.size == boardWidth * boardHeight
    && corners.all (fun (x, y, c) =>
      let expected : UInt8 := if x == 15 && y == 15 then 29 else UInt8.ofNat c.toInt.toNat
      snapResp.body.data[y.toInt.toNat * boardWidth + x.toInt.toNat]? == some expected)
    && snapResp.body.data[15 * boardWidth + 14]? == some 0

  -- 2b. Multi-actor cooldown isolation + exact time advancement (t=1000 -> 5999 blocked -> 6000 allowed)
  let ipA := Ip.parse "198.51.100.10"
  let ipB := Ip.parse "198.51.100.20"
  let lbTime0 := { Http.Loopback.ofSchema (Web.router config {} testOrigin false)
    (cmdHandler config).run PixelPageDb.empty with now_ms := 1000 }
  let (lbT1, rA1) := lbTime0.send (postPixelFrom 1 1 5 ipA [] 1000)
  let lbT2 := { lbT1 with now_ms := 1500 }
  let (lbT3, rB1) := lbT2.send (postPixelFrom 2 2 6 ipB [] 1500)
  let lbT4 := { lbT3 with now_ms := 5999 }
  let (lbT5, rA2) := lbT4.send (postPixelFrom 3 3 7 ipA [] 5999)
  let lbT6 := { lbT5 with now_ms := 6000 }
  let (_, rA3) := lbT6.send (postPixelFrom 3 3 7 ipA [] 6000)
  let timingOk := rA1.status == 200 && rB1.status == 200
    && rA2.status == 429 && shows (text rA2) "\"retry_after_ms\":1"
    && rA3.status == 200

  -- 2c. TrustedProxyConfig anti-spoofing + IPv6 /64 grouping
  let proxyPeer := Ip.parse "10.0.0.5"
  let untrustedPeer := Ip.parse "198.51.100.99"
  let proxyCfg : Http.TrustedProxyConfig :=
    { trustedCidrs := (Ip.Prefix.parse "10.0.0.0/8").toList }
  let lbProxy := Http.Loopback.ofSchema (Web.router config proxyCfg testOrigin false)
    (cmdHandler config).run PixelPageDb.empty
  -- Untrusted peer spoofing two different XFF IPs still shares its own peer IP cooldown
  let (lbP1, u1) := lbProxy.send (postPixelFrom 5 5 1 untrustedPeer [("x-forwarded-for", "1.1.1.1")])
  let (lbP2, u2) := lbP1.send (postPixelFrom 6 5 2 untrustedPeer [("x-forwarded-for", "2.2.2.2")])
  -- Trusted proxy forwarding two IPv6 addresses in the same /64 shares one cooldown; different /64 is independent
  let (lbP3, v6a) := lbP2.send (postPixelFrom 7 5 3 proxyPeer [("x-forwarded-for", "2001:db8:1:2::1, 10.0.0.5")])
  let (lbP4, v6b) := lbP3.send (postPixelFrom 8 5 4 proxyPeer [("x-forwarded-for", "2001:db8:1:2::ffff, 10.0.0.5")])
  let (_, v6c) := lbP4.send (postPixelFrom 9 5 5 proxyPeer [("x-forwarded-for", "2001:db8:1:3::1, 10.0.0.5")])
  let proxyIpv6Ok := u1.status == 200 && u2.status == 429
    && v6a.status == 200 && v6b.status == 429 && v6c.status == 200

  -- 2d. In-memory RateLimitPolicy (enableRateLimit := true): writes rely on DB cooldown (no tight
  -- writeRateLimit) and globalRateLimit enforces burst 320 per IP in RAM
  let lbRL := Http.Loopback.ofSchema (Web.router zeroCfg {} testOrigin true)
    (cmdHandler zeroCfg).run PixelPageDb.empty
  let (lbW1, w1) := lbRL.send (postPixelFrom 1 1 1 ipA [] 1000)
  let (lbW2, w2) := lbW1.send (postPixelFrom 2 1 2 ipA [] 1000)
  let (lbW3, w3) := lbW2.send (postPixelFrom 3 1 3 ipA [] 1000)
  let (_, w4) := lbW3.send (postPixelFrom 4 1 4 ipA [] 1000)
  let writeRlOk := w1.status == 200 && w2.status == 200 && w3.status == 200 && w4.status == 200
  -- Global read limit (burst 320) on ipB
  let reqRead : Http.Request := { getCooldown with peerAddr := ipB, arrived_ms := 1000 }
  let (lbR320, reads320) := (List.range 320).foldl
    (fun (acc : Http.Loopback PixelPageDb PixelError Cmd × Bool) _ =>
      let (lb', r) := acc.1.send reqRead; (lb', acc.2 && r.status == 200))
    (lbRL, true)
  let (_, read321) := lbR320.send reqRead
  let globalRlOk := reads320 && read321.status == 429

  -- 2e. Retention prunes + WebSocket resync when cursor was pruned
  let idGen : Nat → Int64 := fun i => Int64.ofNat (i + 1)
  let m1 : Moment := { now_ms := 1000 }
  let m2 : Moment := { now_ms := 10000 }
  let (ev1Id, db1, idx1) := match (placePixel config.cooldownMs "ip:1.1.1.1" ⟨10, by decide⟩ ⟨10, by decide⟩ ⟨5, by decide⟩).run m1 idGen 0 PixelPageDb.empty with
    | .ok (res, d, i) => (res.event.id, d, i)
    | .error _ => (0, PixelPageDb.empty, 0)
  let (ev2Id, db2, idx2) := match (placePixel config.cooldownMs "ip:2.2.2.2" ⟨20, by decide⟩ ⟨20, by decide⟩ ⟨9, by decide⟩).run m2 idGen idx1 db1 with
    | .ok (res, d, i) => (res.event.id, d, i)
    | .error _ => (0, db1, idx1)
  let (prunedEv, db3, idx3) := match (pruneEventsBefore 5000).run m2 idGen idx2 db2 with
    | .ok (n, d, i) => (n, d, i)
    | .error _ => (0, db2, idx2)
  let (prunedCd, db4, _) := match (pruneCooldownsBefore 5000).run m2 idGen idx3 db3 with
    | .ok (n, d, i) => (n, d, i)
    | .error _ => (0, db3, idx3)
  let pruneOk := ev1Id == 1 && ev2Id == 2 && prunedEv == 1 && prunedCd == 1
    && (db4.pixel_events.get ev1Id).isNone && (db4.pixel_events.get ev2Id).isSome
    && (db4.cooldowns.get "ip:1.1.1.1").isNone && (db4.cooldowns.get "ip:2.2.2.2").isSome
    && (db4.pixels.get (pixelId ⟨10, by decide⟩ ⟨10, by decide⟩)).isSome
    && (db4.pixels.get (pixelId ⟨20, by decide⟩ ⟨20, by decide⟩)).isSome
  -- WebSocket ?after=1 (pruned) must emit {"resync":true}; ?after=2 (present) must not
  let lbPruned := Http.Loopback.ofSchema (Web.router config {} testOrigin false) (cmdHandler config).run db4
  let (_, wsStale) := lbPruned.connectWs (wsUpgradeReq [("after", toString ev1Id)] testOrigin)
  let (_, wsFresh) := lbPruned.connectWs (wsUpgradeReq [("after", toString ev2Id)] testOrigin)
  let staleResync := match wsStale with
    | .ok (_, msgs) => msgs.any fun | .text s => shows s "\"resync\":true" | .binary _ => false
    | .error _ => false
  let freshNoResync := match wsFresh with
    | .ok (_, msgs) => msgs.isEmpty
    | .error _ => false
  let resyncOk := staleResync && freshNoResync

  let backlog (n : Nat) : Bool :=
    let events := (List.range n).map fun i =>
      let id := Int64.ofNat (i + 1)
      (id, ({ id, x := 1, y := 1, color := 1, placed_at_ms := 1 } : PixelEvent))
    let state := { PixelPageDb.empty with pixel_events := .ofList events }
    let board := Http.Loopback.ofSchema (Web.router config {} testOrigin false) (cmdHandler config).run state
    match (board.connectWs (wsUpgradeReq [("after", "0")] testOrigin)).2 with
    | .ok (_, [.text msg]) =>
      if n == 1024 then shows msg "[1024,1,1,1]" else shows msg "\"resync\":true"
    | _ => false

  return [
    ("pixelpage: WebSocket returns 1,024 events and requests resync at 1,025",
      backlog 1024 && backlog 1025),
    ("pixelpage: all 9 chunk-boundary/corner coords round-trip through materializeCanvas without neighbor corruption",
      cornersOk),
    ("pixelpage: multi-actor cooldown isolation and exact boundary timing (5999ms=429, 6000ms=200)",
      timingOk),
    ("pixelpage: TrustedProxyConfig ignores untrusted XFF spoofing and groups IPv6 by /64",
      proxyIpv6Ok),
    ("pixelpage: writes are governed by DB cooldown without tight per-core writeRateLimit",
      writeRlOk),
    ("pixelpage: globalRateLimit enforces burst 320 per IP in RAM",
      globalRlOk),
    ("pixelpage: pruneEventsBefore and pruneCooldownsBefore delete old rows while preserving recent rows and pixels",
      pruneOk),
    ("pixelpage: WebSocket /ws/pixels emits {\"resync\":true} for pruned cursor and stays quiet for live cursor",
      resyncOk) ]

/-! ## 3. Live in-memory server smoke test (`Serve.app`) -/

def served : IO (List (String × Bool)) := do
  let env : App.EnvConfig :=
    { host := "127.0.0.1", origin := some testOrigin, idle_ms := 10000, drain_ms := 1000,
      database := none, liveKey := none, uses := .live }
  let resRef ← IO.mkRef (none : Option (Http.Response × Http.Response))
  let exit ← App.run
    { Serve.app { env, config, trustedCidrs := {} } with
      waitForStop := some fun srv => do
        try
          let r1 ← Http.Client.fetch srv.port (postPixelReq 42 99 12)
          let r2 ← Http.Client.fetch srv.port getCanvas
          resRef.set (some (r1, r2))
        finally Lanes.block srv.stop }
    ["--memory", "0"]
  let ok := match ← resRef.get with
    | some (r1, r2) =>
      r1.status == 200
        && r2.status == 200
        && r2.body.size == boardWidth * boardHeight
        && r2.body.data[99 * boardWidth + 42]? == some 12
    | none => false
  return [("pixelpage: Serve.app serves --memory, places pixel, and materializes 512×512 canvas",
    exit == 0 && ok)]

/-- Apply the shipped operations to a legacy row with the last pixel set.
An absent pixel stays blank. Unrelated durable state survives. -/
def migrationTest : IO (List (String × Bool)) := do
  let bytes := ByteArray.mk (Array.replicate 255 0 |>.push 31)
  let old : Db.Sql.State := { tables := [
    ("chunks", [[.int 1023, .bytes bytes, .int 5]]),
    ("cooldowns", [[.text "actor", .int 7]]),
    ("pixel_events", [[.int 42, .int 511, .int 511, .int 31, .int 5]])] }
  let next := (migrations.drop 1).foldl (fun state migration => migration.apply state) old
  return [("pixel migration: row-major id, sparse zeros, event and cooldown retention",
    next.rows "pixels" == [[.int 262143, .int 31]] && !next.holds "chunks" &&
    next.rows "cooldowns" == old.rows "cooldowns" && next.rows "pixel_events" == old.rows "pixel_events")]

/-! ## 4. Real PostgreSQL integration suite (runs when `PIXELPAGE_TEST_DATABASE_URL` is set) -/

def postgresSuite : IO (List (String × Bool)) := do
  let some url ← IO.getEnv "PIXELPAGE_TEST_DATABASE_URL" | return []
  let clientCfg ← Postgres.Client.fromEnv url
  let pg ← Postgres.Database.openMigrations clientCfg migrations
  try
    let schemaErrs ← Lanes.block (pg.prepareSchema PixelPageDb.schema PixelPageDb.schema.liveTables)
    if !schemaErrs.isEmpty then
      return [("pixelpage (postgres): prepareSchema matches PixelPageDb.schema", false)]
    let store := pg.store PixelPageDb PixelError PixelPageDb.schema.liveTables
    let m : Moment := { now_ms := 10000 }
    let r1 ← Lanes.block (store.txn "place" m (placePixel config.cooldownMs "ip:pg-test-1" ⟨511, by decide⟩ ⟨511, by decide⟩ ⟨19, by decide⟩))
    let r2 ← Lanes.block (store.txn "place" m (placePixel config.cooldownMs "ip:pg-test-1" ⟨510, by decide⟩ ⟨511, by decide⟩ ⟨20, by decide⟩))
    let r3 ← Lanes.block (store.txn "place" m (placePixel config.cooldownMs "ip:pg-test-2" ⟨0, by decide⟩ ⟨0, by decide⟩ ⟨11, by decide⟩))
    let snap ← Lanes.block (store.query "canvas" m (loadCanvas.mapError (fun e => nomatch e)))
    let ev1Id := match r1 with | .ok res => res.event.id | _ => 0
    let ok1 := match r1 with | .ok res => res.event.color == 19 | _ => false
    let ok2 := match r2 with | .aborted (.cooldown _) => true | _ => false
    let ok3 := match r3 with | .ok res => res.event.color == 11 | _ => false
    let okCanvas := match snap with
      | .ok s =>
        let raw := materializeCanvas s
        raw.size == boardWidth * boardHeight
          && raw.data[511 * boardWidth + 511]? == some 19
          && raw.data[0]? == some 11
      | _ => false
    let curOk ← match ← Lanes.block (store.query "cursor" m ((checkWsCursor ev1Id).mapError (fun e => nomatch e))) with
      | .ok (true, _) => pure true
      | _ => pure false
    let curMissing ← match ← Lanes.block (store.query "cursor-missing" m ((checkWsCursor 999999999).mapError (fun e => nomatch e))) with
      | .ok (false, _) => pure true
      | _ => pure false
    return [
      ("pixelpage (postgres): migrations, placePixel, and cooldown 429 abort work on real PostgreSQL",
        ok1 && ok2 && ok3),
      ("pixelpage (postgres): loadCanvas + materializeCanvas round-trips corner pixels (0,0) and (511,511)",
        okCanvas),
      ("pixelpage (postgres): checkWsCursor detects live vs pruned cursors on real PostgreSQL",
        curOk && curMissing) ]
  finally Lanes.block pg.close

def main (args : List String) : IO UInt32 := do
  if let some find := Find.command args searches then return ← find
  Testing.run args
    [ .build "the proofs and their axiom gate" ["Proofs.Axioms"],
      .tests [loopbackCore, loopbackDeep, served, migrationTest, postgresSuite],
      .checks [modelCheck],
      .searches searches ]
