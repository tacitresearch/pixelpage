import Lanes
import PixelPage.Domain

/-!
# PixelPage on the web

Typed routes (`Routes`), HTML shell, binary canvas snapshot (`GET /api/canvas`), cooldown status
(`GET /api/cooldown`), pixel placement (`POST /api/pixels`), push-only WebSocket delta stream
(`GET /ws/pixels`), and multi-layer rate limiting (`RateLimitPolicy` + `TrustedProxyConfig`).
-/

namespace PixelPage.Web

open Lanes Lanes.Db Lanes.Http
open scoped Lanes.Html

namespace Routes

/-- `GET /`: the interactive 512×512 pixel canvas page. -/
def home : Http.Route Unit := .get .root

/-- `GET /api/canvas`: 256 KiB raw binary board snapshot + `X-PixelPage-Cursor` header. -/
def canvas : Http.Route Unit := .get ("api" /> Path.seg "canvas")

/-- `GET /api/cooldown`: remaining cooldown in milliseconds for the caller's IP. -/
def cooldown : Http.Route Unit := .get ("api" /> Path.seg "cooldown")

/-- `GET /api/stats`: live active user count across all replicas. -/
def stats : Http.Route Unit := .get ("api" /> Path.seg "stats")

/-- `POST /api/pixels`: place a single pixel `{ x, y, color }`. -/
def placePixel : Http.Route Unit := .post ("api" /> Path.seg "pixels")

/-- `GET /ws/pixels`: push-only WebSocket stream of committed pixel deltas (`?after=<id>`). -/
def wsPixels : Http.Route Unit := .get ("ws" /> Path.seg "pixels")

end Routes

private def styleCss : String := include_str "../assets/style.css"
private def appJs : String := include_str "../assets/app.js"

/-- Embedded stylesheet (`assets/style.css`). -/
def stylesheet : Http.Static.Asset :=
  Http.Static.Asset.ofText ["style.css"] styleCss

/-- Embedded canvas & WebSocket client script (`assets/app.js`). -/
def appScript : Http.Static.Asset :=
  Http.Static.Asset.ofText ["app.js"] appJs

/-- Typed HTML element IDs referenced by `assets/app.js`. -/
def viewportId : Html.Id := .lit "viewport"
def statusDotId : Html.Id := .lit "status-dot"
def statusTextId : Html.Id := .lit "status-text"
def coordsId : Html.Id := .lit "coords"
def zoomId : Html.Id := .lit "zoom"
def cooldownId : Html.Id := .lit "cooldown"
def btnZoomOutId : Html.Id := .lit "btn-zoom-out"
def btnZoomInId : Html.Id := .lit "btn-zoom-in"
def btnResetId : Html.Id := .lit "btn-reset"
def toastId : Html.Id := .lit "toast"
def paletteId : Html.Id := .lit "palette"

/-- JSON body accepted by `POST /api/pixels`. -/
lanes_data structure PlaceRequest where
  x : Int64
  y : Int64
  color : Int64
  deriving DecidableEq, Repr, ToJson, FromJson

/-- JSON body returned on `200 OK` from `POST /api/pixels`. -/
lanes_data structure PlaceResponse where
  event_id : Int64
  x : Int64
  y : Int64
  color : Int64
  cooldown_ms : Int64
  next_allowed_ms : Int64
  deriving DecidableEq, Repr, ToJson, FromJson

/-- JSON body returned on `429 Too Many Requests` cooldown refusal. -/
lanes_data structure CooldownErrorResponse where
  error : String
  retry_after_ms : Nat
  deriving DecidableEq, Repr, ToJson, FromJson

/-- JSON body returned by `GET /api/cooldown`. -/
lanes_data structure CooldownStatusResponse where
  cooldown_ms : Int64
  remaining_ms : Nat
  deriving DecidableEq, Repr, ToJson, FromJson

/-- JSON body returned by `GET /api/stats`. -/
lanes_data structure StatsResponse where
  active_users : Nat
  window_ms : Int64
  deriving DecidableEq, Repr, ToJson, FromJson

/-- JSON body returned on `400 Bad Request` / `500` errors. -/
lanes_data structure ErrorResponse where
  error : String
  message : String
  deriving DecidableEq, Repr, ToJson, FromJson

