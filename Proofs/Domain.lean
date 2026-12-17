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

/-- Setting pixel at `off₁` on a 256-byte chunk leaves every other offset `off₂ ≠ off₁` unchanged. -/
theorem setChunkPixel_get_ne {bs : ByteArray} (hbs : bs.size = chunkBytes)
    {off₁ off₂ : Nat} (hne : off₁ ≠ off₂) (color : ColorIdx) :
    (setChunkPixel bs off₁ color).data[off₂]? = bs.data[off₂]? := by
  unfold setChunkPixel
  simp only [hbs, ↓reduceIte]
  split
  · rename_i hlt
    rw [Array.getElem?_set_ne hlt hne]
  · rfl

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

/-- **Chunk coordinate injectivity**: no two distinct pixels `(x₁, y₁) ≠ (x₂, y₂)` can ever map
to the same `(chunkIdOf, localOffsetOf)` slot. -/
theorem chunkCoord_injective {x₁ y₁ x₂ y₂ : Coord}
    (hcid : chunkIdOf x₁ y₁ = chunkIdOf x₂ y₂)
    (hoff : localOffsetOf x₁ y₁ = localOffsetOf x₂ y₂) :
    x₁ = x₂ ∧ y₁ = y₂ := by
  have hx10 : (0 : Int) ≤ x₁.val.toInt := by simpa [Int64.le_iff_toInt_le] using x₁.property.1
  have hx11 : x₁.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x₁.property.2
  have hy10 : (0 : Int) ≤ y₁.val.toInt := by simpa [Int64.le_iff_toInt_le] using y₁.property.1
  have hy11 : y₁.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y₁.property.2
  have hx20 : (0 : Int) ≤ x₂.val.toInt := by simpa [Int64.le_iff_toInt_le] using x₂.property.1
  have hx21 : x₂.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x₂.property.2
  have hy20 : (0 : Int) ≤ y₂.val.toInt := by simpa [Int64.le_iff_toInt_le] using y₂.property.1
  have hy21 : y₂.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y₂.property.2
  have h1lt : (y₁.val.toInt / 16).toNat * 32 + (x₁.val.toInt / 16).toNat < 2 ^ 63 := by omega
  have h2lt : (y₂.val.toInt / 16).toNat * 32 + (x₂.val.toInt / 16).toNat < 2 ^ 63 := by omega
  have hcidInt : (chunkIdOf x₁ y₁).toInt = (chunkIdOf x₂ y₂).toInt := congrArg Int64.toInt hcid
  unfold chunkIdOf at hcidInt
  dsimp only at hcidInt
  rw [Int64.toInt_ofNat_of_lt h1lt, Int64.toInt_ofNat_of_lt h2lt] at hcidInt
  unfold localOffsetOf at hoff
  dsimp only at hoff
  have hxEq : x₁.val.toInt = x₂.val.toInt := by omega
  have hyEq : y₁.val.toInt = y₂.val.toInt := by omega
  exact ⟨Subtype.ext (Int64.toInt_inj.mp hxEq), Subtype.ext (Int64.toInt_inj.mp hyEq)⟩

/-- `ByteArray.copySlice` preserves `dest.size` when both source and destination slices are in bounds. -/
theorem copySlice_size (src dest : ByteArray) (srcOff dstOff len : Nat) (exact : Bool)
    (hs : srcOff + len ≤ src.size) (hd : dstOff + len ≤ dest.size) :
    (ByteArray.copySlice src srcOff dest dstOff len exact).size = dest.size := by
  simp only [ByteArray.copySlice, ByteArray.size, Array.size_append, Array.size_extract] at hs hd ⊢
  omega

/-- `blitChunkRows` preserves the 262,144-byte board buffer size. -/
theorem blitChunkRows_size (pixels : ByteArray) (cx cy rows : Nat) (buf : ByteArray)
    (hcx : cx < chunksPerSide) (hcy : cy < chunksPerSide) (hr : rows ≤ chunkSize)
    (hp : pixels.size = chunkBytes) (hb : buf.size = boardWidth * boardHeight) :
    (blitChunkRows pixels cx cy rows buf).size = boardWidth * boardHeight := by
  induction rows generalizing buf with
  | zero => exact hb
  | succ r ih =>
    unfold blitChunkRows
    have hstep :
        (ByteArray.copySlice pixels (r * chunkSize) buf
          ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).size =
          boardWidth * boardHeight := by
      rw [copySlice_size]
      · exact hb
      · simp only [chunkBytes, chunkSize] at hp hr ⊢; omega
      · simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega
    exact ih _ (by omega) hstep

