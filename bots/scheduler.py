"""Each painter chooses a project, draws it, then defends it for a fixed time."""
import random
from collections import deque


class Person:
    def __init__(self, sample, defense=180):
        self.sample = sample
        self.defense = defense
        self.drawing = []
        self.defend_until = None

    def choose(self, now, matches):
        if not self.drawing or (self.defend_until is not None and now >= self.defend_until):
            self.drawing = self.sample(self.drawing)
            self.defend_until = None
        return self.inspect(now, matches)

    def inspect(self, now, matches):
        # Build and repair are the same operation. Damage never extends the deadline.
        for pixel in self.drawing:
            if not matches(pixel):
                return pixel
        if self.drawing and self.defend_until is None:
            self.defend_until = now + self.defense
        return None


class Gallery:
    """Keep a shared catalog of starter pieces and generated artwork for people to join."""

    def __init__(self, board, width, doodle):
        self.board = board
        self.width = width
        self.doodle = doodle
        self.colors = {}
        self.sections = deque()
        self.claims = {}

    def set_layers(self, layers):
        self.colors = {(x, y): c for layer in layers for x, y, c in layer.pixels}
        # A single artist can finish a small section of a collaborative drawing.
        tiles = {}
        for (x, y), c in self.colors.items():
            tiles.setdefault((x // 8, y // 8), []).append((x, y, c))
        for point, color in self.colors.items():
            if point in self.claims and self.claims[point][0] != color:
                del self.claims[point]  # a new mural supersedes an older drawing here
        self.sections = list(tiles.values())
        random.shuffle(self.sections)
        self.sections = deque(self.sections)

    def matches(self, pixel):
        x, y, c = pixel
        return self.colors.get((x, y), c) != c or self.board[y * self.width + x] == c

    def sample(self, previous):
        for x, y, _ in previous:
            if (x, y) in self.claims and self.claims[x, y][1] is previous:
                del self.claims[x, y]
        for _ in range(min(8, len(self.sections))):
            tile = self.sections[0]
            self.sections.rotate()
            drawing = [p for p in tile if p[:2] not in self.claims]
            if any(not self.matches(p) for p in drawing):
                break
        else:
            drawing = self.doodle(self)
        for x, y, c in drawing:
            self.claims[x, y] = (c, drawing)
        return drawing


class Budget:
    """Reserve before starting a job. Refill short bursts while enforcing both rolling caps."""

    def __init__(self, hourly, daily):
        self.hourly, self.daily = hourly, daily
        self.starts = deque()
        self.credits = 2
        self.last = None

    def reserve(self, now):
        if min(self.hourly, self.daily) <= 0:
            return False
        while self.starts and now - self.starts[0] >= 86400:
            self.starts.popleft()
        if self.last is not None:
            self.credits = min(2, self.credits + (now - self.last) * self.hourly / 3600)
        self.last = now
        if self.credits < 1 or len(self.starts) >= self.daily:
            return False
        if len(self.starts) >= self.hourly and now - self.starts[-self.hourly] < 3600:
            return False
        self.starts.append(now)
        self.credits -= 1
        return True
