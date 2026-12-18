# Local scaling measurements

The baseline was Pixelpage 9af65d77 with Lanes v0.2.3. The new build uses independent
pixel keys, least-loaded socket dispatch, indexed deadlines, and shared public reads.
PostgreSQL isolation remained SERIALIZABLE and the actor cooldown remained five seconds.

## Workload

The application, PostgreSQL 17.11 and the Python drivers ran together on one 10-core,
16 GB Mac. Each run began with a fresh database. Each participant had its own identity
and WebSocket, fetched the board, checked cooldowns and stats, and placed random pixels.
The driver shares HTTP connection pools within each process. It counts received events
without rendering a board. It does not call an AI model.

Five processes ramped for 36 seconds and measured 15 seconds after ramp. Throughput counts
HTTP 200 placements during that interval. Latency is for acknowledged placements over
the whole run, including ramp. Writers count distinct identities with a successful
placement. End connections are sampled separately from writers and from the site's
60-second active actor count. These are individual runs and can vary with host load.

| Requested | Build | Connected at end | Writers | Placements/s | p95 | Placement 503s |
|---:|---|---:|---:|---:|---:|---:|
| 1,000 | Original | 53 | 322 | 1.93 | 782 ms | 213 |
| 1,000 | Updated | 1,000 | 1,000 | 179.46 | 4 ms | 0 |
| 4,000 | Original | 26 | 249 | 0.47 | 847 ms | 232 |
| 4,000 | Updated | 4,000 | 4,000 | 709.80 | 145 ms | 0 |

The pinned 4,000 run saw four stream closures and 35 placements in flight at cutoff.
It received 80,877,068 events. The server issued 37 canvas and 51 stats store calls.
It retried 3,451 conflicting placement attempts. No placement exhausted retries.
A separate 60-second measurement after ramp reached 701.16 placements/s with all
4,000 connected at the end, p95 of 318 ms, 60 requests in flight, and no recorded
errors. The 1,000 and longer 4,000 measurements used the local build before the final
shutdown-only PostgreSQL cancellation change. The 4,000 short run used the original Git pin 134498c9. The later
reviewed pin 84da195e fixes snapshot expiry and refresh generation handling.
The table records the earlier measurements.

## 10,000 participants

With eight processes, a 90-second ramp, a 15-second measurement and a socket
budget of 32,768, both runs overloaded. The pinned server and local database
used the same defaults except for the predicate lock setting shown below.

| Predicate budget | Connected at end | Writers | Placements/s | p95 | Placement 503s |
|---:|---:|---:|---:|---:|---:|
| 64 | 3,653 | 9,050 | 701.46 | 1,065 ms | 12,280 |
| 256 | 4,419 | 7,924 | 656.23 | 793 ms | 24,725 |

Both PostgreSQL logs contained serialization failures and no shared-memory
exhaustion. Neither server refused a socket for lack of room. With the default
budget the store recorded 157,917 attempts for 71,687 placement calls,
12,797 unavailable outcomes and 177 exhausted conflicts. Client counts can
differ from server counts when connections close or the driver stops.

The 64 run saw 15,537 stream closures. Reconnects repeat the snapshot,
cooldown and catch-up queries, adding load. A previous 64 run ended at
3,524 connected. These measurements show store pressure and reconnects.
They cannot isolate the costs of broadcasting, database checkout queues
and client processing on a shared machine.

## Tradeoffs

- In a burst of 1,200 placements in a 16×16 region (12 together every 30 ms),
  placement 503s fell from eight to one, while conflicting attempts rose from 965
  to 1,254. The new layout removes shared chunk updates. Concurrent indices,
  event inserts and actor lookups can still conflict. A single run cannot isolate
  the contribution of each change.
- Cold PostgreSQL reads of a populated 32-color board took about 62 ms with chunks
  and about 501 ms with individual rows. Anonymous requests can share a response
  for one second. Requests with cookies, authorization or Cache-Control bypass
  sharing. The browser's no-store fetches can therefore cost more than these clients.
