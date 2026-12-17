# Pixelpage artists

The director in [ambient_bots.py](ambient_bots.py) casts one artist per piece. Worker bots then share the job of painting and defending it.

After the first piece, each draw has a 70% chance of introducing a new artist, 20% of bringing back an artist from the last 32 pieces, and 10% of responding to the latest piece. History lives in the worker process and resets on restart. Returning artists keep their handle, theme, skill, visual style, behavior and preferred colors. Placement and size are drawn again.

The weight tables above `Artist` give the base percentages. Each occurrence in the last eight pieces reduces the weight of a theme, style or palette to its base weight divided by one plus the occurrence count. The planner also sees the last twelve subjects. These preferences encourage variety without ruling out recurring motifs.

Interaction weights reserve part of each placement category. For example, rainbow vandals use five of the twelve percentage points for drawing over art. Responses favor the area around the last piece. On an empty board, artists can start anywhere. Tags and rainbows need enough room to remain legible.

Placement uses the live board before adding screenshot gridlines. Palette index zero (white) counts as empty, including white paint. Noise uses Shannon entropy of the colors in a candidate rectangle. Gaps and connections use painted strips around its edges as a heuristic. Behind, near, gap, connection and empty placements skip painted pixels and active blueprints. The latest active overlay gets priority when squads defend the same pixel.

Run the offline tests from the Pixelpage root with Pillow installed.

```sh
python3 -m unittest discover -s bots -v
```
