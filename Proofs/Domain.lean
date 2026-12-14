import Lanes.Proofs
import PixelPage.Model

/-!
# PixelPage domain theorems

Kernel-checked Lean 4 proofs for `PixelPage`:
- `validBoard_always`: every reachable SQL state satisfies `ValidBoard` (valid chunk ids `0..1023`,
  exact 256-byte chunk payloads with all palette indices `< 32`, and valid event coords/colors).
- `placePixel_commits`: when an actor's cooldown has elapsed, `placePixel` commits, writes the
  requested color to the exact chunk offset, leaves all other chunks untouched, advances the
  actor's cooldown timestamp, and leaves all other actors' cooldowns untouched.
- `placePixel_refused_during_cooldown`: when an actor's cooldown has not elapsed, `placePixel`
  aborts with `.cooldown` and commits nothing.
- `validBoard_served`: lifts `ValidBoard` to `Check.Service.model` over all router request
  interleavings, crashes, and store faults.
-/

namespace PixelPage

open Lanes Lanes.Db Lanes.Db.DbM Lanes.Check

/-- `chunkIdOf x y` is always in `[0, 1024)`. -/
theorem chunkIdOf_valid (x y : Coord) : 0 ≤ chunkIdOf x y ∧ chunkIdOf x y < 1024 := by
  have hx0 : (0 : Int) ≤ x.val.toInt := by simpa [Int64.le_iff_toInt_le] using x.property.1
  have hx1 : x.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x.property.2
  have hy0 : (0 : Int) ≤ y.val.toInt := by simpa [Int64.le_iff_toInt_le] using y.property.1
  have hy1 : y.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y.property.2
  have hlt1024 : (y.val.toInt / 16).toNat * 32 + (x.val.toInt / 16).toNat < 1024 := by omega
  have hlt63 : (y.val.toInt / 16).toNat * 32 + (x.val.toInt / 16).toNat < 2 ^ 63 := by omega
  unfold chunkIdOf
  rw [Int64.le_iff_toInt_le, Int64.lt_iff_toInt_lt, Int64.toInt_ofNat_of_lt hlt63]
  simp only [Int64.toInt_zero]
  have h1024 : (1024 : Int64).toInt = 1024 := by decide
  rw [h1024]
  exact ⟨by omega, by omega⟩

/-- `localOffsetOf x y` is always strictly less than `chunkBytes` (`256`). -/
theorem localOffsetOf_lt (x y : Coord) : localOffsetOf x y < chunkBytes := by
  have hx0 : (0 : Int) ≤ x.val.toInt := by simpa [Int64.le_iff_toInt_le] using x.property.1
  have hy0 : (0 : Int) ≤ y.val.toInt := by simpa [Int64.le_iff_toInt_le] using y.property.1
  unfold localOffsetOf chunkBytes
  dsimp only
  omega

/-- `ColorIdx.toByte` always has `.toNat < paletteSize` (`32`). -/
theorem ColorIdx.toByte_lt (color : ColorIdx) : color.toByte.toNat < paletteSize := by
  have h0 : (0 : Int) ≤ color.val.toInt := by simpa [Int64.le_iff_toInt_le] using color.property.1
  have h1 : color.val.toInt < 32 := by simpa [Int64.lt_iff_toInt_lt] using color.property.2
  unfold ColorIdx.toByte paletteSize
  simp only [UInt8.toNat, UInt8.ofNat, BitVec.toNat_ofNat]
  omega

/-- `emptyChunkBytes` has exact size `chunkBytes` (`256`), proved symbolically. -/
theorem emptyChunkBytes_size : emptyChunkBytes.size = chunkBytes := by
  change (Array.replicate chunkBytes (0 : UInt8)).size = chunkBytes
  exact Array.size_replicate

/-- A blank chunk satisfies `ValidChunkBytes`, proved symbolically without kernel unfolding. -/
theorem emptyChunkBytes_valid : ValidChunkBytes emptyChunkBytes := by
  refine ⟨emptyChunkBytes_size, ?_⟩
  unfold emptyChunkBytes
  rw [Array.all_eq_true]
  intro i hi
  rw [Array.getElem_replicate]
  decide