- On an intermediate slow renderer, raising max_pred_locks_per_transaction from
  64 to 256 moved throughput from 354 to 373 placements/s. Neither run kept
  2,000 connected out of 4,000. After direct byte writes and shared reads, the
  pinned 4,000 run sampled at most 282 SIReadLocks and a 20 ms oldest transaction
  at the default of 64. Sampling every half second can miss peaks. The setting
  sizes a shared pool and is not a ceiling on the displayed lock count.
- The event cursor is the maximum visible ID. IDs allocated on different cores
  can commit out of order. A client can miss a lower ID on resume or ignore a
  later change with a lower ID. These tests do not establish visual convergence.
  A backlog over 1,024 events now requests a fresh snapshot.

## Reproduction

Run from Pixelpage with PostgreSQL tools on PATH, aiohttp installed and a built
binary. The fixture creates and removes a local cluster. Keep the original executable
separately and pass it via --binary to run the same harness against it.

```sh
lake build --wfail
.lake/packages/lanes/scripts/with-postgres python3 scripts/scale.py \
  --people 4000 --duration 15 --metrics /tmp/pixelpage-4000.metrics
.lake/packages/lanes/scripts/with-postgres python3 scripts/scale.py \
  --people 10000 --connections 32768 --processes 8 --ramp 90 \
  --duration 15 --metrics /tmp/pixelpage-10000.metrics
```

Set LANES_TEST_PREDICATE_LOCKS=256 on the fixture command to test the larger budget.
Redirect stderr to a file to keep request logs off the terminal. A nonzero exit
indicates an incomplete run or a harness failure. Inspect the JSON for disconnects,
non-200 replies, generator lag and outstanding requests even on a successful exit.

## Isolated fan-out and replay investigation

On the initial 134498c9 runtime, one writer process offered 400 single-pixel
placements per second to uniform random coordinates, using a fresh identity
per write. Each eight-second phase added readers in separate processes
(1,000 sockets per reader process). Readers drained batches without reconnecting.
The phases used one database in ascending order, so the board and log also grew.
These are server CPU seconds per elapsed second, HTTP p95 across all statuses,
and store conflict counts including retried attempts.

| Target listeners | Idle cores | Active cores | p95 | Conflicts | 503s out of 3,200 |
|---:|---:|---:|---:|---:|---:|
| 0 | 0.040 | 0.25 | 1.95 ms | 133 | 1 |
| 2,000 | 0.030 | 0.55 | 6.16 ms | 85 | 0 |
| 4,000 | 0.045 | 0.89 | 6.64 ms | 174 | 0 |
| 6,000 | 0.045 | 1.50 | 80.74 ms | 1,263 | 14 |
| 8,000 | 0.060 | 2.14 | 260.76 ms | 3,289 | 166 |
| 10,000 | 0.055 | 2.82 | 276.15 ms | 6,209 | 537 |

All 537 final-phase failures exhausted serialization retries. None ended
unavailable. Compare that with the full participant workload above where
unavailability dominated. Holding idle connections was cheap here. To attribute
the change in conflicts, measure event-loop delay, checkout time and database
round trips separately under fixed fan-out and reconnect rates.

### Historical reconnect failure on the legacy cursor endpoint

On a fresh database with ten server loops, issue sequential writes of color 1
at (5,6) through 22 separate HTTP sessions with distinct actors. Snapshot with
Cache-Control no-cache. Reuse the first session with a new actor to change it
to color 2. Wait two seconds and reconnect using the earlier cursor. In the
observed run the first cursor was 21,505 and the later commit had ID 2.
A fresh snapshot contained color 2 with the same cursor. The reconnect had
no replay during 1.5 seconds of observation. The old browser also ignored updates
with IDs below its snapshot cursor. Exact IDs depend on connection scheduling.

Before relying on incremental replay, test a resume token that orders committed
changes, including late commits, reconnects and retention gaps. Retain the
authoritative snapshot fallback when continuity cannot be established.

