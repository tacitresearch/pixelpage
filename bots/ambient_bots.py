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
import socket
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from PIL import Image, ImageDraw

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


def quantize_image_to_palette(
    img: Image.Image,
    target_w: int,
    target_h: int,
    transparent: bool = False,
    border: bool = False,
) -> tuple[list[tuple[int, int, int]], int, int]:
    """Resize `img` to fit within (target_w, target_h) and Floyd-Steinberg dither to the 32-color palette.

    When `transparent=True`, empty transparent margins are trimmed, aspect ratio is preserved,
    pixels with alpha < 128 are skipped (yielding an organic non-rectangular silhouette), and
    error diffusion only flows into opaque neighbors.
    Returns `(rel_pixels, actual_w, actual_h)`.
    """
    if transparent:
        rgba = img.convert("RGBA")
        # Trim empty transparent margins so the subject fills its target scale cleanly
        alpha_band = rgba.getchannel("A")
        bbox = alpha_band.point(lambda a: 255 if a >= 32 else 0).getbbox()
        if bbox:
            rgba = rgba.crop(bbox)
        src_w, src_h = rgba.size
        scale = min(target_w / max(1, src_w), target_h / max(1, src_h))
        w = max(8, min(target_w, int(round(src_w * scale))))
        h = max(8, min(target_h, int(round(src_h * scale))))
        im = rgba.resize((w, h), Image.Resampling.BOX)
        px = im.load()
        mask = [[px[x, y][3] >= 128 for x in range(w)] for y in range(h)]
        buf = [[[float(px[x, y][0]), float(px[x, y][1]), float(px[x, y][2])] for x in range(w)] for y in range(h)]
    else:
        w, h = target_w, target_h
        im = img.convert("RGB").resize((w, h), Image.Resampling.BOX)
        px = im.load()
        mask = [[True for _ in range(w)] for _ in range(h)]
        buf = [[[float(px[x, y][0]), float(px[x, y][1]), float(px[x, y][2])] for x in range(w)] for y in range(h)]

    out: list[tuple[int, int, int]] = []
    for y in range(h):
        for x in range(w):
            if not mask[y][x]:
                continue
            if border and (x == 0 or y == 0 or x == w - 1 or y == h - 1):
                out.append((x, y, 4))
                continue
            r = max(0, min(255, int(round(buf[y][x][0]))))
            g = max(0, min(255, int(round(buf[y][x][1]))))
            b = max(0, min(255, int(round(buf[y][x][2]))))
            ci = nearest_palette_idx(r, g, b)
            out.append((x, y, ci))
            pr, pg, pb = PALETTE_RGB[ci]
            # Subtle Floyd-Steinberg error diffusion (0.25 keeps flat pixel-art colors bold and crisp)
            er = (r - pr) * 0.25
            eg = (g - pg) * 0.25
            eb = (b - pb) * 0.25
            for dx, dy, wt in ((1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < w and 0 <= ny < h and mask[ny][nx]:
                    buf[ny][nx][0] += er * wt
                    buf[ny][nx][1] += eg * wt
                    buf[ny][nx][2] += eb * wt
    return out, w, h


def render_board_screenshot_b64(board_bytes: bytes) -> str:
    """Render the live 512x512 board to a PNG data URI with subtle coordinate gridlines
    (0, 128, 256, 384) so the multimodal AI director can visually inspect the canvas."""
    rgb = bytearray(BOARD_W * BOARD_H * 3)
    pal = PALETTE_RGB
    for i, ci in enumerate(board_bytes):
        r, g, b = pal[ci & 31]
        j = i * 3
        rgb[j] = r
        rgb[j + 1] = g
        rgb[j + 2] = b
    im = Image.frombytes("RGB", (BOARD_W, BOARD_H), bytes(rgb))
    draw = ImageDraw.Draw(im)
    # Subtle coordinate gridlines every 128px with legible labels
    for g in (128, 256, 384):
        draw.line([(g, 0), (g, BOARD_H - 1)], fill=(255, 255, 255), width=1)
        draw.line([(0, g), (BOARD_W - 1, g)], fill=(255, 255, 255), width=1)
    for gy in (0, 128, 256, 384):
        for gx in (0, 128, 256, 384):
            label = f"{gx},{gy}"
            draw.rectangle([gx + 2, gy + 2, gx + 48, gy + 14], fill=(0, 0, 0))
            draw.text((gx + 4, gy + 3), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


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
    mode: str = "scene"
    num_squads: int = 1  # 1..5 coordinated agent teams splitting this piece spatially
    outline_pixels: list[tuple[int, int, int]] = field(default_factory=list, repr=False)
    fill_pixels: list[tuple[int, int, int]] = field(default_factory=list, repr=False)
    squad_outlines: list[list[tuple[int, int, int]]] = field(default_factory=list, repr=False)
    squad_fills: list[list[tuple[int, int, int]]] = field(default_factory=list, repr=False)

    def _sector_for(self, x: int, y: int) -> int:
        k = max(1, min(5, self.num_squads))
        if k == 1:
            return 0
        lx = (x - self.x0) % BOARD_W
        ly = (y - self.y0) % BOARD_H
        nx = lx / max(1, self.w)
        ny = ly / max(1, self.h)
        if k == 2:
            return (0 if nx < 0.5 else 1) if self.w >= self.h else (0 if ny < 0.5 else 1)
        if k == 3:
            t = nx if self.w >= self.h else ny
            return 0 if t < 1 / 3 else (1 if t < 2 / 3 else 2)
        if k == 4:
            return (0 if nx < 0.5 else 1) + (0 if ny < 0.5 else 2)
        # k == 5: center hero squad + 4 outer quadrants (NW, NE, SW, SE)
        if 0.28 <= nx <= 0.72 and 0.28 <= ny <= 0.72:
            return 4
        return (0 if nx < 0.5 else 1) + (0 if ny < 0.5 else 2)

    def __post_init__(self):
        # Partition pixels into silhouette/dark outline pixels vs interior fill pixels,
        # and split across `num_squads` (1..5) coordinated spatial sectors.
        self.num_squads = max(1, min(5, self.num_squads))
        if not self.pixels:
            return
        coords = {(x, y) for x, y, _ in self.pixels}
        outlines: list[tuple[int, int, int]] = []
        fills: list[tuple[int, int, int]] = []
        sq_out: list[list[tuple[int, int, int]]] = [[] for _ in range(self.num_squads)]
        sq_fill: list[list[tuple[int, int, int]]] = [[] for _ in range(self.num_squads)]
        for x, y, c in self.pixels:
            is_dark = c in (3, 4, 5)
            is_edge = (
                ((x - 1) % BOARD_W, y) not in coords
                or ((x + 1) % BOARD_W, y) not in coords
                or (x, (y - 1) % BOARD_H) not in coords
                or (x, (y + 1) % BOARD_H) not in coords
            )
            sid = self._sector_for(x, y)
            if is_dark or is_edge:
                outlines.append((x, y, c))
                sq_out[sid].append((x, y, c))
            else:
                fills.append((x, y, c))
                sq_fill[sid].append((x, y, c))
        self.outline_pixels = outlines or self.pixels
        self.fill_pixels = fills or self.pixels
        self.squad_outlines = [s or self.outline_pixels for s in sq_out]
        self.squad_fills = [s or self.fill_pixels for s in sq_fill]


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
    """Minimal Lean/Lanes center emblem — no bland procedural rectangles, so autonomous AI
    artworks, collaborative extensions, and living scenes own the entire 512x512 canvas."""
    factions: list[Faction] = [
        make_flag("Pride-Ribbon", 0, 244, 512, 16, [6, 7, 9, 12, 18, 23], False, "", priority=2),
        make_banner("LEAN 4", "LEAN 4", 190, 212, bg=17, fg=0, scale=3, priority=14),
        make_banner("LANES", "LANES", 206, 254, bg=4, fg=19, scale=2, priority=12),
        make_banner("QED", "QED!", 326, 216, bg=11, fg=9, scale=2, priority=10),
    ]
    return factions


def resolve_replica_ips(host: str, port: int) -> list[str]:
    """Resolve all unique IPv6/IPv4 addresses for `host` (e.g. Railway multi-replica internal DNS)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips: list[str] = []
        for info in infos:
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
        return ips or [host]
    except Exception:
        return [host]


class KeepAlivePool:
    """Bounded HTTP/1.1 keep-alive connection pool balanced across all replica IPs."""

    def __init__(self, host: str, port: int, size: int):
        self.host = host
        self.port = port
        self.size = size
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=size)
        self._open_count = 0
        self._rr = 0
        for _ in range(size):
            self._queue.put_nowait(None)

    @property
    def open_connections(self) -> int:
        return self._open_count

    async def _connect(self):
        ips = await asyncio.to_thread(resolve_replica_ips, self.host, self.port)
        target_ip = ips[self._rr % len(ips)]
        self._rr += 1
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(target_ip, self.port), timeout=5.0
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
    """Continuous multi-front creeping Void (3 simultaneous organic tendrils) that constantly
    erupts across different quadrants and forces faction defenders into live turf battles."""

    def __init__(self, num_fronts: int = 3):
        self.rng = random.Random(777)
        self.num_fronts = num_fronts
        self.active = False
        self.fronts: list[dict] = []

    def _spawn_front(self, now: float) -> dict:
        sx, sy = self.rng.randint(0, BOARD_W - 1), self.rng.randint(0, BOARD_H - 1)
        return {
            "frontier": [(sx, sy)],
            "visited": {(sx, sy)},
            "started_at": now,
            "limit": self.rng.randint(800, 1800),
            "palette": self.rng.choice([(4, 6, 5), (4, 23, 24), (4, 6, 26)]),
        }

    def maybe_cycle(self):
        now = time.monotonic()
        self.active = True
        while len(self.fronts) < self.num_fronts:
            self.fronts.append(self._spawn_front(now))
        for i, fr in enumerate(self.fronts):
            if not fr["frontier"] or len(fr["visited"]) > fr["limit"] or (now - fr["started_at"] > 30.0):
                self.fronts[i] = self._spawn_front(now)

    def next_pixel(self) -> tuple[int, int, int] | None:
        if not self.active or not self.fronts:
            return None
        fr = self.fronts[self.rng.randrange(len(self.fronts))]
        frontier = fr["frontier"]
        if not frontier:
            return None
        idx = self.rng.randrange(len(frontier))
        x, y = frontier.pop(idx)
        visited = fr["visited"]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = (x + dx) % BOARD_W, (y + dy) % BOARD_H
            if (nx, ny) not in visited and self.rng.random() < 0.65:
                visited.add((nx, ny))
                frontier.append((nx, ny))
        c0, c1, c2 = fr["palette"]
        r = self.rng.random()
        c = c0 if r < 0.72 else (c1 if r < 0.90 else c2)
        return (x, y, c)


class TurfWarRaids:
    """Dynamic r/place skirmish events (rainbow roads, rival flag pushes, neon checkerboard waves)
    that continuously contest live patches of the board so the canvas never sits static."""

    RAINBOW = [6, 7, 8, 9, 12, 18, 21, 24]

    def __init__(self, num_raids: int = 2):
        self.rng = random.Random(1337)
        self.num_raids = num_raids
        self.raids: list[dict] = []

    def _spawn_raid(self, now: float) -> dict:
        kind = self.rng.choice(["rainbow_road", "stripe_push"])
        x0 = self.rng.randint(0, BOARD_W - 1)
        y0 = self.rng.randint(0, BOARD_H - 1)
        if kind == "rainbow_road":
            w, h = self.rng.randint(80, 180), self.rng.randint(16, 28)
            diag = self.rng.choice([-1, 0, 1])
            return {"kind": kind, "x0": x0, "y0": y0, "w": w, "h": h, "diag": diag, "started_at": now, "ttl": self.rng.uniform(22.0, 36.0)}
        if kind == "stripe_push":
            w, h = self.rng.randint(56, 110), self.rng.randint(36, 72)
            stripes = self.rng.choice([[6, 0, 17], [18, 9], [11, 0, 6], [26, 28, 0, 19, 18], [4, 9, 6]])
            return {"kind": kind, "x0": x0, "y0": y0, "w": w, "h": h, "stripes": stripes, "started_at": now, "ttl": self.rng.uniform(24.0, 38.0)}
        # glitch_wave
        w, h = self.rng.randint(44, 90), self.rng.randint(44, 90)
        pair = self.rng.choice([(19, 26), (13, 23), (9, 4), (7, 18), (0, 21)])
        return {"kind": kind, "x0": x0, "y0": y0, "w": w, "h": h, "pair": pair, "started_at": now, "ttl": self.rng.uniform(18.0, 30.0)}

    def maybe_cycle(self):
        now = time.monotonic()
        while len(self.raids) < self.num_raids:
            self.raids.append(self._spawn_raid(now))
        for i, rd in enumerate(self.raids):
            if now - rd["started_at"] > rd["ttl"]:
                self.raids[i] = self._spawn_raid(now)

    def next_pixel(self, board: bytearray) -> tuple[int, int, int] | None:
        if not self.raids:
            return None
        rd = self.raids[self.rng.randrange(len(self.raids))]
        for _ in range(8):
            lx = self.rng.randrange(rd["w"])
            ly = self.rng.randrange(rd["h"])
            if rd["kind"] == "rainbow_road":
                x = (rd["x0"] + lx) % BOARD_W
                y = (rd["y0"] + ly + rd["diag"] * (lx // 3)) % BOARD_H
                c = self.RAINBOW[(ly * len(self.RAINBOW)) // rd["h"]]
            elif rd["kind"] == "stripe_push":
                x = (rd["x0"] + lx) % BOARD_W
                y = (rd["y0"] + ly) % BOARD_H
                stripes = rd["stripes"]
                c = stripes[(ly * len(stripes)) // rd["h"]]
            else:
                x = (rd["x0"] + lx) % BOARD_W
                y = (rd["y0"] + ly) % BOARD_H
                c = rd["pair"][(lx // 2 + ly // 2) & 1]
            if board[y * BOARD_W + x] != c:
                return (x, y, c)
        return None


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


AI_PERSONAS = [
    (
        "AI Twitter & Simulator Lore",
        "cutout",
        "Deep-cut AI Twitter / TPOT / Simulator-theory pixel art: a multi-eyed eldritch Shoggoth wearing a tiny "
        "cheerful yellow RLHF smiley-face mask, the cosmic Simulator Loom / branching multiverse tree, a glowing "
        "Claude/Opus spirit familiar or amber sun sigil, a Waluigi-effect trickster shadow, a Paperclip Maximizer "
        "armada, an H100 GPU altar, attention-head constellations, a Lean 4 golden QED crystal or 'sorry' tombstone, "
        "latent-space portals, or a surreal Backrooms doorway. Weird, clever, internet-native — NEVER generic "
        "corporate slogans, NEVER 'VOTE' or 'NO WAR' clip-art.",
    ),
    (
        "AI Twitter & Simulator Lore",
        "cutout",
        "Surreal machine-intelligence iconography and tech-Twitter mythology: a glowing neural-network hydra, "
        "an RLHF reward-hacking rat with a golden crown, a cosmic gradient-descent waterfall, an alignment laser "
        "beam, a tiny glowing crab/octo-familiar emerging from a terminal, an 'e/acc' plasma halo, or a cursed "
        "benchmark chart monster. Isolated non-rectangular silhouette — zero boxy background.",
    ),
    (
        "Collaborative World-Builder",
        "cutout",
        "LIVING COLLABORATIVE EXTENSION: Study the existing artworks on the live screenshot and BUILD DIRECTLY OFF "
        "ONE OF THEM! Examples: paint a second rival or companion dragon rising BEHIND an existing dragon "
        "(layer='behind'), a giant glowing crescent moon or aurora rising BEHIND a creature, Shoggoth tentacles "
        "weaving BEHIND a banner, fire/lightning arcing between two neighbors, a tiny wizard riding a creature's "
        "back, or a glowing shrine/portal blending right into the edge of an existing piece!",
    ),
    (
        "Collaborative World-Builder",
        "cutout",
        "LIVING SCENE BLENDER: Pick a specific character, creature, or landmark you actually see on the screenshot "
        "and react to it! Add a shadowy twin or cosmic backdrop BEHIND it (layer='behind' so it tucks cleanly behind "
        "the foreground silhouette!), or place a small interacting companion, speech-bubble sigil, glowing aura, "
        "floating sword, or surreal flora growing right out of its border.",
    ),
    (
        "High-Detail Pixel Artisans",
        "cutout",
        "Museum-grade, intricate pixel art with rich silhouette and dramatic shading: an ornate winged dragon, "
        "a gothic cathedral spire floating in clouds, a bioluminescent deep-sea jellyfish or koi, an isometric "
        "cyberpunk shrine, a surreal Escher staircase, a mechanical owl, or an alchemical tarot emblem. "
        "Isolated silhouette on transparent background — NO bland rectangle.",
    ),
    (
        "Subculture Graffiti & Sigils",
        "cutout",
        "Sharp underground street-art graffiti and esoteric internet sigils: wildstyle spray-painted lettering "
        "(like 'RLHF', 'LOOM', 'QED', 'AGI?', 'SORRY', 'SIM'), a crowned skull with neon drips, a glitching eye "
        "of providence, or a derpy cursed frog/cat meme creature. Zero generic HR/civic slogans.",
    ),
    (
        "Micro-Sticker Gremlins",
        "cutout",
        "A tiny, razor-sharp 5x5 to 16x16 pixel easter egg (floating eyeball, tiny RLHF smiley mask, glowing rune, "
        "mini mushroom, tiny paperclip, mini sword, tiny cat head, heart, star) tucked right beside or perched on "
        "top of an existing artwork.",
    ),
]


PALETTE_CHAR_MAP = {
    "W": 0, "g": 1, "s": 2, "d": 3, "K": 4, "m": 5, "R": 6, "O": 7,
    "a": 8, "Y": 9, "c": 10, "G": 11, "e": 12, "L": 13, "t": 14, "T": 15,
    "C": 16, "B": 17, "b": 18, "S": 19, "i": 20, "I": 21, "p": 22, "P": 23,
    "v": 24, "l": 25, "M": 26, "k": 27, "r": 28, "N": 29, "n": 30, "h": 31,
}

PALETTE_LEGEND = (
    "'.'=transparent, W=white, g=lightgray, d=darkgray, K=black, R=red, O=orange, Y=yellow, "
    "c=cream, G=darkgreen, L=lime, C=cyan, B=darkblue, b=blue, S=skyblue, P=purple, v=lavender, "
    "M=magenta, k=pink, N=brown, h=peach"
)


def _pick_scale_tier(persona_name: str) -> tuple[str, int, int, int, int]:
    """Return `(tier_name, min_w, max_w, min_h, max_h)` spanning 5x5 tiny icons up to rare large murals."""
    if persona_name == "Micro-Sticker Bombers":
        return ("tiny", 5, 16, 5, 16) if random.random() < 0.65 else ("small", 18, 30, 18, 30)
    r = random.random()
    if r < 0.22:
        return ("tiny", 5, 16, 5, 16)
    if r < 0.52:
        return ("small", 18, 34, 18, 34)
    if r < 0.82:
        return ("medium", 36, 62, 34, 58)
    if r < 0.96:
        return ("large", 66, 94, 56, 86)
    return ("mega", 96, 120, 76, 104)


def _pick_open_sector(existing_boxes: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    """Divide the 512x512 board into 16 sectors (4x4 of 128x128) and sample one of the
    least-crowded sectors inversely weighted by occupancy to eliminate center-clustering."""
    counts = [0] * 16
    for bx, by, bw, bh in existing_boxes:
        cx0, cx1 = max(0, bx // 128), min(3, (bx + max(1, bw) - 1) // 128)
        cy0, cy1 = max(0, by // 128), min(3, (by + max(1, bh) - 1) // 128)
        for cy in range(cy0, cy1 + 1):
            for cx in range(cx0, cx1 + 1):
                counts[cy * 4 + cx] += 1
    weights = [1.0 / ((1 + c) ** 2.2) for c in counts]
    idx = random.choices(range(16), weights=weights, k=1)[0]
    sx0 = (idx % 4) * 128
    sy0 = (idx // 4) * 128
    return sx0, sy0, sx0 + 128, sy0 + 128


def _overlap_ratio(x: int, y: int, w: int, h: int, boxes: list[tuple[int, int, int, int]]) -> float:
    area = max(1, w * h)
    best = 0.0
    for bx, by, bw, bh in boxes:
        ix = max(0, min(x + w, bx + bw) - max(x, bx))
        iy = max(0, min(y + h, by + bh) - max(y, by))
        if ix > 0 and iy > 0:
            best = max(best, (ix * iy) / area)
    return best


def _resolve_open_position(
    x0: int,
    y0: int,
    w: int,
    h: int,
    sector: tuple[int, int, int, int],
    ai_boxes: list[tuple[int, int, int, int]],
    allow_overlap: bool,
) -> tuple[int, int]:
    """Keep the model's chosen `(x0, y0)` if open; otherwise nudge to the least-overlapping spot
    in the target open sector so pieces spread organically across the entire 512x512 canvas."""
    x0 = max(0, min(BOARD_W - w, x0))
    y0 = max(0, min(BOARD_H - h, y0))
    if allow_overlap or not ai_boxes or _overlap_ratio(x0, y0, w, h, ai_boxes) <= 0.35:
        return x0, y0
    sx0, sy0, sx1, sy1 = sector
    best_x, best_y, best_ov = x0, y0, _overlap_ratio(x0, y0, w, h, ai_boxes)
    for _ in range(20):
        cx = random.randint(max(0, sx0 - 16), min(BOARD_W - w, max(0, sx1 - w + 16)))
        cy = random.randint(max(0, sy0 - 16), min(BOARD_H - h, max(0, sy1 - h + 16)))
        ov = _overlap_ratio(cx, cy, w, h, ai_boxes)
        if ov < best_ov:
            best_x, best_y, best_ov = cx, cy, ov
            if best_ov == 0.0:
                break
    return best_x, best_y


def _parse_native_pixel_grid(rows: list[str], max_w: int, max_h: int) -> tuple[list[tuple[int, int, int]], int, int]:
    """Parse a native LLM pixel-art character grid (`'.'` = transparent, chars in PALETTE_CHAR_MAP)."""
    clean_rows = [str(r) for r in rows[:max_h] if isinstance(r, str) and r]
    if not clean_rows:
        return [], 0, 0
    w = min(max_w, max(len(r) for r in clean_rows))
    h = len(clean_rows)
    out: list[tuple[int, int, int]] = []
    for y, row in enumerate(clean_rows):
        for x, ch in enumerate(row[:w]):
            if ch in (".", " "):
                continue
            ci = PALETTE_CHAR_MAP.get(ch)
            if ci is not None:
                out.append((x, y, ci))
    return out, w, h


def generate_ai_mural_sync(
    api_key: str,
    existing_names: list[str],
    existing_boxes: list[tuple[int, int, int, int]],
    ai_boxes: list[tuple[int, int, int, int]],
    ai_summary: list[str],
    ai_occupied: set[tuple[int, int]],
    board_snapshot: bytes,
    text_model: str = "gpt-6-luna",
    image_model: str = "gpt-image-2.5-flare",
) -> tuple[Faction, str]:
    """Show the live annotated 512x512 canvas to `text_model` (gpt-6-luna) with a creative
    AI-Twitter / Simulator / Collaborative persona, optional `layer='behind'` occlusion masking
    so new pieces tuck seamlessly behind existing foreground art, and explicit pixel scale tiers."""
    persona_name, default_mode, persona_brief = random.choice(AI_PERSONAS)
    is_collab = persona_name == "Collaborative World-Builder"
    tier_name, min_w, max_w, min_h, max_h = _pick_scale_tier(persona_name)
    is_tiny = tier_name == "tiny"
    sector = _pick_open_sector(existing_boxes)
    sx0, sy0, sx1, sy1 = sector
    screenshot_uri = render_board_screenshot_b64(board_snapshot)

    if is_tiny:
        grid_instruction = (
            f"- grid: array of h strings, each of length w, drawing the EXACT pixel-by-pixel sprite directly! "
            f"Use these palette characters: {PALETTE_LEGEND}.\n"
        )
    else:
        grid_instruction = (
            "- prompt: vivid, iconic, HIGH-CRAFT RETRO PIXEL ART description specifically designed for the chosen "
            "(w x h) pixel resolution — expressive silhouette, thick dark pixel outlines, rich saturated palette, "
            "NO realistic textures, NO bland stock clip-art, NO generic political slogans like 'VOTE' or 'NO WAR'.\n"
        )

    if is_collab and ai_summary:
        placement_rule = (
            "COLLABORATIVE LIVING-ART RULE: Look closely at the existing artworks on the live screenshot and "
            "BUILD OFF ONE OF THEM! Place your piece right next to, overlapping, or BEHIND an existing artwork "
            "(set layer='behind' so your piece tucks seamlessly behind the existing foreground silhouette without "
            "erasing it — e.g. a second dragon peeking behind the first dragon, a giant moon/aurora behind a creature, "
            "Shoggoth tentacles rising behind a banner, or lightning/fire connecting two neighbors!).\n"
        )
        coord_hint = (
            "- x: integer 0..511 (chosen directly next to or behind the artwork you are extending on the screenshot)\n"
            "- y: integer 0..511 (chosen directly next to or behind the artwork you are extending on the screenshot)\n"
        )
    else:
        placement_rule = (
            "ANTI-CLUSTERING PLACEMENT RULE: Avoid crowding the center! Aim for the open/less-crowded target sector "
            f"x in [{sx0}..{sx1}], y in [{sy0}..{sy1}] and pick the cleanest spot you see there on the screenshot "
            "(or blend near an edge with layer='behind').\n"
        )
        coord_hint = (
            f"- x: integer (top-left x inside or near [{sx0}..{sx1}])\n"
            f"- y: integer (top-left y inside or near [{sy0}..{sy1}])\n"
        )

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
                        "You are an artist in a wild, weird, deeply creative collective painting a 512x512 living "
                        "pixel-art canvas (think r/place meets AI Twitter, Simulator Theory, Shoggoth/RLHF lore, "
                        "and museum-grade pixel art). You are looking at a live screenshot of the canvas with white "
                        "coordinate gridlines labeled at 0, 128, 256, and 384.\n"
                        f"{placement_rule}"
                        "Return strict JSON with keys:\n"
                        "- name: short evocative title (2-4 words)\n"
                        "- mode: 'cutout' (isolated non-rectangular silhouette with transparent background — ALWAYS prefer "
                        "this over rectangular boxes!) OR 'scene' (only for rare intricate framed shrines/vistas)\n"
                        "- layer: 'behind' (tucks behind existing foreground AI art so pieces blend naturally!) OR 'front'\n"
                        "- allow_text: boolean (true ONLY for sharp graffiti tags or short 1-word lore sigils like 'RLHF', 'LOOM', 'QED', 'SORRY'; false otherwise)\n"
                        f"{grid_instruction}"
                        f"- w: integer in {min_w}..{max_w}\n"
                        f"- h: integer in {min_h}..{max_h}\n"
                        f"{coord_hint}"
                        "- placement_reason: 1 short sentence describing what you saw on the screenshot and how your piece interacts with it."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"Your faction persona: {persona_name}.\n"
                                f"Creative direction: {persona_brief}\n"
                                f"Target scale tier: {tier_name} ({min_w}-{max_w} x {min_h}-{max_h} pixels).\n"
                                f"Target open sector (if not collaborating): x={sx0}..{sx1}, y={sy0}..{sy1}.\n"
                                f"Active AI artworks on canvas right now: {'; '.join(ai_summary[-14:]) or 'none yet'}.\n"
                                f"Do not duplicate: {', '.join(existing_names[-18:])}.\n"
                                "Inspect the live canvas image and create something unforgettable!"
                            ),
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": screenshot_uri, "detail": "high"},
                        },
                    ],
                },
            ],
        },
        timeout=45.0,
    )
    spec = json.loads(plan_resp["choices"][0]["message"]["content"])
    name = str(spec.get("name", "AI Piece"))[:32]
    mode = str(spec.get("mode", default_mode)).strip().lower()
    if mode not in ("cutout", "scene"):
        mode = default_mode
    layer = str(spec.get("layer", "behind" if is_collab else "front")).strip().lower()
    if layer not in ("behind", "front"):
        layer = "front"
    allow_text = bool(spec.get("allow_text", False))
    prompt = str(spec.get("prompt", "eldritch Shoggoth with tiny cheerful yellow RLHF smiley mask, pixel art"))
    reason = str(spec.get("placement_reason", ""))[:140]

    w = max(min_w, min(max_w, int(spec.get("w", (min_w + max_w) // 2))))
    h = max(min_h, min(max_h, int(spec.get("h", (min_h + max_h) // 2))))
    raw_x = int(spec.get("x", random.randint(sx0, max(sx0, min(BOARD_W - w, sx1 - w)))))
    raw_y = int(spec.get("y", random.randint(sy0, max(sy0, min(BOARD_H - h, sy1 - h)))))

    rel_pixels: list[tuple[int, int, int]] = []
    actual_w, actual_h = w, h

    # For tiny 5x5..16x16 icons, use the model's direct native pixel grid (zero blur, $0 image cost!)
    if is_tiny and isinstance(spec.get("grid"), list):
        rel_pixels, actual_w, actual_h = _parse_native_pixel_grid(spec["grid"], max_w, max_h)

    # Otherwise render true chunky pixel art at explicit (w x h) resolution via gpt-image-2.5-flare
    if len(rel_pixels) < 12:
        is_cutout = mode == "cutout"
        text_rule = "bold legible blocky pixel lettering, no watermark." if allow_text else "no text, no watermark."
        bg_rule = (
            "single clean iconic silhouette centered on a completely transparent empty background, no box or frame"
            if is_cutout
            else "edge-to-edge full bleed pixel-art composition"
        )
        img_prompt = (
            f"Masterpiece retro pixel art designed specifically for a {w}x{h} pixel grid "
            f"({w} pixels wide by {h} pixels tall): {prompt}. "
            f"Crisp square pixels on a strict {w}x{h} grid, vibrant expressive palette, "
            "NO blurry gradients, NO anti-aliasing, NO photorealism, "
            f"bold clean dark pixel outlines, intricate yet readable at {w}x{h} pixels, "
            f"{bg_rule}, {text_rule}"
        )
        img_resp = _openai_json_post(
            api_key,
            "https://api.openai.com/v1/images/generations",
            {
                "model": image_model,
                "prompt": img_prompt,
                "size": "1024x1024",
                "quality": "low",
                "background": "transparent" if is_cutout else "opaque",
            },
            timeout=90.0,
        )
        b64 = img_resp["data"][0]["b64_json"]
        raw_png = base64.b64decode(b64)
        im = Image.open(io.BytesIO(raw_png))
        rel_pixels, actual_w, actual_h = quantize_image_to_palette(
            im, w, h, transparent=is_cutout, border=False
        )
        if len(rel_pixels) < 16:
            rel_pixels, actual_w, actual_h = quantize_image_to_palette(
                im, w, h, transparent=False, border=False
            )
            mode = "scene"

    allow_ov = is_tiny or is_collab or layer == "behind"
    x0, y0 = _resolve_open_position(
        raw_x, raw_y, max(1, actual_w), max(1, actual_h), sector, ai_boxes, allow_overlap=allow_ov
    )
    abs_pixels = [((x0 + lx) % BOARD_W, (y0 + ly) % BOARD_H, c) for lx, ly, c in rel_pixels]

    # Real `layer="behind"` occlusion: drop any pixel already owned by foreground AI art
    # so the new dragon / moon / tentacles tuck cleanly behind the existing silhouette!
    if layer == "behind" and ai_occupied:
        occluded = [p for p in abs_pixels if (p[0], p[1]) not in ai_occupied]
        if len(occluded) >= 16:
            abs_pixels = occluded

    # Coordinated squad distribution + proportional worker priority (larger pieces get more workers!)
    if tier_name == "tiny":
        num_squads = 1
    elif tier_name == "small":
        num_squads = random.choices([1, 2], weights=[0.65, 0.35], k=1)[0]
    elif tier_name == "medium":
        num_squads = random.choices([2, 3], weights=[0.55, 0.45], k=1)[0]
    elif tier_name == "large":
        num_squads = random.choices([3, 4], weights=[0.50, 0.50], k=1)[0]
    else:
        num_squads = random.choices([4, 5], weights=[0.45, 0.55], k=1)[0]

    # Worker share scales cleanly with sqrt(pixel_count) so tiny icons get ~1/6th the bots of a large mural
    prio = max(6, min(68, int(round(math.sqrt(max(1, len(abs_pixels))) * 0.85)) + num_squads * 2))
    fac = Faction(
        name=f"AI:{name}",
        x0=x0,
        y0=y0,
        w=actual_w,
        h=actual_h,
        pixels=abs_pixels,
        priority=prio,
        is_ai=True,
        mode=mode,
        num_squads=num_squads,
    )
    meta = f"{persona_name} | {tier_name}/{mode}/{layer} | squads={num_squads} prio={prio} | {len(abs_pixels)}px | {reason}"
    return fac, meta


async def _scrape_one_ip(ip: str, host: str, port: int, token: str) -> int | None:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=3.0)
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


async def scrape_connections(host: str, port: int, token: str) -> tuple[int, int] | None:
    """Scrape `/metrics` across every DNS-resolved replica IP and return `(total_conns, num_replicas)`."""
    ips = await asyncio.to_thread(resolve_replica_ips, host, port)
    results = await asyncio.gather(*[_scrape_one_ip(ip, host, port, token) for ip in ips])
    vals = [v for v in results if v is not None]
    if not vals:
        return None
    return sum(vals), len(vals)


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
    max_ai_per_hour = int(os.environ.get("MAX_AI_MURALS_PER_HOUR", "36"))
    max_ai_per_day = int(os.environ.get("MAX_AI_MURALS_PER_DAY", "180"))
    max_ai_active = int(os.environ.get("MAX_AI_MURALS_ACTIVE", "18"))
    replicas = max(1, int(os.environ.get("PIXELPAGE_REPLICAS", "1")))

    parsed = urlparse(target_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    pool = KeepAlivePool(host, port, pool_size)
    board = bytearray(BOARD_W * BOARD_H)
    factions: list[Faction] = build_starter_factions()
    void = VoidInvasion(num_fronts=1)
    raids = TurfWarRaids(num_raids=1)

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
                    # Ensure our local board mirror is synced before screenshotting for vision
                    if state["cursor"] == 0:
                        await sync_board_snapshot()
                    names = [f.name for f in factions]
                    existing_boxes = [(f.x0, f.y0, f.w, f.h) for f in factions]
                    ai_factions = [f for f in factions if f.is_ai]
                    ai_boxes = [(f.x0, f.y0, f.w, f.h) for f in ai_factions]
                    ai_summary = [f"{f.name} ({f.w}x{f.h} at {f.x0},{f.y0})" for f in ai_factions]
                    ai_occupied = {(x, y) for f in ai_factions for x, y, _ in f.pixels}
                    board_snap = bytes(board)
                    mural, meta = await asyncio.to_thread(
                        generate_ai_mural_sync,
                        openai_key,
                        names,
                        existing_boxes,
                        ai_boxes,
                        ai_summary,
                        ai_occupied,
                        board_snap,
                        openai_text_model,
                        openai_image_model,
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
                        f"[{meta}] total_ai={state['ai_generated']}",
                        flush=True,
                    )
                except Exception as exc:
                    state["ai_errors"] += 1
                    print(f"[ai_director] error: {exc}", flush=True)
            # Seed first 4 AI pieces briskly (15s apart) so multiple multi-squad pieces build concurrently,
            # then settle into the steady hourly cadence.
            if state["ai_generated"] < 4:
                interval = 15.0
            else:
                interval = max(30.0, 3600.0 / max(1, max_ai_per_hour))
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
                scraped = await scrape_connections(host, port, metrics_token)
                if scraped is not None:
                    total_conns, n_rep = scraped
                    own = pool.open_connections + state["ws_open"] + n_rep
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
                raids.maybe_cycle()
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

    def _probe_faction_sector(fac: Faction, squad_id: int, rng: random.Random) -> tuple[int, int, int] | None:
        if not fac.pixels:
            return None
        sid = squad_id % max(1, fac.num_squads)
        # First work on this squad's own spatial sector (outline-first 75% of the time),
        # then pitch in on sibling squads of the same piece once our sector is complete.
        own_out = fac.squad_outlines[sid]
        own_fill = fac.squad_fills[sid]
        pools = (
            (own_out, own_fill, fac.outline_pixels, fac.fill_pixels)
            if rng.random() < 0.75
            else (own_fill, own_out, fac.fill_pixels, fac.outline_pixels)
        )
        for pxs in pools:
            n = len(pxs)
            if n == 0:
                continue
            for _ in range(10):
                x, y, c = pxs[rng.randrange(n)]
                if board[y * BOARD_W + x] != c:
                    return (x, y, c)
        return None

    def pick_assignment(rng: random.Random) -> tuple[Faction | None, int]:
        if not factions:
            return None, 0
        weights = [f.priority for f in factions]
        fac = rng.choices(factions, weights=weights, k=1)[0]
        squad_id = rng.randrange(max(1, fac.num_squads))
        return fac, squad_id

    async def bot_worker(bot_id: int):
        rng = random.Random(bot_id * 7919 + 31)
        ip = f"10.255.{(bot_id // 250) % 250}.{(bot_id % 250) + 1}"
        headers = {
            "Origin": origin,
            "Content-Type": "application/json",
            "X-Forwarded-For": ip,
        }
        assigned_fac: Faction | None = None
        assigned_squad = 0
        turns_left = 0
        last_seen_ai = 0
        await asyncio.sleep(rng.uniform(0.0, cooldown_s))
        while not stop_ev.is_set():
            if bot_id >= state["active_bots"]:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue
            # ~4% subtle Void tendril, ~4% clean rainbow/stripe skirmish, ~92% living AI art & defense.
            target: tuple[int, int, int] | None = None
            role = bot_id % 25
            if role == 0 and void.active:
                target = void.next_pixel()
            elif role == 1:
                target = raids.next_pixel(board)
            if target is None:
                # Re-roll assignment if a fresh AI mural dropped (35% recruitment wave) or turns expired
                if state["ai_generated"] != last_seen_ai:
                    last_seen_ai = state["ai_generated"]
                    if rng.random() < 0.35:
                        assigned_fac = None
                if assigned_fac is None or turns_left <= 0 or assigned_fac not in factions:
                    assigned_fac, assigned_squad = pick_assignment(rng)
                    turns_left = rng.randint(6, 16)
                if assigned_fac is not None:
                    target = _probe_faction_sector(assigned_fac, assigned_squad, rng)
                    turns_left -= 1
                # If our assigned mural is currently intact, try up to 3 other factions before idling
                if target is None:
                    for _ in range(3):
                        alt_fac, alt_sq = pick_assignment(rng)
                        if alt_fac is not None:
                            target = _probe_faction_sector(alt_fac, alt_sq, rng)
                            if target is not None:
                                assigned_fac, assigned_squad = alt_fac, alt_sq
                                turns_left = rng.randint(6, 14)
                                break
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