/-- Normalize a resolved IP address into a stable rate-limit / cooldown actor key:
IPv4 exact, IPv6 grouped by `/64` prefix (matching `Lanes.Db.Live`). -/
def normalizeIpKey : Option Ip.Addr → String
  | none => "ip:unknown"
  | some (.v4 n) => "ip:" ++ Ip.print (.v4 n)
  | some (.v6 n) =>
    let pfx : Ip.Prefix := ⟨.v6 n, 64, by simp [Ip.Addr.width]⟩
    "ip:" ++ Ip.print pfx.masked.addr

/-- Actor key for `req` under `proxy`. -/
def actorKeyOf (proxy : TrustedProxyConfig) (req : Http.Request) : String :=
  normalizeIpKey (req.resolveClient proxy).clientIp

/-- Parse optional `?after=<int64>` query parameter for WebSocket resume cursor. -/
def parseAfterCursor (req : Http.Request) : Int64 :=
  match req.query.find? (fun (k, _) => k == "after") with
  | some (_, v) =>
    match v.toInt? with
    | some n => if 0 ≤ n then Int64.ofInt n else 0
    | none => 0
  | none => 0

/-- Drop repeated ids, keeping the first occurrence so commit order is preserved. A single
announcement batch can name the same `pixel_events` key more than once (observed live: every
key appeared twice per frame), so dedupe before fetching and encoding. -/
def dedupIds (ids : List Int64) : List Int64 :=
  (ids.foldl (init := ((∅ : Std.HashSet Int64), ([] : List Int64))) fun (seen, acc) i =>
    if seen.contains i then (seen, acc) else (seen.insert i, i :: acc)).2.reverse

/-- Encode a batch of `PixelEvent`s into one compact JSON array frame `[[id,x,y,color],...]`. -/
def encodeEventBatch (events : List PixelEvent) : WebSocket.Message :=
  let items := events.map fun e => s!"[{e.id},{e.x},{e.y},{e.color}]"
  .text ("[" ++ ",".intercalate items ++ "]")

/-- Subscribe before loading a fresh canvas. Event IDs are unique but not commit ordered.
Use announcement keys to read the current color even if an older event arrives late. -/
def boardStream (req : Request) : Bool :=
  req.query.contains ("stream", "1")

def boardChanges (cs : List Db.Change) : QueryM PixelPageDb Empty (Option (List WebSocket.Message)) := do
  let some keys := PixelPageDb.pixelsRef.keysFromChanges cs | return none
  let ids := dedupIds keys
  if ids.isEmpty then return some []
  let rows ← PixelPageDb.pixelsRef.getManyChunked ids
  if rows.length != ids.length then return none
  let items := rows.map fun p => s!"[{p.id % 512},{p.id / 512},{p.color}]"
  return some [.text ("[" ++ ",".intercalate items ++ "]")]

/-- Advance `cursor` and produce at most one batched delta frame for `rows`. -/
def deltaStep (cursor : Int64) (rows : List PixelEvent) : Int64 × List WebSocket.Message :=
  match rows with
  | [] => (cursor, [])
  | _ =>
    let nextCursor := (rows.getLast?.map (·.id)).getD cursor
    (nextCursor, [encodeEventBatch rows])

/-- The HTML shell for the 512×512 interactive pixel canvas. -/
def Page : Html :=
  <html lang="en">
    <head>
      <meta charset="utf-8"/>
      <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no"/>
      <title>"PixelPage — 512×512 Collaborative Canvas"</title>
      <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600&display=swap"/>
      {Html.rawStyle styleCss}
    </head>
    <body>
      <canvas id={viewportId}></canvas>
      <header class="hud-top">
        <div class="bar">
          <span class="brand">"PixelPage"</span>
          <span class="sep"></span>
          <span class="status">
            <span id={statusDotId} class="status-dot"></span>
            <span id={statusTextId} class="brand-sub">"Loading..."</span>
          </span>
        </div>
        <div class="bar hud-center">
          <span id={coordsId} class="mono readout">"(-, -)"</span>
          <span class="sep"></span>
          <span id={zoomId} class="mono zoom-val">"2x"</span>
          <span class="sep"></span>
          <span id={cooldownId} class="mono cooldown ready">"Ready"</span>
        </div>
        <div class="controls">
          <button id={btnZoomOutId} class="icon-btn" type="button" title="Zoom out (-)">"−"</button>
          <button id={btnZoomInId} class="icon-btn" type="button" title="Zoom in (+)">"+"</button>
          <button id={btnResetId} class="icon-btn text-btn" type="button" title="Reset view (0)">"Fit"</button>
        </div>
      </header>
      <div id={toastId} class="toast" role="status" aria-live="polite"></div>
      <footer class="dock">
        <div id={paletteId} class="palette" role="group" aria-label="Color palette"></div>
      </footer>
      <script src={s!"{appScript.url}?v={hash appJs}"} defer></script>
    </body>
  </html>

