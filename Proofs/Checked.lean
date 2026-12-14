import Lanes.Proofs
import Proofs.Domain
import Tests.Service

/-!
Connects `PixelPage.validBoard_served` directly to the model-check workload `Tests.Service.checked`.
-/

namespace PixelPage.ServiceTests

open Lanes Lanes.Check PixelPage

/-- `PixelPage.validBoard_served` applies directly to the `checked` workload run by `lake test`. -/
example : (Service.model checked).toSpec.Invariant fun s => ValidBoard s.db :=
  validBoard_served config {} testOrigin checked rfl fun _ => ⟨_, _, rfl⟩

end PixelPage.ServiceTests
