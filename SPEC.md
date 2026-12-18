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
- `PixelPage.migration0002`: `Lanes.Db.MigrationOp.dropTable`, `Lanes.Db.MigrationOp.rawSql`; kept by `PixelPage.migration0002_keeps` (**raw SQL**: its text is compared with its Lean function by tests only)

## 3. Routes
- `PixelPage.Web.router` (`PixelPage/Web.lean`)
  - GET `/` (`home`): anonymous
  - GET `/favicon.ico` (`favicon`): anonymous
  - GET `/api/canvas` (`canvas`): anonymous
  - GET `/api/cooldown` (`cooldown`): anonymous
  - GET `/api/stats` (`stats`): anonymous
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
- `PixelPage.prunes_preserve`: Every retention prune task preserves `ValidBoard` (deleting rows from `pixel_events` or `cooldowns` never introduces invalid pixels or events).
  ```lean
  ∀ (t : Lanes.Db.PruneTask PixelPage.PixelPageDb PixelPage.PixelError),
    t ∈ PixelPage.pruneTasks → t.Preserves PixelPage.ValidBoard
  ```
- `PixelPage.first_keeps`: The empty database satisfies `ValidBoard`.
  ```lean
  PixelPage.ValidBoard PixelPage.PixelPageDb.empty
  ```
- `PixelPage.migration0002_keeps`: For arbitrary rows in the original schema, the migration produces exactly the expanded pixels, retains all events and cooldowns, and removes the old chunks.
  ```lean
  ∀ (chunks events actors : List Lanes.Db.Sql.Row),
    PixelPage.migration0002.Keeps
      (fun db ↦
        db = { tables := [("chunks", chunks), ("pixel_events", events), ("cooldowns", actors)] })
      fun db ↦
      db =
        {
          tables :=
            [("pixel_events", events), ("cooldowns", actors),
              ("pixels", List.flatMap PixelPage.expandChunk chunks)] }
  ```
- `PixelPage.placePixel_commits`: A successful placement sets exactly one color, updates exactly one actor and records the event.
  ```lean
  ∀ (cooldownMs : PixelPage.CooldownMs) (actorKey : String) (x y : PixelPage.Coord)
    (color : PixelPage.ColorIdx) {m : Lanes.Moment} {db : PixelPage.PixelPageDb},
    (∀ (prev : PixelPage.PixelPageDb.cooldownsCodec.RowType),
        db.cooldowns.get actorKey = some prev →
          PixelPage.cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) →
      Lanes.Db.DbM.wpTotal (PixelPage.placePixel cooldownMs actorKey x y color)
        (fun r db' ↦
          r.event.x = x.val ∧
            r.event.y = y.val ∧
              r.event.color = color.val ∧
                r.event.placed_at_ms = Int64.ofNat m.now_ms ∧
                  db'.pixels.get (PixelPage.pixelId x y) =
                      some { id := PixelPage.pixelId x y, color := color.val } ∧
                    (∀ (k : Int64), k ≠ PixelPage.pixelId x y → db'.pixels.get k = db.pixels.get k) ∧
                      db'.cooldowns.get actorKey =
                          some { actor_key := actorKey, last_placed_ms := Int64.ofNat m.now_ms } ∧
                        (∀ (k : String), k ≠ actorKey → db'.cooldowns.get k = db.cooldowns.get k) ∧
                          db'.pixel_events.get r.event.id = some r.event)
        m db
  ```
