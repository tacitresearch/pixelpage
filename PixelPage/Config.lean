import Lanes

/-!
# PixelPage configuration

What `pixelpage` reads once at start (`Setup`, by `setup`): the variables every Lanes binary reads
(`App.envReader .live`: listen host, public origin, `DATABASE_URL`, `LANES_LIVE_KEY`), the per-IP
placement cooldown (`PIXELPAGE_COOLDOWN_MS`), and optional trusted reverse-proxy CIDRs
(`PIXELPAGE_TRUSTED_CIDRS`) for resolving `X-Forwarded-For` behind Railway's edge proxy.
-/

namespace PixelPage

open Lanes

/-- Per-IP pixel placement cooldown in milliseconds (`0` to `3,600,000`, i.e. 1 hour). -/
abbrev CooldownMs := { n : Int64 // 0 ≤ n ∧ n ≤ 3600000 }

/-- Default cooldown: 5 seconds (5,000 ms). -/
def defaultCooldownMs : CooldownMs := ⟨5000, by decide⟩

instance : Environment.Value CooldownMs :=
  .refine (fun s => s.toNat?.bind fun n =>
      if h : n ≤ 3600000 then
        some ⟨.ofNat n, by
          have hlt : n < 2 ^ 63 := by omega
          constructor
          · exact Int64.le_iff_toInt_le.mpr (by rw [Int64.toInt_ofNat_of_lt hlt]; simp)
          · exact Int64.le_iff_toInt_le.mpr (by rw [Int64.toInt_ofNat_of_lt hlt]; simp; omega)⟩
      else none)
    (toString ·.val) "a whole number of milliseconds between 0 and 3600000"

/-- Comma-separated list of trusted reverse-proxy CIDRs (e.g. `10.0.0.0/8,100.64.0.0/10`). -/
structure TrustedCidrs where
  cidrs : List Ip.Cidr := []
  deriving DecidableEq, Repr

def TrustedCidrs.parse (s : String) : Option TrustedCidrs :=
  let trimmed := s.trimAscii.toString
  if trimmed.isEmpty then some { cidrs := [] }
  else
    let parts := trimmed.splitOn ","
    (parts.mapM fun p => Ip.Prefix.parse p.trimAscii.toString).map fun cidrs => { cidrs }

def TrustedCidrs.print (t : TrustedCidrs) : String :=
  ",".intercalate (t.cidrs.map Ip.Prefix.print)

instance : Environment.Value TrustedCidrs :=
  .refine TrustedCidrs.parse TrustedCidrs.print
    "comma-separated CIDR prefixes (e.g. 10.0.0.0/8,100.64.0.0/10)"

/-- Domain configuration (everything pure transactions depend on). -/
structure Config where
  cooldownMs : CooldownMs := defaultCooldownMs
  deriving DecidableEq, Repr

/-- Validated PostgreSQL connection pool maximum (`1..256`, default `24`). -/
abbrev PoolMax := { n : Nat // 1 ≤ n ∧ n ≤ 256 }

def defaultPoolMax : PoolMax := ⟨24, by decide⟩

instance : Environment.Value PoolMax :=
  .refine (fun s => s.toNat?.bind fun n =>
      if h : 1 ≤ n ∧ n ≤ 256 then some ⟨n, h⟩ else none)
    (toString ·.val) "a whole number between 1 and 256"

/-- Full startup configuration read once from the environment. -/
structure Setup where
  env : App.EnvConfig
  config : Config
  trustedCidrs : TrustedCidrs
  metricsToken : Option String := none
  dbPoolMax : PoolMax := defaultPoolMax
  connectionsMax : Nat := 8192

open Environment in
/-- The `Environment.Reader` for `pixelpage`: `pixelpage --env-example` prints every variable it
reads. Uses `.live` because `pixel_events` is a `live table` whose PostgreSQL announcements wake
WebSocket `watch` queries across replicas. -/
def setup : Reader Setup := do
  let env ← App.envReader .live
  let cooldownMs ← get "PIXELPAGE_COOLDOWN_MS" defaultCooldownMs
    (doc := "Per-IP pixel placement cooldown in milliseconds (0 to 3600000; default 5000).")
  let trustedCidrs ← get "PIXELPAGE_TRUSTED_CIDRS" ({ cidrs := [] } : TrustedCidrs)
    (doc := "Comma-separated trusted proxy CIDRs whose X-Forwarded-For headers are read (e.g. Railway edge proxy).")
  let metricsTokRaw ← get "PIXELPAGE_METRICS_TOKEN" ""
    (doc := "Optional Bearer token enabling private /metrics scraping for internal workers (empty = loopback only).")
  let metricsToken := if metricsTokRaw.trimAscii.toString.isEmpty then none else some metricsTokRaw.trimAscii.toString
  let dbPoolMax ← get "PIXELPAGE_DB_POOL_MAX" defaultPoolMax
    (doc := "Maximum PostgreSQL connection pool size (1 to 256; default 24).")
  let connectionsMax ← get "PIXELPAGE_CONNECTIONS_MAX" 8192
    (doc := "Server socket budget including HTTP and WebSocket connections (default 8192).")
  return { env, config := { cooldownMs }, trustedCidrs, metricsToken, dbPoolMax, connectionsMax }

end PixelPage
