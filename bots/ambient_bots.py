#!/usr/bin/env python3
"""
PixelPage r/place Faction War + Autonomous OpenAI Mural Director.

Runs as a companion worker inside Railway (`pixelpage-bots`), talking to `pixelpage` over
Railway's private network ($0 egress).

Features:
  - Live 512x512 board mirror (`GET /api/canvas` + `/ws/pixels` delta stream) so bots only spend
    cooldowns on pixels that differ from their faction's blueprint, and actively defend/repair
    damaged murals when rivals, the Void, or humans paint over them.
  - Dense edge-to-edge r/place world: patchwork flags/territories, crisp 5x7 pixel-font banners
    (LEAN 4, LANES, PIXELPAGE, PROOF, QED, ALT+F4, 404, 0xFF, VOID), detailed multi-color
    pixel-art landmarks (night skyline, sunset mountains, rocket, castle, sprites), and a
    creeping black-and-crimson Void faction.
  - Autonomous OpenAI Director (when `OPENAI_API_KEY` is set):
      1. `gpt-6-luna` (configurable via `OPENAI_TEXT_MODEL`) invents a new faction mural concept.
      2. `gpt-image-2.5-flare` (`quality: low`, ~$0.005/mural, configurable via `OPENAI_IMAGE_MODEL`)
         generates a bold pixel-art illustration.
      3. Pillow resizes and Floyd-Steinberg dithers it to PixelPage's exact 32-color palette.
      4. A bot squad swarms in to build and defend the new AI-designed mural live!
  - Strict cost & idle guardrails:
      - Sleeps completely (0 OpenAI calls, 0 writes/sec) when 0 real humans are connected.
      - Hard caps on AI mural generations (`MAX_AI_MURALS_PER_HOUR`, `MAX_AI_MURALS_PER_DAY`).
      - Scales active bots smoothly to `max(0, BOT_TARGET - real_humans)` while obeying the real
        5-second per-IP cooldown through `POST /api/pixels`.
"""

import asyncio
import base64
import io
import json
import math
import os
import random
import re
import signal
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from PIL import Image

BOARD_W = 512
BOARD_H = 512

# Exact 32-color palette matching assets/app.js
PALETTE_HEX = [
    "#FFFFFF", "#D4D7D9", "#898D90", "#515252", "#000000", "#6D001A", "#BE0039", "#FF4500",
    "#FFA800", "#FFD635", "#FFF8B8", "#00A368", "#00CC78", "#7EED56", "#00756F", "#009EAA",
    "#00CCC0", "#2450A4", "#3690EA", "#51E9F4", "#493AC1", "#6A5CFF", "#94B3FF", "#811E9F",
    "#B44AC0", "#E4ABFF", "#DE107F", "#FF3881", "#FF99AA", "#6D482F", "#9C6926", "#FFB470",
]
PALETTE_RGB = [
    (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))
    for h in PALETTE_HEX
]

