import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sponsors  # noqa: E402
import pipeline as pl  # noqa: E402

DEAL = {"name": "Acme Coffee", "start": "2027-01-06", "end": "2027-02-02", "templates": ["kenya"],
        "line": "Proudly grown in Nyeri."}
KENYA = {"id": "2027-w02-d2-kenya", "template": "kenya", "series": "Kenya at its best",
         "publish_at": "2027-01-12T11:15:00+03:00", "caption": "Kenya's tea goes to 40 countries. #KenyaOnRecord"}
DAY = dt.date(2027, 1, 12)


def deals(*ds):
    return [dict(d, problems=sponsors.problems(d)) for d in ds]


class Rules(unittest.TestCase):
    def test_a_good_deal_has_no_problems(self):
        self.assertEqual(sponsors.problems(DEAL), [])

    def test_a_deal_can_never_reach_the_news(self):
        for t in ("sauti", "searching", "straight", "whosaid", "money", "promise"):
            self.assertTrue(sponsors.problems(dict(DEAL, templates=["kenya", t])), t)

    def test_bad_dates_names_and_links_are_caught(self):
        self.assertTrue(sponsors.problems(dict(DEAL, end="2027-01-01")))
        self.assertTrue(sponsors.problems(dict(DEAL, start="next week")))
        self.assertTrue(sponsors.problems(dict(DEAL, name="")))
        self.assertTrue(sponsors.problems(dict(DEAL, line="Order at acme.co.ke/now")))
        self.assertTrue(sponsors.problems(dict(DEAL, line="Follow @acme")))
        self.assertTrue(sponsors.problems(dict(DEAL, templates=[])))


class Apply(unittest.TestCase):
    def test_the_disclosure_opens_the_caption_inside_the_dates(self):
        out = sponsors.apply(KENYA["caption"], KENYA, deals(DEAL), DAY)
        self.assertTrue(out.startswith("Paid partnership with Acme Coffee. Proudly grown in Nyeri.\n\n"))
        self.assertTrue(out.endswith(KENYA["caption"]))

    def test_outside_the_dates_nothing_changes(self):
        self.assertEqual(sponsors.apply("x", KENYA, deals(DEAL), dt.date(2027, 2, 3)), "x")
        self.assertEqual(sponsors.apply("x", KENYA, deals(DEAL), dt.date(2027, 1, 5)), "x")

    def test_news_and_appeals_never_carry_a_sponsor_even_if_the_file_says_so(self):
        loose = dict(DEAL, templates=["kenya", "sauti", "searching"])   # a bad deal is dropped whole
        for post in (dict(KENYA, template="sauti", hot=True), dict(KENYA, template="searching"),
                     dict(KENYA, hot=True), dict(KENYA, angle="stalled")):
            self.assertEqual(sponsors.apply("x", post, deals(DEAL, loose), DAY), "x")

    def test_a_deal_with_a_problem_is_never_used(self):
        self.assertEqual(sponsors.apply("x", KENYA, deals(dict(DEAL, line="see acme.com/x")), DAY), "x")

    def test_applying_twice_adds_the_line_once(self):
        once = sponsors.apply("x", KENYA, deals(DEAL), DAY)
        self.assertEqual(sponsors.apply(once, KENYA, deals(DEAL), DAY), once)

    def test_a_missing_or_broken_file_means_no_deals(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sponsors.load(Path(d) / "none.json"), [])
            bad = Path(d) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(sponsors.load(bad), [])


class InTheCaption(unittest.TestCase):
    def _caption(self, policy: dict, deal_file: dict | None):
        with tempfile.TemporaryDirectory() as d:
            pol, spo = Path(d) / "policy.json", Path(d) / "sponsors.json"
            pol.write_text(json.dumps(policy), encoding="utf-8")
            if deal_file is not None:
                spo.write_text(json.dumps(deal_file), encoding="utf-8")
            with mock.patch.object(pl, "POLICY", pol), mock.patch.object(pl, "SPONSORS", spo):
                return pl.caption_for(dict(KENYA))

    def test_off_by_default(self):
        self.assertNotIn("Paid partnership", self._caption({}, {"deals": [DEAL]}))

    def test_on_with_a_deal(self):
        self.assertTrue(self._caption({"sponsors": True}, {"deals": [DEAL]}).startswith("Paid partnership with Acme"))

    def test_on_without_a_deal_file_changes_nothing(self):
        self.assertNotIn("Paid partnership", self._caption({"sponsors": True}, None))


if __name__ == "__main__":
    unittest.main()
