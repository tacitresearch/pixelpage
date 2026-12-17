import PixelPage.Serve
import Lanes.Services.Postgres
import Lanes.Services.Sqlite

/-!
`pixelpage [--memory] [port]`. Reads configuration once (`setup`), then serves in memory
(`--memory`), on SQLite (`DATABASE_URL=sqlite:PATH`), or on PostgreSQL (`DATABASE_URL`, `PG*`,
`LANES_DB_*`), running `migrations` and verifying `PixelPageDb.schema`.
`pixelpage --env-example` prints every environment variable read.
-/

open Lanes PixelPage

def main (args : List String) : IO UInt32 := do
  let s ← Environment.load setup "pixelpage" args
  App.run
    { Serve.app s with
      stores :=
        [ Postgres.App.store (pool := { max := s.dbPoolMax.val, waiting_max := 1024 })
        , Sqlite.App.store ] }
    args