# Crisp 5x7 bitmap font for r/place banners
FONT_5X7 = {
    "A": [".XXX.", "X...X", "X...X", "XXXXX", "X...X", "X...X", "X...X"],
    "B": ["XXXX.", "X...X", "X...X", "XXXX.", "X...X", "X...X", "XXXX."],
    "C": [".XXXX", "X....", "X....", "X....", "X....", "X....", ".XXXX"],
    "D": ["XXXX.", "X...X", "X...X", "X...X", "X...X", "X...X", "XXXX."],
    "E": ["XXXXX", "X....", "X....", "XXXX.", "X....", "X....", "XXXXX"],
    "F": ["XXXXX", "X....", "X....", "XXXX.", "X....", "X....", "X...."],
    "G": [".XXXX", "X....", "X....", "X..XX", "X...X", "X...X", ".XXXX"],
    "H": ["X...X", "X...X", "X...X", "XXXXX", "X...X", "X...X", "X...X"],
    "I": [".XXX.", "..X..", "..X..", "..X..", "..X..", "..X..", ".XXX."],
    "J": ["..XXX", "...X.", "...X.", "...X.", "X..X.", "X..X.", ".XX.."],
    "K": ["X...X", "X..X.", "X.X..", "XX...", "X.X..", "X..X.", "X...X"],
    "L": ["X....", "X....", "X....", "X....", "X....", "X....", "XXXXX"],
    "M": ["X...X", "XX.XX", "X.X.X", "X...X", "X...X", "X...X", "X...X"],
    "N": ["X...X", "XX..X", "X.X.X", "X..XX", "X...X", "X...X", "X...X"],
    "O": [".XXX.", "X...X", "X...X", "X...X", "X...X", "X...X", ".XXX."],
    "P": ["XXXX.", "X...X", "X...X", "XXXX.", "X....", "X....", "X...."],
    "Q": [".XXX.", "X...X", "X...X", "X...X", "X.X.X", "X..X.", ".XX.X"],
    "R": ["XXXX.", "X...X", "X...X", "XXXX.", "X.X..", "X..X.", "X...X"],
    "S": [".XXXX", "X....", "X....", ".XXX.", "....X", "....X", "XXXX."],
    "T": ["XXXXX", "..X..", "..X..", "..X..", "..X..", "..X..", "..X.."],
    "U": ["X...X", "X...X", "X...X", "X...X", "X...X", "X...X", ".XXX."],
    "V": ["X...X", "X...X", "X...X", "X...X", "X...X", ".X.X.", "..X.."],
    "W": ["X...X", "X...X", "X...X", "X...X", "X.X.X", "XX.XX", "X...X"],
    "X": ["X...X", "X...X", ".X.X.", "..X..", ".X.X.", "X...X", "X...X"],
    "Y": ["X...X", "X...X", ".X.X.", "..X..", "..X..", "..X..", "..X.."],
    "Z": ["XXXXX", "....X", "...X.", "..X..", ".X...", "X....", "XXXXX"],
    "0": [".XXX.", "X..XX", "X.X.X", "X.X.X", "XX..X", "X...X", ".XXX."],
    "1": ["..X..", ".XX..", "..X..", "..X..", "..X..", "..X..", ".XXX."],
    "2": [".XXX.", "X...X", "....X", "..XX.", ".X...", "X....", "XXXXX"],
    "3": ["XXXX.", "....X", "....X", ".XXX.", "....X", "....X", "XXXX."],
    "4": ["X...X", "X...X", "X...X", "XXXXX", "....X", "....X", "....X"],
    "5": ["XXXXX", "X....", "XXXX.", "....X", "....X", "X...X", ".XXX."],
    "6": [".XXX.", "X....", "XXXX.", "X...X", "X...X", "X...X", ".XXX."],
    "7": ["XXXXX", "....X", "...X.", "..X..", ".X...", ".X...", ".X..."],
    "8": [".XXX.", "X...X", "X...X", ".XXX.", "X...X", "X...X", ".XXX."],
    "9": [".XXX.", "X...X", "X...X", ".XXXX", "....X", "....X", ".XXX."],
    "+": [".....", "..X..", "..X..", "XXXXX", "..X..", "..X..", "....."],
    "=": [".....", ".....", "XXXXX", ".....", "XXXXX", ".....", "....."],
    ".": [".....", ".....", ".....", ".....", ".....", "..XX.", "..XX."],
    "!": ["..X..", "..X..", "..X..", "..X..", "..X..", ".....", "..X.."],
    " ": [".....", ".....", ".....", ".....", ".....", ".....", "....."],
}


def nearest_palette_idx(r: int, g: int, b: int) -> int:
    best_i = 0
    best_d = 10**9
    for i, (pr, pg, pb) in enumerate(PALETTE_RGB):
        # Perceptually weighted RGB distance
        dr = r - pr
        dg = g - pg
        db = b - pb
        d = 2 * dr * dr + 4 * dg * dg + 3 * db * db
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


def quantize_image_to_palette(img: Image.Image, target_w: int, target_h: int) -> list[tuple[int, int, int]]:
    """Resize `img` to (target_w, target_h), Floyd-Steinberg dither to the 32-color palette,
    and return list of (lx, ly, color_idx) with a crisp 1px black border."""
    im = img.convert("RGB").resize((target_w, target_h), Image.Resampling.LANCZOS)
    px = im.load()
    buf = [[list(px[x, y]) for x in range(target_w)] for y in range(target_h)]
    out: list[tuple[int, int, int]] = []
    for y in range(target_h):
        for x in range(target_w):
            if x == 0 or y == 0 or x == target_w - 1 or y == target_h - 1:
                out.append((x, y, 4))  # crisp 1px black r/place frame
                continue
            r = max(0, min(255, int(round(buf[y][x][0]))))
            g = max(0, min(255, int(round(buf[y][x][1]))))
            b = max(0, min(255, int(round(buf[y][x][2]))))
            ci = nearest_palette_idx(r, g, b)
            out.append((x, y, ci))
            pr, pg, pb = PALETTE_RGB[ci]
            # Mild Floyd-Steinberg error diffusion (0.65 strength keeps pixel art crisp)
            er = (r - pr) * 0.65
            eg = (g - pg) * 0.65
            eb = (b - pb) * 0.65
            for dx, dy, w in ((1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)):
                nx, ny = x + dx, y + dy
                if 1 <= nx < target_w - 1 and 1 <= ny < target_h - 1:
                    buf[ny][nx][0] += er * w
                    buf[ny][nx][1] += eg * w
                    buf[ny][nx][2] += eb * w
    return out


@dataclass
class Faction:
    name: str
    x0: int
    y0: int
    w: int
    h: int
    pixels: list[tuple[int, int, int]]  # absolute (x, y, color)
    priority: int = 10  # higher = more bots assigned
    created_at: float = field(default_factory=time.monotonic)
    is_ai: bool = False