/-- `GET /`: serve the HTML shell. -/
def homeHandler : Http.ReadHandlerM PixelPageDb PixelError Http.Response :=
  return .html Page.document

/-- `GET /api/canvas`: materialize all painted pixels into a 256 KiB binary buffer and attach
the latest event id in `X-PixelPage-Cursor`. -/
def canvasHandler : Http.ReadHandlerM PixelPageDb PixelError Http.Response := do
  match ← Http.HandlerM.query loadCanvas.ofTotal with
  | .ok snap =>
    let raw := materializeCanvas snap
    return {
      status := 200
      headers := [
        ("content-type", "application/octet-stream"),
        ("cache-control", "public, max-age=1"),
        ("x-pixelpage-cursor", toString snap.cursor)
      ]
      body := raw
    }
  | .error _ =>
    return Http.Response.ofJson ({ error := "internal", message := "failed to read canvas" } : ErrorResponse) 500

/-- `GET /api/cooldown`: return configured cooldown and remaining wait for the caller's IP. -/
def cooldownHandler (config : Config) (proxy : TrustedProxyConfig) (req : Http.Request) :
    Http.ReadHandlerM PixelPageDb PixelError Http.Response := do
  let actor := actorKeyOf proxy req
  match ← Http.HandlerM.query (checkCooldown config.cooldownMs actor).ofTotal with
  | .ok remaining =>
    return Http.Response.ofJson ({ cooldown_ms := config.cooldownMs.val, remaining_ms := remaining } : CooldownStatusResponse)
  | .error _ =>
    return Http.Response.ofJson ({ error := "internal", message := "failed to read cooldown" } : ErrorResponse) 500

/-- `GET /api/stats`: return distinct active actors in the last 60s across all replicas. -/
def statsHandler : Http.ReadHandlerM PixelPageDb PixelError Http.Response := do
  match ← Http.HandlerM.query countActiveActors.ofTotal with
  | .ok active =>
    return (Http.Response.ofJson ({ active_users := active, window_ms := activeWindowMs } : StatsResponse) 200)
      |>.withHeader "cache-control" "public, max-age=1"
  | .error _ =>
    return Http.Response.ofJson ({ error := "internal", message := "failed to read stats" } : ErrorResponse) 500

/-- `POST /api/pixels`: parse JSON `{ x, y, color }`, validate bounds, and commit `Cmd.placePixel`. -/
def placePixelHandler (config : Config) (proxy : TrustedProxyConfig) (req : Http.Request) :
    Http.HandlerM PixelPageDb PixelError Cmd Http.Response := do
  match req.decodeJson (α := PlaceRequest) with
  | .error _ =>
    return Http.Response.ofJson ({ error := "invalid_json", message := "Expected JSON { x, y, color }" } : ErrorResponse) 400
  | .ok body =>
    match Coord.ofInt64? body.x, Coord.ofInt64? body.y, ColorIdx.ofInt64? body.color with
    | some x, some y, some color =>
      let actor := actorKeyOf proxy req
      match ← Http.HandlerM.cmd (.placePixel actor x y color) with
      | .ok res =>
        return Http.Response.ofJson ({
          event_id := res.event.id
          x := res.event.x
          y := res.event.y
          color := res.event.color
          cooldown_ms := config.cooldownMs.val
          next_allowed_ms := res.next_allowed_ms
        } : PlaceResponse) 200
      | .error (.cooldown rem) =>
        let retryAfterSec := max 1 ((rem + 999) / 1000)
        return (Http.Response.ofJson ({ error := "cooldown", retry_after_ms := rem } : CooldownErrorResponse) 429)
          |>.withHeader "retry-after" (toString retryAfterSec)
    | _, _, _ =>
      return Http.Response.ofJson ({ error := "out_of_bounds", message := s!"x,y must be 0..{boardWidth - 1} and color 0..{paletteSize - 1}" } : ErrorResponse) 400