/-- Setting any byte of a valid chunk to a valid `ColorIdx` preserves `ValidChunkBytes`. -/
theorem setChunkPixel_valid {bs : ByteArray} (hbs : ValidChunkBytes bs) (offset : Nat)
    (color : ColorIdx) : ValidChunkBytes (setChunkPixel bs offset color) := by
  unfold setChunkPixel
  have hsz : bs.size = chunkBytes := hbs.1
  simp only [hsz, ↓reduceIte]
  split
  · rename_i hlt
    refine ⟨?_, ?_⟩
    · change (bs.data.set offset color.toByte hlt).size = chunkBytes
      rw [Array.size_set]
      exact hsz
    · rw [Array.all_eq_true]
      intro i hi
      have hi' : i < bs.data.size := by simpa [Array.size_set] using hi
      by_cases heq : offset = i
      · subst heq
        simp only [Array.getElem_set_self, decide_eq_true_eq]
        exact ColorIdx.toByte_lt color
      · rw [Array.getElem_set_ne hlt hi' heq]
        exact (Array.all_eq_true.mp hbs.2) i hi'
  · exact hbs

/-- Setting pixel at `offset < 256` on a 256-byte chunk stores `color.toByte` at `offset`. -/
theorem setChunkPixel_get {bs : ByteArray} (hbs : bs.size = chunkBytes) {offset : Nat}
    (ho : offset < chunkBytes) (color : ColorIdx) :
    (setChunkPixel bs offset color).data[offset]? = some color.toByte := by
  unfold setChunkPixel
  simp only [hbs, ↓reduceIte]
  have hlt : offset < bs.data.size := by
    have hsz : bs.data.size = chunkBytes := hbs
    omega
  simp only [hlt, ↓reduceDIte]
  rw [Array.getElem?_set_self hlt]

/-- Every command in `cmdHandler` preserves `ValidBoard`. -/
theorem cmd_preserves (config : Config) :
    CmdPreserves (cmdHandler config).run ValidBoard := by
  intro _ cmd m db hinv
  cases cmd with
  | placePixel actorKey x y color =>
    unfold cmdHandler placePixel
    have hcur : ValidChunkBytes (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes) := by
      cases hg : db.chunks.get (chunkIdOf x y) with
      | none => exact emptyChunkBytes_valid
      | some row =>
        exact (hinv.1 _ ((TableMap.get_some_iff_mem _ _ _).mp hg)).2.2
    have hstep :
        (db.chunks.upsert (chunkIdOf x y)
          { chunk_id := chunkIdOf x y
            pixels := setChunkPixel (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes)
              (localOffsetOf x y) color
            updated_at_ms := Int64.ofNat m.now_ms }).Every
          (fun (c : ChunkRow) => 0 ≤ c.chunk_id ∧ c.chunk_id < 1024 ∧ ValidChunkBytes c.pixels) :=
      TableMap.every_upsert hinv.1
        ⟨(chunkIdOf_valid x y).1, (chunkIdOf_valid x y).2, setChunkPixel_valid hcur (localOffsetOf x y) color⟩
    have hev : ∀ (eid : Int64),
        (db.pixel_events.upsert eid
          { id := eid, x := x.val, y := y.val, color := color.val, placed_at_ms := Int64.ofNat m.now_ms }).Every
          (fun (e : PixelEvent) => 0 ≤ e.x ∧ e.x < 512 ∧ 0 ≤ e.y ∧ e.y < 512 ∧ 0 ≤ e.color ∧ e.color < 32) :=
      fun eid => TableMap.every_upsert hinv.2
        ⟨x.property.1, x.property.2, y.property.1, y.property.2, color.property.1, color.property.2⟩
    db_wp
    cases hcd : db.cooldowns.get actorKey with
    | none =>
      db_wp
      intro eid
      exact ⟨hstep, hev eid⟩
    | some prev =>
      db_wp
      intro _ eid
      exact ⟨hstep, hev eid⟩

/-- Every retention prune task preserves `ValidBoard` (deleting rows from `pixel_events` or
`cooldowns` never introduces invalid chunks or events). -/
theorem prunes_preserve :
    ∀ t ∈ pruneTasks, t.Preserves ValidBoard := by
  intro t ht cutoff m db hinv
  simp only [pruneTasks, List.mem_cons, List.not_mem_nil, or_false] at ht
  rcases ht with rfl | rfl
  · unfold pruneEventsBefore
    db_wp
    refine ⟨hinv.1, TableMap.every_of_get fun k e hget => ?_⟩
    rw [TableMap.get_deleteWhere_snd] at hget
    cases hg : db.pixel_events.get k with
    | none => simp [hg] at hget
    | some v =>
      simp only [hg, Option.bind_some] at hget
      split at hget
      · cases hget
      · cases Option.some.inj hget
        exact hinv.2 (k, e) ((TableMap.get_some_iff_mem _ _ _).mp hg)
  · unfold pruneCooldownsBefore
    db_wp
    exact hinv

/-- The empty database satisfies `ValidBoard`. -/
theorem first_keeps : ValidBoard PixelPageDb.empty :=
  ⟨TableMap.every_empty _, TableMap.every_empty _⟩

/-- **The board invariant always holds in PostgreSQL/SQLite.** Every raw SQL state reachable via
any sequence of commands, retention prunes, retries, aborts, and crashes satisfies `ValidBoard`. -/
theorem validBoard_always (config : Config) : (writes config).Always ValidBoard :=
  App.Writes.always PixelPageDb.stores_empty first_keeps
    { commands := cmd_preserves config
      workers := by intro w hw; simp [writes] at hw
      prunes := prunes_preserve }

/-- **No request through the router breaks `ValidBoard`.** Lifted to `Check.Service.model` under
all interleavings, crashes, and store faults. -/
theorem validBoard_served {X R D OE : Type} [BEq X] (config : Config)
    (proxy : Http.TrustedProxyConfig) (origin : String)
    (app : Service.Setup X PixelPageDb PixelError Unit Unit R D OE)
    (hdb : app.db = PixelPageDb.empty)
    (htask : ∀ x, ∃ observe request, app.task x = route config proxy origin observe request)
    (htaskAt : app.taskAt = none := by rfl) :
    (Service.model app).toSpec.Invariant fun s => ValidBoard s.db :=
  Service.invariant app (hdb ▸ first_keeps) (fun x => by
    obtain ⟨observe, request, h⟩ := htask x
    rw [h]
    exact (routes config).task_preserves _ (cmd_preserves config) _)
    (htaskAt := htaskAt)

/-- **Commit witness for `placePixel`**: when `actorKey` is not on cooldown and `ValidBoard db`
holds, `placePixel` commits, sets the target pixel in its 16×16 chunk, leaves every other chunk
untouched, updates `actorKey`'s cooldown to `Int64.ofNat m.now_ms`, and leaves every other
actor's cooldown untouched. -/
theorem placePixel_commits (cooldownMs : CooldownMs) (actorKey : String) (x y : Coord)
    (color : ColorIdx) {m : Moment} {db : PixelPageDb}
    (hinv : ValidBoard db)
    (hready : ∀ prev, db.cooldowns.get actorKey = some prev →
      cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) :
    (placePixel cooldownMs actorKey x y color).wpTotal (fun r db' =>
      r.event.x = x.val ∧
      r.event.y = y.val ∧
      r.event.color = color.val ∧
      r.event.placed_at_ms = Int64.ofNat m.now_ms ∧
      (∃ ch, db'.chunks.get (chunkIdOf x y) = some ch ∧
        ch.pixels.data[localOffsetOf x y]? = some color.toByte) ∧
      (∀ k, k ≠ chunkIdOf x y → db'.chunks.get k = db.chunks.get k) ∧
      db'.cooldowns.get actorKey = some { actor_key := actorKey, last_placed_ms := Int64.ofNat m.now_ms } ∧
      (∀ k, k ≠ actorKey → db'.cooldowns.get k = db.cooldowns.get k) ∧
      db'.pixel_events.get r.event.id = some r.event) m db := by
  have hcurSz : (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes).size = chunkBytes := by
    cases hg : db.chunks.get (chunkIdOf x y) with
    | none => exact emptyChunkBytes_size
    | some row => exact (hinv.1 _ ((TableMap.get_some_iff_mem _ _ _).mp hg)).2.2.1
  have hnextGet : (setChunkPixel (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes)
      (localOffsetOf x y) color).data[localOffsetOf x y]? = some color.toByte :=
    setChunkPixel_get hcurSz (localOffsetOf_lt x y) color
  unfold placePixel
  db_wp
  cases hcd : db.cooldowns.get actorKey with
  | none =>
    db_wp
    intro eid
    generalize hpx : setChunkPixel (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes)
      (localOffsetOf x y) color = nextPx at hnextGet ⊢
    refine ⟨?_, ?_, ?_, ?_, ?_⟩
    · exact ⟨{ chunk_id := chunkIdOf x y, pixels := nextPx, updated_at_ms := Int64.ofNat m.now_ms },
        by simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte], hnextGet⟩
    · intro k hk; simp only [TableMap.get_upsert, beq_iff_eq, hk, ↓reduceIte]
    · simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte]
    · intro k hk; simp only [TableMap.get_upsert, beq_iff_eq, hk, ↓reduceIte]
    · simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte]
  | some prev =>
    have hel : cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true := hready prev hcd
    simp only [hel, Bool.not_true, Bool.false_eq_true, ↓reduceIte]
    db_wp
    intro eid
    generalize hpx : setChunkPixel (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes)
      (localOffsetOf x y) color = nextPx at hnextGet ⊢
    refine ⟨?_, ?_, ?_, ?_, ?_⟩
    · exact ⟨{ chunk_id := chunkIdOf x y, pixels := nextPx, updated_at_ms := Int64.ofNat m.now_ms },
        by simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte], hnextGet⟩
    · intro k hk; simp only [TableMap.get_upsert, beq_iff_eq, hk, ↓reduceIte]
    · simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte]
    · intro k hk; simp only [TableMap.get_upsert, beq_iff_eq, hk, ↓reduceIte]
    · simp only [TableMap.get_upsert, beq_self_eq_true, ↓reduceIte]

