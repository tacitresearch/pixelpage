#!/usr/bin/env python3
"""Pixelpage artists share a board plan. Each painter runs its own live client."""

import asyncio
import base64
import io
import json
import os
import random
import re
import signal
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from weakref import WeakSet

import aiohttp
from participants import Admissions, Results, participant
from PIL import Image, ImageDraw
from scheduler import Budget, Gallery, Person
from yarl import URL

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
        w = max(1, min(target_w, round(src_w * scale)))
        h = max(1, min(target_h, round(src_h * scale)))
        im = rgba.resize((w, h), Image.Resampling.BOX)
    else:
        w, h = target_w, target_h
        im = img.convert("RGB").resize((w, h), Image.Resampling.BOX)
    px = im.load()
    mask = [[not transparent or px[x, y][3] >= 128 for x in range(w)] for y in range(h)]
    buf = [[list(px[x, y][:3]) for x in range(w)] for y in range(h)]

    out: list[tuple[int, int, int]] = []
    for y in range(h):
        for x in range(w):
            if not mask[y][x]:
                continue
            r = max(0, min(255, round(buf[y][x][0])))
            g = max(0, min(255, round(buf[y][x][1])))
            b = max(0, min(255, round(buf[y][x][2])))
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
    im = Image.frombytes("P", (BOARD_W, BOARD_H), board_bytes)
    im.putpalette(bytes(channel for rgb in PALETTE_RGB for channel in rgb))
    im = im.convert("RGB")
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


@dataclass(eq=False)
class Faction:
    name: str
    x0: int
    y0: int
    w: int
    h: int
    pixels: list[tuple[int, int, int]]  # absolute (x, y, color)


def make_banner(name: str, text: str, x0: int, y0: int, bg: int, fg: int, border: int = 4, scale: int = 2) -> Faction:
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
    for x, y, _ in draw_tag(text, fg):
        for dy in range(scale):
            for dx in range(scale):
                px, py = pad_x + x * scale + dx, pad_y + y * scale + dy
                grid[py + 1][px + 1] = 4
                grid[py][px] = fg
    pixels = [((x0 + x) % BOARD_W, (y0 + y) % BOARD_H, grid[y][x]) for y in range(h) for x in range(w)]
    return Faction(name=name, x0=x0, y0=y0, w=w, h=h, pixels=pixels)


