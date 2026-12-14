import Lanes.Check
import Lanes.Testing
import PixelPage.Model

/-!
Pure checks for `PixelPage`: the service model check (`modelCheck`) over `Web.router` with
fault injection (crashes, store failures, unknown outcomes), and the `Find.Db` counterexample
search (`searches`) over `cmdHandler`.
-/

namespace PixelPage.ServiceTests

open Lanes Lanes.Db Lanes.Check PixelPage

/-- Test config with a 5-second cooldown. -/
def config : Config := { cooldownMs := ⟨5000, by decide⟩ }

/-- Test origin used in loopback, model-check, and live in-memory tests. -/
def testOrigin : String := "http://127.0.0.1"

/-- Build a JSON `POST /api/pixels` request. -/
def postPixelReq (x y color : Int64) (origin : String := testOrigin) : Http.Request :=
  { Web.Routes.placePixel.request () ()
      [("origin", origin), ("content-type", "application/json")] with
    body := (toJson ({ x, y, color } : Web.PlaceRequest)).compress.toUTF8 }

/-- Model-check workload: two same-origin placements from the same IP (exercising commit + 429
cooldown refusal), one cross-origin placement (403), and a canvas read, with crash and store faults. -/
def checked : Service.Closed Http.Request PixelPageDb PixelError Nat :=
  let requests :=
    [ postPixelReq 10 20 5
    , postPixelReq 11 20 6
    , postPixelReq 12 20 7 "https://evil.example"
    , Web.Routes.cooldown.request () () ]
  service config {} testOrigin requests { crashes := 1, storeFails := 1, storeUnknowns := 1 }

instance : DecidableEq State := Service.instDecidableEqState
instance : BEq State := instBEqOfDecidableEq

/-- Exhaustive model check of `checked` against `properties`. -/
def modelCheck : IO Testing.Result := do
  let report := Check.search (Service.model checked) properties { states_max := 100000 }
    Service.Label.kind
  return .check "pixelpage in the service model: ValidBoard holds under crashes and store faults, \
    and reaches 200, 429, and 403" report (report.render (fun _ => "") reprStr)

/-- Candidate databases for `Find.Db` counterexample search. -/
def candidateDbs : List PixelPageDb :=
  let validChunk : ChunkRow :=
    { chunk_id := 0, pixels := setChunkPixel emptyChunkBytes 0 ⟨3, by decide⟩, updated_at_ms := 0 }
  let cd0 : CooldownRow := { actor_key := "ip:1.2.3.4", last_placed_ms := 0 }
  [ PixelPageDb.empty
  , { PixelPageDb.empty with chunks := TableMap.empty.upsert 0 validChunk }
  , { PixelPageDb.empty with
      chunks := TableMap.empty.upsert 0 validChunk
      cooldowns := TableMap.empty.upsert "ip:1.2.3.4" cd0 } ]

/-- Candidate placement inputs covering corners and multiple actors. -/
def candidateInputs : List (String × Coord × Coord × ColorIdx) :=
  [ ("ip:1.2.3.4", ⟨0, by decide⟩, ⟨0, by decide⟩, ⟨1, by decide⟩)
  , ("ip:1.2.3.4", ⟨511, by decide⟩, ⟨511, by decide⟩, ⟨31, by decide⟩)
  , ("ip:5.6.7.8", ⟨16, by decide⟩, ⟨16, by decide⟩, ⟨15, by decide⟩) ]

/-- `Find.Db` search: from every candidate database satisfying `ValidBoard`, every `placePixel`
command preserves `ValidBoard`. -/
def searches : List Find.Search :=
  let problem : Find.Db.Problem PixelPageDb (String × Coord × Coord × ColorIdx) PlacementResult PixelError := {
    handler := fun _ (actor, x, y, c) => (cmdHandler config).run (.placePixel actor x y c)
    invariants := [validBoard]
    dbs := candidateDbs
    requests := candidateInputs
    kinds := ["placePixel"]
    kind := fun _ => "placePixel"
    showState := fun db => [s!"chunks={db.chunks.entries.length}, events={db.pixel_events.entries.length}"]
  }
  [problem.toSearch "every placePixel command preserves ValidBoard"]

end PixelPage.ServiceTests
