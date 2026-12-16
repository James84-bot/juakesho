import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mediakit as mk  # noqa: E402

ROWS = [
    {"at": "2026-11-08T06:37+03:00", "facebook": {"followers": 5}, "instagram": {"followers": 1053},
     "youtube": {"subscribers": 1, "views": 4126}},
    {"at": "2026-12-09T06:37+03:00", "facebook": {"followers": 6}, "instagram": {"followers": 1045},
     "youtube": {"subscribers": 20, "views": 24000}},
    {"at": "2026-12-16T08:28+03:00", "facebook": {"followers": 6}, "instagram": {"followers": 1043},
     "youtube": {"subscribers": 25, "views": 32831}},
]
LEARNED = {"all": [{"opening": "a", "reach": 10}, {"opening": "b", "reach": 20}, {"opening": "c", "reach": 90}],
           "youtube": [{"opening": "Ruto <b>mourned</b>", "views": 1009}, {"opening": "Derby", "views": 760},
                       {"opening": "x", "views": 17}]}


class Numbers(unittest.TestCase):
    def test_windows_use_real_readings_only(self):
        self.assertEqual(mk.youtube_views_in(ROWS, 7), 32831 - 24000)
        self.assertIsNone(mk.youtube_views_in(ROWS, 30))   # no reading near 30 days back: no figure, not a longer one
        self.assertEqual(mk.youtube_views_in(ROWS, 38), 32831 - 4126)
        self.assertIsNone(mk.youtube_views_in(ROWS, 60))   # never stretch a shorter record
        self.assertIsNone(mk.youtube_views_in(ROWS[:1], 7))

    def test_summary(self):
        s = mk.summary(ROWS, LEARNED)
        self.assertEqual(s["as_of"], "2026-12-16")
        self.assertEqual(s["instagram_followers"], 1043)
        self.assertEqual(s["youtube_subscribers"], 25)
        self.assertEqual(s["instagram_median_reach"], 20)
        self.assertEqual(s["youtube_median_views"], 760)
        self.assertEqual(s["top_youtube"][0]["views"], 1009)

    def test_weekly_views_skip_weeks_without_a_reading(self):
        weeks = mk.youtube_weekly(ROWS, 6)
        self.assertEqual(weeks[-1], ("2026-12-16", 32831 - 24000))
        self.assertEqual(len(weeks), 1)   # 8 Nov to 9 Dec has no readings: those weeks are left out, not shown as 0
        self.assertEqual(mk.youtube_weekly(ROWS[:1]), [])
        self.assertTrue(all(day <= "2026-12-16" for day, _ in weeks))

    def test_missing_data_says_not_measured(self):
        page = mk.render(mk.summary([], {}))
        self.assertIn("not measured", page)


class Page(unittest.TestCase):
    def test_writes_an_escaped_page_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "stats.jsonl").write_text("\n".join(json.dumps(r) for r in ROWS) + "\nnot json\n", encoding="utf-8")
            (d / "learnings.json").write_text(json.dumps(LEARNED), encoding="utf-8")
            mk.build(d / "stats.jsonl", d / "learnings.json", d / "out" / "index.html")
            page = (d / "out" / "index.html").read_text(encoding="utf-8")
        self.assertIn("1,043", page)
        self.assertIn("&lt;b&gt;mourned&lt;/b&gt;", page)
        self.assertNotIn("<b>mourned</b>", page)
        self.assertIn("never put a sponsor on news", page)


if __name__ == "__main__":
    unittest.main()