/-- Per-IP anti-flood token bucket sized for 32-core `RateLimitPolicy.forCore` division
(320 burst / 128 req/s total → 10 burst / 4 req/s per core on 32 vCPUs). Per-pixel cooldowns
are enforced atomically and globally in PostgreSQL via `placePixel`. -/
def globalRateLimit : RateLimitPolicy where
  config := {
    bucket := { burst := 320, count := 128, period_ms := 1000 }
    keys_max := 65536
    sweep_ms := 10000
  }
  keyOf := fun client _ => some (normalizeIpKey client.clientIp)

/-- WebSocket bounds for `/ws/pixels`: 20s ping, 60s idle timeout, 256 KiB per-socket outbox cap. -/
def wsConfig : WebSocket.Session.Config :=
  { ping_ms := 20_000, idle_ms := 60_000, outbox_max := 262_144 }

/-- The router's type. -/
abbrev Router :=
  Http.Router PixelPageDb PixelError Cmd

/-- Read & WebSocket sub-router (`GET /`, `/favicon.ico`, `/api/canvas`, `/api/cooldown`,
`/api/stats`, `/ws/pixels`, `/assets/*`). -/
def readSubRouter (config : Config) (proxy : TrustedProxyConfig) (origin : String) :
    Http.SubRouter PixelPageDb PixelError Cmd where
  name := "pixelpage"
  auth := { origin := some origin }
  endpoints := [
    .read "home" Routes.home .anon fun _ => homeHandler,
    .read "favicon" (.get (Path.seg "favicon.ico")) .anon fun _ => return Http.Response.empty 204,
    .read "canvas" Routes.canvas .anon fun _ => canvasHandler,
    .read "cooldown" Routes.cooldown .anon fun r => cooldownHandler config proxy r.request,
    .read "stats" Routes.stats .anon fun _ => statsHandler,
    .ws "ws-pixels" Routes.wsPixels .anon
      (onConnect := fun r => do
        if boardStream r.request then return .accept (0 : Int64) []
        let startCursor := parseAfterCursor r.request
        let checkAndRead : QueryM PixelPageDb Empty (Bool × Int64 × List PixelEvent) := do
          let (stillPresent, latestId) ← checkWsCursor startCursor
          if !stillPresent then
            return (false, latestId, [])
          else
            let rows ← eventsAfter startCursor 1025
            if rows.length > 1024 then return (false, startCursor, [])
            return (true, startCursor, rows)
        match ← Http.HandlerM.query checkAndRead.ofTotal with
        | .ok (false, latestId, _) =>
          return .accept latestId [.text "{\"resync\":true}"]
        | .ok (true, _, rows) =>
          let (cursor, msgs) := deltaStep startCursor rows
          return .accept cursor msgs
        | .error _ =>
          return .reject (Http.Response.text "failed to open pixel stream" 500))
      (onMessage := fun _ _ _ => return .close 1003 "push-only pixel stream")
      (watch := WsWatch.changesTotal
        (topic := fun r _ => if boardStream r.request then "board" else "canvas")
        (onChanges := fun _ topic cs => do
          if topic == "board" then return ← boardChanges cs
          match PixelPageDb.pixel_eventsRef.keysFromChanges cs with
          | none => return none
          | some [] => return some []
          | some ids =>
            let rows ← PixelPageDb.pixel_eventsRef.getManyChunked (dedupIds ids)
            if rows.isEmpty then return some []
            else return some [encodeEventBatch rows])
        (onLost := fun _ _ => [.text "{\"resync\":true}"]))
      (config := wsConfig),
    .static "assets" [stylesheet, appScript]
  ]

/-- Write sub-router (`POST /api/pixels`) with same-origin CSRF enforcement. Per-IP 5s cooldowns
are enforced atomically in PostgreSQL (`placePixel`), avoiding per-core `forCore` false 429s. -/
def writeSubRouter (config : Config) (proxy : TrustedProxyConfig) (origin : String)
    (_enableRateLimit : Bool := true) :
    Http.SubRouter PixelPageDb PixelError Cmd where
  name := "pixelpage-write"
  auth := { origin := some origin }
  rateLimit := none
  endpoints := [
    .write "place-pixel" Routes.placePixel .anon fun r => placePixelHandler config proxy r.request
  ]

/-- Complete PixelPage router for `origin`. -/
def router (config : Config) (proxy : TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool := true) : Router :=
  Http.Router.of
    [ (readSubRouter config proxy origin).mount
    , (writeSubRouter config proxy origin enableRateLimit).mount ]
    (proxy := proxy)
    (rateLimit := if enableRateLimit then some globalRateLimit else none)

end PixelPage.Web