/-- **Strict cooldown enforcement**: if `actorKey` placed a pixel too recently (within `cooldownMs`),
`placePixel` aborts with `.cooldown` and commits nothing. -/
theorem placePixel_refused_during_cooldown (cooldownMs : CooldownMs) (actorKey : String)
    (x y : Coord) (color : ColorIdx) {m : Moment} {db : PixelPageDb} {prev : CooldownRow}
    (hcd : db.cooldowns.get actorKey = some prev)
    (hwait : cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = false) :
    (placePixel cooldownMs actorKey x y color).wpResult (fun _ _ => False)
      (· = .cooldown (cooldownRemainingMs prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs)) m db := by
  unfold placePixel
  db_wp
  simp only [hcd, hwait, Bool.not_false, ↓reduceIte]
  db_wp

/-- **Commit witness for `pruneEventsBefore`**: pruning old `pixel_events` always commits and
leaves `chunks` and `cooldowns` untouched. -/
theorem pruneEventsBefore_commits (cutoffMs : Int64) (m : Moment) (db : PixelPageDb) :
    (pruneEventsBefore cutoffMs).wpTotal (fun _ db' =>
      db'.chunks = db.chunks ∧ db'.cooldowns = db.cooldowns) m db := by
  unfold pruneEventsBefore
  db_wp

/-- **Commit witness for `pruneCooldownsBefore`**: pruning expired `cooldowns` always commits and
leaves `chunks` and `pixel_events` untouched. -/
theorem pruneCooldownsBefore_commits (cutoffMs : Int64) (m : Moment) (db : PixelPageDb) :
    (pruneCooldownsBefore cutoffMs).wpTotal (fun _ db' =>
      db'.chunks = db.chunks ∧ db'.pixel_events = db.pixel_events) m db := by
  unfold pruneCooldownsBefore
  db_wp

end PixelPage
