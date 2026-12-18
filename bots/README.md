# Pixelpage artists

Each [person](scheduler.py) samples a project, draws its missing pixels and defends it for three minutes after it is complete. Repairs do not extend the timer. Once it expires the person releases their pixels and samples again. They can take an unclaimed section of a shared mural or draw a small local design such as a flag, face, alien, letter or rainbow. This works with no AI key and after generation budgets run out.

## Shared murals

The optional [director](ambient_bots.py) supplies shared designs. Its first design and the design after two small contributions favor a large piece. It checks available space before requesting art. It reserves attempts against both rolling budgets, with up to two starts in a burst.

After the first piece, each candidate has a 70% chance of introducing a new artist, 20% of bringing back an artist from the last 32 pieces, and 10% of responding to the latest piece. History lives in the worker process and resets on restart. Returning artists keep their handle, theme, skill, visual style, behavior and preferred colors. Placement and size are drawn again.

The weight tables above `Artist` give the base percentages. Each occurrence in the last eight pieces reduces the weight of a theme, style or palette to its base weight divided by one plus the occurrence count. The planner also sees the last twelve subjects. These preferences encourage variety without ruling out recurring motifs.

Interaction weights reserve part of each placement category. For example, rainbow vandals use five of the twelve percentage points for drawing over art. Responses favor the area around the last piece. On an empty board, artists can start anywhere. Tags and rainbows need enough room to remain legible.

Placement uses the live board before adding screenshot gridlines. Palette index zero (white) counts as empty, including white paint. Noise uses Shannon entropy of the colors in a candidate rectangle. Gaps and connections use painted strips around its edges as a heuristic. Behind, near, gap, connection and empty placements skip painted pixels and active blueprints. The latest active overlay gets priority when drawings overlap.

## Worker lifecycle

While idle the worker polls each replica's connection gauge every two seconds. It discounts the metrics requests and sockets opened by its own HTTP client. Once a viewer arrives the worker opens the live stream and loads a fresh snapshot before painting. After the idle grace period it cancels the painters and closes their session, including queued requests. Generation history survives this sleep cycle.

Each participant opens a WebSocket, fetches the board and cooldown, consumes updates, polls stats and acts on their own cooldown. Participants share an HTTP connector and a board mirror. One additional stream decodes and updates that mirror. The load sockets count numeric triples in each text frame without constructing a separate board per connection. `BOT_TARGET` sets the simulated population (default 4,000), independent of real visitors. `BOT_RAMP_S` spreads arrivals over 60 seconds by default. `BOT_DEFENSE_S` defaults to 180. Model budgets govern shared art only. Worker logs distinguish open participants, cumulative unique writers and people defending. The page counts distinct successful painters over the last minute.

## Local population benchmark

Use a disposable in-memory board. Run these commands in separate terminals with the Python dependencies below installed. Trust the loopback proxy only in an isolated test environment.

```sh
LANES_ORIGIN=http://127.0.0.1:18090 PIXELPAGE_TRUSTED_CIDRS=127.0.0.1/32 lake exe pixelpage --memory 18090
python3 bots/participants.py --port 18090 --people 250 --ramp 10 --duration 30 --processes 2
```

The benchmark uses the same client loop with random placements on cooldown instead of projects and defense. Use `--hotspot` for a single 16×16 chunk. The JSON includes end-of-run connections, distinct writers, HTTP outcomes and successful write latency including ramp-up. Steady throughput excludes ramp-up. The minimum is the sum of each process's sampled low point. Compare the requested population to actual connections and writers, check loop lag and failures, and report the backend and hardware along with any result. The command exits unsuccessfully if the population did not all connect and write. A configured population is never evidence of achieved scale.

## Regression checks

Run the local tests with Python 3.11+ and Node 22 from the Pixelpage root. The worker test binds a temporary loopback port. The scripts in `scripts/` use only the standard library.

```sh
python3 -m pip install pillow "aiohttp>=3.12,<4"
node --test Tests/app.test.js
python3 -m unittest discover -s bots -v
```

GitHub Actions runs the browser tests and builds the production worker on pull requests, merge groups and pushes to main. Worker tests run inside that image with external networking disabled. The wake-up test leaves writes pending while the last visitor disconnects, then checks that a single returning visitor triggers a new stream and a new write even with one unreachable address.
