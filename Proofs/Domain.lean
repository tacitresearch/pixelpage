import PixelPage.Migrations
import Lanes.Proofs
import PixelPage.Model

namespace PixelPage

open Lanes Lanes.Db Lanes.Db.DbM Lanes.Check

theorem pixelId_index (x y : Coord) :
    (pixelId x y).toInt = ↑(y.val.toInt.toNat * boardWidth + x.val.toInt.toNat) := by
  have hx : x.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x.property.2
  have hy : y.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y.property.2
  unfold pixelId boardWidth
  rw [Int64.toInt_ofNat_of_lt (by omega)]

theorem pixelId_valid (x y : Coord) : 0 ≤ pixelId x y ∧ pixelId x y < 262144 := by
  have hx : x.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x.property.2
  have hy : y.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y.property.2
  rw [Int64.le_iff_toInt_le, Int64.lt_iff_toInt_lt, pixelId_index]
  change (0 : Int) ≤ _ ∧ _ < (262144 : Int)
  unfold boardWidth
  omega

/-- Two coordinates with the same pixel key must agree on both axes. -/
theorem pixelId_injective {x₁ y₁ x₂ y₂ : Coord}
    (h : pixelId x₁ y₁ = pixelId x₂ y₂) : x₁ = x₂ ∧ y₁ = y₂ := by
  have hx10 : (0 : Int) ≤ x₁.val.toInt := by simpa [Int64.le_iff_toInt_le] using x₁.property.1
  have hx11 : x₁.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x₁.property.2
  have hy10 : (0 : Int) ≤ y₁.val.toInt := by simpa [Int64.le_iff_toInt_le] using y₁.property.1
  have hy11 : y₁.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y₁.property.2
  have hx20 : (0 : Int) ≤ x₂.val.toInt := by simpa [Int64.le_iff_toInt_le] using x₂.property.1
  have hx21 : x₂.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using x₂.property.2
  have hy20 : (0 : Int) ≤ y₂.val.toInt := by simpa [Int64.le_iff_toInt_le] using y₂.property.1
  have hy21 : y₂.val.toInt < 512 := by simpa [Int64.lt_iff_toInt_lt] using y₂.property.2
  have heq := congrArg Int64.toInt h
  rw [pixelId_index, pixelId_index] at heq
  unfold boardWidth at heq
  exact ⟨Subtype.ext (Int64.toInt_inj.mp (by omega)), Subtype.ext (Int64.toInt_inj.mp (by omega))⟩

/-- Every command in `cmdHandler` preserves `ValidBoard`. -/
theorem cmd_preserves (config : Config) :
    CmdPreserves (cmdHandler config).run ValidBoard := by
  intro _ cmd m db hinv
  cases cmd with
  | placePixel actorKey x y color =>
    unfold cmdHandler placePixel
    have hstep :
        (db.pixels.upsert (pixelId x y) { id := pixelId x y, color := color.val }).Every
          (fun (p : PixelRow) => 0 ≤ p.id ∧ p.id < 262144 ∧ 0 ≤ p.color ∧ p.color < 32) :=
      TableMap.every_upsert hinv.1 ⟨(pixelId_valid x y).1, (pixelId_valid x y).2, color.property⟩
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
`cooldowns` never introduces invalid pixels or events). -/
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

