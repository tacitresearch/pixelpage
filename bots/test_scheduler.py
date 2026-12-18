import random
import unittest
from types import SimpleNamespace

import ambient_bots
from participants import identity
from scheduler import Budget, Gallery, Person


class People(unittest.TestCase):
    def test_build_repair_then_move_on(self):
        a, b, c = (0, 0, 6), (1, 0, 4), (2, 0, 9)
        projects = iter([[a, b], [c]])
        artist = Person(lambda old: next(projects))
        painted = set()
        step = lambda t: artist.choose(t, painted.__contains__)
        self.assertEqual(step(0), a)
        self.assertEqual(step(200), a)  # rejected write, still building
        painted.add(a)
        self.assertEqual(step(206), b)
        painted.add(b)
        self.assertIsNone(step(212))
        self.assertEqual(artist.defend_until, 392)
        painted.remove(a)
        self.assertEqual(step(225), a)
        painted.add(a)
        self.assertIsNone(step(391))
        painted.remove(b)
        self.assertEqual(step(392), c)
        self.assertIsNone(artist.defend_until)

    def test_independent_projects_without_ai_or_damage(self):
        board = bytearray(4)
        drawings = iter([[(0, 0, 6)], [(1, 0, 3)], [(2, 0, 5)]])
        gallery = Gallery(board, 4, lambda _: next(drawings))
        first, second = Person(gallery.sample), Person(gallery.sample)
        self.assertEqual(first.choose(0, gallery.matches), (0, 0, 6))
        board[0] = 6
        self.assertIsNone(first.choose(5, gallery.matches))
        self.assertEqual(second.choose(50, gallery.matches), (1, 0, 3))
        self.assertEqual(first.choose(185, gallery.matches), (2, 0, 5))
        self.assertNotIn((0, 0), gallery.claims)
        self.assertEqual(second.choose(186, gallery.matches), (1, 0, 3))

    def test_collaboration_and_newer_overlay(self):
        gallery = Gallery(bytearray(2), 2, lambda _: [])
        base = SimpleNamespace(pixels=[(0, 0, 3), (1, 0, 4)])
        gallery.set_layers([base])
        person = Person(gallery.sample)
        self.assertEqual(person.choose(0, gallery.matches), (0, 0, 3))
        self.assertEqual(gallery.sample([]), [])
        gallery.set_layers([base, SimpleNamespace(pixels=[(0, 0, 6)])])
        self.assertEqual(person.choose(5, gallery.matches), (1, 0, 4))

    def test_model_limits(self):
        budget = Budget(2, 3)
        self.assertTrue(budget.reserve(0))
        self.assertTrue(budget.reserve(1))
        self.assertFalse(budget.reserve(3599))
        self.assertTrue(budget.reserve(3600))
        self.assertFalse(budget.reserve(86399))
        self.assertTrue(budget.reserve(86400))
        self.assertFalse(Budget(0, 1).reserve(0))

    def test_full_board_keeps_rotating_without_ai(self):
        state = random.getstate()
        self.addCleanup(random.setstate, state)
        random.seed(29)
        board = bytearray([4]) * 512**2
        gallery = Gallery(board, 512, ambient_bots.doodle)
        gallery.set_layers(ambient_bots.build_starter_factions())
        people = [Person(gallery.sample) for _ in range(4000)]
        first = {}
        rotated = set()
        for t in range(0, 720, 6):
            for person in people:
                pixel = person.choose(t, gallery.matches)
                if pixel is not None:
                    x, y, color = pixel
                    self.assertNotEqual(board[y * 512 + x], color)
                    board[y * 512 + x] = color
                    person.inspect(t, gallery.matches)
                    if first.setdefault(person, person.drawing) is not person.drawing:
                        rotated.add(person)
        self.assertEqual(len(rotated), len(people))

    def test_distinct_identities(self):
        from ipaddress import ip_address

        def key(i):
            ip = ip_address(identity(i))
            return (ip.version, int(ip) if ip.version == 4 else int(ip) >> 64)

        self.assertEqual(len({key(i) for i in range(125001)}), 125001)
        self.assertEqual(len({identity(i).rsplit(".", 1)[0] for i in range(1000)}), 250)
        self.assertEqual(key(62499)[0], 4)
        self.assertEqual(key(62500)[0], 6)
