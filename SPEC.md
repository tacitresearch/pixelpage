# What is proved of `pixelpage`

The receipt of this application, written from its built modules by
`lake exe lanesReach --app <dir> --receipt --write`. Do not edit it: `lake exe lanesReach --app <dir>`
fails when it is not what that command writes.

Of what the application does, only what the statements of section 4 say is proved. Anything
else is at most model-checked or tested, and this file does not say which. Nor does it show the
models of outside services the theorems are about, or the IO the application gives its routes
and workers.

## 1. Writes: `App.Writes` and its commands
- `PixelPage.writes` (`PixelPage/Domain.lean`): a gated theorem names it
- Nothing writes to the store outside an `App.Writes`.

Commands (the top-level write transactions):
- `PixelPage.placePixel`: commits by `PixelPage.placePixel_commits`, `PixelPage.placePixel_preserves_other_pixels`
- `PixelPage.pruneCooldownsBefore`: commits by `PixelPage.pruneCooldownsBefore_commits`
- `PixelPage.pruneEventsBefore`: commits by `PixelPage.pruneEventsBefore_commits`

## 2. Migrations that change rows (run at start, outside `App.Writes`)
- No reached definition changes or drops rows in a migration.

## 3. Routes
- `PixelPage.Web.router` (`PixelPage/Web.lean`)
  - GET `/` (`home`): anonymous
  - GET `/favicon.ico` (`favicon`): anonymous
  - GET `/api/canvas` (`canvas`): anonymous
  - GET `/api/cooldown` (`cooldown`): anonymous
  - GET `/ws/pixels` (`ws-pixels`): anonymous
  - GET `/style.css`, `/app.js` (`assets`): anonymous
  - POST `/api/pixels` (`place-pixel`): anonymous, CSRF checked
  - Auth scheme in `PixelPage.Web.readSubRouter`: none (no request is logged in)
  - Auth scheme in `PixelPage.Web.writeSubRouter`: none (no request is logged in)

## 4. Gated theorems (statements, without proofs)
- `PixelPage.validBoard_always`: **The board invariant always holds in PostgreSQL/SQLite.** Every raw SQL state reachable via any sequence of commands, retention prunes, retries, aborts, and crashes satisfies `ValidBoard`.
  ```lean
  ∀ (config : PixelPage.Config), (PixelPage.writes config).Always PixelPage.ValidBoard
  ```
- `PixelPage.validBoard_served`: **No request through the router breaks `ValidBoard`.** Lifted to `Check.Service.model` under all interleavings, crashes, and store faults.
  ```lean
  ∀ {X R D OE : Type} [inst : BEq X] (config : PixelPage.Config)
    (proxy : Lanes.Http.TrustedProxyConfig) (origin : String)
    (app : Lanes.Check.Service.Setup X PixelPage.PixelPageDb PixelPage.PixelError Unit Unit R D OE),
    app.db = PixelPage.PixelPageDb.empty →
      (∀ (x : X),
          ∃ observe request, app.task x = PixelPage.route config proxy origin observe request) →
        autoParam (app.taskAt = none) PixelPage.validBoard_served._auto_1 →
          (Lanes.Check.Service.model app).toSpec.Invariant fun s ↦ PixelPage.ValidBoard s.db
  ```
- `PixelPage.cmd_preserves`: Every command in `cmdHandler` preserves `ValidBoard`.
  ```lean
  ∀ (config : PixelPage.Config),
    Lanes.Db.DbM.CmdPreserves (fun {R} ↦ (PixelPage.cmdHandler config).run) PixelPage.ValidBoard
  ```
- `PixelPage.prunes_preserve`: Every retention prune task preserves `ValidBoard` (deleting rows from `pixel_events` or `cooldowns` never introduces invalid chunks or events).
  ```lean
  ∀ (t : Lanes.Db.PruneTask PixelPage.PixelPageDb PixelPage.PixelError),
    t ∈ PixelPage.pruneTasks → t.Preserves PixelPage.ValidBoard
  ```
- `PixelPage.first_keeps`: The empty database satisfies `ValidBoard`.
  ```lean
  PixelPage.ValidBoard PixelPage.PixelPageDb.empty
  ```
