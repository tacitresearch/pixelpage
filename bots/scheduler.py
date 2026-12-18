"""Single-owner paintings and generation budgets."""
import random
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    theme: str
    style: str
    size: int
    place: str
    accents: tuple[int, int]


@dataclass(eq=False)
class Project:
    key: int
    theme: str
    work: dict


class Gallery:
    """Fresh designs wait for one owner. Cached designs belong to their requester."""

    def __init__(self, board, width):
        self.board = board
        self.width = width
        self.waiting = []
        self.paintings = {}
        self.reserved = set()

    def add(self, pixels, snapshot, key=0, theme="", *, owner=None):
        if owner is not None and owner in self.paintings:
            return 0  # The requester claimed fresh work while placement was computed.
        work = {}
        for x, y, color in pixels:
            i = y * self.width + x
            if (x, y) not in self.reserved and self.board[i] == snapshot[i] != color:
                work[x, y] = (color, snapshot[i])
        if work:
            self.reserved.update(work)
            project = Project(key, theme, work)
            if owner is None:
                self.waiting.append(project)
            else:
                self.paintings[owner] = project
        return len(work)

    def occupied(self):
        return self.reserved.copy()

    def active_keys(self):
        return {p.key for p in self.paintings.values()} | {p.key for p in self.waiting}

    def choose(self, index, profile=None):
        if index not in self.paintings and self.waiting:
            favorites = [p for p in self.waiting if profile and p.theme == profile.theme]
            project = random.choice(favorites or self.waiting)
            self.waiting.remove(project)
            self.paintings[index] = project

        # Keep the same pixel reserved through retries, reconnects and idle sleep.
        while index in self.paintings:
            work = self.paintings[index].work
            x, y = next(reversed(work))
            color, original = work[x, y]
            if self.board[y * self.width + x] == original:
                return x, y, color
            self.placed(index)
        return None

    def placed(self, index):
        work = self.paintings[index].work
        point, _ = work.popitem()
        self.reserved.remove(point)
        if not work:
            del self.paintings[index]


class Budget:
    """Reserve before starting a job. Refill short bursts while enforcing both rolling caps."""

    def __init__(self, hourly, daily, library=None):
        self.hourly, self.daily = hourly, daily
        self.library = library
        self.starts = None
        self.credits = 2
        self.last = None

    def reserve(self, now):
        if min(self.hourly, self.daily) <= 0:
            return False
        if self.starts is None:
            self.starts = deque(self.library.starts(now) if self.library else ())
            if self.starts:
                self.credits, self.last = 0, self.starts[-1]
        while self.starts and now - self.starts[0] >= 86400:
            self.starts.popleft()
        if self.last is not None:
            self.credits = min(2, self.credits + (now - self.last) * self.hourly / 3600)
        self.last = now
        if self.credits < 1 or len(self.starts) >= self.daily:
            return False
        if len(self.starts) >= self.hourly and now - self.starts[-self.hourly] < 3600:
            return False
        if self.library:
            self.library.reserve(now)
        self.starts.append(now)
        self.credits -= 1
        return True
