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
    ((router config proxy origin enableRateLimit).decide req).isDone = true := by
  refine Router.forall_mutating_routes _ req hmut (fun ep hmem => ?_)
  have hmem' : ep ∈ (Http.Router.of
      [ (readSubRouter config proxy origin).mount
      , (writeSubRouter config proxy origin enableRateLimit).mount ]).endpoints := hmem
  revert hmem'
  refine Router.forall_mem_of (P := fun ep =>
      ep.matchesReq ((router config proxy origin enableRateLimit).normalizeReq req) = true →
      (ep.auth = AuthMode.required ∧
        ep.verifyOk ((router config proxy origin enableRateLimit).normalizeReq req) = false) ∨
      ((ep.policy).csrf = true ∧
        ep.csrfOk ((router config proxy origin enableRateLimit).normalizeReq req) = false))
    (fun sub hsub ep hep hm => ?_) ep
  simp only [List.mem_cons, List.not_mem_nil, or_false] at hsub
  rcases hsub with rfl | rfl
  · rw [Router.normalizeReq_strict (router config proxy origin enableRateLimit) req] at hm ⊢
    exact .inr (SubRouter.csrf_of_mem_mount _ rfl hep hmut hm
      (AuthScheme.checkCsrf_cross_origin _ req rfl rfl hbad rfl))
  · rw [Router.normalizeReq_strict (router config proxy origin enableRateLimit) req] at hm ⊢
    exact .inr (SubRouter.csrf_of_mem_mount _ rfl hep hmut hm
      (AuthScheme.checkCsrf_cross_origin _ req rfl rfl hbad rfl))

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

end PixelPage.Web
