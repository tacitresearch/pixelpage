import PixelPage.Migrations
import PixelPage.Web

/-!
# Serving PixelPage

Pure `App.Config` wired from `Setup`: `Main.lean` adds the PostgreSQL/SQLite drivers and runs it,
while `Tests/` can run the exact same `App.Config` in memory.
-/

namespace PixelPage.Serve

open Lanes

/-- `pixelpage` as `App.run` serves it under `s` (without database drivers; `Main` adds them). -/
def app (s : Setup) : App.Config PixelPageDb PixelError Cmd :=
  let proxy : Http.TrustedProxyConfig := { trustedCidrs := s.trustedCidrs.cidrs }
  { name := "pixelpage"
    migrations
    writes := writes s.config
    router := fun origin => Web.router s.config proxy origin
    env := some s.env
    options := fun _ opts => { opts with publicSnapshots :=
      [{ endpoint := "canvas", windowMs := 5000, path := ["api", "canvas"], metadata := ["x-pixelpage-cursor"] },
       { endpoint := "stats", path := ["api", "stats"] }] }
    server := { App.serverConfig with
      cores := 0
      -- Dispatch to the least loaded core, including on hosts where reusePort skews.
      reusePort := false
      connections_max := s.connectionsMax
      accepts_max := 1024
      gate := { pending_max := 8192 }
      ops := { App.serverConfig.ops with
        metricsAccess := match s.metricsToken with
          | some tok => .token tok
          | none => .loopback } } }

end PixelPage.Serve
