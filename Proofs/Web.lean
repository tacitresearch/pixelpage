import Lanes.Proofs
import PixelPage.Web

/-!
# PixelPage web & router theorems

Proves that `Web.router` has disjoint routes, enforces same-origin CSRF on every mutating request
(including `POST /api/pixels`), and answers `405 Method Not Allowed` on unsupported methods.
-/

namespace PixelPage.Web

open Lanes Lanes.Http

/-- **No two routes overlap or share a name.** -/
theorem router_routesDisjoint (config : Config) (proxy : TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool) :
    (router config proxy origin enableRateLimit).routesDisjoint = true := by
  cases enableRateLimit <;> rfl

/-- **Every state-changing request requires the same origin**: a mutating request that fails
`sameOrigin origin` is rejected before any database query or transaction runs. -/
theorem router_enforces_csrf (config : Config) (proxy : TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool) (req : Request)
    (hmut : req.method.isMutating = true) (hbad : req.sameOrigin origin = false) :
    ((router config proxy origin enableRateLimit).decide req).isDone = true :=
  Router.enforces_csrf_of_subrouters req hmut fun sub hsub ep hep hm => by
    simp only [List.mem_cons, List.not_mem_nil, or_false] at hsub
    rcases hsub with rfl | rfl
    · exact SubRouter.csrf_of_mem_mount _ rfl hep hmut hm
        (AuthScheme.checkCsrf_cross_origin _ req rfl rfl hbad rfl)
    · exact SubRouter.csrf_of_mem_mount _ rfl hep hmut hm
        (AuthScheme.checkCsrf_cross_origin _ req rfl rfl hbad rfl)

/-- **Wrong HTTP method on a served path returns `405 Method Not Allowed`.** -/
theorem router_405_on_wrong_method (config : Config) (proxy : TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool) (req : Request)
    (hserved : (router config proxy origin enableRateLimit).allowedMethods req.path ≠ [])
    (hnot : req.method ∉ (router config proxy origin enableRateLimit).allowedMethods req.path) :
    ∃ resp, (router config proxy origin enableRateLimit).decide req = .done (.response resp) ∧
      resp.status = 405 := by
  refine ⟨_, Router.methodNotAllowed_405 _ req hnot (by simpa using hserved)
    (hnotRedir := TrailingSlashPolicy.redirectTarget?_strict req)
    (hnotSubPre := Router.subPreflight?_eq_none _ req rfl), ?_⟩
  simp [router]

/-- **Cross-Site WebSocket Hijacking (CSWSH) guard**: any browser WebSocket upgrade carrying an
`Origin` header that does not match `origin` is rejected fail-closed (`checkWsOrigin = false`)
by `readSubRouter`'s policy. -/
theorem readSubRouter_ws_enforces_origin (config : Config) (proxy : TrustedProxyConfig)
    (origin origHdr : String) (req : Request) (auth : Option (AuthenticatedAs Unit))
    (hhdr : req.header? "origin" = some origHdr) (hbad : req.sameOrigin origin = false) :
    checkWsOrigin (readSubRouter config proxy origin).auth
      ((readSubRouter config proxy origin).defaultPolicy.getD {}) req auth = false :=
  checkWsOrigin_cross_origin_false _ _ req auth origin origHdr rfl rfl hhdr hbad

end PixelPage.Web
