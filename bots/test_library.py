import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

import ambient_bots as bots
from art_library import CLEAR, Library, encode, remix, reserve_seed
from scheduler import Budget, Gallery


class LibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = directory.name + "/art.db"
        self.library = Library(self.path)
        self.addCleanup(self.library.db.close)
        self.profile = bots.profile(34)
        self.entry = bots.Artwork(bots.Artist("Astro", self.profile.theme, "", "", "", ""),
                                  "planet", 111, 222, 2, 2)
        self.data = encode(2, 2, [(0, 0, 0), (1, 1, 4)])

    def test_reopen_dedup_transparency_and_cooldown(self):
        key = self.library.save(self.entry, self.data, 100)
        self.assertIsNone(self.library.save(replace(self.entry, x=10), self.data, 101))
        reopened = Library(self.path)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.count(), 1)
        self.assertIsNone(reopened.pick(self.profile, 1899, set()))
        self.assertIsNone(reopened.pick(self.profile, 1900, {key}))
        row = reopened.pick(self.profile, 1900, set())
        self.assertEqual(remix(row, self.profile).tobytes(), bytes([0, CLEAR, CLEAR, 4]))
        reopened.used(key, 1900)
        self.assertIsNone(self.library.pick(self.profile, 1901, set()))

    def test_active_designs_do_not_hide_eligible_designs_beyond_the_first_128(self):
        keys = [self.library.save(self.entry, bytes([i // 32, i % 32, 1, 2]), 0)
                for i in range(129)]
        row = self.library.pick(self.profile, 2000, set(keys[:-1]))
        self.assertEqual(row["id"], keys[-1])

    def test_cached_murals_can_shrink_to_small_without_rewriting_the_source(self):
        entry = replace(self.entry, w=120, h=80)
        self.library.save(entry, bytes([4]) * 9600, 0)
        row = self.library.pick(self.profile, 2000, set())
        self.assertEqual(remix(row, replace(self.profile, size=24)).size, (24, 16))
        self.assertEqual(remix(row, replace(self.profile, size=120)).size, (120, 80))

    def test_personal_preferences_and_project_membership(self):
        self.assertEqual(bots.profile(34), self.profile)
        self.assertNotEqual(bots.profile(35), self.profile)
        other = replace(self.entry, artist=replace(self.entry.artist, theme="other"))
        self.library.save(other, bytes([1, 2, 3, 4]), 0)
        key = self.library.save(self.entry, self.data, 0)
        self.assertEqual(self.library.pick(self.profile, 2000, set())["id"], key)
        board = bytearray(3)
        gallery = Gallery(board, 3)
        gallery.add([(0, 0, 1)], bytes(board), 1, "other")
        gallery.add([(1, 0, 2), (2, 0, 2)], bytes(board), key, self.profile.theme)
        self.assertEqual(gallery.choose(34, self.profile), (2, 0, 2))
        gallery.placed(34)
        self.assertEqual(gallery.choose(34, self.profile), (1, 0, 2))

    def test_spend_survives_restart_and_failed_requests(self):
        self.assertTrue(Budget(1, 2, self.library).reserve(10))
        self.assertFalse(Budget(1, 2, self.library).reserve(11))
        with patch("art_library.MAX_ATTEMPTS", 5):
            self.assertEqual(reserve_seed(self.library.db, 2000), [1, 2, 3, 4])
            reopened = Library(self.path)
            self.addCleanup(reopened.db.close)
            self.assertEqual(reserve_seed(reopened.db, 2000), [5])
            self.assertFalse(reserve_seed(reopened.db, 2000))

    def test_seed_stops_at_target(self):
        self.assertEqual(reserve_seed(self.library.db, 1), [1])
        self.library.save(self.entry, self.data, 0, 1)
        self.assertFalse(reserve_seed(self.library.db, 1))
        self.assertIsNone(self.library.save(self.entry, bytes([3])*4, 0, 2))

    def test_seed_briefs_are_distinct_and_follow_persona_mix(self):
        from collections import Counter
        briefs = [bots.seed_subject(i) for i in range(1, 2001)]
        self.assertEqual(len(set(briefs)), 2000)
        self.assertEqual(Counter(theme for theme, _, _ in briefs[:100]), bots.THEMES)
        self.assertEqual(len({subject for _, subject, _ in briefs[:100]}), 100)

    def test_deleted_seed_frees_target_but_never_refunds_attempt(self):
        reserve_seed(self.library.db, 1)
        key = self.library.save(self.entry, self.data, 0, 1)
        self.library.db.execute("DELETE FROM art WHERE id=?", (key,))
        self.library.save(self.entry, self.data, 0)
        self.assertEqual(reserve_seed(self.library.db, 1), [2])

    def test_solid_block_fails_before_review(self):
        bitmap = bytes([CLEAR, 29, 29, 29, CLEAR, 4, 29, 29, 29, 7, 6, 0, 4, 7, 6])
        with patch.object(bots, "_openai_json_post") as post:
            self.assertFalse(bots.approve_sprite("test", bitmap, 5, 3))
            post.assert_not_called()

    def test_review_requires_explicit_approval(self):
        for verdict in ({}, {"subject":"owl", "recognizable":True, "well_drawn":False},
                        {"subject":"owl", "recognizable":"false", "well_drawn":True}):
            response = {"choices": [{"message": {"content": json.dumps(verdict)}}]}
            with patch.object(bots, "_openai_json_post", return_value=response) as post:
                self.assertFalse(bots.approve_sprite("test", bytes(range(9)), 3, 3))
                post.assert_called_once()

    def test_rejected_or_failed_review_never_enters_library(self):
        plan = {"name": "robot", "grid": ["KRYG"*6]*24}
        response = {"choices": [{"message": {"content": json.dumps(plan)}}]}
        with patch.object(bots, "_openai_json_post", return_value=response), \
             patch.object(bots, "approve_sprite", side_effect=[False, TimeoutError()]), \
             patch.object(bots.asyncio, "sleep"), patch("art_library.MAX_ATTEMPTS", 2):
            asyncio.run(bots.populate(self.library, "test", 1))
        self.assertEqual(self.library.count(), 0)
        self.assertEqual(reserve_seed(self.library.db, 1), [3])

    def test_seed_and_blind_review_are_capped(self):
        plan = {"name": "robot", "grid": ["KRYG"*6]*24}
        response = {"choices": [{"message": {"content": json.dumps(plan)}}]}
        verdict = {"subject":"mech", "recognizable":True, "well_drawn":True}
        review = {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        with patch.object(bots, "_openai_json_post", side_effect=[response, review]) as post:
            entry, bitmap = bots.make_seed("test", 17, [])
        self.assertEqual(post.call_count, 2)
        judge = post.call_args.args[2]
        self.assertEqual(judge["max_completion_tokens"], 1024)
        content = judge["messages"][0]["content"]
        self.assertNotIn("robot", content[0]["text"])
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        body = post.call_args_list[0].args[2]
        self.assertEqual(body["model"], "gpt-6-luna")
        self.assertEqual(body["max_completion_tokens"], 8192)
        self.assertEqual(len(bitmap), entry.w * entry.h)
        self.assertLessEqual(max(entry.w, entry.h), 128)
