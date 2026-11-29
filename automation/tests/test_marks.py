"""Flags and logos when no photo of the story fits (29 Nov). No network: Commons and Wikidata are replaced."""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import marks  # noqa: E402
import photos  # noqa: E402

INDONESIA = {"id": "2026-w48-hot-1129-r3", "template": "sauti", "hot": True,
             "beats": ["Indonesia and Kenya opened talks for a new trade pact in Nairobi.", "Both want more trade.",
                       "What imported goods do you buy most?"]}


def png(colour, size=(300, 200)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGBA", size, colour).save(out, "PNG")
    return out.getvalue()


def pd(name):
    return png((0, 120, 60, 255)), {"licence": "Public domain", "artist": "", "url": f"https://commons.test/{name}"}


class Flags(unittest.TestCase):
    def test_the_flags_are_the_countries_the_headline_names_kenya_first(self):
        self.assertEqual(marks.countries(INDONESIA), ["Kenya", "Indonesia"])
        self.assertEqual(marks.countries({"beats": ["Nigeria records its first Ebola case.", "b", "c"]}), ["Nigeria"])
        self.assertEqual(marks.countries({"beats": ["Fishermen on the Indian Ocean lose nets.", "b", "c"]}), [])
        self.assertEqual(marks.countries({"beats": ["Fuel prices rise in Nairobi.", "b", "c"]}), [])

    def test_two_flags_on_one_card_with_their_credit(self):
        asked = []
        with mock.patch.object(marks, "commons_file", lambda t, width=900: asked.append(t) or pd(t)):
            data, info = marks.flags(INDONESIA)
        from PIL import Image
        self.assertEqual(Image.open(io.BytesIO(data)).size, (1600, 1200))
        self.assertEqual(asked, ["Flag of Kenya.svg", "Flag of Indonesia.svg"])
        self.assertEqual((info["kind"], info["credit"]), ("mark", "Flags: Wikimedia Commons (public domain)"))

    def test_commons_names_some_flags_its_own_way_and_half_a_pair_is_never_shown(self):
        tried = []

        def only_the(title, width=900):
            tried.append(title)
            return pd("x") if title.startswith("Flag of the ") or title == "Flag of Kenya.svg" else None
        with mock.patch.object(marks, "commons_file", only_the):
            self.assertIsNotNone(marks.flags({"beats": ["The US and Kenya sign a trade deal.", "b", "c"]}))
        self.assertIn("Flag of the United States.svg", tried)
        with mock.patch.object(marks, "commons_file", lambda t, width=900: pd("x") if "Kenya" in t else None):
            self.assertIsNone(marks.flags(INDONESIA))


class Logos(unittest.TestCase):
    def test_the_body_is_the_first_one_the_headline_names(self):
        self.assertEqual(marks.org_of({"beats": ["KRA will audit Safaricom agents.", "b", "c"]}),
                         ("Kenya Revenue Authority", True))
        self.assertIsNone(marks.org_of({"beats": ["Apple farmers in Nyeri count losses.", "b", "c"]}))
        self.assertIsNone(marks.org_of({"beats": ["Intel reports warn of attacks.", "b", "c"]}))

    def test_the_logo_is_the_one_wikidata_gives_for_that_kenyan_body(self):
        def wd(url):
            if "wbsearchentities" in url:
                return {"search": [{"id": "Q1", "label": "Kenya Revenue Authority", "description": "agency in Uganda"},
                                   {"id": "Q2", "label": "Kenya Revenue Authority",
                                    "description": "government agency of Kenya",
                                    "match": {"text": "Kenya Revenue Authority"}}]}
            return {"entities": {"Q2": {"claims": {"P154": [{"mainsnak": {"datavalue": {"value": "KRA logo.svg"}}}]}}}}
        with mock.patch.object(marks, "_json", wd):
            self.assertEqual(marks.logo_file("Kenya Revenue Authority", True), "KRA logo.svg")
        with mock.patch.object(marks, "_json", lambda url: {"search": [{"id": "Q9", "label": "Kenya Revenue Authority",
                                                                       "description": "a band"}]}):
            self.assertIsNone(marks.logo_file("Kenya Revenue Authority", True))

    def test_todays_logo_not_the_first_one_listed(self):
        claims = [{"rank": "normal", "mainsnak": {"datavalue": {"value": "Microsoft logo (1980).svg"}},
                   "qualifiers": {"P580": [{"datavalue": {"value": {"time": "+1980-01-01T00:00:00Z"}}}],
                                  "P582": [{"datavalue": {"value": {"time": "+1987-01-01T00:00:00Z"}}}]}},
                  {"rank": "normal", "mainsnak": {"datavalue": {"value": "Microsoft logo (2012).svg"}},
                   "qualifiers": {"P580": [{"datavalue": {"value": {"time": "+2012-08-23T00:00:00Z"}}}]}},
                  {"rank": "deprecated", "mainsnak": {"datavalue": {"value": "Fake.svg"}}}]
        self.assertEqual(marks._current(claims), "Microsoft logo (2012).svg")
        claims[0]["rank"] = "preferred"
        self.assertEqual(marks._current(claims), "Microsoft logo (1980).svg")   # Wikidata's own choice wins

    def test_a_logo_card(self):
        with mock.patch.object(marks, "logo_file", lambda name, home: "KRA logo.svg"), \
                mock.patch.object(marks, "commons_file", lambda t, width=900: (png((200, 0, 0, 255), (800, 300)),
                                                                              {"licence": "Public domain", "artist": "",
                                                                               "url": "https://commons.test/kra"})):
            data, info = marks.logo({"beats": ["KRA will audit Safaricom agents.", "b", "c"]})
        self.assertEqual(info["credit"], "Logo: Kenya Revenue Authority / Wikimedia Commons, Public domain")
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        self.assertEqual(im.size, (1600, 1200))
        self.assertTrue(all(abs(a - b) <= 3 for a, b in zip(im.getpixel((20, 20)), marks.LOGO_GROUND)))   # JPEG


class InTheChain(unittest.TestCase):
    def test_flags_come_before_any_file_photo_when_the_story_has_no_photo_that_fits(self):
        post = {**INDONESIA, "who": "Musalia Mudavadi", "photo_query": "Nairobi expo"}
        called = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(photos, "approved_photo", lambda p: None), \
                mock.patch.object(photos, "event_photo", lambda p: None), \
                mock.patch.object(photos, "news_photos_ok", lambda: True), \
                mock.patch("posted.find", lambda p: None), \
                mock.patch("posted.search_event", lambda p: None), \
                mock.patch("posted.find_named", lambda p: called.append("file photo")), \
                mock.patch.object(marks, "flags", lambda p: (png((0, 0, 0, 255)), {"credit": "Flags: Wikimedia Commons (public domain)",
                                                                                   "kind": "mark", "url": ""})):
            got = photos.fetch(post, Path(d))
        self.assertEqual((got["kind"], called), ("mark", []))


if __name__ == "__main__":
    unittest.main()
