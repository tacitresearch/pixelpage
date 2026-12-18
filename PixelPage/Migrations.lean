import PixelPage.Schema

/-!
# PixelPage migrations

Day-1 pinned migrations creating `chunks`, `pixel_events` (live), `cooldowns`, their secondary
indexes, and the `lanes_ids` sequence. The second migration expands each painted byte into one row.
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

def expandChunk : Sql.Row → List Sql.Row
  | [.int id, .bytes bs, .int _] =>
    (List.range 256).filterMap fun i => do
      let b ← bs.data[i]?
      guard (b != 0)
      let k := id.toInt.toNat
      return [.int (.ofNat ((k / 32 * 16 + i / 16) * 512 + k % 32 * 16 + i % 16)), .int (.ofNat b.toNat)]
  | _ => []

/-- The old and new writer formats are incompatible. Drain old writers before migration.
The access-exclusive lock prevents a concurrent legacy update between backfill and drop. -/
def migration0002 : Db.Migration :=
  Migration.ofOps "0002_pixels"
      [ .rawSql "LOCK TABLE chunks IN ACCESS EXCLUSIVE MODE" "SELECT 1" id
      , .createTable { name := "pixels", columns := [{ name := "id", ty := .int },
          { name := "color", ty := .int }], key := 1, live := true }
      , (.rawSql
          "INSERT INTO pixels (id, color)
           SELECT (chunk_id / 32 * 16 + i / 16) * 512 + chunk_id % 32 * 16 + i % 16, get_byte(pixels, i)
           FROM chunks CROSS JOIN generate_series(0,255) AS offsets(i) WHERE get_byte(pixels, i) <> 0"
          "WITH RECURSIVE offsets(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM offsets WHERE i<255)
           INSERT INTO pixels (id, color)
           SELECT (chunk_id / 32 * 16 + i / 16) * 512 + chunk_id % 32 * 16 + i % 16,
                  unicode(substr(pixels,i+1,1))
           FROM chunks CROSS JOIN offsets WHERE hex(substr(pixels,i+1,1)) <> '00'"
          (fun db => db.setRows "pixels" ((db.rows "chunks").flatMap expandChunk))),
        .dropTable "chunks" ]

/-- Never edit a previously shipped migration. -/
def migrations : List Db.Migration :=
  [ Migration.ofOps "0001_initial"
      ([chunksV1, pixelEventsV1, cooldownsV1].map .createTable ++ [.createSequence])
  , migration0002 ]

end PixelPage
