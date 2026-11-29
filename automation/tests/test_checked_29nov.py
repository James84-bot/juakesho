"""29 Nov midday: an invented source, unscored posts replaced four times, and four posts out in six minutes.
No network: every model and Meta call is replaced."""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

for _k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY"):
    os.environ.pop(_k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import draft  # noqa: E402
import guard  # noqa: E402
import news  # noqa: E402
import pipeline as pl  # noqa: E402

EAT = dt.timezone(dt.timedelta(hours=3))
NOW = dt.datetime(2026, 11, 29, 13, 24, tzinfo=EAT)
PEOPLE_DAILY = {"outlet": "People Daily", "title": "Maraga revisits Nyandarua potato crisis, links farmers’ losses to corruption",
                "link": "https://news.google.com/rss/articles/pd-maraga", "published": "2026-11-27"}
INVENTED = {"outlet": "Auditor-General", "title": "Auditor-General report on Nyandarua potato losses",
            "link": "https://www.agc.go.ke/reports/2026-nyandarua-potato-losses.pdf", "published": "2026-11-20"}


def news_post(pid, **extra):
    return {"id": pid, "template": "sauti", "bg": "usiku", "lane": "everyone", "hot": True, "beat": "life",
            "publish_at": "2026-11-29T12:45:00+03:00", "status": "awaiting", "drafted_at": "2026-11-29T09:15:00+03:00",
            "message": f"Story {pid}", "beats": ["Indonesia and Kenya opened trade talks.", "Both want more trade.",
                                                 "What do you import most?"],
            "caption": "Kenya and Indonesia are talking trade.", "source": "Capital FM News, 2026-11-29",
            "guard": {"errors": [], "warnings": []}, "source_links": [{"outlet": "Capital FM News", "title": "Talks",
                                                                         "link": "https://n.test/1"}], **extra}


class Sources(unittest.TestCase):
    def test_a_report_the_writer_lists_must_be_one_we_collected(self):
        slot = {"id": "2026-w48-hot-1129-r4", "template": "sauti", "bg": "usiku", "lane": "everyone", "hot": True,
                "publish_at": "2026-11-29T12:45:00+03:00"}
        written = {"id": slot["id"], "template": "sauti", "line": "Former CJ Maraga blames *corruption* for losses.",
                   "beats": ["Maraga links potato losses to corruption.", "Potatoes rot in Nyandarua.",
                             "What did you pay for a kilo?"],
                   "source": "People Daily; Auditor-General", "source_links": [PEOPLE_DAILY, INVENTED]}
        with mock.patch.object(news, "refs", lambda *a, **k: {"n7": PEOPLE_DAILY}):
            got = draft._merge([slot], [written])[0]
        self.assertEqual([x["outlet"] for x in got["source_links"]], ["People Daily"])
        # and the source line that still names it fails the check, so the post is fixed before it goes anywhere
        self.assertIn("Auditor-General", guard.source_problem(got))

    def test_named_sources_need_a_report_a_web_address_or_an_act(self):
        links = [{"outlet": "Citizen Digital", "title": "x", "link": "https://c.test/1"}]
        self.assertEqual(guard.source_problem({"source": "Citizen Digital, 2026-11-19, Judiciary of Kenya (court.go.ke)",
                                               "source_links": links}), "")
        self.assertEqual(guard.source_problem({"source": "Citizen Digital; Finance Act, 2023", "source_links": links}), "")
        self.assertIn("county reports", guard.source_problem({"source": "Citizen Digital; county reports",
                                                              "source_links": links}))
        # where a rumour was seen is not what backs our facts
        self.assertEqual(guard.source_problem({"source": "Citizen Digital", "claim_source": "TikTok posts",
                                               "source_links": links}), "")

    def test_a_web_address_people_are_sent_to_must_open(self):
        post = {"template": "sauti", "action": "Read the trade pact details on investment.go.ke", "caption": "Talks.",
                "beats": ["a", "b", "c"]}
        with mock.patch.object(guard, "VERIFY_LINKS", True), \
                mock.patch.object(guard, "link_dead", lambda url: "kenyalaw.org" not in url):
            self.assertEqual(guard.dead_links(post), ["investment.go.ke"])
            self.assertEqual(guard.dead_links({**post, "action": "Read the Act on kenyalaw.org"}), [])
        self.assertEqual(guard.dead_links(post), [])   # off GitHub nothing is opened


class TempWeeks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [mock.patch.object(pl, "WEEKS", root / "weeks"), mock.patch.object(pl, "STATE", root / "state"),
                        mock.patch.object(pl, "now", lambda: NOW), mock.patch.object(pl, "_notify", lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def week(self, posts, label="2026-W48"):
        pl.save_week({"collection": label, "posts": posts, "scripts": {}})

    def posts(self, label="2026-W48"):
        return {p["id"]: p for p in pl.load_week(label)["posts"]}


class Unscored(TempWeeks):
    def test_a_post_the_editor_never_read_is_scored_in_the_next_run_not_replaced(self):
        self.week([news_post("2026-w48-hot-1129-r3")])
        drafts = []
        with mock.patch.object(pl, "draft", lambda *a, **k: drafts.append(1)):
            self.assertEqual(pl.retry_held_hot("2026-W48"), [])
        self.assertEqual(drafts, [])
        with mock.patch.object(draft, "critique", lambda posts: {p["id"]: {"avg": 7.6, "note": "Clear."} for p in posts}):
            self.assertEqual(pl.rescore(), ["2026-w48-hot-1129-r3 7.6"])
        p = self.posts()["2026-w48-hot-1129-r3"]
        self.assertEqual((p["critic"]["avg"], pl.auto_ok(p)), (7.6, ""))   # out by itself now
        self.assertEqual(pl.auto_approve(), ["2026-w48-hot-1129-r3 (11-29 12:45)"])

    def test_a_weak_score_holds_it_and_then_it_is_rewritten(self):
        self.week([news_post("2026-w48-hot-1129-r3")])
        with mock.patch.object(draft, "critique", lambda posts: {p["id"]: {"avg": 5.0, "note": "Generic."} for p in posts}):
            pl.rescore()
        p = self.posts()["2026-w48-hot-1129-r3"]
        self.assertTrue(p["guard"]["errors"][0].startswith("weak: editor scored 5.0/10"))
        with mock.patch.object(pl, "draft", lambda *a, **k: None):
            self.assertEqual(pl.retry_held_hot("2026-W48"), ["2026-w48-hot-1129-r4"])

    def test_the_editor_is_asked_again_only_so_many_times(self):
        self.week([news_post("2026-w48-hot-1129-r3", score_tries=pl.RESCORE_TRIES)])
        with mock.patch.object(draft, "critique", lambda posts: self.fail("asked again")):
            self.assertEqual(pl.rescore(), [])


class TheEditorsCall(unittest.TestCase):
    def test_the_call_is_the_post_as_read_and_fits_the_free_backups(self):
        post = news_post("2026-w48-hot-1129-r3", quotes=[{"text": "x" * 900, "context": "y" * 900}],
                         avoid=["a story"] * 5, photo_file="/home/runner/x.jpg", ig_id="1849")
        seen = {}

        def fake(system, user, max_tokens=12000, model=None):
            seen.update(user=user, max_tokens=max_tokens)
            return json.dumps({"scores": [{"id": post["id"], "hook": 7, "note": "ok"}]})
        with mock.patch.object(draft, "call_claude", fake), mock.patch.object(draft, "can_afford", lambda *a, **k: True):
            got = draft.critique([post])
        self.assertEqual(got[post["id"]]["avg"], 7.0)
        sent = json.loads(seen["user"])[0]
        self.assertNotIn("quotes", sent)
        self.assertNotIn("ig_id", sent)
        self.assertEqual(sent["reports"], ["Capital FM News: Talks"])
        self.assertLessEqual(seen["max_tokens"], 1100)

    def test_a_cut_off_free_reply_is_asked_once_more_with_room(self):
        budgets = []

        class Reply:
            def __init__(self, finish):
                self.body = json.dumps({"choices": [{"finish_reason": finish, "message": {"content": '{"ok": 1}'}}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.body

        def urlopen(req, timeout=0):
            budgets.append(json.loads(req.data)["max_tokens"])
            return Reply("length" if len(budgets) == 1 else "stop")
        b = {"name": "OpenRouter", "env": "OPENROUTER_API_KEY", "url": "https://o.test", "models": ["free"], "fits": None}
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(draft.urllib.request, "urlopen", urlopen):
            self.assertEqual(draft._backup(b, "s", "u", 1050), '{"ok": 1}')
        self.assertEqual(budgets, [1050, 3150])

    def test_a_reply_cut_off_every_time_says_so(self):
        class Cut:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}).encode()
        b = {"name": "OpenRouter", "env": "OPENROUTER_API_KEY", "url": "https://o.test", "models": ["free"], "fits": None}
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), \
                mock.patch.object(draft.urllib.request, "urlopen", lambda req, timeout=0: Cut()):
            with self.assertRaisesRegex(RuntimeError, "cut off"):
                draft._backup(b, "s", "u", 1050)


class Spacing(TempWeeks):
    def setUp(self):
        super().setUp()
        self.out = []
        for target, value in (("meta_ready", lambda: True), ("already_on_instagram", lambda p: None),
                              ("publish_instagram", lambda label, members: self.out.append(members[0]["id"]) or "ig"),
                              ("_facebook_or_later", lambda label, members: None), ("post_receipts", lambda *a: None),
                              ("share_story", lambda *a: None), ("share_facebook_story", lambda *a: None),
                              ("record_evidence", lambda *a: None), ("_youtube_short", lambda *a: None),
                              ("_tiktok_post", lambda *a: True), ("retry_pending", lambda *a, **k: False)):
            p = mock.patch.object(pl, target, value)
            p.start()
            self.patches.append(p)

    def approved(self, pid, **extra):
        return news_post(pid, status="approved", **extra)

    def test_posts_due_together_go_out_an_hour_apart(self):
        self.week([self.approved(f"2026-w48-hot-1129{r}") for r in ("", "-r2", "-r3", "-r4")])
        pl.publish()
        self.assertEqual(self.out, ["2026-w48-hot-1129"])
        by = self.posts()
        self.assertEqual([by[f"2026-w48-hot-1129{r}"]["publish_at"][11:16] for r in ("-r2", "-r3", "-r4")],
                         ["14:24", "15:24", "16:24"])
        self.assertEqual(by["2026-w48-hot-1129-r2"]["slot_at"], "2026-11-29T12:45:00+03:00")

    def test_breaking_news_and_stories_are_never_held(self):
        self.week([self.approved("2026-w48-hot-1129"), self.approved("2026-w48-hot-1129b1310", breaking={"title": "x"}),
                   self.approved("2026-w48-searching-1129", size="story")])
        pl.publish()
        self.assertEqual(self.out, ["2026-w48-hot-1129", "2026-w48-hot-1129b1310", "2026-w48-searching-1129"])

    def test_a_spaced_post_keeps_clear_of_the_next_slot_and_of_the_night(self):
        self.assertEqual(pl.spaced_time(dt.datetime(2026, 11, 29, 20, 30, tzinfo=EAT)),
                         dt.datetime(2026, 11, 30, 7, 0, tzinfo=EAT))
        self.assertEqual(pl.spaced_time(dt.datetime(2026, 11, 29, 14, 0, tzinfo=EAT)),
                         dt.datetime(2026, 11, 29, 15, 0, tzinfo=EAT))
        self.assertEqual(pl.spaced_time(dt.datetime(2026, 11, 29, 14, 0, 40, tzinfo=EAT)),
                         dt.datetime(2026, 11, 29, 15, 1, tzinfo=EAT))   # a full hour, never 40 seconds inside it
        afternoon = [{"publish_at": "2026-11-29T15:30:00+03:00", "status": "approved"}]
        self.assertEqual(pl.spaced_time(dt.datetime(2026, 11, 29, 14, 0, tzinfo=EAT), afternoon),
                         dt.datetime(2026, 11, 29, 16, 30, tzinfo=EAT))   # an hour clear of the 15:30 edition


if __name__ == "__main__":
    unittest.main()
