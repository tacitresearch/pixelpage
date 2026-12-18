import base64
import io
import json
import random
import unittest
from unittest.mock import patch

import ambient_bots as bots
from PIL import Image


class Artists(unittest.TestCase):
    def setUp(self):
        state = random.getstate()
        self.addCleanup(random.setstate, state)
        random.seed(42)
        self.board = Image.new("L", (512, 512))
        self.artist = bots.Artist("Astro", "history", "amateur", "flat", "independent", "warm")
        self.last = bots.Artwork(self.artist, "Roman arch", 220, 310, 16, 16)

    def test_weights_and_roles(self):
        for weights in (bots.PLACES, bots.SIZES, bots.THEMES, bots.ACTIONS, bots.STYLES, bots.SKILLS):
            self.assertEqual(sum(weights.values()), 100)
        self.assertEqual(bots.cast_artist([], False)[1], "new")
        self.assertEqual(sum(bots.FREE_PLACES.values()), 53)
        self.assertGreaterEqual(min(bots.FREE_PLACES.values()), 0)
        roles, places = [], []
        history = [self.last]
        for _ in range(10000):
            artist, role, place, tier = bots.cast_artist(history, True)
            roles.append(role)
            places.append(place)
            if role == "return":
                self.assertIn(artist, [work.artist for work in history])
            history = history[-31:] + [bots.Artwork(artist, "sample", 10, 10, 16, 16)]
            if artist.action == "rainbow vandal":
                self.assertEqual(place, "over")
                self.assertNotEqual(tier, "micro")
        for role, probability in (("new", .7), ("return", .2), ("respond", .1)):
            self.assertAlmostEqual(roles.count(role)/len(roles), probability, delta=.02)
        for place in ("noise", "over"):
            self.assertAlmostEqual(places.count(place)/len(places), bots.PLACES[place]/100, delta=.02)
        self.assertLess(sum(bots.pick({"a": 1, "b": 1}, ["a"]*8) == "a"
                            for _ in range(1000)), 160)

    def test_small_plans_survive_startup_and_consecutive_small_pieces(self):
        self.assertEqual(bots.SIZES, dict(micro=15, tiny=20, small=30, medium=22, large=10, massive=3))
        with patch.object(bots, "cast_artist", return_value=(self.artist, "new", "random", "small")):
            for history in ([], [self.last, self.last]):
                plan = bots.plan_piece(self.board, history, set())
                self.assertEqual(plan[3], "small")
                self.assertLessEqual(max(plan[-2:]), 32)
        self.assertEqual(bots.THEMES["countries, flags and national symbols"], 2)

    def test_empty_plans_do_not_generate_substitutes(self):
        for tier in ("tiny", "large"):
            for spec in ({}, {"grid": ["..."]}):
                with patch.object(bots, "cast_artist", return_value=(self.artist, "new", "random", tier)), \
                     patch.object(bots, "_openai_json_post", return_value={
                         "choices": [{"message": {"content": json.dumps(spec)}}]}) as post:
                    self.assertIsNone(bots.generate_ai_mural_sync("", [self.last], set(), self.board.tobytes()))
                    post.assert_called_once()

    def test_locations(self):
        self.board.paste(4, (0, 0, 128, 128))
        self.board.paste(Image.frombytes("L", (128, 128), bytes(range(16))*1024), (256, 256))
        x, y = bots.choose_position(self.board, "noise", 16, 16)
        self.assertTrue(256 <= x <= 368 and 256 <= y <= 368)
        for place in bots.PLACES:
            for size in (3, 128):
                x, y = bots.choose_position(self.board, place, size, size)
                self.assertTrue(0 <= x <= 512-size and 0 <= y <= 512-size)
                if place == "edge":
                    self.assertTrue(x in (0, 512-size) or y in (0, 512-size))
                if place == "empty":
                    self.assertIsNone(self.board.crop((x,y,x+size,y+size)).getbbox())
        self.board = Image.new("L", (512,512))
        self.board.putpixel((11,11), 4)
        self.board.putpixel((20,11), 4)
        for place in ("gap", "connect"):
            x, y = bots.choose_position(self.board, place, 8, 8)
            self.assertEqual(x, 12)
            self.assertTrue(y <= 11 < y+8)

    def generate(self, artist, place, tier, replies, role="new", occupied=None):
        with patch.object(bots, "approve_sprite", return_value=True) as review, \
             patch.object(bots, "cast_artist", return_value=(artist, role, place, tier)), \
             patch.object(bots, "_openai_json_post", side_effect=replies) as post:
            mural, _, _ = bots.generate_ai_mural_sync("", [self.last], occupied or set(), self.board.tobytes())
            if artist.action == "rainbow vandal" or bots.wants_tag(artist):
                review.assert_not_called()
            else:
                review.assert_called_once_with("", mural.bitmap, mural.w, mural.h)
            return mural, post

    def test_overlays(self):
        self.board.putpixel((200, 300), 3)
        for action in ("signature", "rainbow vandal"):
            artist = bots.Artist("Astro", "history", "amateur", "flat", action, "warm")
            mural, post = self.generate(artist, "over", "large", [])
            post.assert_not_called()
            self.assertIn((200,300), {(x,y) for x,y,_ in mural.pixels})
            if action == "signature":
                self.assertEqual(mural.name, "AI:ASTRO WAS HERE")
                self.assertEqual(mural.h, 7)
            else:
                self.assertEqual(len({c for x,y,c in mural.pixels}), 6)

    def test_native_grid_and_occlusion(self):
        self.board.putpixel((220,310), 3)
        plan = {"name":"arch friend", "grid":["KRK"]*3}
        with patch.object(bots, "choose_position", return_value=(220,310)):
            mural, post = self.generate(self.artist, "behind", "micro",
                [{"choices":[{"message":{"content":json.dumps(plan)}}]}], "respond", {(221,310)})
        self.assertEqual(len(mural.pixels), 7)
        self.assertIn("Respond directly to Roman arch", str(post.call_args))
        self.assertTrue(all((x,y) not in ((220,310), (221,310)) for x,y,c in mural.pixels))

    def test_image_direction(self):
        png = io.BytesIO()
        Image.new("RGBA", (60, 20), "red").save(png, "PNG")
        mural, post = self.generate(self.artist, "empty", "small", [
            {"choices":[{"message":{"content":'{"name":"legion","prompt":"marching soldiers"}'}}]},
            {"data":[{"b64_json":base64.b64encode(png.getvalue()).decode()}]}], "return")
        self.assertGreater(mural.w, mural.h)
        self.assertIn("Continue your personal motif from Roman arch", str(post.call_args_list[0]))
        self.assertIn("amateur, flat", post.call_args.args[2]["prompt"])
