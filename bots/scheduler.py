"""Shared, one-pass mural work and generation budgets."""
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
    initiate: float


@dataclass(eq=False)
class Project:
    key: int
    theme: str
    work: dict


class Gallery:
    """Hand out each planned pixel once. Only unacknowledged work can retry."""

    def __init__(self, board, width):
        self.board = board
        self.width = width
        self.projects = []
        self.members = {}
        self.assigned = {}

    def add(self, pixels, snapshot, key=0, theme=""):
        # A later plan must not undo edits made while the model was working.
        occupied = self.occupied()
        work = {}
        for x, y, color in pixels:
            i = y * self.width + x
            if (x, y) not in occupied and self.board[i] == snapshot[i] != color:
                work[x, y] = (color, snapshot[i])
        if work:
            self.projects.append(Project(key, theme, work))
        return len(work)

    def occupied(self):
        return {point for project in self.projects for point in project.work} | {
            (x, y) for x, y, _, _ in self.assigned.values()
        }

    def choose(self, index, profile=None):
        while True:
            if index not in self.assigned:
                if not self.projects:
                    return None
                project = self.members.get(index)
                if project not in self.projects:
                    favorites = [p for p in self.projects if profile and p.theme == profile.theme]
                    project = random.choice(favorites or self.projects)
                    self.members[index] = project
                work = project.work
                (x, y), (color, original) = work.popitem()
                if not work:
                    self.projects.remove(project)
                self.assigned[index] = (x, y, color, original)
            x, y, color, original = self.assigned[index]
            if self.board[y * self.width + x] == original:
                return x, y, color
            del self.assigned[index]

    def placed(self, index):
        del self.assigned[index]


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
