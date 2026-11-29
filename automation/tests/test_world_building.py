"""The World Is Building (29 Nov, James: "educate and question Kenyans on the advancements of tech"). No network."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import material  # noqa: E402
import news  # noqa: E402
import pipeline as pl  # noqa: E402

SLOT = {"id": "2026-w49-d1-sauti", "template": "sauti", "series": "The World Is Building", "angle": "future",
        "publish_at": "2026-11-30T17:30:00+03:00"}
UAE = {"title": "UAE launches 5GW AI campus with US partners", "outlet": "Reuters", "link": "https://r.test/uae",
       "published": "2026-11-28T08:00:00+00:00"}
KENYA_DC = {"title": "Kenya's 1GW geothermal data centre plan stalls", "outlet": "Business Daily",
            "link": "https://bd.test/dc", "published": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=40)).isoformat()}


class Material(unittest.TestCase):
    def test_the_series_takes_a_report_of_something_built_somewhere_else(self):
        self.assertEqual(material.kind(SLOT), "future")
        fits = lambda t: material._fits("future", t)
        self.assertTrue(fits(UAE["title"]))
        self.assertTrue(fits("Microsoft to invest $1bn in new data centres"))
        self.assertFalse(fits("Kenya launches national AI strategy"))          # Kenya's own news is another series
        self.assertFalse(fits("Ruto says AI will create jobs for the youth"))   # nothing built, nowhere else
        self.assertFalse(fits("Indonesia and Kenya open trade talks"))          # not the future of tech

    def test_where_kenya_stands_comes_from_a_kenyan_report_or_is_not_said(self):
        asked = []
        m = material.pick(SLOT, set(), used={}, news=[UAE],
                          search=lambda q: asked.append(q) or [{"title": "Arsenal win again", "outlet": "BBC",
                                                                "link": "x", "published": ""}, KENYA_DC])
        self.assertEqual(asked, ["Kenya artificial intelligence"])
        self.assertIsNone(m["kenya"])   # the Kenyan report found is about data centres, not AI: not the same subject
        dc = dict(UAE, title="Saudi Arabia to build 2GW data centre for AI", link="https://r.test/sa")
        m = material.pick(SLOT, set(), used={}, news=[dc], search=lambda q: [KENYA_DC])
        self.assertEqual(m["kenya"]["outlet"], "Business Daily")

    def test_both_reports_are_the_sources_and_the_brief_says_what_is_known(self):
        m = {"kind": "future", "key": "news:x", **{k: UAE[k] for k in ("title", "outlet", "link")}, "published": "2026-11-28",
             "kenya": {"title": KENYA_DC["title"], "outlet": "Business Daily", "link": "https://bd.test/dc",
                       "published": "2026-10-20"}}
        brief = material.brief(m)
        self.assertIn("THE KENYA SIDE", brief)
        self.assertIn("NO Kenyan report", material.brief({**m, "kenya": None}))
        post = {"material": m, "beats": ["The UAE is building a 5GW AI campus.", "Kenya planned a 1GW data centre.",
                                         "Should Kenya build its own?"]}
        self.assertEqual(material.numbers_problem(post), "")   # 5 from the world report, 1 from the Kenyan one
        post["beats"][1] = "Kenya planned a 3GW data centre."
        self.assertIn("'3", material.numbers_problem(post))

    def test_attach_locks_both_links_into_the_post(self):
        orig = material.pick
        try:
            material.pick = lambda s, taken, used=None: {"kind": "future", "key": "news:u", "title": UAE["title"],
                                                         "outlet": "Reuters", "link": UAE["link"], "published": "2026-11-28",
                                                         "kenya": {"title": KENYA_DC["title"], "outlet": "Business Daily",
                                                                   "link": KENYA_DC["link"], "published": "2026-10-20"}}
            ready, held = material.attach([dict(SLOT)])
        finally:
            material.pick = orig
        self.assertEqual(held, [])
        self.assertEqual(ready[0]["source"], "Reuters, 2026-11-28; Business Daily, 2026-10-20")
        self.assertEqual([x["link"] for x in ready[0]["source_links"]], [UAE["link"], KENYA_DC["link"]])


class Review29Nov(unittest.TestCase):
    """What the reviewer found in the first live drafts (TEAM.md, 29 Nov 18:00, C10)."""
    def test_a_kenya_side_is_dated_recent_and_used_once(self):
        old = dict(KENYA_DC, link="https://bd.test/old",
                   published=(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=300)).isoformat())
        undated = dict(KENYA_DC, link="https://bd.test/undated", published="")
        self.assertIsNone(material.kenya_side("Saudi Arabia to build 2GW data centre", lambda q: [old, undated]))
        self.assertIsNone(material.kenya_side("Saudi Arabia to build 2GW data centre", lambda q: [KENYA_DC],
                                              skip={KENYA_DC["link"]}))
        a = dict(UAE, title="Saudi Arabia to build 2GW data centre for AI", link="https://r.test/sa")
        b = dict(UAE, title="Japan's JERA to build data centers near power plants", link="https://r.test/jp")
        orig = material.pick
        got = []
        try:
            material.pick = lambda s, taken, used=None: got.append(orig(s, taken, used or {}, news=[a, b],
                                                                       search=lambda q: [KENYA_DC])) or got[-1]
            ready, held = material.attach([dict(SLOT), dict(SLOT, id="2026-w49-d3-sauti")])
        finally:
            material.pick = orig
        self.assertEqual([bool(m.get("kenya")) for m in got], [True, False])   # the second post asks instead

    def test_the_card_says_where_and_when_the_world_story_is_and_states_no_impact(self):
        orig = material.pick
        try:
            material.pick = lambda s, taken, used=None: {"kind": "future", "key": "news:j", "title": "Japan's JERA to "
                                                         "build data centers", "outlet": "Nikkei Asia", "link": "https://n.test/j",
                                                         "published": "2026-11-26", "kenya": None}
            ready, _ = material.attach([dict(SLOT)])
        finally:
            material.pick = orig
        self.assertEqual((ready[0]["where"], ready[0]["when"], ready[0]["impact"]), ("Japan", "26 Nov 2026", ""))
        self.assertTrue({"where", "when", "impact"} <= set(material.LOCKED))
        import guard
        post = {"id": "x", "template": "sauti", "message": "m", "side": "none", "tone": "explainer", "impact": "",
                "material": {"kind": "future", "title": "t"}}
        self.assertFalse(any("impact" in e for e in guard.check(post).errors))


class Pictures(unittest.TestCase):
    def test_the_photo_is_searched_by_the_world_reports_words_not_the_kenyan_sides(self):
        import posted
        title = "Starlink approved for launch of one million satellites into Earth orbit to create data centres in space"
        self.assertEqual(material.search_words(title), "Starlink approved launch one million satellites")
        post = {"material": {"kind": "future", "title": title}, "event_query": material.search_words(title),
                "line": "Starlink is approved to launch one million satellites.",
                "beats": ["Starlink is approved.", "Vodafone is also setting up data centres in Kenya.", "Will it matter?"]}
        self.assertEqual(posted.event_query(post), "Starlink approved launch one million satellites")
        self.assertIn("event_query", material.LOCKED)


class LaterLines(unittest.TestCase):
    """29 Nov: Monday's Reel showed an Optica shop under 'Vodafone ... data centres in Kenya' and a hooded hacker under
    'Data centres are ... computers': topic photos matched 'centre' and 'data' alone, and the AI look passed both."""
    def test_a_two_word_subject_needs_both_words(self):
        import posted
        from unittest import mock
        now = dt.datetime.now(dt.timezone.utc)
        items = [{"link": f"https://k/{i}", "title": t, "outlet": "Kenyans.co.ke", "when": now, "text": ""}
                 for i, t in enumerate(["Optica Opens New Branch in Syokimau at Diamond Biz Centre",
                                        "Experts Explain What Happens After Your Critical Data Has Been Breached",
                                        "Vodafone Group to set up data centres in Kenya"])]
        picked = []
        with mock.patch.object(posted, "feed_items", lambda: items), \
                mock.patch.object(posted, "_photo_of", lambda item, check=True: picked.append(item["title"]) or None):
            posted.find_topic({"id": "p", "photo_query": "modern data centre", "beats": ["a", "b", "c"]}, 2)
        self.assertEqual(picked, ["Vodafone Group to set up data centres in Kenya"])
        self.assertEqual(posted.subject_pairs("Kenyan fuel station pump Nairobi"), [])   # 'fuel' alone still counts

    def test_the_series_reel_takes_no_topic_photos(self):
        import photos
        import posted
        from unittest import mock
        post = {"id": "p", "beats": ["a", "b", "c"], "material": {"kind": "future", "title": "t"}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(photos, "news_photos_ok", lambda: True), \
                mock.patch.object(posted, "find_more", lambda *a, **k: []), \
                mock.patch.object(posted, "find_topic", lambda *a, **k: self.fail("topic photos on the series")):
            self.assertEqual(photos.extra_photos(post, {"kind": "posted", "url": "u"}, Path(d)), [])


class Plan(unittest.TestCase):
    def test_three_posts_a_week_clear_of_the_news_editions(self):
        posts = [p for p in pl._calendar_posts("2026-W49") if p.get("series") == "The World Is Building"]
        self.assertEqual([p["publish_at"][:16] for p in posts],
                         ["2026-11-30T17:30", "2026-12-02T16:45", "2026-12-05T14:00"])
        self.assertTrue(all(p["angle"] == "future" and p["template"] == "sauti" for p in posts))

    def test_the_feeds_are_series_material_from_newsrooms(self):
        self.assertIn("future", news.SERIES_TOPICS)
        self.assertTrue(news.newsroom("TechCabal") and news.newsroom("Reuters") and news.newsroom("CNBC"))
        self.assertFalse(news.newsroom("Some Blog"))


if __name__ == "__main__":
    unittest.main()
