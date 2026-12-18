import Lanes

/-!
# PixelPage schema and board geometry

A sparse row per painted pixel, a live event log and per-actor cooldowns.
-/

namespace PixelPage

open Lanes Lanes.Db

/-- Canvas width in pixels. -/
def boardWidth : Nat := 512

/-- Canvas height in pixels. -/
def boardHeight : Nat := 512

/-- Number of colors in the curated palette (`0..31`). -/
def paletteSize : Nat := 32

/-- A valid pixel coordinate (`0 ≤ n < 512`). -/
abbrev Coord := { n : Int64 // 0 ≤ n ∧ n < 512 }

/-- A valid palette color index (`0 ≤ c < 32`). -/
abbrev ColorIdx := { c : Int64 // 0 ≤ c ∧ c < 32 }

/-- Parse a coordinate from an `Int64`. -/
def Coord.ofInt64? (n : Int64) : Option Coord :=
  if h : 0 ≤ n ∧ n < 512 then some ⟨n, h⟩ else none

/-- Parse a color index from an `Int64`. -/
def ColorIdx.ofInt64? (c : Int64) : Option ColorIdx :=
  if h : 0 ≤ c ∧ c < 32 then some ⟨c, h⟩ else none

/-- Row-major byte offset in the public canvas. -/
def pixelId (x y : Coord) : Int64 :=
  Int64.ofNat (y.val.toInt.toNat * boardWidth + x.val.toInt.toNat)

/-- Missing rows are blank. Updating a color never needs the previous row. -/
lanes_data structure PixelRow where
  id : Int64
  color : Int64
  deriving DecidableEq, Repr, Hashable
  live table pixels key id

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
  pixels
  pixel_events
  cooldowns

end PixelPage
