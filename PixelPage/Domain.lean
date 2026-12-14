import PixelPage.Config
import PixelPage.Schema

/-!
# PixelPage domain

Pure `QueryM` / `TxnM` operations, typed domain aborts (`PixelError`), commands (`Cmd`,
`cmdHandler`, `writes`), retention prune tasks, and the `ValidBoard` invariant.
No IO, no HTTP/HTML, and no theorems.
-/

namespace PixelPage

open Lanes Lanes.Db Lanes.Db.DbM

/-- Why a pixel placement command is refused. Each abort rolls its `SERIALIZABLE` transaction back. -/
inductive PixelError where
  /-- The actor must wait `remaining_ms` milliseconds before placing another pixel. -/
  | cooldown (remaining_ms : Nat)
  deriving DecidableEq, Repr

/-- Whether `actor`'s cooldown has elapsed at `nowMs` (exact `Int` arithmetic, never wraps). -/
def cooldownElapsed (lastMs nowMs : Int64) (cooldownMs : CooldownMs) : Bool :=
  decide (lastMs.toInt + cooldownMs.val.toInt ≤ nowMs.toInt)

/-- Milliseconds remaining until `actor` may place again (at least 1 when `!cooldownElapsed`). -/
def cooldownRemainingMs (lastMs nowMs : Int64) (cooldownMs : CooldownMs) : Nat :=
  max 1 (lastMs.toInt + cooldownMs.val.toInt - nowMs.toInt).toNat

/-- Full canvas snapshot with the latest event cursor id (`0` when no events exist yet). -/
structure CanvasSnapshot where
  chunks : List ChunkRow
  cursor : Int64
  deriving DecidableEq, Repr

/-- Load all non-empty chunks and the latest `pixel_events` id in one `SERIALIZABLE READ ONLY`
query. -/
def loadCanvas : QueryM PixelPageDb Empty CanvasSnapshot := do
  let chunks ← PixelPageDb.chunksRef.scanWhere .true_ chunks.col.chunk_id.asc chunkCount
  let latest ← PixelPageDb.pixel_eventsRef.scanWhere .true_ pixel_events.col.id.desc 1
  let cursor := (latest.head?.map (·.id)).getD 0
  return { chunks, cursor }

/-- Current remaining cooldown in milliseconds for `actorKey` (`0` if ready to place). -/
def checkCooldown (cooldownMs : CooldownMs) (actorKey : String) : QueryM PixelPageDb Empty Nat := do
  let now ← DbM.nowMs
  match ← PixelPageDb.cooldownsRef.get actorKey with
  | none => return 0
  | some row =>
    if cooldownElapsed row.last_placed_ms now cooldownMs then return 0
    else return cooldownRemainingMs row.last_placed_ms now cooldownMs

/-- Read up to `limit` pixel events strictly after `cursor`, ordered by `id ASC`. -/
def eventsAfter (cursor : Int64) (limit : Nat := 256) :
    QueryM PixelPageDb Empty (List PixelEvent) :=
  PixelPageDb.pixel_eventsRef.scanKeyset .true_ pixel_events.col.id.asc
    (some (KeysetCursor.of1 pixel_events.col.id cursor .asc)) limit

/-- Check whether `cursor` is still present in `pixel_events` (returns `false` if pruned), along
with the latest event id so a resyncing WebSocket can advance its cursor cleanly. -/
def checkWsCursor (cursor : Int64) : QueryM PixelPageDb Empty (Bool × Int64) := do
  if cursor ≤ 0 then
    return (true, 0)
  else
    let exists? ← PixelPageDb.pixel_eventsRef.get cursor
    let latest ← PixelPageDb.pixel_eventsRef.scanWhere .true_ pixel_events.col.id.desc 1
    let latestId := (latest.head?.map (·.id)).getD 0
    return (exists?.isSome, latestId)

/-- Result of a committed pixel placement. -/
structure PlacementResult where
  event : PixelEvent
  next_allowed_ms : Int64
  deriving DecidableEq, Repr

/-- Atomically check `actorKey`'s cooldown, update the target 16×16 chunk, record the new cooldown
timestamp, and append a `pixel_events` row in one `SERIALIZABLE` transaction. -/
def placePixel (cooldownMs : CooldownMs) (actorKey : String) (x y : Coord) (color : ColorIdx) :
    TxnM PixelPageDb PixelError PlacementResult := do
  let now ← DbM.nowMs
  if let some prev ← PixelPageDb.cooldownsRef.get actorKey then
    if !cooldownElapsed prev.last_placed_ms now cooldownMs then
      DbM.abort (.cooldown (cooldownRemainingMs prev.last_placed_ms now cooldownMs))
  let cid := chunkIdOf x y
  let offset := localOffsetOf x y
  let curBytes := ((← PixelPageDb.chunksRef.get cid).map (·.pixels)).getD emptyChunkBytes
  let nextBytes := setChunkPixel curBytes offset color
  PixelPageDb.chunksRef.upsert_ { chunk_id := cid, pixels := nextBytes, updated_at_ms := now }
  PixelPageDb.cooldownsRef.upsert_ { actor_key := actorKey, last_placed_ms := now }
  let eventId ← DbM.freshId
  let ev : PixelEvent :=
    { id := eventId, x := x.val, y := y.val, color := color.val, placed_at_ms := now }
  PixelPageDb.pixel_eventsRef.upsert_ ev
  return { event := ev, next_allowed_ms := now + cooldownMs.val }