/-- `blitChunk` preserves the 262,144-byte board buffer size. -/
theorem blitChunk_size (buf : ByteArray) (ch : ChunkRow)
    (hb : buf.size = boardWidth * boardHeight) :
    (blitChunk buf ch).size = boardWidth * boardHeight := by
  unfold blitChunk
  dsimp only
  split
  · rename_i h
    refine blitChunkRows_size ch.pixels _ _ chunkSize buf ?_ ?_ (Nat.le_refl _) h.2.2 hb
    · simp only [chunksPerSide, chunkCount] at h ⊢; omega
    · simp only [chunksPerSide, chunkCount] at h ⊢; omega
  · exact hb

/-- **`materializeCanvas` always produces an exact 262,144-byte (`512×512`) buffer.** -/
theorem materializeCanvas_size (snap : CanvasSnapshot) :
    (materializeCanvas snap).size = boardWidth * boardHeight := by
  unfold materializeCanvas
  have hfold : ∀ (cs : List ChunkRow) (acc : ByteArray),
      acc.size = boardWidth * boardHeight →
      (cs.foldl blitChunk acc).size = boardWidth * boardHeight := by
    intro cs
    induction cs with
    | nil => intro acc h; exact h
    | cons c rest ih => intro acc h; exact ih (blitChunk acc c) (blitChunk_size acc c h)
  refine hfold snap.chunks emptyBoardBytes ?_
  change (Array.replicate (boardWidth * boardHeight) (0 : UInt8)).size = boardWidth * boardHeight
  exact Array.size_replicate

/-- Reading a byte inside the destination slice of `ByteArray.copySlice` returns the corresponding
source byte; reading outside the destination slice leaves `dest` unchanged. -/
theorem copySlice_getElem_eq (src dest : ByteArray) (srcOff dstOff len : Nat) (exact : Bool)
    (hs : srcOff + len ≤ src.size) (hd : dstOff + len ≤ dest.size) (i : Nat)
    (hi : i < (ByteArray.copySlice src srcOff dest dstOff len exact).data.size) :
    (ByteArray.copySlice src srcOff dest dstOff len exact).data[i]'hi =
      if h : dstOff ≤ i ∧ i < dstOff + len then
        src.data[srcOff + (i - dstOff)]'(by
          have hs' : srcOff + len ≤ src.data.size := hs
          omega)
      else
        dest.data[i]'(by
          have hsz : (ByteArray.copySlice src srcOff dest dstOff len exact).data.size = dest.data.size :=
            copySlice_size src dest srcOff dstOff len exact hs hd
          omega) := by
  have hs' : srcOff + len ≤ src.data.size := hs
  have hd' : dstOff + len ≤ dest.data.size := hd
  have hmin : min len (src.data.size - srcOff) = len := by omega
  simp only [ByteArray.copySlice, hmin]
  split
  · rename_i hin
    rw [Array.getElem_append_left (by simp only [Array.size_append, Array.size_extract]; omega)]
    rw [Array.getElem_append_right (by simp only [Array.size_extract]; omega)]
    rw [Array.getElem_extract]
    simp only [Array.size_extract]
    congr 1; omega
  · rename_i hout
    by_cases hlt : i < dstOff
    · rw [Array.getElem_append_left (by simp only [Array.size_append, Array.size_extract]; omega)]
      rw [Array.getElem_append_left (by simp only [Array.size_extract]; omega)]
      rw [Array.getElem_extract]
      congr 1; omega
    · rw [Array.getElem_append_right (by simp only [Array.size_append, Array.size_extract]; omega)]
      rw [Array.getElem_extract]
      simp only [Array.size_append, Array.size_extract]
      congr 1; omega

