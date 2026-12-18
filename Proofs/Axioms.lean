import Lanes.Proofs
import Proofs.Checked
import Proofs.Web

/-!
Axiom gate: every headline theorem depends only on Lean's three standard axioms
(`[propext, Classical.choice, Quot.sound]`). Any `sorry` or extra axiom fails the build.
-/

lanes_gate [
  PixelPage.validBoard_always,
  PixelPage.validBoard_served,
  PixelPage.cmd_preserves,
  PixelPage.prunes_preserve,
  PixelPage.first_keeps,
  PixelPage.migration0002_keeps,
  PixelPage.placePixel_commits,
  PixelPage.placePixel_preserves_other_pixels,
  PixelPage.placePixel_refused_during_cooldown,
  PixelPage.pruneEventsBefore_commits,
  PixelPage.pruneCooldownsBefore_commits,
  PixelPage.pixelId_injective,
  PixelPage.materializeCanvas_size,
  PixelPage.materializeCanvas_at,
  PixelPage.materializeCanvas_of_unique_pixel,
  PixelPage.cooldownElapsed_clock_skew,
  PixelPage.Web.router_routesDisjoint,
  PixelPage.Web.router_enforces_csrf,
  PixelPage.Web.router_405_on_wrong_method,
  PixelPage.Web.readSubRouter_ws_enforces_origin
]