/-- A successful placement sets exactly one color, updates exactly one actor and records the event. -/
theorem placePixel_commits (cooldownMs : CooldownMs) (actorKey : String) (x y : Coord)
    (color : ColorIdx) {m : Moment} {db : PixelPageDb}
    (hready : ∀ prev, db.cooldowns.get actorKey = some prev →
      cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) :
    (placePixel cooldownMs actorKey x y color).wpTotal (fun r db' =>
      r.event.x = x.val ∧
      r.event.y = y.val ∧
      r.event.color = color.val ∧
      r.event.placed_at_ms = Int64.ofNat m.now_ms ∧
      db'.pixels.get (pixelId x y) = some { id := pixelId x y, color := color.val } ∧
      (∀ k, k ≠ pixelId x y → db'.pixels.get k = db.pixels.get k) ∧
      db'.cooldowns.get actorKey = some { actor_key := actorKey, last_placed_ms := Int64.ofNat m.now_ms } ∧
      (∀ k, k ≠ actorKey → db'.cooldowns.get k = db.cooldowns.get k) ∧
      db'.pixel_events.get r.event.id = some r.event) m db := by
  unfold placePixel
  db_wp
  cases hcd : db.cooldowns.get actorKey with
  | none => db_wp; intro eid; simp [TableMap.get_upsert]; grind
  | some prev =>
    simp only [hready prev hcd, Bool.not_true, Bool.false_eq_true, ↓reduceIte]
    db_wp
    intro eid
    simp [TableMap.get_upsert]
    grind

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
leaves `pixels` and `cooldowns` untouched. -/
theorem pruneEventsBefore_commits (cutoffMs : Int64) (m : Moment) (db : PixelPageDb) :
    (pruneEventsBefore cutoffMs).wpTotal (fun _ db' =>
      db'.pixels = db.pixels ∧ db'.cooldowns = db.cooldowns) m db := by
  unfold pruneEventsBefore
  db_wp

/-- **Commit witness for `pruneCooldownsBefore`**: pruning expired `cooldowns` always commits and
leaves `pixels` and `pixel_events` untouched. -/
theorem pruneCooldownsBefore_commits (cutoffMs : Int64) (m : Moment) (db : PixelPageDb) :
    (pruneCooldownsBefore cutoffMs).wpTotal (fun _ db' =>
      db'.pixels = db.pixels ∧ db'.pixel_events = db.pixel_events) m db := by
  unfold pruneCooldownsBefore
  db_wp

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

/-- An allowed placement preserves the value at every other pixel key. -/
theorem placePixel_preserves_other_pixels (cooldownMs : CooldownMs) (actorKey : String)
    (x y : Coord) (color : ColorIdx) {m : Moment} {db : PixelPageDb}
    (hready : ∀ prev, db.cooldowns.get actorKey = some prev →
      cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) :
    (placePixel cooldownMs actorKey x y color).wpTotal (fun _ db' =>
      ∀ (x' y' : Coord), (x' ≠ x ∨ y' ≠ y) →
        db'.pixels.get (pixelId x' y') = db.pixels.get (pixelId x' y')) m db := by
  have hn : ∀ (x' y' : Coord), x' ≠ x ∨ y' ≠ y → pixelId x' y' ≠ pixelId x y := by
    intro a b h eq
    obtain ⟨rfl, rfl⟩ := pixelId_injective eq
    simp at h
  unfold placePixel
  db_wp
  cases hcd : db.cooldowns.get actorKey with
  | none =>
    db_wp
    intro _ a b h
    simp [TableMap.get_upsert, hn a b h]
  | some prev =>
    simp only [hready prev hcd, Bool.not_true, Bool.false_eq_true, ↓reduceIte]
    db_wp
    intro _ a b h
    simp [TableMap.get_upsert, hn a b h]

private theorem paint_data (buf : ByteArray) (p : PixelRow) :
    (paint buf p).data = buf.data.setIfInBounds p.id.toInt.toNat (UInt8.ofNat p.color.toInt.toNat) := by
  simp only [paint, Array.setIfInBounds, ByteArray.size]
  split <;> simp

@[simp] theorem paint_size (buf : ByteArray) (p : PixelRow) : (paint buf p).size = buf.size := by
  change (paint buf p).data.size = buf.data.size
  rw [paint_data, Array.size_setIfInBounds]

private theorem paintAll_size (rows : List PixelRow) (buf : ByteArray) :
    (rows.foldl paint buf).size = buf.size := by
  induction rows generalizing buf with
  | nil => rfl
  | cons p ps ih => simp [ih]

/-- Rendering any snapshot produces exactly one byte per board coordinate. -/
theorem materializeCanvas_size (snap : CanvasSnapshot) :
    (materializeCanvas snap).size = boardWidth * boardHeight := by
  rw [materializeCanvas, paintAll_size]
  simp [emptyBoardBytes, ByteArray.size]

/-- Painting an in-bounds pixel writes its color at the corresponding byte offset. -/
theorem materializeCanvas_at (buf : ByteArray) (p : PixelRow)
    (h : p.id.toInt.toNat < buf.size) :
    (paint buf p).data[p.id.toInt.toNat]? = some (UInt8.ofNat p.color.toInt.toNat) := by
  rw [paint_data]
  exact Array.getElem?_setIfInBounds_self_of_lt h

private theorem paintAll_other (rows : List PixelRow) (buf : ByteArray) (i : Nat)
    (h : ∀ p ∈ rows, p.id.toInt.toNat ≠ i) :
    (rows.foldl paint buf).data[i]? = buf.data[i]? := by
  induction rows generalizing buf with
  | nil => rfl
  | cons p ps ih =>
    rw [List.foldl_cons, ih _ (fun q hq => h q (by simp [hq]))]
    have hn := h p (by simp)
    rw [paint_data]
    exact Array.getElem?_setIfInBounds_ne hn

/-- A uniquely addressed pixel in the snapshot has its specified color in the rendered board. -/
theorem materializeCanvas_of_unique_pixel (snap : CanvasSnapshot) (p : PixelRow)
    (hp : p ∈ snap.pixels) (hi : p.id.toInt.toNat < boardWidth * boardHeight)
    (hu : ∀ q ∈ snap.pixels, q.id.toInt.toNat = p.id.toInt.toNat → q = p) :
    (materializeCanvas snap).data[p.id.toInt.toNat]? = some (UInt8.ofNat p.color.toInt.toNat) := by
  unfold materializeCanvas
  generalize h : snap.pixels = rows at *
  have hs : emptyBoardBytes.size = boardWidth * boardHeight := by simp [emptyBoardBytes, ByteArray.size]
  clear h
  generalize emptyBoardBytes = buf at *
  induction rows generalizing buf with
  | nil => simp at hp
  | cons q qs ih =>
    rw [List.foldl_cons]
    by_cases ht : p ∈ qs
    · exact ih ht (fun r hr => hu r (by simp [hr])) _ (by simp [hs])
    · have eq : p = q := (List.mem_cons.mp hp).resolve_right ht
      subst q
      rw [paintAll_other]
      · exact materializeCanvas_at _ _ (by omega)
      · intro r hr he
        exact ht (hu r (by simp [hr]) he ▸ hr)

/-- For arbitrary rows in the original schema, the migration produces exactly the expanded
pixels, retains all events and cooldowns, and removes the old chunks. -/
theorem migration0002_keeps (chunks events actors : List Sql.Row) :
    migration0002.Keeps
      (fun db => db = ⟨[("chunks", chunks), ("pixel_events", events), ("cooldowns", actors)]⟩)
      (fun db => db = ⟨[("pixel_events", events), ("cooldowns", actors),
        ("pixels", chunks.flatMap expandChunk)]⟩) := by
  intro db h
  subst db
  rfl

end PixelPage
