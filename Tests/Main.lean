import Lanes
import Lanes.Testing
import PixelPage.Serve
import Tests.Service

/-!
`lake test`: builds the proofs and their axiom gate, runs `Http.Loopback` tests (HTTP, CSRF,
cooldowns, binary canvas, WebSocket deltas, migrations), runs a live in-memory server smoke test,
and runs the model check and `Find.Db` counterexample search.
-/

open Lanes PixelPage PixelPage.ServiceTests Std.Async
open Lanes.Testing (text shows page)

def getHome : Http.Request := Web.Routes.home.request () ()
def getCanvas : Http.Request := Web.Routes.canvas.request () ()
def getCooldown : Http.Request := Web.Routes.cooldown.request () ()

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

/-! ## Router & WebSocket tests in `Http.Loopback` -/

open Http.Loopback (fetch) in
def loopback : IO (List (String × Bool)) := do
  let lb := Http.Loopback.ofSchema (Web.router config {} testOrigin false)
    (cmdHandler config).run PixelPageDb.empty
  let httpResults := lb.session do
    let home ← fetch getHome
    let initialCanvas ← fetch getCanvas
    let initialCooldown ← fetch getCooldown
    let crossOrigin ← fetch (postPixelReq 5 5 3 "https://evil.example")
    let noOrigin ← fetch { Web.Routes.placePixel.request () () [("content-type", "application/json")] with
      body := (toJson ({ x := 5, y := 5, color := 3 } : Web.PlaceRequest)).compress.toUTF8 }
    let wrongMethod ← fetch { postPixelReq 5 5 3 with method := .delete }
    let badBounds ← fetch (postPixelReq 512 0 1)
    let badColor ← fetch (postPixelReq 0 0 32)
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
      ("pixelpage: out-of-bounds coord (512, 0) returns 400", badBounds.status == 400),
      ("pixelpage: out-of-bounds color (32) returns 400", badColor.status == 400),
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
  return httpResults ++ [
    ("pixelpage: WebSocket /ws/pixels rejects cross-origin upgrade with 403",
      match wsBadOrigin with | .error r => r.status == 403 | .ok _ => false),
    ("pixelpage: WebSocket /ws/pixels delivers delta batch on connect and closes 1003 on client frame",
      wsDeltaOk) ]

/-! ## Live in-memory server smoke test (`Serve.app`) -/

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

def main (args : List String) : IO UInt32 := do
  if let some find := Find.command args searches then return ← find
  Testing.run args
    [ .build "the proofs and their axiom gate" ["Proofs.Axioms"],
      .tests [loopback, served],
      .checks [modelCheck],
      .searches searches ]