/-- Prune `pixel_events` older than `cutoffMs`. Keeps `chunks` untouched so durable canvas state
is never lost. -/
def pruneEventsBefore (cutoffMs : Int64) : TxnM PixelPageDb PixelError Nat :=
  PixelPageDb.pixel_eventsRef.deleteWhereCount (pixel_events.col.placed_at_ms.lt cutoffMs)

/-- Prune expired `cooldowns` older than `cutoffMs`. -/
def pruneCooldownsBefore (cutoffMs : Int64) : TxnM PixelPageDb PixelError Nat :=
  PixelPageDb.cooldownsRef.deleteWhereCount (cooldowns.col.last_placed_ms.lt cutoffMs)

/-- Retention prune tasks registered in `App.Writes.prunes`. -/
def pruneTasks : List (PruneTask PixelPageDb PixelError) :=
  [ { name := "prune.pixel_events"
      interval_ms := 60_000
      retention_ms := 60 * 60 * 1000 -- 1 hour of live delta history
      run := pruneEventsBefore }
  , { name := "prune.cooldowns"
      interval_ms := 60_000
      retention_ms := 2 * 60 * 60 * 1000 -- 2 hours (strictly > max 1h cooldown)
      run := pruneCooldownsBefore } ]

/-- Every write command the router can issue. -/
lanes_data inductive Cmd : Type → Type where
  | placePixel (actorKey : String) (x y : Coord) (color : ColorIdx) : Cmd PlacementResult
  deriving CmdKind

/-- Command dispatcher mapping each `Cmd` to its pure `TxnM` transaction. -/
def cmdHandler (config : Config) : CmdHandler PixelPageDb PixelError Cmd where
  run
    | .placePixel actorKey x y color => placePixel config.cooldownMs actorKey x y color

/-- Closed write set of the application: commands plus retention prunes. -/
def writes (config : Config) : App.Writes PixelPageDb PixelError Cmd where
  commands := cmdHandler config
  prunes := pruneTasks

/-- **Board invariant**: every stored chunk has a valid chunk id (`0..1023`), exact length 256,
and every pixel byte `< 32`; and every stored pixel event has valid coordinates (`0..511`) and
valid palette color (`0..31`). -/
def ValidBoard (db : PixelPageDb) : Prop :=
  (db.chunks.Every fun (c : ChunkRow) =>
    0 ≤ c.chunk_id ∧ c.chunk_id < 1024 ∧ ValidChunkBytes c.pixels) ∧
  (db.pixel_events.Every fun (e : PixelEvent) =>
    0 ≤ e.x ∧ e.x < 512 ∧ 0 ≤ e.y ∧ e.y < 512 ∧ 0 ≤ e.color ∧ e.color < 32)
  deriving Decidable

/-- `ValidBoard` packaged for `Find.Db` and `Check.Service`. -/
def validBoard : Invariant PixelPageDb :=
  { name := "every stored chunk and pixel event has valid coordinates, length, and palette color"
    holds := ValidBoard }

/-- Build a 1,024-entry lookup array of chunk payloads from `chunks`, defaulting missing or
malformed chunks to `emptyChunkBytes`. -/
def chunkLookupArray (chunks : List ChunkRow) : Array ByteArray :=
  chunks.foldl (init := Array.replicate chunkCount emptyChunkBytes) fun acc ch =>
    let cid := ch.chunk_id.toInt
    if 0 ≤ cid then
      let idx := cid.toNat
      if h1 : idx < acc.size then
        if ch.pixels.size == chunkBytes then acc.set idx ch.pixels h1 else acc
      else acc
    else acc

/-- Flatten a `CanvasSnapshot`'s non-empty chunks into a 262,144-byte (`512×512`) raw canvas
buffer (row-major, 1 byte per pixel, palette index `0..31`). -/
def materializeCanvas (snap : CanvasSnapshot) : ByteArray :=
  let table := chunkLookupArray snap.chunks
  ⟨Array.ofFn (n := boardWidth * boardHeight) fun idx =>
    let x := idx.val % boardWidth
    let y := idx.val / boardWidth
    let cid := (y / chunkSize) * chunksPerSide + (x / chunkSize)
    let off := (y % chunkSize) * chunkSize + (x % chunkSize)
    (table[cid]?.getD emptyChunkBytes).data[off]?.getD 0⟩

end PixelPage
