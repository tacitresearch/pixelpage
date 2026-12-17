#!/usr/bin/env python3
"""
PixelPage r/place Faction War + Autonomous OpenAI Mural Director.

Runs as a companion worker inside Railway (`pixelpage-bots`), talking to `pixelpage` over
Railway's private network ($0 egress).

Features:
  - Live 512x512 board mirror (`GET /api/canvas` + `/ws/pixels` delta stream) so bots only spend
    cooldowns on pixels that differ from their faction's blueprint, and actively defend/repair
    damaged murals when rivals, the Void, or humans paint over them.
  - Three starter pieces and an autonomous director with returning artists, live placement,
    native pixel grids, bitmap lettering, rainbow raids and palette-quantized image generation.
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
        w = max(1, min(target_w, int(round(src_w * scale))))
        h = max(1, min(target_h, int(round(src_h * scale))))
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
    """Only the three hardcoded center pieces (LEAN 4, LANES, rainbow ribbon);
    everything else on the 512x512 canvas is pure autonomous AI art."""
    return [
        make_flag("Pride-Ribbon", 0, 244, 512, 16, [6, 7, 9, 12, 18, 23], False, "", priority=2),
        make_banner("LEAN 4", "LEAN 4", 190, 212, bg=17, fg=0, scale=3, priority=14),
        make_banner("LANES", "LANES", 206, 254, bg=4, fg=19, scale=2, priority=12),
    ]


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


# Base weights. Recent repeats and physical constraints change the realized mix.
PLACES = {"empty": 20, "near": 20, "noise": 15, "over": 12, "gap": 10,
          "behind": 8, "edge": 5, "connect": 5, "random": 5}
THEMES = {
    "goofy doodles, smileys and silly little guys": 10, "tags and inside jokes": 10,
    "programming languages, mascots and developer culture": 8, "video games": 8,
    "anime and manga": 7, "internet memes and obscure references": 7,
    "countries, flags and national symbols": 7, "movies and television": 6,
    "history, Rome and other civilizations across eras": 6, "animals and nature": 5,
    "AI Twitter, Lean and simulator lore": 5, "fantasy and mythology": 5,
    "pop culture and music": 4, "space and science": 3, "food and everyday objects": 3,
    "abstract geometry and patterns": 3, "architecture and landmarks": 2, "sports": 1,
}
SIZES = {"micro": 15, "tiny": 20, "small": 30, "medium": 22, "large": 10, "massive": 3}
SPANS = {"micro": (3, 8), "tiny": (9, 16), "small": (17, 32),
         "medium": (33, 56), "large": (57, 88), "massive": (89, 128)}
SKILLS = {"endearingly bad, crooked and uneven": 12, "casual amateur": 25,
          "competent hobbyist": 30, "skilled pixel artist": 23, "obsessively detailed master": 10}
STYLES = {"flat colors": 18, "8-bit sprite": 15, "hand drawn doodle": 12,
          "detailed 16-bit art": 12, "minimal monochrome": 8, "graffiti lettering": 8,
          "cute pastel": 7, "dark gothic": 5, "psychedelic neon": 5, "isometric": 4,
          "realistic pixel shading": 3, "experimental glitch": 3}
# Reserve percentage points for interactions with specific spatial needs.
# Independent artists and jokers share the remaining placement budget.
INTERACTIONS = {
    "complement": {"near": 7, "behind": 5, "gap": 3},
    "signature": {"over": 4, "near": 2, "noise": 2},
    "add accessories": {"near": 4, "behind": 2, "gap": 1},
    "rainbow vandal": {"over": 5},
    "expand a pattern or civilization": {"near": 3, "gap": 1, "connect": 1},
    "territorial rivalry": {"noise": 4},
    "link two works": {"connect": 3},
    "repair or improve": {"over": 3},
}
ACTIONS = {"independent": 40, "visual joke": 10,
           **{action: sum(weights.values()) for action, weights in INTERACTIONS.items()}}
FREE_PLACES = {place: weight - sum(group.get(place, 0) for group in INTERACTIONS.values())
               for place, weight in PLACES.items()}
PALETTES = dict.fromkeys(("earth tones", "icy blues", "warm sunset", "grayscale",
                          "jewel tones", "candy colors", "acid brights", "muted greens"), 1)


@dataclass(frozen=True)
class Artist:
    handle: str
    theme: str
    skill: str
    style: str
    action: str
    palette: str


@dataclass(frozen=True)
class Artwork:
    artist: Artist
    subject: str
    x: int
    y: int
    w: int
    h: int


def pick(weights, recent=()):
    return random.choices(list(weights), [v / (1 + recent.count(k)) for k, v in weights.items()])[0]


def cast_artist(history: list[Artwork], has_ink: bool) -> tuple[Artist, str, str, str]:
    role = pick({"new": 70, "return": 20, "respond": 10}) if history else "new"
    if role == "return":
        artist = random.choice(history).artist
    else:
        recent = [work.artist for work in history[-8:]]
        handle = random.choice(("Astro", "Pip", "Hex", "Moth", "Nova", "Bo", "Fig", "Echo",
                                "Rune", "Dot", "Zed", "Kiwi", "Luna", "Moss", "Byte", "Sol"))
        if any(work.artist.handle == handle for work in history):
            handle += str(random.randrange(1000))
        artist = Artist(handle, pick(THEMES, [a.theme for a in recent]), pick(SKILLS),
                        pick(STYLES, [a.style for a in recent]), pick(ACTIONS),
                        pick(PALETTES, [a.palette for a in recent]))
    place = pick(INTERACTIONS.get(artist.action, FREE_PLACES))
    if role == "respond" and place in ("edge", "random", "empty"):
        place = "near"
    tier = pick(SIZES)
    if not has_ink and role != "respond" and place not in ("edge", "random"):
        place = "empty"
    if artist.action == "rainbow vandal" and tier == "micro":
        tier = "small"
    if wants_tag(artist):
        minimum = 6 * len(artist.handle) - 1 if artist.action == "signature" else 11
        if SPANS[tier][1] < minimum:
            tier = next(key for key, (_, high) in SPANS.items() if high >= minimum)
    return artist, role, place, tier


def wants_tag(artist: Artist) -> bool:
    return artist.action == "signature" or (
        artist.theme == "tags and inside jokes" and artist.action == "independent")


def choose_position(board: Image.Image, place: str, w: int, h: int,
                    target: Artwork | None = None) -> tuple[int, int]:
    """Score candidate footprints and their surrounding strips on the live palette-index image."""
    width, height = board.size
    xmax, ymax = width - w, height - h
    if place == "random":
        return random.randint(0, xmax), random.randint(0, ymax)
    if place == "edge":
        return random.choice([(random.choice((0, xmax)), random.randint(0, ymax)),
                              (random.randint(0, xmax), random.choice((0, ymax)))])

    def ink(box):
        left, top, right, bottom = box
        return board.crop((max(0, left), max(0, top), min(width, right), min(height, bottom))).getbbox() is not None

    def score(point):
        x, y = point
        patch = board.crop((x, y, x + w, y + h))
        if place == "noise":
            return patch.entropy()
        fill = 1 - patch.histogram()[0] / (w * h)
        if place == "over":
            return fill
        if place == "empty":
            return -fill
        d = 5
        left = ink((x-d, y, x, y+h))
        right = ink((x+w, y, x+w+d, y+h))
        above = ink((x, y-d, x+w, y))
        below = ink((x, y+h, x+w, y+h+d))
        sides = sum((left, right, above, below))
        if place == "behind":
            return -abs(fill - .25)
        if place == "connect":
            return 2 * int((left and right) or (above and below)) + sides / 10 - fill
        if place == "gap":
            return sides - 5 * fill
        return int(sides > 0) - 2 * fill

    # Seed candidates from actual paint so even a lone tiny doodle can attract a neighbor.
    def candidates():
        if target:
            anchors = [(target.x + random.randrange(target.w), target.y + random.randrange(target.h))
                       for _ in range(64)]
        else:
            for _ in range(160):
                yield random.randint(0, xmax), random.randint(0, ymax)
            if place == "empty":
                return
            painted = [i for i, value in enumerate(board.tobytes()) if value]
            anchors = [(i % width, i // width) for i in random.choices(painted, k=64)] if painted else []
        for ax, ay in anchors:
            x, y = ax - random.randrange(w), ay - random.randrange(h)
            for u, v in ((x, y), (ax+1, y), (ax-w, y), (x, ay+1), (x, ay-h)):
                yield max(0, min(xmax, u)), max(0, min(ymax, v))

    return max(candidates(), key=score)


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


def draw_tag(text: str, color: int) -> list[tuple[int, int, int]]:
    return [(6 * i + x, y, color) for i, ch in enumerate(text)
            for y, row in enumerate(FONT_5X7[ch]) for x, cell in enumerate(row) if cell == "X"]


def generate_ai_mural_sync(
    api_key: str,
    history: list[Artwork],
    occupied: set[tuple[int, int]],
    board_snapshot: bytes,
    text_model: str = "gpt-6-luna",
    image_model: str = "gpt-image-2.5-flare",
) -> tuple[Faction, str, Artwork]:
    board = Image.frombytes("L", (BOARD_W, BOARD_H), board_snapshot)
    artist, role, place, tier_name = cast_artist(history, bool(board.getbbox()))
    target = history[-1] if role == "respond" else None
    previous = next((a.subject for a in reversed(history) if a.artist == artist), None)
    lo, hi = SPANS[tier_name]
    w = h = random.randint(lo, hi)
    mode = "cutout"
    direction = (f"{artist.handle}, {artist.skill}, {artist.style}, interested in {artist.theme}. "
                 f"Intent: {artist.action}. Favor {artist.palette} where appropriate.")
    if artist.action == "rainbow vandal":
        name = f"{artist.handle}'s rainbow"
        colors = (6, 7, 9, 12, 18, 24)
        h = 6 + w // 3
        slope = random.choice((-1, 1))
        rel_pixels = [(x, i + (x if slope > 0 else w-1-x) // 3, c)
                      for x in range(w) for i, c in enumerate(colors)]
        x0, y0 = choose_position(board, place, w, h, target)
    elif artist.action == "signature":
        name = artist.handle.upper()
        if 6 * (len(name) + 9) - 1 <= hi:
            name += " WAS HERE"
        w, h = 6 * len(name) - 1, 7
        tier_name = next(key for key, (_, high) in SPANS.items() if high >= w)
        x0, y0 = choose_position(board, place, w, h, target)
        rel_pixels = draw_tag(name, random.choice((4, 6, 17, 23, 26)))
    else:
        tag = wants_tag(artist)
        if tag:
            w, h = hi, 7
        x0, y0 = choose_position(board, place, w, h, target)
        if tag:
            instruction = (f"Return tag: up to {(w+1)//6} characters A-Z, digits, spaces, ! or +. "
                           "Invent a short joke or sign your handle, e.g. ASTRO WAS HERE.")
        elif w <= 16:
            instruction = (f"Return grid: {h} strings of exactly {w} pixels per row. "
                           f"Use {PALETTE_LEGEND}. Include a fallback image prompt.")
        else:
            instruction = ("Return prompt: describe the artwork for a pixel artist. "
                           "Return mode: cutout for transparent art or scene for a full rectangle. "
                           "Allow wide or tall compositions. For interactions draw only your addition.")
        brief = (
            f"You are {direction} Draw original pixel art on this shared 512x512 canvas. "
            f"Placement: {place}, top left ({x0},{y0}), footprint {w}x{h}. Study that part of the image. "
            f"Recent subjects: {[a.subject for a in history[-12:]]}. Choose a fresh subject. "
            f"Return JSON with name (specific subject in a few words). {instruction}"
        )
        if previous:
            brief += f" Continue your personal motif from {previous} with a variation."
        if target:
            brief += f" Respond directly to {target.subject} at ({target.x},{target.y})."
        response = _openai_json_post(
            api_key, "https://api.openai.com/v1/chat/completions",
            {"model": text_model, "response_format": {"type": "json_object"},
             "messages": [{"role": "user", "content": [
                 {"type": "text", "text": brief},
                 {"type": "image_url", "image_url": {
                     "url": render_board_screenshot_b64(board_snapshot), "detail": "high"}},
             ]}]}, timeout=45.0)
        spec = json.loads(response["choices"][0]["message"]["content"])
        name = str(spec.get("name", artist.handle))[:40]
        rel_pixels = []
        if tag:
            text = str(spec.get("tag", ""))
            name = "".join(c for c in text.upper() if c in FONT_5X7)[:(w+1)//6].strip() or "!"
            w = 6 * len(name) - 1
            tier_name = next(key for key, (_, high) in SPANS.items() if high >= w)
            rel_pixels = draw_tag(name, random.choice((4, 6, 17, 23, 26)))
        elif w <= 16 and isinstance(spec.get("grid"), list):
            rel_pixels, _, _ = _parse_native_pixel_grid(spec["grid"], w, h)
        if not rel_pixels:
            if spec.get("mode") == "scene" and place in ("empty", "random", "edge", "noise"):
                mode = "scene"
            prompt = str(spec.get("prompt") or name)
            background = "transparent" if mode == "cutout" else "opaque"
            img_resp = _openai_json_post(
                api_key, "https://api.openai.com/v1/images/generations",
                {"model": image_model, "size": "1024x1024", "quality": "low", "background": background,
                 "prompt": f"{direction} {prompt}. Pixel art for {w}x{h} pixels. "
                           f"Use square pixels, {background} background, no watermark."},
                timeout=90.0)
            im = Image.open(io.BytesIO(base64.b64decode(img_resp["data"][0]["b64_json"])))
            rel_pixels, w, h = quantize_image_to_palette(im, w, h, transparent=mode == "cutout", border=False)

    # Sparse overlays (especially diagonal rainbows) can miss their subject even
    # when the bounding box overlaps. Align a painted pixel with the nearest ink.
    if place == "over" and rel_pixels and not any(
        board_snapshot[(y0+y)*BOARD_W + x0+x] for x, y, _ in rel_pixels
    ):
        ax, ay, _ = random.choice(rel_pixels)
        nearest = min(((i % BOARD_W - ax, i // BOARD_W - ay)
                       for i, c in enumerate(board_snapshot) if c
                       and ax <= i % BOARD_W <= BOARD_W - w + ax
                       and ay <= i // BOARD_W <= BOARD_H - h + ay),
                      key=lambda pt: abs(pt[0]-x0) + abs(pt[1]-y0), default=None)
        if nearest:
            x0, y0 = nearest
    abs_pixels = [(x0+x, y0+y, c) for x, y, c in rel_pixels]
    if place in ("behind", "near", "gap", "connect", "empty"):
        abs_pixels = [(x, y, c) for x, y, c in abs_pixels
                      if not board_snapshot[y * BOARD_W + x] and (x, y) not in occupied]
    if not abs_pixels:
        raise ValueError("No visible pixels at the chosen placement")

    # Coordinated squad distribution + proportional worker priority (larger pieces get more workers!)
    if tier_name in ("micro", "tiny"):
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
        w=w,
        h=h,
        pixels=abs_pixels,
        priority=prio,
        is_ai=True,
        mode=mode,
        num_squads=num_squads,
    )
    meta = f"{role} | {direction} | {place}/{tier_name}/{mode} | {len(abs_pixels)}px"
    return fac, meta, Artwork(artist, name, x0, y0, w, h)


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
    history: list[Artwork] = []
    # The most recent active overlay owns shared pixels until eviction.
    owners: dict[tuple[int, int], Faction] = {}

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
        nonlocal owners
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
                    occupied = {(x, y) for f in factions for x, y, _ in f.pixels}
                    ai_timestamps.append(time.time())
                    mural, meta, work = await asyncio.to_thread(
                        generate_ai_mural_sync, openai_key, history.copy(), occupied,
                        bytes(board), openai_text_model, openai_image_model,
                    )
                    history.append(work)
                    del history[:-32]
                    state["ai_generated"] += 1
                    factions.append(mural)
                    # Keep at most max_ai_active AI murals (evict oldest AI mural)
                    ai_list = [f for f in factions if f.is_ai]
                    if len(ai_list) > max_ai_active:
                        factions.remove(ai_list[0])
                    owners = {(x, y): f for f in factions if f.is_ai for x, y, _ in f.pixels}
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
                if board[y * BOARD_W + x] != c and owners.get((x, y), fac) is fac:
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
            # 100% of bots build and defend the 3 core pieces (LEAN 4, LANES, rainbow) + pure AI art.
            target: tuple[int, int, int] | None = None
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
