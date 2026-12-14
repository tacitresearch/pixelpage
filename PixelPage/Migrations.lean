import PixelPage.Schema

/-!
# PixelPage migrations

Day-1 pinned migrations creating `chunks`, `pixel_events` (live), `cooldowns`, their secondary
indexes, and the `lanes_ids` sequence used by `DbM.freshId`. Append new migrations (`0002_...`)
for future schema changes rather than editing `0001_initial`.
-/

namespace PixelPage

open Lanes Lanes.Db

/-- Day-1 `chunks` table. -/
def chunksV1 : Db.Sql.Table :=
  { name := "chunks"
    columns :=
      [ { name := "chunk_id", ty := .int }
      , { name := "pixels", ty := .bytes }
      , { name := "updated_at_ms", ty := .int } ]
    key := 1 }

/-- Day-1 `pixel_events` live table with index on `placed_at_ms` for retention pruning. -/
def pixelEventsV1 : Db.Sql.Table :=
  { name := "pixel_events"
    columns :=
      [ { name := "id", ty := .int }
      , { name := "x", ty := .int }
      , { name := "y", ty := .int }
      , { name := "color", ty := .int }
      , { name := "placed_at_ms", ty := .int } ]
    key := 1
    indexes := [{ name := "by_placed", columns := [4] }]
    live := true }

/-- Day-1 `cooldowns` table with index on `last_placed_ms` for retention pruning. -/
def cooldownsV1 : Db.Sql.Table :=
  { name := "cooldowns"
    columns :=
      [ { name := "actor_key", ty := .text }
      , { name := "last_placed_ms", ty := .int } ]
    key := 1
    indexes := [{ name := "by_last_placed", columns := [1] }] }

/-- Append-only migration list run at startup. -/
def migrations : List Db.Migration :=
  [ Migration.ofOps "0001_initial"
      ([chunksV1, pixelEventsV1, cooldownsV1].map .createTable ++ [.createSequence]) ]

end PixelPage