def build_starter_factions() -> list[Faction]:
    stripes = [6, 7, 9, 12, 18, 23]
    ribbon = [(x, y + 244, 4 if x in (0, 511) or y in (0, 15) else stripes[y * 6 // 16])
              for y in range(16) for x in range(512)]
    return [
        Faction("Pride-Ribbon", 0, 244, 512, 16, ribbon),
        make_banner("LEAN 4", "LEAN 4", 190, 212, bg=17, fg=0, scale=3),
        make_banner("LANES", "LANES", 206, 254, bg=4, fg=19, scale=2),
    ]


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
    pixels: int = 0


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


# Cheap individual projects are always available between collaborative murals.
# Each row is a bitmap. A mirrored random silhouette gives each alien a different face.
ICONS = (
    (14, 17, 21, 17, 27, 14),          # smiley
    (54, 63, 63, 30, 12),              # heart
    (4, 14, 31, 14, 4),                # sparkle
    (2, 6, 12, 31, 6, 12, 8),         # lightning
    (14, 31, 21, 31, 14, 10),          # skull
    (17, 27, 31, 21, 31, 14),          # cat
)


def doodle(gallery):
    """Sample a small motif, then look for a spot clear of active projects."""
    ink, accent = random.sample(range(4, 32), 2)
    kind = random.randrange(6)
    if kind == 0:
        pixels = draw_tag(random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), ink)
    elif kind == 1:
        pixels = [(x, y, c) for x in range(9) for y, c in enumerate((6, 7, 9, 12, 18, 23))]
    elif kind == 2:
        colors = random.choice(((17, 0, 6), (4, 6, 9), (11, 0, 6), (6, 0, 17), (17, 9, 6)))
        vertical = colors in ((17, 0, 6), (11, 0, 6))
        pixels = [(x, y, colors[x // 3 if vertical else y // 2]) for y in range(6) for x in range(9)]
    else:
        rows = random.choice(ICONS)
        if kind == 3:
            rows = [sum((1 << x) | (1 << (6-x)) for x in range(3) if random.getrandbits(1)) | 8
                    for _ in range(7)]
        pixels = [(x, y, accent if y == 2 else ink)
                  for y, row in enumerate(rows) for x in range(7) if row & (1 << x)]
    best = []
    for _ in range(16):
        x0, y0 = random.randrange(BOARD_W - 8), random.randrange(BOARD_H - 6)
        candidate = [(x0+x, y0+y, c) for x, y, c in pixels
                     if (x0+x, y0+y) not in gallery.colors and (x0+x, y0+y) not in gallery.claims]
        if len(candidate) > len(best) and any(not gallery.matches(p) for p in candidate):
            best = candidate
            if len(best) == len(pixels):
                break
    return best


PROTECTED = {"behind", "near", "gap", "connect", "empty"}


def plan_piece(board, history, occupied):
    """Choose a feasible brief before calling a model. Never silently clip a whole scene."""
    blocked = board.copy()
    for point in occupied:
        blocked.putpixel(point, 1)
    has_ink = bool(board.getbbox())
    # Keep small contributions, but also give the painters a substantial shared project.
    large = not history or (len(history) >= 2 and all(a.pixels < 400 for a in history[-2:]))
    for _ in range(12):
        artist, role, place, tier = cast_artist(history, has_ink)
        tag = wants_tag(artist)
        rainbow = artist.action == "rainbow vandal"
        if large:
            if tag or rainbow or artist.action in ("add accessories", "repair or improve"):
                continue
            if tier != "massive":
                tier = "large"
        lo, hi = SPANS[tier]
        w = h = random.randint(lo, hi)
        if tag:
            w, h = hi, 7
            if artist.action == "signature":
                length = len(artist.handle)
                if 6 * (length + 9) - 1 <= hi:
                    length += 9
                w = 6 * length - 1
        elif rainbow:
            h = 6 + (w - 1) // 3
        target = history[-1] if role == "respond" else None
        x, y = choose_position(board, place, w, h, target)
        if place in PROTECTED:
            free = blocked.crop((x, y, x+w, y+h)).histogram()[0]
            if free < w * h * 0.65:
                continue
        return artist, role, place, tier, x, y, w, h
    return None


def generate_ai_mural_sync(
    api_key: str,
    history: list[Artwork],
    occupied: set[tuple[int, int]],
    board_snapshot: bytes,
    text_model: str = "gpt-6-luna",
    image_model: str = "gpt-image-2.5-flare",
) -> tuple[Faction, str, Artwork] | None:
    board = Image.frombytes("L", (BOARD_W, BOARD_H), board_snapshot)
    plan = plan_piece(board, history, occupied)
    if not plan:
        return None
    artist, role, place, tier_name, x0, y0, w, h = plan
    target = history[-1] if role == "respond" else None
    previous = next((a.subject for a in reversed(history) if a.artist == artist), None)
    mode = "cutout"
    direction = (f"{artist.handle}, {artist.skill}, {artist.style}, interested in {artist.theme}. "
                 f"Intent: {artist.action}. Favor {artist.palette} where appropriate.")
    if artist.action == "rainbow vandal":
        name = f"{artist.handle}'s rainbow"
        colors = (6, 7, 9, 12, 18, 24)
        slope = random.choice((-1, 1))
        rel_pixels = [(x, i + (x if slope > 0 else w-1-x) // 3, c)
                      for x in range(w) for i, c in enumerate(colors)]
    elif artist.action == "signature":
        name = artist.handle.upper()
        if w > 6 * len(name) - 1:
            name += " WAS HERE"
        tier_name = next(key for key, (_, high) in SPANS.items() if high >= w)
        rel_pixels = draw_tag(name, random.choice((4, 6, 17, 23, 26)))
    else:
        tag = wants_tag(artist)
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
            rel_pixels, w, h = quantize_image_to_palette(im, w, h, transparent=mode == "cutout")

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
    if place in PROTECTED:
        abs_pixels = [(x, y, c) for x, y, c in abs_pixels
                      if not board_snapshot[y * BOARD_W + x] and (x, y) not in occupied]
    if not any(board_snapshot[y * BOARD_W + x] != c for x, y, c in abs_pixels):
        return None

    fac = Faction(f"AI:{name}", x0, y0, w, h, abs_pixels)
    meta = f"{role} | {direction} | {place}/{tier_name}/{mode} | {len(abs_pixels)}px"
    return fac, meta, Artwork(artist, name, x0, y0, w, h, len(abs_pixels))


class BotSockets:
    """Count the worker's actual open sockets, including the board WebSocket."""
    def __init__(self):
        self.sockets = WeakSet()

    def open(self, address):
        sock = socket.socket(*address[:3])
        self.sockets.add(sock)
        return sock

    def __len__(self):
        return sum(sock.fileno() >= 0 for sock in self.sockets)


async def scrape_connections(url: URL, token: str) -> int | None:
    """Read every replica, excluding each metrics request from its own count."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def count(ip):
        async with client.get(url.with_host(ip).with_path("/metrics"), allow_redirects=False) as res:
            res.raise_for_status()
            match = re.search(r"^lanes_http_connections\s+(\d+)", await res.text(), re.MULTILINE)
            if not match:
                raise ValueError("missing connection gauge")
            return max(0, int(match[1]) - 1)

    try:
        async with asyncio.timeout(5), aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=3)) as client:
            addresses = await asyncio.get_running_loop().getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM)
            ips = {addr[4][0] for addr in addresses}
            # DNS can include a closed IPv6 listener alongside healthy IPv4 replicas.
            results = await asyncio.gather(*(count(ip) for ip in ips), return_exceptions=True)
            counts = [value for value in results if isinstance(value, int)]
            if counts:
                return sum(counts)
            raise OSError("no reachable metrics endpoint")
    except (OSError, aiohttp.ClientError, ValueError) as exc:
        print(f"[monitor] metrics unavailable: {exc}")
        return None


def apply_event(board, versions, event):
    # A POST response can arrive after another writer's newer WebSocket update.
    eid, x, y, color = event
    if not (all(type(v) is int for v in event) and 0 <= x < BOARD_W and
            0 <= y < BOARD_H and 0 <= color < 32):
        raise ValueError("invalid pixel event")
    index = y * BOARD_W + x
    if eid > versions[index]:
        board[index] = color
        versions[index] = eid


async def mirror(client, board, versions, ready):
    while True:
        try:
            async with client.get("/api/canvas") as res:
                res.raise_for_status()
                cursor = int(res.headers["x-pixelpage-cursor"])
                data = await res.read()
                if len(data) != BOARD_W * BOARD_H or max(data) >= 32 or cursor < 0:
                    raise ValueError("invalid snapshot")
                board[:] = data
                versions[:] = [cursor] * len(data)
            async with client.ws_connect(f"/ws/pixels?after={cursor}",
                                         headers={"X-Forwarded-For": "10.254.0.1"}) as ws:
                ready.set()
                async for frame in ws:
                    if frame.type != aiohttp.WSMsgType.TEXT:
                        break
                    batch = frame.json()
                    if not isinstance(batch, list):  # resync from a fresh snapshot
                        ready.clear()
                        break
                    for event in batch:
                        apply_event(board, versions, event)
        except (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError) as exc:
            print(f"[mirror] reconnecting: {exc}")
        finally:
            ready.clear()
        await asyncio.sleep(1)


async def run():
    target_url = os.environ.get("PIXELPAGE_INTERNAL_URL", "http://pixelpage.railway.internal:8080")
    origin = os.environ.get("PIXELPAGE_ORIGIN", "https://pixelpage-production.up.railway.app")
    metrics_token = os.environ.get("PIXELPAGE_METRICS_TOKEN", "")
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openai_text_model = os.environ.get("OPENAI_TEXT_MODEL", "gpt-6-luna").strip()
    openai_image_model = os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-2.5-flare").strip()
    target_bots = int(os.environ.get("BOT_TARGET", "4000"))
    cooldown_s = float(os.environ.get("BOT_COOLDOWN_S", "5.3"))
    idle_grace_s = float(os.environ.get("BOT_IDLE_GRACE_S", "20.0"))
    ramp = float(os.environ.get("BOT_RAMP_S", "60"))
    always_on = os.environ.get("BOT_ALWAYS_ON", "0") == "1"
    max_ai_per_hour = int(os.environ.get("MAX_AI_MURALS_PER_HOUR", "36"))
    max_ai_per_day = int(os.environ.get("MAX_AI_MURALS_PER_DAY", "180"))
    max_ai_active = int(os.environ.get("MAX_AI_MURALS_ACTIVE", "18"))
    url = URL(target_url)
    defense = float(os.environ.get("BOT_DEFENSE_S", "180"))
    if min(target_bots, ramp, cooldown_s, defense) < 0:
        raise ValueError("Negative population, ramp or cooldown")
    sockets = BotSockets()
    ready = asyncio.Event()
    versions = [0] * (BOARD_W * BOARD_H)
    board = bytearray(BOARD_W * BOARD_H)
    starters = build_starter_factions()
    murals: list[Faction] = []
    gallery = Gallery(board, BOARD_W, doodle)
    gallery.set_layers(starters)
    people = [Person(gallery.sample, defense) for _ in range(target_bots)]
    results = Results()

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
        "ai_generated": 0,
        "ai_errors": 0,
    }
    budget = Budget(max_ai_per_hour, max_ai_per_day)
    history: list[Artwork] = []

    print(
        f"[rplace_bots] starting: target={target_url} participants={target_bots} ramp={ramp}s "
        f"murals={len(murals)} openai={'ENABLED' if openai_key else 'disabled'} always_on={always_on}",
        flush=True,
    )

    async def ai_director_loop():
        """When OPENAI_API_KEY is set and humans are watching, invent and drop fresh pixel-art murals."""
        if not openai_key or max_ai_active <= 0:
            return
        while True:
            await ready.wait()
            if not budget.reserve(time.monotonic()):
                await asyncio.sleep(1)
                continue
            try:
                snapshot = bytes(board)
                result = await asyncio.to_thread(
                    generate_ai_mural_sync, openai_key, history.copy(), set(gallery.colors),
                    snapshot, openai_text_model, openai_image_model,
                )
            except Exception as exc:
                state["ai_errors"] += 1
                print(f"[ai_director] error: {exc}", flush=True)
                await asyncio.sleep(5)
                continue
            if result is None:
                print("[ai_director] skipped: no suitable space or visible change")
                continue
            mural, meta, entry = result
            # Leave intervening edits alone, even for a deliberate overlay.
            mural.pixels = [(x, y, c) for x, y, c in mural.pixels
                            if board[y * BOARD_W + x] == snapshot[y * BOARD_W + x]]
            if not mural.pixels:
                continue
            history.append(entry)
            del history[:-32]
            state["ai_generated"] += 1
            murals.append(mural)
            del murals[:-max_ai_active]
            gallery.set_layers(starters + murals)
            print(f"[ai_director] spawned {mural.name} at {mural.x0},{mural.y0} "
                  f"[{meta}]", flush=True)

    async def simulate(client, index, person, admissions):
        def choose():
            if ready.is_set():
                return person.choose(time.monotonic(), gallery.matches)
            return None

        def finish(pixel, eid):
            if type(eid) is int:
                apply_event(board, versions, (eid, *pixel))
                person.inspect(time.monotonic(), gallery.matches)

        await participant(client, index, 0, cooldown_s, choose, finish, results, admissions)

    async def paint():
        # The participant population bounds requests: each has one stream and
        # at most one concurrent HTTP operation. No shared throughput throttle.
        connector = aiohttp.TCPConnector(limit=0, socket_factory=sockets.open)
        timeout = aiohttp.ClientTimeout(total=30, sock_connect=5, sock_read=10)
        async with aiohttp.ClientSession(base_url=url, connector=connector, timeout=timeout,
                                         headers={"Origin": origin}) as client:
            async with asyncio.TaskGroup() as workers:
                workers.create_task(mirror(client, board, versions, ready))
                await ready.wait()
                admissions = Admissions(ramp / target_bots)
                for index, person in enumerate(people):
                    workers.create_task(simulate(client, index, person, admissions))

    painting = None

    async def monitor_loop(group):
        nonlocal painting
        last_log = 0.0
        while True:
            if not always_on:
                count = await scrape_connections(url, metrics_token)
                humans = max(0, count - len(sockets)) if count is not None else 0
                state["real_humans"] = humans
                if humans:
                    state["last_human_seen"] = time.monotonic()
                    state["active_bots"] = target_bots
                elif time.monotonic() - state["last_human_seen"] > idle_grace_s:
                    state["active_bots"] = 0
            if state["active_bots"] and painting is None:
                painting = group.create_task(paint())
            elif not state["active_bots"] and painting is not None:
                painting.cancel()
                await asyncio.gather(painting, return_exceptions=True)
                ready.clear()
                painting = None
            now = time.monotonic()
            if now - last_log >= 15:
                last_log = now
                print(
                    f"[rplace_bots] humans={state['real_humans']} capacity={state['active_bots']} "
                    f"murals={len(murals)} ai={state['ai_generated']} (err={state['ai_errors']}) "
                    f"sockets={len(sockets)} live={ready.is_set()} defending={sum(p.defend_until is not None for p in people)} "
                    f"clients={results.report()}",
                    flush=True,
                )
            await asyncio.sleep(2)

    async with asyncio.TaskGroup() as group:
        director = group.create_task(ai_director_loop())
        monitor = group.create_task(monitor_loop(group))
        await stop_ev.wait()
        director.cancel()
        monitor.cancel()
        if painting:
            painting.cancel()


if __name__ == "__main__":
    asyncio.run(run())
