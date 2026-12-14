import Lanes.Proofs
import Proofs.Checked
import Proofs.Web

/-!
Axiom gate: every headline theorem depends only on Lean's three standard axioms
(`[propext, Classical.choice, Quot.sound]`). Any `sorry` or extra axiom fails the build.
-/

/-- info: 'PixelPage.validBoard_always' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.validBoard_always

/-- info: 'PixelPage.validBoard_served' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.validBoard_served

/-- info: 'PixelPage.cmd_preserves' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.cmd_preserves

/-- info: 'PixelPage.prunes_preserve' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.prunes_preserve

/-- info: 'PixelPage.first_keeps' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.first_keeps

/-- info: 'PixelPage.placePixel_commits' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.placePixel_commits

/-- info: 'PixelPage.placePixel_refused_during_cooldown' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.placePixel_refused_during_cooldown

/-- info: 'PixelPage.pruneEventsBefore_commits' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.pruneEventsBefore_commits

/-- info: 'PixelPage.pruneCooldownsBefore_commits' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.pruneCooldownsBefore_commits

/-- info: 'PixelPage.chunkCoord_injective' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.chunkCoord_injective

/-- info: 'PixelPage.materializeCanvas_size' depends on axioms: [propext] -/
#guard_msgs in #print axioms PixelPage.materializeCanvas_size

/-- info: 'PixelPage.materializeCanvas_at' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.materializeCanvas_at

/-- info: 'PixelPage.cooldownElapsed_clock_skew' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.cooldownElapsed_clock_skew

/-- info: 'PixelPage.Web.router_routesDisjoint' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.Web.router_routesDisjoint

/-- info: 'PixelPage.Web.router_enforces_csrf' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.Web.router_enforces_csrf

/-- info: 'PixelPage.Web.router_405_on_wrong_method' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in #print axioms PixelPage.Web.router_405_on_wrong_method