- `PixelPage.placePixel_commits`: **Commit witness for `placePixel`**: when `actorKey` is not on cooldown and `ValidBoard db` holds, `placePixel` commits, sets the target pixel in its 16×16 chunk, leaves every other chunk untouched, updates `actorKey`'s cooldown to `Int64.ofNat m.now_ms`, and leaves every other actor's cooldown untouched.
  ```lean
  ∀ (cooldownMs : PixelPage.CooldownMs) (actorKey : String) (x y : PixelPage.Coord)
    (color : PixelPage.ColorIdx) {m : Lanes.Moment} {db : PixelPage.PixelPageDb},
    PixelPage.ValidBoard db →
      (∀ (prev : PixelPage.PixelPageDb.cooldownsCodec.RowType),
          db.cooldowns.get actorKey = some prev →
            PixelPage.cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) →
        Lanes.Db.DbM.wpTotal (PixelPage.placePixel cooldownMs actorKey x y color)
          (fun r db' ↦
            r.event.x = x.val ∧
              r.event.y = y.val ∧
                r.event.color = color.val ∧
                  r.event.placed_at_ms = Int64.ofNat m.now_ms ∧
                    (∃ ch,
                        db'.chunks.get (PixelPage.chunkIdOf x y) = some ch ∧
                          ch.pixels.data[PixelPage.localOffsetOf x y]? = some color.toByte) ∧
                      (∀ (k : Int64),
                          k ≠ PixelPage.chunkIdOf x y → db'.chunks.get k = db.chunks.get k) ∧
                        db'.cooldowns.get actorKey =
                            some { actor_key := actorKey, last_placed_ms := Int64.ofNat m.now_ms } ∧
                          (∀ (k : String), k ≠ actorKey → db'.cooldowns.get k = db.cooldowns.get k) ∧
                            db'.pixel_events.get r.event.id = some r.event)
          m db
  ```
- `PixelPage.placePixel_preserves_other_pixels`: **Intra-chunk & cross-chunk neighbor preservation**: placing a pixel at `(x, y)` leaves every other pixel `(x', y') ≠ (x, y)` — including all 255 neighbors inside the same 16×16 chunk — completely unchanged.
  ```lean
  ∀ (cooldownMs : PixelPage.CooldownMs) (actorKey : String) (x y : PixelPage.Coord)
    (color : PixelPage.ColorIdx) {m : Lanes.Moment} {db : PixelPage.PixelPageDb},
    PixelPage.ValidBoard db →
      (∀ (prev : PixelPage.PixelPageDb.cooldownsCodec.RowType),
          db.cooldowns.get actorKey = some prev →
            PixelPage.cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) →
        Lanes.Db.DbM.wpTotal (PixelPage.placePixel cooldownMs actorKey x y color)
          (fun x_1 db' ↦
            ∀ (x' y' : PixelPage.Coord),
              x' ≠ x ∨ y' ≠ y →
                ((Option.map (fun x ↦ x.pixels) (db'.chunks.get (PixelPage.chunkIdOf x' y'))).getD
                        PixelPage.emptyChunkBytes).data[PixelPage.localOffsetOf x' y']? =
                  ((Option.map (fun x ↦ x.pixels) (db.chunks.get (PixelPage.chunkIdOf x' y'))).getD
                        PixelPage.emptyChunkBytes).data[PixelPage.localOffsetOf x' y']?)
          m db
  ```
- `PixelPage.placePixel_refused_during_cooldown`: **Strict cooldown enforcement**: if `actorKey` placed a pixel too recently (within `cooldownMs`), `placePixel` aborts with `.cooldown` and commits nothing.
  ```lean
  ∀ (cooldownMs : PixelPage.CooldownMs) (actorKey : String) (x y : PixelPage.Coord)
    (color : PixelPage.ColorIdx) {m : Lanes.Moment} {db : PixelPage.PixelPageDb}
    {prev : PixelPage.CooldownRow},
    db.cooldowns.get actorKey = some prev →
      PixelPage.cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = false →
        Lanes.Db.DbM.wpResult (PixelPage.placePixel cooldownMs actorKey x y color) (fun x x_1 ↦ False)
          (fun x ↦
            x =
              PixelPage.PixelError.cooldown
                (PixelPage.cooldownRemainingMs prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs))
          m db
  ```
- `PixelPage.pruneEventsBefore_commits`: **Commit witness for `pruneEventsBefore`**: pruning old `pixel_events` always commits and leaves `chunks` and `cooldowns` untouched.
  ```lean
  ∀ (cutoffMs : Int64) (m : Lanes.Moment) (db : PixelPage.PixelPageDb),
    Lanes.Db.DbM.wpTotal (PixelPage.pruneEventsBefore cutoffMs)
      (fun x db' ↦ db'.chunks = db.chunks ∧ db'.cooldowns = db.cooldowns) m db
  ```
