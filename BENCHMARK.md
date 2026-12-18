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
shutdown-only PostgreSQL cancellation change. The 4,000 short run used the Git pin.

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
