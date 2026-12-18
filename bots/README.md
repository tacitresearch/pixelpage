# Pixelpage artists

The director in [ambient_bots.py](ambient_bots.py) casts one artist per piece. Worker bots then share the job of painting and defending it.

After the first piece, each draw has a 70% chance of introducing a new artist, 20% of bringing back an artist from the last 32 pieces, and 10% of responding to the latest piece. History lives in the worker process and resets on restart. Returning artists keep their handle, theme, skill, visual style, behavior and preferred colors. Placement and size are drawn again.

The weight tables above `Artist` give the base percentages. Each occurrence in the last eight pieces reduces the weight of a theme, style or palette to its base weight divided by one plus the occurrence count. The planner also sees the last twelve subjects. These preferences encourage variety without ruling out recurring motifs.

Interaction weights reserve part of each placement category. For example, rainbow vandals use five of the twelve percentage points for drawing over art. Responses favor the area around the last piece. On an empty board, artists can start anywhere. Tags and rainbows need enough room to remain legible.

Placement uses the live board before adding screenshot gridlines. Palette index zero (white) counts as empty, including white paint. Noise uses Shannon entropy of the colors in a candidate rectangle. Gaps and connections use painted strips around its edges as a heuristic. Behind, near, gap, connection and empty placements skip painted pixels and active blueprints. The latest active overlay gets priority when squads defend the same pixel.

## Worker lifecycle

While idle the worker polls each replica's connection gauge every two seconds. It discounts the metrics requests and sockets opened by its own HTTP client. Once a viewer arrives the worker loads a complete snapshot and opens the live stream before painting. After the idle grace period it cancels the painters and closes their session, including queued requests. Generation history survives this sleep cycle.

Run the local tests with Python 3.11+ and Node 22 from the Pixelpage root. The worker test binds a temporary loopback port. The scripts in `scripts/` use only the standard library.

```sh
python3 -m pip install pillow "aiohttp>=3.12,<4"
node --test Tests/app.test.js
python3 -m unittest discover -s bots -v
```

GitHub Actions runs the browser tests and builds the production worker on pull requests, merge groups and pushes to main. Worker tests run inside that image with external networking disabled. The wake-up test leaves writes pending while the last visitor disconnects, then checks that a single returning visitor triggers a new stream and a new write even with one unreachable address.