- `PixelPage.pruneCooldownsBefore_commits`: **Commit witness for `pruneCooldownsBefore`**: pruning expired `cooldowns` always commits and leaves `chunks` and `pixel_events` untouched.
  ```lean
  ∀ (cutoffMs : Int64) (m : Lanes.Moment) (db : PixelPage.PixelPageDb),
    Lanes.Db.DbM.wpTotal (PixelPage.pruneCooldownsBefore cutoffMs)
      (fun x db' ↦ db'.chunks = db.chunks ∧ db'.pixel_events = db.pixel_events) m db
  ```
- `PixelPage.chunkCoord_injective`: **Chunk coordinate injectivity**: no two distinct pixels `(x₁, y₁) ≠ (x₂, y₂)` can ever map to the same `(chunkIdOf, localOffsetOf)` slot.
  ```lean
  ∀ {x₁ y₁ x₂ y₂ : PixelPage.Coord},
    PixelPage.chunkIdOf x₁ y₁ = PixelPage.chunkIdOf x₂ y₂ →
      PixelPage.localOffsetOf x₁ y₁ = PixelPage.localOffsetOf x₂ y₂ → x₁ = x₂ ∧ y₁ = y₂
  ```
- `PixelPage.materializeCanvas_size`: **`materializeCanvas` always produces an exact 262,144-byte (`512×512`) buffer.**
  ```lean
  ∀ (snap : PixelPage.CanvasSnapshot),
    (PixelPage.materializeCanvas snap).size = PixelPage.boardWidth * PixelPage.boardHeight
  ```
- `PixelPage.materializeCanvas_at`: **`blitChunk` writes pixel `(x, y)` of chunk `ch` to `y * 512 + x` from `localOffsetOf x y`.**
  ```lean
  ∀ (buf : ByteArray) (ch : PixelPage.ChunkRow) (x y : PixelPage.Coord),
    buf.size = PixelPage.boardWidth * PixelPage.boardHeight →
      ch.chunk_id = PixelPage.chunkIdOf x y →
        ch.pixels.size = PixelPage.chunkBytes →
          (PixelPage.blitChunk buf
                  ch).data[y.val.toInt.toNat * PixelPage.boardWidth + x.val.toInt.toNat]? =
            ch.pixels.data[PixelPage.localOffsetOf x y]?
  ```
- `PixelPage.materializeCanvas_of_unique_chunk`: **End-to-end canvas snapshot faithfulness**: for any `CanvasSnapshot` with unique `chunk_id`s containing `ch` for `(x, y)` (such as `loadCanvas` after `placePixel`), `materializeCanvas snap` returns `ch.pixels.data[localOffsetOf x y]?` at row-major index `y * 512 + x`.
  ```lean
  ∀ (snap : PixelPage.CanvasSnapshot) (ch : PixelPage.ChunkRow) (x y : PixelPage.Coord),
    ch ∈ snap.chunks →
      (∀ (c : PixelPage.ChunkRow), c ∈ snap.chunks → c.chunk_id = ch.chunk_id → c = ch) →
        ch.chunk_id = PixelPage.chunkIdOf x y →
          ch.pixels.size = PixelPage.chunkBytes →
            (PixelPage.materializeCanvas
                    snap).data[y.val.toInt.toNat * PixelPage.boardWidth + x.val.toInt.toNat]? =
              ch.pixels.data[PixelPage.localOffsetOf x y]?
  ```
- `PixelPage.cooldownElapsed_clock_skew`: **Clock-skew safety**: if the wall clock steps backwards (`nowMs < lastMs`) while `cooldownMs > 0`, `cooldownElapsed` always returns `false` (never bypasses cooldown).
  ```lean
  ∀ {lastMs nowMs : Int64} {cooldownMs : PixelPage.CooldownMs},
    0 < cooldownMs.val → nowMs ≤ lastMs → PixelPage.cooldownElapsed lastMs nowMs cooldownMs = false
  ```
- `PixelPage.Web.router_routesDisjoint`: **No two routes overlap or share a name.**
  ```lean
  ∀ (config : PixelPage.Config) (proxy : Lanes.Http.TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool),
    Lanes.Http.Router.routesDisjoint (PixelPage.Web.router config proxy origin enableRateLimit) = true
  ```
- `PixelPage.Web.router_enforces_csrf`: **Every state-changing request requires the same origin**: a mutating request that fails `sameOrigin origin` is rejected before any database query or transaction runs.
  ```lean
  ∀ (config : PixelPage.Config) (proxy : Lanes.Http.TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool) (req : Lanes.Http.Request),
    req.method.isMutating = true →
      req.sameOrigin origin = false →
        Lanes.Db.Workflow.Of.isDone
            (Lanes.Http.Router.decide (PixelPage.Web.router config proxy origin enableRateLimit)
              req) =
          true
  ```