- `PixelPage.placePixel_preserves_other_pixels`: An allowed placement preserves the value at every other pixel key.
  ```lean
  ∀ (cooldownMs : PixelPage.CooldownMs) (actorKey : String) (x y : PixelPage.Coord)
    (color : PixelPage.ColorIdx) {m : Lanes.Moment} {db : PixelPage.PixelPageDb},
    (∀ (prev : PixelPage.PixelPageDb.cooldownsCodec.RowType),
        db.cooldowns.get actorKey = some prev →
          PixelPage.cooldownElapsed prev.last_placed_ms (Int64.ofNat m.now_ms) cooldownMs = true) →
      Lanes.Db.DbM.wpTotal (PixelPage.placePixel cooldownMs actorKey x y color)
        (fun x_1 db' ↦
          ∀ (x' y' : PixelPage.Coord),
            x' ≠ x ∨ y' ≠ y →
              db'.pixels.get (PixelPage.pixelId x' y') = db.pixels.get (PixelPage.pixelId x' y'))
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
- `PixelPage.pruneEventsBefore_commits`: **Commit witness for `pruneEventsBefore`**: pruning old `pixel_events` always commits and leaves `pixels` and `cooldowns` untouched.
  ```lean
  ∀ (cutoffMs : Int64) (m : Lanes.Moment) (db : PixelPage.PixelPageDb),
    Lanes.Db.DbM.wpTotal (PixelPage.pruneEventsBefore cutoffMs)
      (fun x db' ↦ db'.pixels = db.pixels ∧ db'.cooldowns = db.cooldowns) m db
  ```
- `PixelPage.pruneCooldownsBefore_commits`: **Commit witness for `pruneCooldownsBefore`**: pruning expired `cooldowns` always commits and leaves `pixels` and `pixel_events` untouched.
  ```lean
  ∀ (cutoffMs : Int64) (m : Lanes.Moment) (db : PixelPage.PixelPageDb),
    Lanes.Db.DbM.wpTotal (PixelPage.pruneCooldownsBefore cutoffMs)
      (fun x db' ↦ db'.pixels = db.pixels ∧ db'.pixel_events = db.pixel_events) m db
  ```
- `PixelPage.pixelId_injective`: Two coordinates with the same pixel key must agree on both axes.
  ```lean
  ∀ {x₁ y₁ x₂ y₂ : PixelPage.Coord},
    PixelPage.pixelId x₁ y₁ = PixelPage.pixelId x₂ y₂ → x₁ = x₂ ∧ y₁ = y₂
  ```
- `PixelPage.materializeCanvas_size`: Rendering any snapshot produces exactly one byte per board coordinate.
  ```lean
  ∀ (snap : PixelPage.CanvasSnapshot),
    (PixelPage.materializeCanvas snap).size = PixelPage.boardWidth * PixelPage.boardHeight
  ```
- `PixelPage.materializeCanvas_at`: Painting an in-bounds pixel writes its color at the corresponding byte offset.
  ```lean
  ∀ (buf : ByteArray) (p : PixelPage.PixelRow),
    p.id.toInt.toNat < buf.size →
      (PixelPage.paint buf p).data[p.id.toInt.toNat]? = some (UInt8.ofNat p.color.toInt.toNat)
  ```
- `PixelPage.materializeCanvas_of_unique_pixel`: A uniquely addressed pixel in the snapshot has its specified color in the rendered board.
  ```lean
  ∀ (snap : PixelPage.CanvasSnapshot) (p : PixelPage.PixelRow),
    p ∈ snap.pixels →
      p.id.toInt.toNat < PixelPage.boardWidth * PixelPage.boardHeight →
        (∀ (q : PixelPage.PixelRow), q ∈ snap.pixels → q.id.toInt.toNat = p.id.toInt.toNat → q = p) →
          (PixelPage.materializeCanvas snap).data[p.id.toInt.toNat]? =
            some (UInt8.ofNat p.color.toInt.toNat)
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
- `PixelPage.ValidBoard`: Every stored pixel and event addresses the board and has a palette color.
  ```lean
  fun db ↦
    Lanes.Db.TableMap.Every (fun p ↦ 0 ≤ p.id ∧ p.id < 262144 ∧ 0 ≤ p.color ∧ p.color < 32)
        db.pixels ∧
      Lanes.Db.TableMap.Every
        (fun e ↦ 0 ≤ e.x ∧ e.x < 512 ∧ 0 ≤ e.y ∧ e.y < 512 ∧ 0 ≤ e.color ∧ e.color < 32)
        db.pixel_events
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