def make_banner(name: str, text: str, x0: int, y0: int, bg: int, fg: int, border: int = 4, scale: int = 2, priority: int = 18) -> Faction:
    pad_x = 4 * scale
    pad_y = 3 * scale
    char_w = 6 * scale
    w = pad_x * 2 + len(text) * char_w - scale
    h = pad_y * 2 + 7 * scale
    grid = [[bg for _ in range(w)] for _ in range(h)]
    # Outer black frame + inner subtle accent
    for x in range(w):
        grid[0][x] = border
        grid[h - 1][x] = border
    for y in range(h):
        grid[y][0] = border
        grid[y][w - 1] = border
    # Render crisp pixel typography with 1px drop shadow
    for ci, ch in enumerate(text.upper()):
        glyph = FONT_5X7.get(ch, FONT_5X7[" "])
        gx0 = pad_x + ci * char_w
        for gy, row in enumerate(glyph):
            for gx, bit in enumerate(row):
                if bit == "X":
                    for dy in range(scale):
                        for dx in range(scale):
                            px = gx0 + gx * scale + dx
                            py = pad_y + gy * scale + dy
                            if 1 <= px + 1 < w - 1 and 1 <= py + 1 < h - 1 and bg != 4:
                                grid[py + 1][px + 1] = 4
                    for dy in range(scale):
                        for dx in range(scale):
                            px = gx0 + gx * scale + dx
                            py = pad_y + gy * scale + dy
                            if 1 <= px < w - 1 and 1 <= py < h - 1:
                                grid[py][px] = fg
    pixels = [((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, grid[y][x]) for y in range(h) for x in range(w)]
    return Faction(name=name, x0=x0, y0=y0, w=w, h=h, pixels=pixels, priority=priority)


def make_flag(name: str, x0: int, y0: int, w: int, h: int, stripes: list[int], vertical: bool = False, emblem: str = "", priority: int = 8) -> Faction:
    pixels = []
    n = len(stripes)
    for y in range(h):
        for x in range(w):
            if x == 0 or y == 0 or x == w - 1 or y == h - 1:
                c = 4
            elif vertical:
                c = stripes[min(n - 1, (x * n) // w)]
            else:
                c = stripes[min(n - 1, (y * n) // h)]
            if emblem == "star":
                dx, dy = abs(x - w // 2), abs(y - h // 2)
                if dx + dy <= min(w, h) // 5 or (dx <= 2 and dy <= min(w, h) // 4) or (dy <= 2 and dx <= min(w, h) // 4):
                    c = 9
            elif emblem == "sun":
                if (x - w // 2) ** 2 + (y - h // 2) ** 2 <= (min(w, h) // 4) ** 2:
                    c = 6
            elif emblem == "heart":
                nx = (x - w / 2) / (min(w, h) * 0.28)
                ny = -(y - h / 2) / (min(w, h) * 0.28)
                if (nx * nx + ny * ny - 1) ** 3 - nx * nx * ny * ny * ny <= 0:
                    c = 6
            pixels.append(((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, c))
    return Faction(name=name, x0=x0, y0=y0, w=w, h=h, pixels=pixels, priority=priority)


def make_skyline_mural(x0: int, y0: int, w: int = 96, h: int = 64) -> Faction:
    """Crisp pixel-art neon night skyline with moon, stars, and lit windows."""
    rng = random.Random(101)
    grid = [[20 for _ in range(w)] for _ in range(h)]
    # Night sky gradient (indigo -> purple -> dark blue)
    for y in range(h):
        col = 20 if y < h // 3 else (23 if y < (2 * h) // 3 else 17)
        for x in range(w):
            grid[y][x] = col
    # Stars
    for _ in range(45):
        sx, sy = rng.randint(2, w - 3), rng.randint(2, h // 2)
        grid[sy][sx] = 10 if rng.random() < 0.7 else 0
    # Crescent moon
    mx, my = w - 20, 14
    for y in range(max(1, my - 8), min(h - 1, my + 9)):
        for x in range(max(1, mx - 8), min(w - 1, mx + 9)):
            if (x - mx) ** 2 + (y - my) ** 2 <= 42 and (x - (mx + 4)) ** 2 + (y - (my - 2)) ** 2 > 34:
                grid[y][x] = 9
    # Buildings
    bx = 2
    while bx < w - 4:
        bw = rng.randint(7, 14)
        bh = rng.randint(18, 42)
        bcol = rng.choice([4, 3, 20])
        for y in range(h - bh, h - 1):
            for x in range(bx, min(w - 1, bx + bw)):
                grid[y][x] = bcol
        # Lit windows
        for y in range(h - bh + 2, h - 3, 3):
            for x in range(bx + 2, min(w - 2, bx + bw - 1), 3):
                if rng.random() < 0.65:
                    grid[y][x] = rng.choice([9, 10, 19, 27])
        bx += bw + rng.randint(0, 2)
    # Border
    for x in range(w):
        grid[0][x] = grid[h - 1][x] = 4
    for y in range(h):
        grid[y][0] = grid[y][w - 1] = 4
    pixels = [((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, grid[y][x]) for y in range(h) for x in range(w)]
    return Faction(name="Neon Skyline", x0=x0, y0=y0, w=w, h=h, pixels=pixels, priority=20)


def make_sunset_mountain_mural(x0: int, y0: int, w: int = 88, h: int = 64) -> Faction:
    """Synthwave / pixel mountain sunset mural."""
    grid = [[17 for _ in range(w)] for _ in range(h)]
    sky_bands = [20, 23, 26, 27, 7, 8, 9]
    for y in range(h):
        c = sky_bands[min(len(sky_bands) - 1, (y * len(sky_bands)) // max(1, int(h * 0.68)))]
        for x in range(w):
            grid[y][x] = c
    # Big striped retro sun
    cx, cy, sr = w // 2, int(h * 0.44), 16
    for y in range(max(1, cy - sr), min(h - 1, cy + sr + 1)):
        for x in range(max(1, cx - sr), min(w - 1, cx + sr + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 <= sr * sr:
                if y > cy and (y - cy) % 3 == 0:
                    continue
                grid[y][x] = 9 if y < cy else 8
    # Twin mountain peaks
    for x in range(1, w - 1):
        p1 = int(h * 0.78 - max(0, 26 - abs(x - 24)))
        p2 = int(h * 0.80 - max(0, 32 - abs(x - 62)))
        peak = min(p1, p2)
        for y in range(max(1, peak), h - 1):
            if y - peak < 5 and (abs(x - 24) < 6 or abs(x - 62) < 7):
                grid[y][x] = 0  # snowcap
            else:
                grid[y][x] = 4 if (x + y) % 5 == 0 else 23
    # Water reflection at bottom
    for y in range(int(h * 0.78), h - 1):
        for x in range(1, w - 1):
            if abs(x - cx) < max(4, 16 - (y - int(h * 0.78))) and y % 2 == 0:
                grid[y][x] = 9
            else:
                grid[y][x] = 17 if (x + y) % 3 else 18
    for x in range(w):
        grid[0][x] = grid[h - 1][x] = 4
    for y in range(h):
        grid[y][0] = grid[y][w - 1] = 4
    pixels = [((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, grid[y][x]) for y in range(h) for x in range(w)]
    return Faction(name="Synthwave Sunset", x0=x0, y0=y0, w=w, h=h, pixels=pixels, priority=20)


def make_rocket_mural(x0: int, y0: int, w: int = 56, h: int = 72) -> Faction:
    """Pixel-art rocket blasting off into space."""
    rng = random.Random(202)
    grid = [[4 for _ in range(w)] for _ in range(h)]
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            grid[y][x] = 20 if y < h - 18 else 17
    for _ in range(40):
        grid[rng.randint(2, h - 16)][rng.randint(2, w - 3)] = rng.choice([0, 10, 19])
    cx = w // 2
    # Rocket body
    for y in range(12, 48):
        half_w = min(9, max(1, (y - 10) // 2)) if y < 28 else 9
        for x in range(cx - half_w, cx + half_w + 1):
            if y < 22:
                grid[y][x] = 6  # red nose cone
            elif x == cx - half_w or x == cx + half_w:
                grid[y][x] = 2
            else:
                grid[y][x] = 0
    # Porthole window
    for y in range(28, 36):
        for x in range(cx - 4, cx + 5):
            d = (x - cx) ** 2 + (y - 32) ** 2
            if d <= 16:
                grid[y][x] = 19 if d <= 9 else 3
    # Fins
    for dy in range(12):
        for dx in range(1, 7):
            if dx <= dy // 2 + 1:
                grid[38 + dy][cx - 9 - dx] = 6
                grid[38 + dy][cx + 9 + dx] = 6
    # Exhaust flame
    for y in range(48, h - 2):
        spread = max(2, 10 - (y - 48) // 2)
        for x in range(cx - spread, cx + spread + 1):
            grid[y][x] = 9 if abs(x - cx) < spread // 2 else (7 if (x + y) % 2 == 0 else 8)
    for x in range(w):
        grid[0][x] = grid[h - 1][x] = 4
    for y in range(h):
        grid[y][0] = grid[y][w - 1] = 4
    pixels = [((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, grid[y][x]) for y in range(h) for x in range(w)]
    return Faction(name="Space Rocket", x0=x0, y0=y0, w=w, h=h, pixels=pixels, priority=18)


def build_starter_factions() -> list[Faction]:
    """Dense edge-to-edge r/place patchwork covering the full 512x512 canvas."""
    factions: list[Faction] = []

    # 1. Background patchwork flags & colorful territory tiles covering the whole 512x512 grid
    flag_palettes = [
        ([6, 0, 17], False, ""),
        ([17, 9], False, ""),
        ([6, 0, 6], True, "heart"),
        ([11, 0, 6], True, ""),
        ([4, 6, 9], False, ""),
        ([18, 0, 18], False, "sun"),
        ([6, 7, 9, 12, 18, 23], False, ""),
        ([14, 16, 19, 0, 19, 16, 14], False, ""),
        ([27, 28, 0, 22, 18], False, ""),
        ([20, 21, 24, 26, 27], False, "star"),
        ([11, 12, 13, 9], False, ""),
        ([6, 9, 6], False, ""),
    ]
    tile_w, tile_h = 128, 64
    idx = 0
    for ty in range(0, BOARD_H, tile_h):
        for tx in range(0, BOARD_W, tile_w):
            stripes, vert, emb = flag_palettes[idx % len(flag_palettes)]
            factions.append(make_flag(f"Territory-{idx}", tx, ty, tile_w, tile_h, stripes, vert, emb, priority=5))
            idx += 1

    # 2. Hero pixel-art landmarks
    factions.append(make_skyline_mural(16, 16, 96, 64))
    factions.append(make_sunset_mountain_mural(396, 20, 96, 64))
    factions.append(make_rocket_mural(24, 340, 56, 72))
    factions.append(make_skyline_mural(380, 390, 96, 64))
    factions.append(make_sunset_mountain_mural(140, 380, 88, 64))

    # 3. Bold r/place pixel-typography banners across the canvas
    factions.append(make_banner("LEAN 4", "LEAN 4", 186, 224, bg=17, fg=0, scale=3, priority=26))
    factions.append(make_banner("LANES", "LANES", 204, 266, bg=4, fg=19, scale=2, priority=24))
    factions.append(make_banner("QED", "QED!", 320, 228, bg=11, fg=9, scale=2, priority=20))
    factions.append(make_banner("ALT+F4", "ALT+F4", 92, 140, bg=18, fg=0, scale=2, priority=18))
    factions.append(make_banner("404", "404", 356, 144, bg=6, fg=0, scale=2, priority=18))
    factions.append(make_banner("PROOF", "PROOF", 210, 128, bg=23, fg=10, scale=2, priority=18))
    factions.append(make_banner("0xFF", "0XFF", 104, 310, bg=4, fg=13, scale=2, priority=18))
    factions.append(make_banner("PIXELPAGE", "PIXEL", 310, 326, bg=7, fg=0, scale=2, priority=20))
    factions.append(make_banner("VOID-SIGN", "VOID", 224, 456, bg=4, fg=6, scale=2, priority=18))

    return factions


class KeepAlivePool:
    """Bounded HTTP/1.1 keep-alive connection pool."""

    def __init__(self, host: str, port: int, size: int):
        self.host = host
        self.port = port
        self.size = size
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=size)
        self._open_count = 0
        for _ in range(size):
            self._queue.put_nowait(None)

    @property
    def open_connections(self) -> int:
        return self._open_count

    async def _connect(self):
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=5.0
        )
        self._open_count += 1
        return (reader, writer)

    async def _close(self, conn):
        if conn is None:
            return
        _, writer = conn
        self._open_count = max(0, self._open_count - 1)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

    async def close_all(self):
        conns = []
        while not self._queue.empty():
            conns.append(self._queue.get_nowait())
        for c in conns:
            await self._close(c)
        for _ in range(self.size):
            self._queue.put_nowait(None)

    async def request(self, method: str, path: str, headers: dict, body: bytes = b""):
        conn = await self._queue.get()
        try:
            for attempt in range(2):
                if conn is None:
                    conn = await self._connect()
                reader, writer = conn
                try:
                    lines = [
                        f"{method} {path} HTTP/1.1",
                        f"Host: {self.host}:{self.port}",
                        "Connection: keep-alive",
                    ]
                    for k, v in headers.items():
                        lines.append(f"{k}: {v}")
                    if body:
                        lines.append(f"Content-Length: {len(body)}")
                    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
                    await writer.drain()

                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
                    status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
                    parts = status_line.split(" ", 2)
                    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                    resp_hdrs = {}
                    for line in head.split(b"\r\n")[1:]:
                        if b":" in line:
                            k, v = line.split(b":", 1)
                            resp_hdrs[k.decode(errors="replace").strip().lower()] = v.decode(
                                errors="replace"
                            ).strip()
                    clen = int(resp_hdrs.get("content-length", "0"))
                    payload = await asyncio.wait_for(reader.readexactly(clen), timeout=5.0) if clen > 0 else b""
                    if resp_hdrs.get("connection", "").lower() == "close":
                        await self._close(conn)
                        conn = None
                    return status, resp_hdrs, payload
                except Exception:
                    await self._close(conn)
                    conn = None
                    if attempt == 1:
                        raise
            return 0, {}, b""
        finally:
            self._queue.put_nowait(conn)


class VoidInvasion:
    """Organic creeping black-and-crimson Void tendril that periodically invades a random patch."""

    def __init__(self):
        self.rng = random.Random(777)
        self.active = False
        self.frontier: list[tuple[int, int]] = []
        self.visited: set[tuple[int, int]] = set()
        self.started_at = 0.0

    def maybe_cycle(self):
        now = time.monotonic()
        if not self.active and now - self.started_at > 50.0:
            self.active = True
            self.started_at = now
            sx, sy = self.rng.randint(0, 511), self.rng.randint(0, 511)
            self.frontier = [(sx, sy)]
            self.visited = {(sx, sy)}
        elif self.active and (now - self.started_at > 35.0 or len(self.visited) > 1800):
            self.active = False
            self.started_at = now
            self.frontier.clear()
            self.visited.clear()

    def next_pixel(self) -> tuple[int, int, int] | None:
        if not self.active or not self.frontier:
            return None
        idx = self.rng.randrange(len(self.frontier))
        x, y = self.frontier.pop(idx)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = (x + dx) % BOARD_W, (y + dy) % BOARD_H
            if (nx, ny) not in self.visited and self.rng.random() < 0.62:
                self.visited.add((nx, ny))
                self.frontier.append((nx, ny))
        # Classic r/place Void: obsidian black core with crimson/magenta tendrils
        c = 4 if self.rng.random() < 0.78 else (6 if self.rng.random() < 0.65 else 5)
        return (x, y, c)


def _openai_json_post(api_key: str, url: str, body: dict, timeout: float = 90.0) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"HTTP {e.code} on {url}: {detail}") from e


def generate_ai_mural_sync(
    api_key: str,
    existing_names: list[str],
    text_model: str = "gpt-6-luna",
    image_model: str = "gpt-image-2.5-flare",
) -> Faction:
    """Ask `text_model` (default gpt-6-luna) for an iconic r/place mural concept, render via
    `image_model` (default gpt-image-2.5-flare), and quantize to the exact 32-color palette."""
    plan_resp = _openai_json_post(
        api_key,
        "https://api.openai.com/v1/chat/completions",
        {
            "model": text_model,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an art director for a 512x512 collaborative pixel canvas like r/place. "
                        "Invent ONE bold, iconic, vibrant pixel-art mural (cute anime/game character, "
                        "famous painting homage like Great Wave or Starry Night, retro arcade scene, "
                        "cyberpunk ramen shop, cozy cottage, dragon, cat astronaut, fantasy castle, etc.). "
                        "Avoid duplicating existing murals. Return JSON with keys: "
                        "name (short 2-4 words), prompt (vivid flat 16-bit pixel art description, bold black outlines, "
                        "high contrast, saturated colors, clean centered subject, NO text), "
                        "w (integer 52..88), h (integer 52..80), x (integer 0..430), y (integer 0..430)."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Existing murals: {', '.join(existing_names[-15:])}. Invent the next mural.",
                },
            ],
        },
        timeout=30.0,
    )
    spec = json.loads(plan_resp["choices"][0]["message"]["content"])
    name = str(spec.get("name", "AI Mural"))[:32]
    prompt = str(spec.get("prompt", "16-bit pixel art cat astronaut in vibrant space, bold outlines"))
    w = max(48, min(92, int(spec.get("w", 68))))
    h = max(48, min(84, int(spec.get("h", 64))))
    x0 = max(0, min(BOARD_W - w, int(spec.get("x", random.randint(0, BOARD_W - w)))))
    y0 = max(0, min(BOARD_H - h, int(spec.get("y", random.randint(0, BOARD_H - h)))))

    img_resp = _openai_json_post(
        api_key,
        "https://api.openai.com/v1/images/generations",
        {
            "model": image_model,
            "prompt": (
                f"{prompt}. Crisp 16-bit pixel art style, bold dark outlines, vibrant saturated colors, "
                "clean iconic silhouette, full bleed background, no text, no watermark."
            ),
            "size": "1024x1024",
            "quality": "low",
        },
        timeout=90.0,
    )
    b64 = img_resp["data"][0]["b64_json"]
    raw_png = base64.b64decode(b64)
    im = Image.open(io.BytesIO(raw_png))
    rel_pixels = quantize_image_to_palette(im, w, h)
    abs_pixels = [((x0 + lx) % BOARD_W, (y0 + ly) % BOARD_H, c) for lx, ly, c in rel_pixels]
    return Faction(name=f"AI:{name}", x0=x0, y0=y0, w=w, h=h, pixels=abs_pixels, priority=32, is_ai=True)


async def scrape_connections(host: str, port: int, token: str) -> int | None:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=3.0)
        try:
            hdrs = ["GET /metrics HTTP/1.1", f"Host: {host}:{port}", "Connection: close"]
            if token:
                hdrs.append(f"Authorization: Bearer {token}")
            writer.write(("\r\n".join(hdrs) + "\r\n\r\n").encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(65536), timeout=3.0)
            text = raw.decode(errors="replace")
            if not text.startswith("HTTP/1.1 200"):
                return None
            m = re.search(r"^lanes_http_connections\s+(\d+)", text, re.MULTILINE)
            return int(m.group(1)) if m else None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
    except Exception:
        return None


async def run():
    target_url = os.environ.get("PIXELPAGE_INTERNAL_URL", "http://pixelpage.railway.internal:8080")
    origin = os.environ.get("PIXELPAGE_ORIGIN", "https://pixelpage-production.up.railway.app")
    metrics_token = os.environ.get("PIXELPAGE_METRICS_TOKEN", "")
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openai_text_model = os.environ.get("OPENAI_TEXT_MODEL", "gpt-6-luna").strip()
    openai_image_model = os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-2.5-flare").strip()
    target_bots = int(os.environ.get("BOT_TARGET", "2000"))
    cooldown_s = float(os.environ.get("BOT_COOLDOWN_S", "5.3"))
    idle_grace_s = float(os.environ.get("BOT_IDLE_GRACE_S", "20.0"))
    pool_size = int(os.environ.get("BOT_POOL_SIZE", "24"))
    always_on = os.environ.get("BOT_ALWAYS_ON", "0") == "1"
    max_ai_per_hour = int(os.environ.get("MAX_AI_MURALS_PER_HOUR", "6"))
    max_ai_per_day = int(os.environ.get("MAX_AI_MURALS_PER_DAY", "30"))
    max_ai_active = int(os.environ.get("MAX_AI_MURALS_ACTIVE", "12"))

    parsed = urlparse(target_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    pool = KeepAlivePool(host, port, pool_size)
    board = bytearray(BOARD_W * BOARD_H)
    factions: list[Faction] = build_starter_factions()
    void = VoidInvasion()

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    state = {
        "active_bots": target_bots if always_on else 0,
        "real_humans": 0,
        "last_human_seen": 0.0,
        "ws_open": 0,
        "cursor": 0,
        "ok_200": 0,
        "err_429": 0,
        "err_503": 0,
        "err_other": 0,
        "ai_generated": 0,
        "ai_errors": 0,
    }
    ai_timestamps: list[float] = []

    print(
        f"[rplace_bots] starting: target={target_url} bots={target_bots} pool={pool_size} "
        f"factions={len(factions)} openai={'ENABLED' if openai_key else 'disabled'} always_on={always_on}",
        flush=True,
    )

    async def sync_board_snapshot():
        try:
            st, hdrs, body = await pool.request("GET", "/api/canvas", {"Origin": origin})
            if st == 200 and len(body) == BOARD_W * BOARD_H:
                board[:] = body
                cur = hdrs.get("x-pixelpage-cursor", "0")
                if cur.isdigit():
                    state["cursor"] = int(cur)
                return True
        except Exception:
            pass
        return False

    async def ws_mirror_loop():
        """Keep the local 512x512 board mirror live while bots are awake."""
        while not stop_ev.is_set():
            if state["active_bots"] == 0:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue
            await sync_board_snapshot()
            reader = writer = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
                key = base64.b64encode(os.urandom(16)).decode()
                req = (
                    f"GET /ws/pixels?after={state['cursor']} HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    f"Origin: {origin}\r\n"
                    f"X-Forwarded-For: 10.254.0.1\r\n"
                    f"Upgrade: websocket\r\n"
                    f"Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n"
                    f"Sec-WebSocket-Version: 13\r\n\r\n"
                ).encode()
                writer.write(req)
                await writer.drain()
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
                if not head.startswith(b"HTTP/1.1 101"):
                    await asyncio.sleep(2.0)
                    continue
                state["ws_open"] = 1
                while not stop_ev.is_set() and state["active_bots"] > 0:
                    try:
                        hdr = await asyncio.wait_for(reader.readexactly(2), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    b0, b1 = hdr[0], hdr[1]
                    opcode = b0 & 0x0F
                    length = b1 & 0x7F
                    if length == 126:
                        length = struct.unpack("!H", await reader.readexactly(2))[0]
                    elif length == 127:
                        length = struct.unpack("!Q", await reader.readexactly(8))[0]
                    payload = await reader.readexactly(length) if length else b""
                    if opcode == 0x8:
                        break
                    elif opcode == 0x9:
                        mask = os.urandom(4)
                        masked = bytes(payload[i] ^ mask[i % 4] for i in range(len(payload)))
                        writer.write(bytes([0x8A, 0x80 | len(payload)]) + mask + masked)
                        await writer.drain()
                    elif opcode == 0x1:
                        try:
                            msg = json.loads(payload.decode())
                            if isinstance(msg, dict) and msg.get("resync"):
                                await sync_board_snapshot()
                            elif isinstance(msg, list):
                                for item in msg:
                                    if isinstance(item, list) and len(item) >= 4:
                                        eid, x, y, c = item[0], item[1], item[2], item[3]
                                        if eid > state["cursor"]:
                                            state["cursor"] = eid
                                        if 0 <= x < BOARD_W and 0 <= y < BOARD_H:
                                            board[y * BOARD_W + x] = c & 31
                        except Exception:
                            pass
            except Exception:
                await asyncio.sleep(1.5)
            finally:
                state["ws_open"] = 0
                if writer:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass

    async def ai_director_loop():
        """When OPENAI_API_KEY is set and humans are watching, invent and drop fresh pixel-art murals."""
        if not openai_key:
            return
        # Short initial delay so starter factions warm up first
        await asyncio.sleep(5.0)
        while not stop_ev.is_set():
            if state["active_bots"] == 0:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
                continue
            now = time.time()
            # Prune timestamps older than 24h
            ai_timestamps[:] = [t for t in ai_timestamps if now - t < 86400]
            last_hour = sum(1 for t in ai_timestamps if now - t < 3600)
            if last_hour < max_ai_per_hour and len(ai_timestamps) < max_ai_per_day:
                try:
                    names = [f.name for f in factions]
                    mural = await asyncio.to_thread(
                        generate_ai_mural_sync, openai_key, names, openai_text_model, openai_image_model
                    )
                    ai_timestamps.append(time.time())
                    state["ai_generated"] += 1
                    factions.append(mural)
                    # Keep at most max_ai_active AI murals (evict oldest AI mural)
                    ai_list = [f for f in factions if f.is_ai]
                    if len(ai_list) > max_ai_active:
                        factions.remove(ai_list[0])
                    print(
                        f"[ai_director] spawned {mural.name} ({mural.w}x{mural.h} at {mural.x0},{mural.y0}) "
                        f"total_ai={state['ai_generated']}",
                        flush=True,
                    )
                except Exception as exc:
                    state["ai_errors"] += 1
                    print(f"[ai_director] error: {exc}", flush=True)
            # Wait before next AI mural (spread evenly across the hour)
            interval = max(45.0, 3600.0 / max(1, max_ai_per_hour))
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def monitor_loop():
        last_log = 0.0
        while not stop_ev.is_set():
            if always_on:
                state["active_bots"] = target_bots
            else:
                total_conns = await scrape_connections(host, port, metrics_token)
                if total_conns is not None:
                    own = pool.open_connections + state["ws_open"] + 1
                    humans = max(0, total_conns - own)
                    state["real_humans"] = humans
                    now = time.monotonic()
                    if humans > 0:
                        state["last_human_seen"] = now
                        state["active_bots"] = max(0, target_bots - humans)
                    elif now - state["last_human_seen"] > idle_grace_s:
                        if state["active_bots"] > 0:
                            state["active_bots"] = 0
                            await pool.close_all()
            if state["active_bots"] > 0:
                void.maybe_cycle()
            now = time.monotonic()
            if now - last_log >= 15.0:
                last_log = now
                print(
                    f"[rplace_bots] humans={state['real_humans']} active_bots={state['active_bots']} "
                    f"factions={len(factions)} ai={state['ai_generated']} (err={state['ai_errors']}) "
                    f"pool={pool.open_connections} ws={state['ws_open']} "
                    f"200={state['ok_200']} 429={state['err_429']} 503={state['err_503']} err={state['err_other']}",
                    flush=True,
                )
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

    def pick_target_pixel(bot_id: int, rng: random.Random) -> tuple[int, int, int] | None:
        # 5% of bots serve the creeping Void when active
        if bot_id % 20 == 0 and void.active:
            vp = void.next_pixel()
            if vp is not None:
                return vp
        # Weighted selection across factions (newer AI murals & banners get higher priority)
        if not factions:
            return None
        # Sample up to 3 candidate factions to find one with mismatched pixels
        weights = [f.priority for f in factions]
        for _ in range(4):
            fac = rng.choices(factions, weights=weights, k=1)[0]
            pxs = fac.pixels
            n = len(pxs)
            if n == 0:
                continue
            # Probe up to 16 random pixels in this faction to find an unpainted/griefed pixel
            for _ in range(16):
                x, y, c = pxs[rng.randrange(n)]
                if board[y * BOARD_W + x] != c:
                    return (x, y, c)
        return None

    async def bot_worker(bot_id: int):
        rng = random.Random(bot_id * 7919 + 31)
        ip = f"10.255.{(bot_id // 250) % 250}.{(bot_id % 250) + 1}"
        headers = {
            "Origin": origin,
            "Content-Type": "application/json",
            "X-Forwarded-For": ip,
        }
        await asyncio.sleep(rng.uniform(0.0, cooldown_s))
        while not stop_ev.is_set():
            if bot_id >= state["active_bots"]:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue
            target = pick_target_pixel(bot_id, rng)
            if target is None:
                # Everything checked is currently intact — patrol again shortly
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=rng.uniform(1.5, 3.5))
                except asyncio.TimeoutError:
                    pass
                continue
            x, y, color = target
            body = json.dumps({"x": x, "y": y, "color": color}).encode()
            try:
                st, _, _ = await pool.request("POST", "/api/pixels", headers, body)
                if st == 200:
                    state["ok_200"] += 1
                    board[y * BOARD_W + x] = color & 31
                    wait_s = rng.uniform(cooldown_s, cooldown_s + 1.4)
                elif st == 429:
                    state["err_429"] += 1
                    wait_s = rng.uniform(cooldown_s + 0.5, cooldown_s + 2.0)
                elif st == 503:
                    state["err_503"] += 1
                    wait_s = rng.uniform(1.5, 3.5)
                else:
                    state["err_other"] += 1
                    wait_s = rng.uniform(2.0, 5.0)
            except Exception:
                state["err_other"] += 1
                wait_s = rng.uniform(2.0, 5.0)
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    tasks = [
        asyncio.create_task(monitor_loop()),
        asyncio.create_task(ws_mirror_loop()),
        asyncio.create_task(ai_director_loop()),
    ]
    tasks.extend(asyncio.create_task(bot_worker(i)) for i in range(target_bots))
    await stop_ev.wait()
    await asyncio.gather(*tasks, return_exceptions=True)
    await pool.close_all()


if __name__ == "__main__":
    asyncio.run(run())
