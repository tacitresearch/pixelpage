import Lanes.Check
import PixelPage.Web

/-!
`pixelpage` as `Check.Service.model` runs it, and the properties its model check searches.
Both `Proofs/` and `Tests/` import this module; `Main` does not.
-/

namespace PixelPage

open Lanes Lanes.Db Lanes.Check

/-- The router's commands as the store runs them. -/
def routes (config : Config) :
    Service.Routes PixelPageDb PixelError Cmd Unit Unit where
  cmd c := (cmdHandler config).run c

/-- A request as a task: what `Web.router` (with rate limits off for deterministic model checking)
decides for it, answered as `observe` reads the response. -/
def route {R : Type} (config : Config) (proxy : Http.TrustedProxyConfig) (origin : String)
    (observe : Http.Response → R) (request : Http.Request) :
    Workflow PixelPageDb PixelError Unit Unit R :=
  (routes config).decide (Web.router config proxy origin false) observe request

/-- `pixelpage` as `Check.Service.model` runs it from the empty database under `faults`. -/
def service (config : Config) (proxy : Http.TrustedProxyConfig) (origin : String)
    (requests : List Http.Request) (faults : Service.Faults := {}) :
    Service.Closed Http.Request PixelPageDb PixelError Nat where
  task := route config proxy origin (·.status)
  db := PixelPageDb.empty
  todo := requests
  faults

/-- A state of `service`'s runs. -/
abbrev State := Service.State Http.Request PixelPageDb Unit Nat Unit

/-- Model-check properties: `ValidBoard` holds in every reachable state, and the search reaches
both a committed pixel placement (`200`), a cooldown refusal (`429`), and a cross-origin refusal (`403`). -/
def properties : List (Check.Property State) :=
  [ validBoard.always (·.db),
    .sometimes "a pixel placement commits" fun s => s.results.any (·.2 == 200),
    .sometimes "a rapid repeat placement is refused with 429" fun s => s.results.any (·.2 == 429),
    .sometimes "a cross-origin placement is refused with 403" fun s => s.results.any (·.2 == 403) ]

end PixelPage