/-- **`blitChunkRows` copies every pixel `(x, y)` in chunk `(cx, cy)` from `localOffsetOf x y`
into `y * 512 + x`.** -/
theorem blitChunkRows_getElem (pixels : ByteArray) (cx cy rows : Nat) (buf : ByteArray)
    (hcx : cx < chunksPerSide) (hcy : cy < chunksPerSide) (hr : rows ≤ chunkSize)
    (hp : pixels.size = chunkBytes) (hb : buf.size = boardWidth * boardHeight)
    (lx ly : Nat) (hlx : lx < chunkSize) (hly : ly < rows) :
    (blitChunkRows pixels cx cy rows buf).data[(cy * chunkSize + ly) * boardWidth + (cx * chunkSize + lx)]? =
      pixels.data[ly * chunkSize + lx]? := by
  induction rows generalizing buf with
  | zero => omega
  | succ r ih =>
    unfold blitChunkRows
    by_cases hlt : ly < r
    · exact ih _ (by omega)
        (by rw [copySlice_size]; exact hb
            · simp only [chunkBytes, chunkSize] at hp hr ⊢; omega
            · simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega) hlt
    · have hlyEq : ly = r := by omega
      -- Row `r` is written now; subsequent iterations only touch rows `< r`, preserving row `r`.
      have hpres : ∀ (k : Nat) (acc : ByteArray),
          k ≤ r → acc.size = boardWidth * boardHeight →
          (blitChunkRows pixels cx cy k acc).data[(cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx)]? =
            acc.data[(cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx)]? := by
        intro k
        induction k with
        | zero => intro acc _ _; rfl
        | succ m ihm =>
          intro acc hmk hacc
          unfold blitChunkRows
          have hsz' : (ByteArray.copySlice pixels (m * chunkSize) acc
              ((cy * chunkSize + m) * boardWidth + cx * chunkSize) chunkSize false).size =
              boardWidth * boardHeight := by
            rw [copySlice_size]; exact hacc
            · simp only [chunkBytes, chunkSize] at hp hr hmk ⊢; omega
            · simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hmk hacc ⊢; omega
          rw [ihm _ (by omega) hsz']
          have hidxLt : (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) < boardWidth * boardHeight := by
            simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hlx ⊢; omega
          have hszData : (ByteArray.copySlice pixels (m * chunkSize) acc
              ((cy * chunkSize + m) * boardWidth + cx * chunkSize) chunkSize false).data.size =
              boardWidth * boardHeight := hsz'
          have haccData : acc.data.size = boardWidth * boardHeight := hacc
          have h1 : (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) <
              (ByteArray.copySlice pixels (m * chunkSize) acc
                ((cy * chunkSize + m) * boardWidth + cx * chunkSize) chunkSize false).data.size := by omega
          have h2 : (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) < acc.data.size := by omega
          rw [Array.getElem?_eq_getElem h1, Array.getElem?_eq_getElem h2]
          congr 1
          rw [copySlice_getElem_eq pixels acc (m * chunkSize)
            ((cy * chunkSize + m) * boardWidth + cx * chunkSize) chunkSize false
            (by simp only [chunkBytes, chunkSize] at hp hr hmk ⊢; omega)
            (by simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hmk hacc ⊢; omega)]
          have hout : ¬(((cy * chunkSize + m) * boardWidth + cx * chunkSize ≤
              (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx)) ∧
              ((cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) <
              (cy * chunkSize + m) * boardWidth + cx * chunkSize + chunkSize)) := by
            simp only [boardWidth, chunkSize] at hlx ⊢; omega
          simp only [hout, ↓reduceDIte]
      have hszStep : (ByteArray.copySlice pixels (r * chunkSize) buf
          ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).size =
          boardWidth * boardHeight := by
        rw [copySlice_size]; exact hb
        · simp only [chunkBytes, chunkSize] at hp hr ⊢; omega
        · simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega
      rw [hlyEq, hpres r _ (Nat.le_refl r) hszStep]
      have hidxLt : (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) < boardWidth * boardHeight := by
        simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hlx ⊢; omega
      have hszStepData : (ByteArray.copySlice pixels (r * chunkSize) buf
          ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).data.size =
          boardWidth * boardHeight := hszStep
      have h1 : (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) <
          (ByteArray.copySlice pixels (r * chunkSize) buf
            ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).data.size := by omega
      have hpData : pixels.data.size = chunkBytes := hp
      have hsrcLt : r * chunkSize + lx < pixels.data.size := by
        simp only [chunkBytes, chunkSize] at hpData hr hlx ⊢; omega
      rw [Array.getElem?_eq_getElem h1, Array.getElem?_eq_getElem hsrcLt]
      congr 1
      rw [copySlice_getElem_eq pixels buf (r * chunkSize)
        ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false
        (by simp only [chunkBytes, chunkSize] at hp hr ⊢; omega)
        (by simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega)]
      have hin : ((cy * chunkSize + r) * boardWidth + cx * chunkSize ≤
          (cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx)) ∧
          ((cy * chunkSize + r) * boardWidth + (cx * chunkSize + lx) <
          (cy * chunkSize + r) * boardWidth + cx * chunkSize + chunkSize) := by
        omega
      simp only [hin, and_self, ↓reduceDIte]
      congr 1; omega

/-- **`blitChunk` writes pixel `(x, y)` of chunk `ch` to `y * 512 + x` from `localOffsetOf x y`.** -/
theorem materializeCanvas_at (buf : ByteArray) (ch : ChunkRow) (x y : Coord)
    (hb : buf.size = boardWidth * boardHeight)
    (hcid : ch.chunk_id = chunkIdOf x y)
    (hsz : ch.pixels.size = chunkBytes) :
    (blitChunk buf ch).data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? =
      ch.pixels.data[localOffsetOf x y]? := by
  have hx0 : (0 : Int) ≤ x.val.toInt := by simpa [Int64.le_iff_toInt_le] using x.property.1
  have hx1 : x.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x.property.2
  have hy0 : (0 : Int) ≤ y.val.toInt := by simpa [Int64.le_iff_toInt_le] using y.property.1
  have hy1 : y.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y.property.2
  have hcidValid := chunkIdOf_valid x y
  have hcid0 : (0 : Int) ≤ (chunkIdOf x y).toInt := by simpa [Int64.le_iff_toInt_le] using hcidValid.1
  have hcid1 : (chunkIdOf x y).toInt < 1024 := by
    have hlt := Int64.lt_iff_toInt_lt.mp hcidValid.2
    have h1024 : (1024 : Int64).toInt = 1024 := by decide
    omega
  have hcond : 0 ≤ ch.chunk_id.toInt ∧ ch.chunk_id.toInt < chunkCount ∧ ch.pixels.size = chunkBytes := by
    rw [hcid]; unfold chunkCount; exact ⟨hcid0, hcid1, hsz⟩
  unfold blitChunk
  dsimp only
  simp only [hcond, and_self, ↓reduceIte]
  have hcidNat : ch.chunk_id.toInt.toNat = (y.val.toInt / 16).toNat * 32 + (x.val.toInt / 16).toNat := by
    rw [hcid]; unfold chunkIdOf; dsimp only
    rw [Int64.toInt_ofNat_of_lt (by omega)]; omega
  have hcx : ch.chunk_id.toInt.toNat % chunksPerSide = (x.val.toInt / 16).toNat := by
    rw [hcidNat]; unfold chunksPerSide; omega
  have hcy : ch.chunk_id.toInt.toNat / chunksPerSide = (y.val.toInt / 16).toNat := by
    rw [hcidNat]; unfold chunksPerSide; omega
  have hidxEq : y.val.toInt.toNat * boardWidth + x.val.toInt.toNat =
      (ch.chunk_id.toInt.toNat / chunksPerSide * chunkSize + (y.val.toInt % 16).toNat) * boardWidth +
      (ch.chunk_id.toInt.toNat % chunksPerSide * chunkSize + (x.val.toInt % 16).toNat) := by
    rw [hcx, hcy]; unfold boardWidth chunkSize; omega
  rw [hidxEq]
  rw [blitChunkRows_getElem ch.pixels _ _ chunkSize buf
    (by rw [hcx]; unfold chunksPerSide; omega)
    (by rw [hcy]; unfold chunksPerSide; omega)
    (Nat.le_refl _) hsz hb
    (x.val.toInt % 16).toNat (y.val.toInt % 16).toNat
    (by unfold chunkSize; omega) (by unfold chunkSize; omega)]
  rfl

/-- **Clock-skew safety**: if the wall clock steps backwards (`nowMs < lastMs`) while `cooldownMs > 0`,
`cooldownElapsed` always returns `false` (never bypasses cooldown). -/
theorem cooldownElapsed_clock_skew {lastMs nowMs : Int64} {cooldownMs : CooldownMs}
    (hpos : 0 < cooldownMs.val) (hback : nowMs ≤ lastMs) :
    cooldownElapsed lastMs nowMs cooldownMs = false := by
  have h1 : (0 : Int) < cooldownMs.val.toInt := by simpa [Int64.lt_iff_toInt_lt] using hpos
  have h2 : nowMs.toInt ≤ lastMs.toInt := by simpa [Int64.le_iff_toInt_le] using hback
  unfold cooldownElapsed
  simp only [decide_eq_false_iff_not]
  omega

/-- **Intra-chunk & cross-chunk neighbor preservation**: placing a pixel at `(x, y)` leaves every
other pixel `(x', y') ≠ (x, y)` — including all 255 neighbors inside the same 16×16 chunk —
completely unchanged. -/
theorem placePixel_preserves_other_pixels (cooldownMs : CooldownMs) (actorKey : String)
    (x y : Coord) (color : ColorIdx) {m : Moment} {db : PixelPageDb}
    (hinv : ValidBoard db)
    (hready : ∀ prev, db.cooldowns.get actorKey = some prev →
      cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) :
    (placePixel cooldownMs actorKey x y color).wpTotal (fun _ db' =>
      ∀ (x' y' : Coord), (x' ≠ x ∨ y' ≠ y) →
        (((db'.chunks.get (chunkIdOf x' y')).map (·.pixels)).getD emptyChunkBytes).data[localOffsetOf x' y']? =
          (((db.chunks.get (chunkIdOf x' y')).map (·.pixels)).getD emptyChunkBytes).data[localOffsetOf x' y']?) m db := by
  have hcurSz : (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes).size = chunkBytes := by
    cases hg : db.chunks.get (chunkIdOf x y) with
    | none => exact emptyChunkBytes_size
    | some row => exact (hinv.1 _ ((TableMap.get_some_iff_mem _ _ _).mp hg)).2.2.1
  have hpres : ∀ (x' y' : Coord), (x' ≠ x ∨ y' ≠ y) →
      ∀ (now : Int64),
      ((((db.chunks.upsert (chunkIdOf x y)
        { chunk_id := chunkIdOf x y
          pixels := setChunkPixel (((db.chunks.get (chunkIdOf x y)).map (·.pixels)).getD emptyChunkBytes)
            (localOffsetOf x y) color
          updated_at_ms := now }).get (chunkIdOf x' y')).map (·.pixels)).getD emptyChunkBytes).data[localOffsetOf x' y']? =
        (((db.chunks.get (chunkIdOf x' y')).map (·.pixels)).getD emptyChunkBytes).data[localOffsetOf x' y']? := by
    intro x' y' hne now
    by_cases hcid : chunkIdOf x' y' = chunkIdOf x y
    · have hoffNe : localOffsetOf x y ≠ localOffsetOf x' y' := by
        intro heq
        have ⟨hx, hy⟩ := chunkCoord_injective hcid.symm heq
        rcases hne with h | h
        · exact h hx.symm
        · exact h hy.symm
      rw [hcid, TableMap.get_upsert]
      simp only [beq_self_eq_true, ↓reduceIte, Option.map_some, Option.getD_some]
      exact setChunkPixel_get_ne hcurSz hoffNe color
    · rw [TableMap.get_upsert]
      simp only [beq_iff_eq, hcid, ↓reduceIte]
  unfold placePixel
  db_wp
  cases hcd : db.cooldowns.get actorKey with
  | none =>
    db_wp
    intro eid x' y' hne
    exact hpres x' y' hne (Int64.ofNat m.now_ms)
  | some prev =>
    have hel : cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true := hready prev hcd
    simp only [hel, Bool.not_true, Bool.false_eq_true, ↓reduceIte]
    db_wp
    intro eid x' y' hne
    exact hpres x' y' hne (Int64.ofNat m.now_ms)

/-- `blitChunkRows` leaves every pixel outside chunk `(cx, cy)` untouched. -/
theorem blitChunkRows_preserves_other (pixels : ByteArray) (cx cy rows : Nat) (buf : ByteArray)
    (hcx : cx < chunksPerSide) (hcy : cy < chunksPerSide) (hr : rows ≤ chunkSize)
    (hp : pixels.size = chunkBytes) (hb : buf.size = boardWidth * boardHeight)
    (px py : Nat) (hpx : px < boardWidth) (hpy : py < boardHeight)
    (hother : px / chunkSize ≠ cx ∨ py / chunkSize ≠ cy) :
    (blitChunkRows pixels cx cy rows buf).data[py * boardWidth + px]? = buf.data[py * boardWidth + px]? := by
  induction rows generalizing buf with
  | zero => rfl
  | succ r ih =>
    unfold blitChunkRows
    have hszStep : (ByteArray.copySlice pixels (r * chunkSize) buf
        ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).size =
        boardWidth * boardHeight := by
      rw [copySlice_size]; exact hb
      · simp only [chunkBytes, chunkSize] at hp hr ⊢; omega
      · simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega
    rw [ih _ (by omega) hszStep]
    have hidxLt : py * boardWidth + px < boardWidth * boardHeight := by
      simp only [boardWidth, boardHeight] at hpx hpy ⊢; omega
    have hszStepData : (ByteArray.copySlice pixels (r * chunkSize) buf
        ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).data.size =
        boardWidth * boardHeight := hszStep
    have hbData : buf.data.size = boardWidth * boardHeight := hb
    have h1 : py * boardWidth + px <
        (ByteArray.copySlice pixels (r * chunkSize) buf
          ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false).data.size := by omega
    have h2 : py * boardWidth + px < buf.data.size := by omega
    rw [Array.getElem?_eq_getElem h1, Array.getElem?_eq_getElem h2]
    congr 1
    rw [copySlice_getElem_eq pixels buf (r * chunkSize)
      ((cy * chunkSize + r) * boardWidth + cx * chunkSize) chunkSize false
      (by simp only [chunkBytes, chunkSize] at hp hr ⊢; omega)
      (by simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hb ⊢; omega)]
    have hout : ¬(((cy * chunkSize + r) * boardWidth + cx * chunkSize ≤ py * boardWidth + px) ∧
        (py * boardWidth + px < (cy * chunkSize + r) * boardWidth + cx * chunkSize + chunkSize)) := by
      rcases hother with h | h <;>
        (simp only [boardWidth, boardHeight, chunkSize, chunksPerSide] at hcx hcy hr hpx hpy h ⊢; omega)
    simp only [hout, ↓reduceDIte]

/-- `blitChunk` leaves every pixel `(x, y)` belonging to a different chunk untouched. -/
theorem blitChunk_preserves_other (buf : ByteArray) (ch : ChunkRow) (x y : Coord)
    (hb : buf.size = boardWidth * boardHeight)
    (hne : ch.chunk_id ≠ chunkIdOf x y) :
    (blitChunk buf ch).data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? =
      buf.data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? := by
  have hx0 : (0 : Int) ≤ x.val.toInt := by simpa [Int64.le_iff_toInt_le] using x.property.1
  have hx1 : x.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x.property.2
  have hy0 : (0 : Int) ≤ y.val.toInt := by simpa [Int64.le_iff_toInt_le] using y.property.1
  have hy1 : y.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y.property.2
  unfold blitChunk
  dsimp only
  split
  · rename_i h
    have hother : x.val.toInt.toNat / chunkSize ≠ ch.chunk_id.toInt.toNat % chunksPerSide ∨
        y.val.toInt.toNat / chunkSize ≠ ch.chunk_id.toInt.toNat / chunksPerSide := by
      by_cases h1 : x.val.toInt.toNat / chunkSize = ch.chunk_id.toInt.toNat % chunksPerSide
      · by_cases h2 : y.val.toInt.toNat / chunkSize = ch.chunk_id.toInt.toNat / chunksPerSide
        · exfalso
          have hcidEq : ch.chunk_id.toInt = (chunkIdOf x y).toInt := by
            unfold chunkIdOf; dsimp only
            rw [Int64.toInt_ofNat_of_lt (by omega)]
            simp only [chunkSize, chunksPerSide, chunkCount] at h h1 h2 ⊢
            omega
          exact hne (Int64.toInt_inj.mp hcidEq)
        · exact .inr h2
      · exact .inl h1
    exact blitChunkRows_preserves_other ch.pixels _ _ chunkSize buf
      (by simp only [chunksPerSide, chunkCount] at h ⊢; omega)
      (by simp only [chunksPerSide, chunkCount] at h ⊢; omega)
      (Nat.le_refl _) h.2.2 hb
      x.val.toInt.toNat y.val.toInt.toNat
      (by unfold boardWidth; omega) (by unfold boardHeight; omega) hother
  · rfl

/-- **End-to-end canvas snapshot faithfulness**: for any `CanvasSnapshot` with unique `chunk_id`s
containing `ch` for `(x, y)` (such as `loadCanvas` after `placePixel`), `materializeCanvas snap`
returns `ch.pixels.data[localOffsetOf x y]?` at row-major index `y * 512 + x`. -/
theorem materializeCanvas_of_unique_chunk (snap : CanvasSnapshot) (ch : ChunkRow) (x y : Coord)
    (hmem : ch ∈ snap.chunks)
    (huniq : ∀ c ∈ snap.chunks, c.chunk_id = ch.chunk_id → c = ch)
    (hcid : ch.chunk_id = chunkIdOf x y)
    (hsz : ch.pixels.size = chunkBytes) :
    (materializeCanvas snap).data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? =
      ch.pixels.data[localOffsetOf x y]? := by
  unfold materializeCanvas
  have hfold : ∀ (cs : List ChunkRow) (acc : ByteArray),
      acc.size = boardWidth * boardHeight →
      ch ∈ cs →
      (∀ c ∈ cs, c.chunk_id = ch.chunk_id → c = ch) →
      (cs.foldl blitChunk acc).data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? =
        ch.pixels.data[localOffsetOf x y]? := by
    intro cs
    induction cs with
    | nil => intro _ _ h; cases h
    | cons c rest ih =>
      intro acc hacc hmem' huniq'
      simp only [List.foldl_cons]
      have hacc' : (blitChunk acc c).size = boardWidth * boardHeight := blitChunk_size acc c hacc
      rcases List.mem_cons.mp hmem' with rfl | hrest
      · -- `c = ch`: blit `ch` now; every element of `rest` either equals `ch` or has a different `chunk_id`.
        have htail : ∀ (rs : List ChunkRow) (b : ByteArray),
            b.size = boardWidth * boardHeight →
            b.data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? = ch.pixels.data[localOffsetOf x y]? →
            (∀ r ∈ rs, r.chunk_id = ch.chunk_id → r = ch) →
            (rs.foldl blitChunk b).data[y.val.toInt.toNat * boardWidth + x.val.toInt.toNat]? =
              ch.pixels.data[localOffsetOf x y]? := by
          intro rs
          induction rs with
          | nil => intro b _ hb _; exact hb
          | cons r rs' ihr =>
            intro b hb hval hru
            simp only [List.foldl_cons]
            refine ihr (blitChunk b r) (blitChunk_size b r hb) ?_ (fun z hz => hru z (List.mem_cons_of_mem _ hz))
            by_cases hrc : r.chunk_id = ch.chunk_id
            · have hreq : r = ch := hru r List.mem_cons_self hrc
              rw [hreq]
              exact materializeCanvas_at b ch x y hb hcid hsz
            · rw [blitChunk_preserves_other b r x y hb (by rw [← hcid]; exact hrc)]
              exact hval
        exact htail rest (blitChunk acc ch) hacc'
          (materializeCanvas_at acc ch x y hacc hcid hsz)
          (fun r hr => huniq' r (List.mem_cons_of_mem _ hr))
      · exact ih (blitChunk acc c) hacc' hrest (fun r hr => huniq' r (List.mem_cons_of_mem _ hr))
  refine hfold snap.chunks emptyBoardBytes ?_ hmem huniq
  change (Array.replicate (boardWidth * boardHeight) (0 : UInt8)).size = boardWidth * boardHeight
  exact Array.size_replicate

end PixelPage
