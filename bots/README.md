# Pixelpage artists

The [scheduler](scheduler.py) gives each painting one owner until completion. Only that participant places its pixels, one per cooldown (at least five seconds on the default server). An acknowledged placement is finished, even if someone changes it later. Failed requests can retry while the original color is still visible. The worker skips edits it sees during generation or before a painter's turn.

Each participant index deterministically selects a theme, style, preferred size, placement strategy and accent colors. Idle painters claim an unowned design, favoring their theme, or pick a separate piece from the library. Ownership survives reconnects and idle sleep. With no available designs, they wait for new work. There are no startup banners, recurring defenses or filler drawings. A restart leaves the existing board in place.

## Persistent library

Run one worker per collection. Mount a persistent volume at `/data` and set `ART_LIBRARY_PATH=/data/art.db` (local default `art.db`). The SQLite file stores compressed palette indices with 255 for transparency, original dimensions, artist metadata, subject, content hash, last use and generation reservations. The live board stays in the application database. The worker records a design before applying board-specific clipping. A repeated bitmap does not create another entry.

The worker scores up to 128 of the oldest eligible designs by theme, style and size. It excludes active projects and waits at least 30 minutes before reusing a piece. A new placement can vary the scale and accent colors. Larger cached designs can shrink to a 16-pixel span. Lettering and small native grids retain their original dimensions. A design with less than 85% space at the proposed location is skipped. Cached artwork can be used without an API key. The director continues adding new work within its own rolling limits, which survive restarts.

Before saving or scheduling generated art, the worker rejects any single solid rectangle covering at least 30% of painted pixels. GPT-6 Luna then sees a nearest-neighbor preview on gray without the brief or title. Both recognition and drawing quality must pass. Errors skip the piece. Locally drawn lettering and rainbow overlays bypass review, as do previously saved designs.

`ART_SEED_TARGET` defaults to zero. A positive target starts a separate one-time batch even without viewers, using up to four concurrent GPT-6 Luna text requests for palette grids. The first 2,000 briefs pair 100 concrete subjects with rotating settings. Each block of 100 follows the theme mix. The target counts saved seed pieces only, up to 2,000. An exact duplicate or repeated seed subject is skipped. The worker pauses after three consecutive batches of errors or eight consecutive batches without saves. It commits a reservation before each attempt and stops after 5,000 attempts including failures. Generation limits the prompt to 3,000 bytes and completion to 8,192 tokens. One optional review per attempt uses a low-detail image up to 256 pixels across and a 1,024-token completion limit. Removing designs frees target slots while preserving spent attempts. The $0.01 reservation per attempt includes headroom at the standard rates of $0.10 per million input tokens and $0.50 per million output tokens. Recheck pricing before starting another batch.

The budget ledger lives in the same database. Disable seeding before replacing or restoring the volume to avoid replaying paid work. Check `[seed]` logs for progress and the worker's `library` and `reused` counts for live use.

## Fresh artwork

The [director](ambient_bots.py) supplies new designs. It checks available space before requesting art. It reserves attempts against both rolling budgets, with up to two starts in a burst.

After the first piece, each candidate has a 70% chance of introducing a new artist, 20% of bringing back an artist from the last 32 pieces, and 10% of responding to the latest piece. History lives in the worker process and resets on restart. Returning artists keep their handle, theme, skill, visual style, behavior and preferred colors. Placement and size are drawn again.

The base size mix is 15% micro, 20% tiny, 30% small, 22% medium, 10% large and 3% massive. Countries, flags and national symbols have a 2% base theme weight. These are planning weights. The final mix depends on placement feasibility, history and how much of each image is transparent.

The weight tables above `Artist` give the base percentages. Each occurrence in the last eight pieces reduces the weight of a theme, style or palette to its base weight divided by one plus the occurrence count. The planner also sees the last twelve subjects. These preferences encourage variety without ruling out recurring motifs.

Interaction weights reserve part of each placement category. For example, rainbow vandals use two of the twelve percentage points for drawing over art. Responses favor the area around the last piece. On an empty board, artists can start anywhere. Tags and rainbows need enough room to remain legible.

Placement uses the live board before adding screenshot gridlines. Palette index zero (white) counts as empty, including white paint. Noise uses Shannon entropy of the colors in a candidate rectangle. Gaps and connections use painted strips around its edges as a heuristic. Behind, near, gap, connection and empty placements skip painted pixels and active blueprints. New projects skip pixels reserved for existing work.

## Worker lifecycle

While idle the worker polls each replica's connection gauge every two seconds. It discounts the metrics requests and sockets opened by its own HTTP client. Once a viewer arrives the worker opens the live stream and loads a fresh snapshot before painting. After the idle grace period it cancels the painters and closes their session, including queued requests. Generation history survives this sleep cycle.

Each participant opens a WebSocket, fetches the board and cooldown, consumes updates, polls stats and acts on their own cooldown. Participants share an HTTP connector and a board mirror. One additional stream decodes and updates that mirror. The load sockets count numeric triples in each text frame without constructing a separate board per connection. `BOT_TARGET` sets the simulated population (default 4,000), independent of real visitors. `BOT_RAMP_S` spreads arrivals over 60 seconds by default. `MAX_AI_MURALS_ACTIVE` limits unclaimed fresh designs (default 18). Zero disables painting. Cached designs can run concurrently up to the available painters, eligible designs and board space. Logs distinguish open participants, cumulative unique writers, queued designs and owners of unfinished paintings. The page counts distinct successful painters over the last minute.

## Local population benchmark

Use a disposable in-memory board. Run these commands in separate terminals with the Python dependencies below installed. Trust the loopback proxy only in an isolated test environment.

```sh
LANES_ORIGIN=http://127.0.0.1:18090 PIXELPAGE_TRUSTED_CIDRS=127.0.0.1/32 lake exe pixelpage --memory 18090
python3 bots/participants.py --port 18090 --people 250 --ramp 10 --duration 30 --processes 2
```

The benchmark uses the same client loop with random placements on cooldown instead of planned artwork. Use `--hotspot` for a single 16×16 chunk. The JSON includes end-of-run connections, distinct writers, HTTP outcomes and successful write latency including ramp-up. Steady throughput excludes ramp-up. The minimum is the sum of each process's sampled low point. Compare the requested population to actual connections and writers, check loop lag and failures, and report the backend and hardware along with any result. The command exits unsuccessfully if the population did not all connect and write. A configured population is never evidence of achieved scale.

## Regression checks

Run the local tests with Python 3.11+ and Node 22 from the Pixelpage root. The worker test binds a temporary loopback port. The scripts in `scripts/` use only the standard library.

```sh
python3 -m pip install pillow "aiohttp>=3.12,<4"
node --test Tests/app.test.js
python3 -m unittest discover -s bots -v
```

GitHub Actions runs the browser tests and builds the production worker on pull requests, merge groups and pushes to main. Worker tests run inside that image with external networking disabled. The wake-up test leaves writes pending while the last visitor disconnects, then checks that a single returning visitor triggers a new stream and a new write even with one unreachable address.
