import Lanes

/-!
# PixelPage schema and board geometry

A 512×512 collaborative pixel canvas stored as 1,024 chunks of 16×16 pixels (256 bytes per chunk,
1 byte per pixel encoding a 32-color palette index `0..31`), paired with a `live table` event log
for WebSocket delta streaming and a `cooldowns` table for atomic per-IP rate limiting.
-/

namespace PixelPage

open Lanes Lanes.Db

/-- Canvas width in pixels. -/
def boardWidth : Nat := 512

/-- Canvas height in pixels. -/
def boardHeight : Nat := 512

/-- Side length of one square chunk in pixels. -/
def chunkSize : Nat := 16

/-- Number of chunks along each axis (`512 / 16 = 32`). -/
def chunksPerSide : Nat := 32

/-- Total number of chunks (`32 * 32 = 1024`). -/
def chunkCount : Nat := 1024

/-- Number of bytes in one chunk (`16 * 16 = 256`). -/
def chunkBytes : Nat := 256

/-- Number of colors in the curated palette (`0..31`). -/
def paletteSize : Nat := 32

/-- A valid pixel coordinate (`0 ≤ n < 512`). -/
abbrev Coord := { n : Int64 // 0 ≤ n ∧ n < 512 }

/-- A valid palette color index (`0 ≤ c < 32`). -/
abbrev ColorIdx := { c : Int64 // 0 ≤ c ∧ c < 32 }

/-- A valid chunk id (`0 ≤ id < 1024`). -/
abbrev ChunkId := { id : Int64 // 0 ≤ id ∧ id < 1024 }

/-- Parse a coordinate from an `Int64`. -/
def Coord.ofInt64? (n : Int64) : Option Coord :=
  if h : 0 ≤ n ∧ n < 512 then some ⟨n, h⟩ else none

/-- Parse a color index from an `Int64`. -/
def ColorIdx.ofInt64? (c : Int64) : Option ColorIdx :=
  if h : 0 ≤ c ∧ c < 32 then some ⟨c, h⟩ else none

/-- Map `(x, y)` to its chunk id `cy * 32 + cx` in `0..1023`. -/
def chunkIdOf (x y : Coord) : Int64 :=
  let cx := (x.val.toInt / 16).toNat
  let cy := (y.val.toInt / 16).toNat
  Int64.ofNat (cy * 32 + cx)

/-- Map `(x, y)` to its byte offset `(y % 16) * 16 + (x % 16)` within its 16×16 chunk (`0..255`). -/
def localOffsetOf (x y : Coord) : Nat :=
  let lx := (x.val.toInt % 16).toNat
  let ly := (y.val.toInt % 16).toNat
  ly * 16 + lx

/-- A blank 16×16 chunk (all 256 pixels set to color `0`). -/
def emptyChunkBytes : ByteArray :=
  ⟨Array.replicate chunkBytes 0⟩

/-- Every byte in `bs` is a valid palette index (`< 32`) and `bs.size = 256`. -/
def ValidChunkBytes (bs : ByteArray) : Prop :=
  bs.size = chunkBytes ∧ bs.data.all (fun b => decide (b.toNat < paletteSize)) = true
  deriving Decidable

/-- Convert a validated palette index (`0..31`) to its `UInt8` byte encoding. -/
def ColorIdx.toByte (c : ColorIdx) : UInt8 :=
  UInt8.ofNat c.val.toInt.toNat

/-- Normalize a stored chunk payload to 256 bytes (falling back to blank if size differs) and set
`offset` to `color`. -/
def setChunkPixel (bs : ByteArray) (offset : Nat) (color : ColorIdx) : ByteArray :=
  let base := if bs.size = chunkBytes then bs.data else emptyChunkBytes.data
  if h : offset < base.size then
    ⟨base.set offset color.toByte h⟩
  else
    ⟨base⟩

/-- One 16×16 chunk of the 512×512 canvas. Missing rows represent blank chunks (all color `0`). -/
lanes_data structure ChunkRow where
  chunk_id : Int64
  pixels : ByteArray
  updated_at_ms : Int64
  deriving DecidableEq, Repr
  table chunks key chunk_id

instance : Hashable ChunkRow where
  hash c := mixHash (hash c.chunk_id) (mixHash (hash c.pixels.data.toList) (hash c.updated_at_ms))

/-- One committed pixel placement event. Marked `live table` so PostgreSQL announces commits in
`lanes_announced` to wake WebSocket `watch` queries across replicas. -/
lanes_data structure PixelEvent where
  id : Int64
  x : Int64
  y : Int64
  color : Int64
  placed_at_ms : Int64
  deriving DecidableEq, Repr, Hashable, ToJson, FromJson
  live table pixel_events key id
    index by_placed on placed_at_ms

/-- Per-actor (normalized client IP) cooldown state, enforced atomically inside `placePixel`. -/
lanes_data structure CooldownRow where
  actor_key : String
  last_placed_ms : Int64
  deriving DecidableEq, Repr, Hashable
  table cooldowns key actor_key
    index by_last_placed on last_placed_ms

lanes_data schema PixelPageDb where
  chunks
  pixel_events
  cooldowns

end PixelPage
