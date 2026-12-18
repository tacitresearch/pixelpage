"""The single worker's persistent collection of board-independent palette sprites."""
import hashlib
import json
import random
import sqlite3
import zlib
from dataclasses import asdict

from PIL import Image

CLEAR = 255  # palette zero is white paint
REUSE_SECONDS = 30 * 60


def encode(width, height, pixels):
    data = bytearray([CLEAR]) * (width * height)
    for x, y, color in pixels:
        data[y * width + x] = color
    return bytes(data)


class Library:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS art (
                id INTEGER PRIMARY KEY, digest BLOB UNIQUE NOT NULL,
                subject TEXT NOT NULL, artist TEXT NOT NULL, theme TEXT NOT NULL,
                style TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
                bitmap BLOB NOT NULL, last_used REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS oldest ON art(last_used);
            CREATE TABLE IF NOT EXISTS seed(attempt INTEGER PRIMARY KEY, art INTEGER);
            CREATE TRIGGER IF NOT EXISTS forget_deleted_seed AFTER DELETE ON art
            BEGIN UPDATE seed SET art=NULL WHERE art=OLD.id; END;
            CREATE TABLE IF NOT EXISTS attempts (started REAL NOT NULL);
        """)

    def save(self, entry, bitmap, now, attempt=None):
        if not bitmap or len(bitmap) != entry.w * entry.h or all(c == CLEAR for c in bitmap):
            raise ValueError("invalid sprite dimensions or empty bitmap")
        key = hashlib.sha256(bytes([entry.w, entry.h]) + bitmap).digest()
        with self.db:
            if attempt and self.db.execute("SELECT 1 FROM art WHERE subject=? COLLATE NOCASE LIMIT 1",
                                           (entry.subject,)).fetchone():
                return None
            row = self.db.execute("""
                INSERT INTO art(digest, subject, artist, theme, style, width, height, bitmap, last_used)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(digest) DO NOTHING RETURNING id
            """, (key, entry.subject, json.dumps(asdict(entry.artist)), entry.artist.theme,
                  entry.artist.style, entry.w, entry.h, zlib.compress(bitmap), now)).fetchone()
            if row and attempt:
                self.db.execute("UPDATE seed SET art=? WHERE attempt=?", (row[0], attempt))
        return row[0] if row else None

    def count(self):
        return self.db.execute("SELECT count(*) FROM art").fetchone()[0]

    def pick(self, profile, now, active):
        # Only score a small set of the least recently drawn pieces. Load one bitmap.
        rows = self.db.execute("""
            SELECT id,theme,style,width,height FROM art WHERE last_used <= ?
              AND id NOT IN (SELECT value FROM json_each(?))
            ORDER BY last_used LIMIT 128
        """, (now - REUSE_SECONDS, json.dumps(list(active)))).fetchall()
        if not rows:
            return None
        def score(r):
            return (4 * (r["theme"] == profile.theme) + 2 * (r["style"] == profile.style)
                    + (abs(max(r["width"], r["height"]) - profile.size) < 20) + random.random())
        key = max(rows, key=score)["id"]
        return self.db.execute("SELECT * FROM art WHERE id=?", (key,)).fetchone()

    def used(self, key, now):
        with self.db:
            self.db.execute("UPDATE art SET last_used=? WHERE id=?", (now, key))

    def starts(self, now):
        return [r[0] for r in self.db.execute(
            "SELECT started FROM attempts WHERE started>? ORDER BY started", (now - 86400,))]

    def reserve(self, now):
        with self.db:
            self.db.execute("DELETE FROM attempts WHERE started<=?", (now - 86400,))
            self.db.execute("INSERT INTO attempts VALUES(?)", (now,))


def remix(row, profile):
    """Vary scale and swap accent colors without changing transparency or neutrals."""
    w, h = row["width"], row["height"]
    image = Image.frombytes("L", (w, h), zlib.decompress(row["bitmap"]))
    # Shrink old murals to the requested span, keeping at least 16px of detail.
    scale = min(1.5, max(16, profile.size) / max(w, h))
    if min(w, h) < 12 or max(w, h) <= 16:
        scale = 1  # preserve lettering and native grids
    size = max(1, round(w * scale)), max(1, round(h * scale))
    image = image.resize(size, Image.Resampling.NEAREST)
    artist = json.loads(row["artist"])
    if artist["action"] != "rainbow vandal" and not row["theme"].startswith("countries"):
        colors = list(range(256))
        a, b = profile.accents
        colors[a], colors[b] = b, a
        image = image.point(colors)
    return image


# A reservation survives crashes and covers failures too. At standard Luna rates
# ($0.10/M input and $0.50/M output), 8192 combined input and 9216 completion tokens
# for generation and review cost under $0.006. Reserve $0.01 per attempt and stop after 5000 attempts.
SEED_TARGET = 2000
MAX_ATTEMPTS = 5000


def reserve_seed(db, target):
    # One producer, at most four parallel requests. Commit before sending any.
    with db:
        attempts, done = db.execute("SELECT count(*), count(a.id) FROM seed s LEFT JOIN art a ON a.id=s.art").fetchone()
        count = min(4, min(target, SEED_TARGET) - done, MAX_ATTEMPTS - attempts)
        return [db.execute("INSERT INTO seed DEFAULT VALUES").lastrowid for _ in range(count)]