### Follow-up on the reviewed runtime (84da195e)

Repeating the listener phases in descending order produced 639 failures and
288 ms p95 at 10,000 listeners on a fresh board. At the end, with zero
listeners, p95 fell to 1.8 ms with zero failures. Board growth alone does
not explain the result. All 639 failures exhausted serialization retries.

At 10,000 listeners and 400 offered writes/s, changing synthetic IPv4
assignment had a large effect. Four 3,200-write phases in the order
sequential, dispersed, dispersed, sequential produced 607, 3, 0 and 396
HTTP 503s respectively. Dispersal used (index × 28711) mod 62497 before
the existing identity function. Each phase had a six-second pause. This
suggests key locality affects contention. It does not identify a specific
index as the cause.

With the full 10,000-participant workload, dispersed identities still ended
at 4,189 connected with 6,653 placement 503s. Sequential identities ended
at 3,920 with 10,238 placement 503s. The latter run made 36,545 cooldown
queries and 28,575 catch-up queries. The server reported 10,686 unavailable
placement calls and 122 exhausted conflicts.

A separate temporary diagnostic build tagged the two resync messages.
Of 5,823 observed resync messages, 5,780 came from the live watch loss
handler and 43 from the connection handler. These are messages, not unique
users or independent failures. A single shared loss can affect many clients.
The next measurement should distinguish shared topic loss, query failures,
queue overflow and per-client catch-up exhaustion before changing limits.
Preserve fail-closed resync until replay continuity is established.

## Launch build on 84da195e

The browser and bots now subscribe before fetching an uncached snapshot. The
stream reads current pixel colors by key. It never filters updates by event
ID. The legacy cursor remains unsuitable for reliable resume. In a separate
PostgreSQL check, scripts/convergence.py compared all 262,144 bytes across
three observers after an overwrite with a lower event ID and a reconnect.

These runs used a 64-connection database pool, dispersed participant identities,
and the 50 ms default poll interval. Each simulated participant consumes the
stream and counts triples without decoding or rendering the board. The bot
worker separately maintains a decoded shared canvas. These are local load
tests. They exclude model calls, public network latency and browser rendering.

| People | Driver processes | Ramp + measurement | Minimum connected | End connected | Writers | Placements/s | p95 | Placement 503s |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 4,000 | 5 | 36 + 30 s | 4,000 | 4,000 | 4,000 | 719.29 | 6 ms | 0 |
| 10,000 | 8 | 90 + 20 s | 102 | 1,134 | 9,646 | 903.93 | 273 ms | 210 |

The 4,000 run recorded 36,688 successes including ramp, no errors and no
outstanding placements at cutoff. A trial with 125 ms polling and larger
batches delivered the same throughput at 4,000. We kept the shorter interval.

The 10,000 run allowed 32,768 connections and failed. It recorded 19,909
stream closures and 27 missed database samples. The driver, application and
database shared one host. Repeat with separate hosts to isolate saturation
before drawing conclusions about server capacity.

## Populated-board check

Add `--prefill --pool 64 --people 4000 --processes 5 --ramp 36 --duration 30`
to the scale command against a fresh database. This seeds all 262,144 pixels
before the ramp. A production refresh of 251,907 stored pixels took 1.1–1.5 s,
exceeding the original one-second sharing window. Clients waiting on a slow
refresh received 503s even when the initiating request succeeded.

| Shared canvas window | Min connected | End writers | Placements/s | p95 | Placement 503s |
|---:|---:|---:|---:|---:|---:|
| 1 s | 3,999 | 4,000 | 719.35 | 10 ms | 1 |
| 5 s | 4,000 | 4,000 | 715.35 | 24 ms | 0 |

Both tests ran on the same developer laptop while other checks ran. Local
reads were faster than production. These are functional load checks, and
the latency difference cannot be attributed to the window alone. The second
run had eight requests still in flight at cutoff. Browser synchronization
and the worker mirror bypass sharing. The shared reads exercise the
individual simulated clients that consume updates without rendering.
