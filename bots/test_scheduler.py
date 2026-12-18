import unittest

from participants import identity
from scheduler import Budget, Gallery


class People(unittest.TestCase):
    def test_retry_before_ack_but_never_defend(self):
        board = bytearray(2)
        gallery = Gallery(board, 2)
        self.assertIsNone(gallery.choose(0))
        gallery.add([(0, 0, 6)], bytes(board))
        self.assertEqual(gallery.choose(0), (0, 0, 6))
        self.assertEqual(gallery.choose(0), (0, 0, 6))
        self.assertIsNone(gallery.choose(1))
        gallery.placed(0)
        self.assertIsNone(gallery.choose(0))  # mirror still behind
        board[0] = 3
        gallery.add([(1, 0, 4)], bytes(board))
        self.assertEqual(gallery.choose(0), (1, 0, 4))
        gallery.placed(0)
        self.assertIsNone(gallery.choose(0))
        self.assertFalse(gallery.occupied())

    def test_intervening_edits_and_overlapping_work(self):
        board = bytearray(4)
        gallery = Gallery(board, 4)
        snapshot = bytes(board)
        board[0] = 2
        self.assertEqual(gallery.add([(x, 0, 6) for x in range(4)], snapshot), 3)
        self.assertEqual(gallery.choose(0), (3, 0, 6))
        self.assertEqual(gallery.add([(x, 0, 3) for x in range(1, 4)], snapshot), 0)
        board[1:] = bytes([3, 6, 4])
        self.assertIsNone(gallery.choose(0))
        self.assertFalse(gallery.occupied())

    def test_large_project_finishes_once_then_everyone_waits(self):
        board = bytearray([4]) * 512**2
        gallery = Gallery(board, 512)
        pixels = [(x, y, 7) for y in range(128) for x in range(128)]
        gallery.add(pixels, bytes(board))
        painted = set()
        for _ in range(5):
            for actor in range(4000):
                pixel = gallery.choose(actor)
                if pixel is not None:
                    self.assertNotIn(pixel, painted)
                    painted.add(pixel)
                    gallery.placed(actor)
        self.assertEqual(painted, set(pixels))
        self.assertTrue(all(gallery.choose(i) is None for i in range(4000)))

    def test_model_limits(self):
        budget = Budget(2, 3)
        self.assertTrue(budget.reserve(0))
        self.assertTrue(budget.reserve(1))
        self.assertFalse(budget.reserve(3599))
        self.assertTrue(budget.reserve(3600))
        self.assertFalse(budget.reserve(86399))
        self.assertTrue(budget.reserve(86400))
        self.assertFalse(Budget(0, 1).reserve(0))

    def test_distinct_identities(self):
        from ipaddress import ip_address

        def key(i):
            ip = ip_address(identity(i))
            return (ip.version, int(ip) if ip.version == 4 else int(ip) >> 64)

        self.assertEqual(len({key(i) for i in range(125001)}), 125001)
        self.assertEqual(len({identity(i).rsplit(".", 1)[0] for i in range(1000)}), 250)
        self.assertEqual(key(62499)[0], 4)
        self.assertEqual(key(62500)[0], 6)