- `PixelPage.Web.router_405_on_wrong_method`: **Wrong HTTP method on a served path returns `405 Method Not Allowed`.**
  ```lean
  ∀ (config : PixelPage.Config) (proxy : Lanes.Http.TrustedProxyConfig) (origin : String)
    (enableRateLimit : Bool) (req : Lanes.Http.Request),
    Lanes.Http.Router.allowedMethods (PixelPage.Web.router config proxy origin enableRateLimit)
          req.path ≠
        [] →
      ¬req.method ∈
            Lanes.Http.Router.allowedMethods
              (PixelPage.Web.router config proxy origin enableRateLimit) req.path →
        ∃ resp,
          Lanes.Http.Router.decide (PixelPage.Web.router config proxy origin enableRateLimit) req =
              Lanes.Db.Workflow.Of.done (Lanes.Http.RouteResult.response Empty Empty resp) ∧
            resp.status = 405
  ```
- `PixelPage.Web.readSubRouter_ws_enforces_origin`: **Cross-Site WebSocket Hijacking (CSWSH) guard**: any browser WebSocket upgrade carrying an `Origin` header that does not match `origin` is rejected fail-closed (`checkWsOrigin = false`) by `readSubRouter`'s policy.
  ```lean
  ∀ (config : PixelPage.Config) (proxy : Lanes.Http.TrustedProxyConfig) (origin origHdr : String)
    (req : Lanes.Http.Request) (auth : Option (Lanes.Http.AuthenticatedAs Unit)),
    req.header? "origin" = some origHdr →
      req.sameOrigin origin = false →
        Lanes.Http.checkWsOrigin
            ((PixelPage.Web.readSubRouter config proxy origin).auth Unit Unit Empty Empty Unit)
            (((PixelPage.Web.readSubRouter config proxy origin).defaultPolicy Unit Unit Empty Empty
                  Unit).getD
              { })
            req auth =
          false
  ```

## 5. The propositions those statements name
- `Lanes.App.Writes.Always`: **`I` holds always**: every raw database the store reaches from the empty database of the schema `S` declares (`Sql.State.empty (DbState.schema S)`), running any of `writes`'s transactions as SQL across commits, aborts, commits not answered and database crashes, stores a state satisfying `I`. An application's headline invariant is stated as `writes.Always I` and proved by `Writes.always`.
  ```lean
  fun {S E} [Lanes.Db.DbState S] {Cmd} writes I ↦
    (Lanes.Db.DbM.Semantics.sqlSpec writes.alphabet
          (Lanes.Db.Sql.State.empty (Lanes.Db.DbState.schema S))).Invariant
      fun w ↦ ∃ s, Lanes.Db.DbState.Stores w.db s ∧ I s
  ```
- `PixelPage.ValidBoard`: **Board invariant**: every stored chunk has a valid chunk id (`0..1023`), exact length 256, and every pixel byte `< 32`; and every stored pixel event has valid coordinates (`0..511`) and valid palette color (`0..31`).
  ```lean
  fun db ↦
    Lanes.Db.TableMap.Every
        (fun c ↦ 0 ≤ c.chunk_id ∧ c.chunk_id < 1024 ∧ PixelPage.ValidChunkBytes c.pixels) db.chunks ∧
      Lanes.Db.TableMap.Every
        (fun e ↦ 0 ≤ e.x ∧ e.x < 512 ∧ 0 ≤ e.y ∧ e.y < 512 ∧ 0 ≤ e.color ∧ e.color < 32)
        db.pixel_events
  ```
- `PixelPage.ValidChunkBytes`: Every byte in `bs` is a valid palette index (`< 32`) and `bs.size = 256`.
  ```lean
  fun bs ↦
    bs.size = PixelPage.chunkBytes ∧
      (bs.data.all fun b ↦ decide (b.toNat < PixelPage.paletteSize)) = true
  ```

Sections 4 and 5 print with the notation of Lean and Lanes only.

## 6. Unproved library code `main` reaches (sections of Lanes' `TRUST.md`)
- The C
- TLS
- Authenticated encryption
- SQLite's binding
- The server on loops
- Serving with a store
- Live routes served
- The store in memory
- The worker of a jobs table
- A hint to wake one waiter
- What the server tells its operators
- A deadline, resolver, and connection pool on network work
- Waiting for a stop signal
- Wall clock and randomness
- Writing log lines
- Reading the environment
- The PostgreSQL client's IO
- The typed store's driver
- SQLite as a store
- The HTTP wire format
- The template macro
- SQL compilation
