"""Tests for the autopilot: planning, approvals, publishing rules and the content guard.
Run: python -m unittest discover -s tests -v   (no network, no credentials needed)"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

for _k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY"):   # AI keys never reach the tests: no real calls, no spend
    os.environ.pop(_k, None)
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import posted as _posted  # noqa: E402
_posted._live_items = lambda: []                  # tests never read live news feeds
_posted.ARCHIVE = Path("/nonexistent/feed_photos.json")   # ...nor the bot's real archive

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import guard  # noqa: E402
import pipeline as pl  # noqa: E402

REAL_PREFLIGHT = pl.preflight  # captured before any test stubs it


USE_PAGE_TOKEN = pl.use_page_token   # the real one; TempWeeks stubs it


class TempWeeks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(pl, "WEEKS", root / "weeks"),
            mock.patch.object(pl, "STATE", root / "state"),
            mock.patch.dict(os.environ, {
                "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42", "META_ACCESS_TOKEN": "m",
                "META_PAGE_ID": "page", "META_IG_USER_ID": "ig", "PUBLIC_BASE_URL": "https://x.test/repo/"}),
            mock.patch.object(pl.time, "sleep", lambda s: None),
            mock.patch.object(pl, "preflight", lambda url, kind: None),  # real check covered in ReelPublishTests
            mock.patch.object(pl, "use_page_token", lambda: False),       # main() would ask Graph; tested on its own
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def week(self, posts, label="2026-W41"):
        data = {"collection": label, "posts": posts, "scripts": {}}
        pl.save_week(data)
        return data


class PlanTests(TempWeeks):
    def test_dates_times_and_carousel(self):
        data = pl.plan("2026-W41")
        first = data["posts"][0]
        monday = json.loads((HERE / "calendar.json").read_text(encoding="utf-8"))["slots"][0]["time"]
        self.assertEqual(first["publish_at"], f"2026-10-05T{monday}:00+03:00")  # Monday 5 Oct 2026, EAT
        cal = json.loads((HERE / "calendar.json").read_text(encoding="utf-8"))["slots"]
        expected = sum(1 + s["carousel"]["slides"] for s in cal if s.get("carousel"))
        self.assertEqual(len([p for p in data["posts"] if p.get("group")]), expected)  # cover + slides per carousel
        self.assertEqual(len(data["posts"]), len(cal) - len([s for s in cal if s.get("carousel")]) + expected)
        self.assertEqual(len({p["id"] for p in data["posts"]}), len(data["posts"]))  # unique ids

    def test_plan_is_idempotent(self):
        a = pl.plan("2026-W41")
        a["posts"][0]["status"] = "approved"
        pl.save_week(a)
        b = pl.plan("2026-W41")
        self.assertEqual(b["posts"][0]["status"], "approved")


class HotPostTests(TempWeeks):
    def test_no_news_post_is_planned_for_the_night(self):
        late = dt.datetime(2026, 10, 14, 20, 15, tzinfo=pl.EAT)   # an hour's lead would land at 21:15
        with mock.patch.object(pl, "now", lambda: late):
            self.assertIsNone(pl.hot_slot(mock=True, evening=True))   # nothing free before 21:00: skipped, not at midnight

    def test_a_busy_evening_moves_the_edition_earlier_instead_of_dropping_it(self):
        t = dt.datetime(2026, 10, 14, 12, 0, tzinfo=pl.EAT)
        busy = [{"publish_at": f"2026-10-14T{h}:{m}:00+03:00", "status": "approved"}
                for h, m in (("18", "30"), ("19", "30"), ("20", "30"))]
        with mock.patch.object(pl, "now", lambda: t):
            got = pl._earlier_slot(dt.datetime(2026, 10, 14, 19, 30, tzinfo=pl.EAT), busy)
        self.assertIsNotNone(got)
        self.assertTrue(7 <= got.hour < pl.QUIET_FROM)
        for p in busy:
            self.assertGreaterEqual(abs(got - dt.datetime.fromisoformat(p["publish_at"])), dt.timedelta(minutes=45))

    def test_afternoon_edition_goes_out_at_half_past_three(self):
        noon = dt.datetime(2026, 10, 13, 14, 10, tzinfo=pl.EAT)   # the 14:10 run: written 80 minutes before it goes out
        with mock.patch.object(pl, "now", lambda: noon):
            label = pl.hot_slot(mock=True, edition="afternoon")
            post = pl.load_week(label)["posts"][-1]
            self.assertEqual((post["id"], post["beat"]), ("2026-w42-hot-1013a", "sport"))
            self.assertEqual(post["publish_at"], "2026-10-13T15:30:00+03:00")
            self.assertIsNone(pl.hot_slot(mock=True, edition="afternoon"))   # never twice

    def test_cards_stay_open_four_hours(self):
        self.assertEqual(pl.EXPIRE_AFTER, dt.timedelta(hours=4))

    def test_one_hot_post_a_day_with_time_to_approve(self):
        morning = dt.datetime(2026, 10, 13, 11, 25, tzinfo=pl.EAT)
        with mock.patch.object(pl, "now", lambda: morning):
            label = pl.hot_slot(mock=True)
            self.assertEqual(label, "2026-W42")
            post = pl.load_week(label)["posts"][-1]
            self.assertEqual((post["id"], post["template"], post["status"], post["hot"]), ("2026-w42-hot-1013", "sauti", "planned", True))
            self.assertEqual(post["publish_at"], "2026-10-13T12:45:00+03:00")   # lunchtime edition
            self.assertIsNone(pl.hot_slot(mock=True))   # never twice the same edition
        afternoon = dt.datetime(2026, 10, 13, 18, 10, tzinfo=pl.EAT)
        with mock.patch.object(pl, "now", lambda: afternoon):
            data = pl.load_week("2026-W42")
            data["posts"][-1]["message"] = "Parliament extends the fuel VAT relief by 90 days."
            pl.save_week(data)
            pl.hot_slot(mock=True, evening=True)
            post = pl.load_week("2026-W42")["posts"][-1]
            self.assertEqual(post["id"], "2026-w42-hot-1013e")
            self.assertEqual(post["publish_at"], "2026-10-13T19:30:00+03:00")
            self.assertEqual(post["avoid"], ["Parliament extends the fuel VAT relief by 90 days."])   # a different story
            self.assertIsNone(pl.hot_slot(mock=True, evening=True))
        late = dt.datetime(2026, 10, 14, 17, 0, tzinfo=pl.EAT)
        with mock.patch.object(pl, "now", lambda: late):
            pl.hot_slot(mock=True)
            post = pl.load_week("2026-W42")["posts"][-1]
            # an hour's lead, and 90 minutes clear of the evening edition's 19:30, held for it until it is planned
            self.assertEqual(post["publish_at"], "2026-10-14T18:00:00+03:00")


class BreakingTests(TempWeeks):
    ITEMS = [  # real headlines, 16-17 Oct 2026
        {"title": "IG Kanja wins police recruitment battle as court limits NPSC", "outlet": "The Star, Kenya",
         "link": "https://s.test/1", "published": "2026-10-17T08:00:00+00:00"},
        {"title": "Court of Appeal upholds ruling barring NPSC from recruiting police constables", "outlet": "Daily Nation",
         "link": "https://s.test/2", "published": "2026-10-17T08:30:00+00:00"},
        {"title": "Court bars NPSC from police recruitment, hands IG Kanja win", "outlet": "Tuko News",
         "link": "https://s.test/3", "published": "2026-10-17T09:10:00+00:00"},
        {"title": "Ruto signs 2 tax bills into law", "outlet": "Tuko News", "link": "https://s.test/4",
         "published": "2026-10-17T09:00:00+00:00"}]

    def test_a_story_several_newsrooms_report_at_once_is_breaking(self):
        import news
        now = dt.datetime(2026, 10, 17, 10, 0, tzinfo=dt.timezone.utc)
        got = news.breaking(self.ITEMS, now=now)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["outlets"], ["Daily Nation", "The Star, Kenya", "Tuko News"])
        self.assertEqual(news.breaking(self.ITEMS, now=now + dt.timedelta(hours=5)), [])   # old news is not breaking

    def test_breaking_post_is_planned_once_and_never_twice_on_one_story(self):
        import news
        eat = dt.datetime(2026, 10, 17, 13, 0, tzinfo=pl.EAT)
        clusters = news.breaking(self.ITEMS, now=eat)
        with mock.patch.object(pl, "now", lambda: eat), mock.patch.object(news, "breaking", lambda: clusters):
            self.assertEqual(pl.hot_slot(edition="breaking"), "2026-W42")
            post = pl.load_week("2026-W42")["posts"][-1]
            self.assertTrue(post["breaking"]["title"])
            self.assertEqual(len(post["source_links"]), 3)
            self.assertEqual(post["publish_at"], "2026-10-17T13:20:00+03:00")   # out as soon as it is approved
            self.assertIsNone(pl.hot_slot(edition="breaking"))                  # the same story is covered
            self.assertIn("BREAKING", pl._preview_text(post))   # the card says so at the top


class ReachTests(unittest.TestCase):
    def test_crosspost_package_has_tiktok_shorts_and_whatsapp(self):
        post = {"id": "p", "reel": True, "caption": "KRA uncovers fraud. #KenyansAreAsking",
                "beats": ["KRA uncovers a *Sh4bn* VAT fraud run through fake invoices.", "b c d e.", "f g h i."],
                "source": "Nation, 2026-10-16", "message": "m"}
        text = pl.crosspost_text(post)
        for part in ("TikTok", "YouTube Shorts", "WhatsApp", "#KenyaOnRecord",
                     "KRA uncovers a Sh4bn VAT fraud run through fake invoices. #Shorts"):
            self.assertIn(part, text)
        self.assertNotIn("#KenyansAreAsking", text)   # the old tag is replaced
        cap = pl.caption_for(dict(post, hot=True))
        self.assertNotIn("Send us your video", cap)   # no boilerplate under every news post
        self.assertTrue(cap.rstrip().endswith("#KenyaOnRecord"))   # hashtags stay last
        self.assertLess(len(text), 4096)
        self.assertNotIn("TikTok", pl.crosspost_text(dict(post, reel=False)))   # an image post: WhatsApp only
        long = dict(post, caption="x " * 3000)
        self.assertLess(len(pl.crosspost_text(long)), 4096)

    def test_receipts_comment_and_whatsapp_text(self):
        post = {"claim_source": "Capital FM, 12 Oct 2026 (link)", "source": "Auditor-General report 2025; Capital FM",
                "beats": ["*Sh304bn.* Idle.", "59% never used.", "14 projects waiting.", "Ask your MP."], "message": "m"}
        c = pl.receipts_comment(post)
        self.assertTrue(c.startswith("Sources:"))   # plain words, no slang
        self.assertIn("Auditor-General", c)
        self.assertIsNone(pl.receipts_comment({"source": "Rehearsal sample: not real data"}))
        w = pl.whatsapp_text(post)
        self.assertTrue(w.startswith("Sh304bn. Idle. 59% never used. 14 projects waiting."))
        self.assertIn("Source: Auditor-General report 2025", w)


class ApprovalTests(TempWeeks):
    def test_group_decision_applies_to_all_slides(self):
        data = {"posts": [{"id": "c", "group": "g", "status": "awaiting"},
                          {"id": "c-1", "group": "g", "status": "awaiting"},
                          {"id": "x", "status": "awaiting"}]}
        changed = pl.apply_decision(data, "g", True)
        self.assertEqual(changed, ["c", "c-1"])
        self.assertEqual(data["posts"][2]["status"], "awaiting")

    def test_collect_only_trusts_owner_chat(self):
        self.week([{"id": "p1", "status": "awaiting", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "p2", "status": "awaiting", "publish_at": "2026-10-05T07:15:00+03:00"}])
        updates = {"ok": True, "result": [
            {"update_id": 10, "callback_query": {"id": "a", "data": "a|2026-W41|p1", "message": {"chat": {"id": 42}}}},
            {"update_id": 11, "callback_query": {"id": "b", "data": "a|2026-W41|p2", "message": {"chat": {"id": 999}}}},
        ]}
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            calls.append(url.rsplit("/", 1)[-1])
            return updates if url.endswith("getUpdates") else {"ok": True}

        with mock.patch.object(pl, "http", fake):
            pl.collect()
        posts = {p["id"]: p["status"] for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(posts, {"p1": "approved", "p2": "awaiting"})
        self.assertEqual((pl.STATE / "telegram_offset.txt").read_text(), "12")

    def test_collect_routes_comment_taps(self):
        import engage
        engage.save(pl.STATE, {"seen": ["17"], "pending": {"17": {"platform": "ig", "reply": "Asante", "post_id": "a",
                                                                    "action": "reply"}}})
        updates = {"ok": True, "result": [
            {"update_id": 20, "callback_query": {"id": "a", "data": "c|r|17", "message": {"chat": {"id": 42}}}}]}
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            calls.append((url.rsplit("/", 1)[-1].split("?")[0], fields))
            return updates if url.endswith("getUpdates") else {"ok": True, "id": "r1"}

        with mock.patch.object(pl, "http", fake):
            pl.collect()
        self.assertIn(("answerCallbackQuery", {"callback_query_id": "a", "text": "replied"}), calls)
        self.assertEqual(engage.load(pl.STATE)["pending"], {})

    def test_remake_replans_the_rest_of_the_week_from_the_calendar(self):
        self.week([{"id": "p1", "status": "awaiting", "template": "hack", "publish_at": "2026-10-07T07:30:00+03:00"},
                   {"id": "p2", "status": "approved", "template": "sauti", "publish_at": "2026-10-08T18:30:00+03:00"},
                   {"id": "h", "hot": True, "status": "awaiting", "publish_at": "2026-10-05T18:30:00+03:00"}])
        with mock.patch.object(pl, "now", lambda: dt.datetime(2026, 10, 6, 20, 0, tzinfo=pl.EAT)):   # Tuesday evening
            ids = pl.remake("2026-W41")
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertIn("p2", posts)
        self.assertIn("h", posts)
        self.assertNotIn("p1", posts)   # an undecided old post is dropped, its old card now matches nothing
        days = sorted({posts[i]["publish_at"][:10] for i in ids})
        self.assertTrue(all(d >= "2026-10-07" for d in days))   # nothing planned in the past
        self.assertNotIn("2026-10-08", days)                    # the approved post's day is not doubled
        self.assertTrue(all(i.endswith("-r2") for i in ids))
        self.assertTrue(all(posts[i]["status"] == "planned" for i in ids))
        self.assertEqual(pl.apply_decision(pl.load_week("2026-W41"), "p1", True), [])
        self.assertEqual(pl._next_rev("p1-r2"), "p1-r3")

    def test_renew_redrafts_approved_posts_that_have_not_gone_out(self):
        self.week([{"id": "a1", "status": "approved", "template": "promise", "publish_at": "2026-10-08T18:30:00+03:00"},
                   {"id": "pub", "status": "published", "template": "sauti", "publish_at": "2026-10-05T07:30:00+03:00"}])
        with mock.patch.object(pl, "now", lambda: dt.datetime(2026, 10, 3, 10, 0, tzinfo=pl.EAT)):   # the Saturday before
            ids = pl.remake("2026-W41", replace_approved=True)
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertNotIn("a1", posts)                  # comes back as a new draft for approval
        self.assertIn("pub", posts)                    # what already went out is never touched
        self.assertTrue(ids and all(posts[i]["status"] == "planned" for i in ids))
        self.assertEqual(pl.apply_decision(pl.load_week("2026-W41"), "a1", True), [])   # the old card is dead
        self.assertTrue(any(posts[i]["template"] == "kenya" for i in ids))   # the new calendar's showcase slots

    def test_rephoto_keeps_words_new_ids_whole_carousel(self):
        self.week([{"id": "p1", "status": "awaiting", "line": "kept", "photo_query": "x", "photo_file": "f", "photo_credit": "c",
                    "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "p2", "status": "approved", "photo_query": "x", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "c-1", "group": "c", "status": "awaiting", "photo_query": "y", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "c-2", "group": "c", "status": "awaiting", "publish_at": "2026-10-05T07:15:00+03:00"}])
        pl.rephoto("2026-W41")
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(set(posts), {"p1-r2", "p2", "c-1-r2", "c-2-r2"})
        self.assertEqual(posts["p1-r2"]["line"], "kept")
        self.assertNotIn("photo_file", posts["p1-r2"])
        self.assertEqual({posts["c-1-r2"]["group"], posts["c-2-r2"]["group"]}, {"c-r2"})
        self.assertEqual(posts["p1-r2"]["status"], "drafted")

    def test_rephoto_one_post_even_approved_never_published(self):
        self.week([{"id": "h1", "status": "approved", "auto": True, "decided_at": "x", "tg_msg": 5, "photo_query": "x",
                    "photo_file": "f", "extra_photos": ["g"], "shot_info": [{}], "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "h2", "status": "approved", "photo_query": "x", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "h3", "status": "published", "photo_query": "x", "publish_at": "2026-10-05T07:15:00+03:00"}])
        self.assertEqual(pl.rephoto("2026-W41", only="h1"), ["h1-r2"])
        self.assertEqual(pl.rephoto("2026-W41", only="h3"), [])   # what went out is never made again
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(set(posts), {"h1-r2", "h2", "h3"})       # the other approved post is left alone
        for k in ("auto", "decided_at", "tg_msg", "photo_file", "extra_photos", "shot_info"):
            self.assertNotIn(k, posts["h1-r2"])                   # approved again only after the new render
        self.assertEqual(posts["h1-r2"]["status"], "drafted")

    def test_send_reels_only_waiting_videos(self):
        self.week([{"id": "v1", "status": "awaiting", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "v2", "status": "approved", "publish_at": "2026-10-05T07:15:00+03:00"},
                   {"id": "v3", "status": "awaiting", "publish_at": "2026-10-05T07:15:00+03:00"}])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pl, "EXPORTS", Path(d)):
            (Path(d) / "2026-W41").mkdir()
            for i in ("v1", "v2"):
                (Path(d) / "2026-W41" / f"{i}.mp4").write_bytes(b"x")
            self.assertEqual(pl.send_reels("2026-W41", dry_run=True), 1)

    def test_collect_queues_a_clip_from_the_owner_only(self):
        import tazama
        updates = {"ok": True, "result": [
            {"update_id": 30, "message": {"message_id": 1, "chat": {"id": 42}, "caption": "ruhusa @kevo254 DM\nMCA road",
                                          "video": {"file_id": "F1", "file_size": 1000, "duration": 20}}},
            {"update_id": 31, "message": {"message_id": 2, "chat": {"id": 999}, "caption": "yangu",
                                          "video": {"file_id": "F2", "file_size": 1000}}}]}
        sent = []

        def fake(method, url, fields=None, files=None, timeout=60):
            sent.append(url.rsplit("/", 1)[-1])
            return updates if url.endswith("getUpdates") else {"ok": True}
        with mock.patch.object(tazama, "STATE_FILE", pl.STATE / "clips.json"), mock.patch.object(pl, "http", fake):
            pl.collect()
            clips = tazama.load()["clips"]
        self.assertEqual([c["file_id"] for c in clips], ["F1"])
        self.assertIn("sendMessage", sent)


class PublishTests(TempWeeks):
    @property
    def PAST(self):  # due an hour ago: on time, so it should publish
        return (pl.now() - dt.timedelta(hours=1)).isoformat()

    def run_publish(self, posts, fail=False):
        self.week(posts)
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            calls.append((url.split("/v26.0/")[-1], dict(fields or {})))
            if fail:
                raise RuntimeError("boom")
            return {"id": f"id{len(calls)}", "ok": True}

        with mock.patch.object(pl, "http", fake):
            pl.publish()
        return calls, pl.load_week("2026-W41")["posts"]

    def test_single_post_goes_to_instagram_and_facebook(self):
        calls, posts = self.run_publish([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "Hi"}])
        paths = [c[0] for c in calls if "graph" not in c[0]]
        self.assertIn("ig/media", paths)
        self.assertIn("ig/media_publish", paths)
        self.assertIn("page/photos", paths)
        media = next(f for p, f in calls if p == "ig/media")
        self.assertEqual(media["image_url"], "https://x.test/repo/exports/2026-W41/p.jpg")
        self.assertEqual(posts[0]["status"], "published")

    def test_not_due_is_not_published(self):
        future = (pl.now() + dt.timedelta(days=2)).isoformat()
        calls, posts = self.run_publish([{"id": "p", "status": "approved", "publish_at": future}])
        self.assertEqual([c for c in calls if "graph" in c[0] or "/" in c[0]], [])
        self.assertEqual(posts[0]["status"], "approved")

    def test_carousel_waits_for_every_slide(self):
        calls, posts = self.run_publish([
            {"id": "c", "group": "g", "status": "approved", "publish_at": self.PAST},
            {"id": "c-1", "group": "g", "n": 1, "status": "awaiting", "publish_at": self.PAST}])
        self.assertEqual(calls, [])

    def test_carousel_publishes_as_one_post(self):
        calls, posts = self.run_publish([
            {"id": "c", "group": "g", "status": "approved", "publish_at": self.PAST, "caption": "Swipe"},
            {"id": "c-1", "group": "g", "n": 1, "status": "approved", "publish_at": self.PAST},
            {"id": "c-2", "group": "g", "n": 2, "status": "approved", "publish_at": self.PAST}])
        ig_media = [f for p, f in calls if p == "ig/media"]
        self.assertEqual(sum(1 for f in ig_media if f.get("is_carousel_item") == "true"), 3)
        self.assertTrue(any(f.get("media_type") == "CAROUSEL" for f in ig_media))
        self.assertTrue(any(p == "page/feed" for p, _ in calls))
        self.assertTrue(all(p["status"] == "published" for p in posts))

    def test_story_goes_to_both_stories_rows_and_never_the_feed(self):
        calls, _ = self.run_publish([{"id": "s", "size": "story", "status": "approved", "publish_at": self.PAST}])
        self.assertTrue(any(f.get("media_type") == "STORIES" for p, f in calls if p == "ig/media"))
        self.assertTrue(any(p == "page/photo_stories" for p, _ in calls))        # Facebook Story
        feed = [f for p, f in calls if p == "page/photos" and f.get("published") != "false"]
        self.assertFalse(feed)                                                    # but no Facebook feed photo

    def test_failure_is_recorded_and_retries_stop(self):
        post = {"id": "p", "status": "approved", "publish_at": self.PAST}
        _, posts = self.run_publish([post], fail=True)
        self.assertEqual(posts[0]["status"], "publish_failed")
        self.assertEqual(posts[0]["attempts"], 1)
        _, posts = self.run_publish([{**posts[0], "attempts": 3}], fail=True)
        self.assertEqual(posts[0]["attempts"], 3)  # no 4th attempt

    def run_with(self, posts, refuse):
        """publish() with Graph calls whose path contains `refuse` failing like Facebook did on 22 Nov."""
        self.week(posts)
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            path = url.split("/v26.0/")[-1]
            calls.append((path, dict(fields or {})))
            if refuse and refuse in path:
                raise RuntimeError('400: {"error":{"message":"(#100) No permission to publish the video"}}')
            return {"id": f"id{len(calls)}", "ok": True}

        with mock.patch.object(pl, "http", fake):
            pl.publish()
        return calls, pl.load_week("2026-W41")["posts"]

    def test_a_facebook_refusal_leaves_the_post_out_and_facebook_for_later(self):
        calls, posts = self.run_with([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "Hi"}],
                                     refuse="page/photos")
        self.assertEqual(posts[0]["status"], "published")
        self.assertTrue(posts[0]["ig_id"])
        self.assertNotIn("fb_id", posts[0])
        self.assertEqual(posts[0]["fb_pending"]["tries"], 1)
        self.assertIn("No permission", posts[0]["fb_pending"]["error"])
        self.assertTrue(any(c[0] == "ig/media" and c[1].get("media_type") == "STORIES" for c in calls))  # the rest went on
        self.assertEqual(sum("sendMessage" in c[0] and "refused" in c[1].get("text", "") for c in calls), 1)

    def test_facebook_is_caught_up_on_the_next_run_and_nothing_is_posted_twice(self):
        first = {"id": "p", "status": "published", "publish_at": self.PAST, "published_at": self.PAST, "ig_id": "ig1",
                 "caption": "Hi", "fb_pending": {"tries": 1, "error": "x"}}
        calls, posts = self.run_with([first], refuse=None)
        self.assertEqual(posts[0]["fb_id"], f"id{[c[0] for c in calls].index('page/photos') + 1}")
        self.assertNotIn("fb_pending", posts[0])
        self.assertFalse(any(c[0] == "ig/media" for c in calls))
        calls, posts = self.run_with(posts, refuse=None)                    # done: nothing more happens
        self.assertFalse(any(c[0].startswith("page/") or c[0].startswith("ig/") for c in calls))

    def test_facebook_gives_up_after_its_tries_and_says_so_once(self):
        stuck = {"id": "p", "status": "published", "publish_at": self.PAST, "published_at": self.PAST, "ig_id": "ig1",
                 "fb_pending": {"tries": pl.FB_RETRIES - 1, "error": "x"}}
        calls, posts = self.run_with([stuck], refuse="page/photos")
        self.assertEqual(posts[0]["fb_pending"]["tries"], pl.FB_RETRIES)
        calls, posts = self.run_with(posts, refuse="page/photos")
        self.assertFalse(any(c[0] == "page/photos" for c in calls))            # too soon after the last try
        posts[0]["fb_pending"]["at"] = (pl.now() - pl.FB_GAP).isoformat()
        calls, posts = self.run_with(posts, refuse="page/photos")
        self.assertTrue(posts[0]["fb_pending"]["gave_up"])
        self.assertFalse(any(c[0] == "page/photos" for c in calls))
        calls, posts = self.run_with(posts, refuse="page/photos")
        self.assertEqual(calls, [])

    def test_facebook_waits_between_tries_while_youtube_still_goes(self):
        post = {"id": "p", "status": "published", "publish_at": self.PAST, "published_at": self.PAST, "ig_id": "ig1",
                "fb_pending": {"tries": 1, "error": "x", "at": pl.now().isoformat()}, "yt_pending": True}
        sent = []
        with mock.patch.object(pl, "_youtube_short", lambda label, p: sent.append(p["id"])):
            calls, posts = self.run_with([post], refuse=None)
        self.assertFalse(any(c[0] == "page/photos" for c in calls))
        self.assertEqual((sent, posts[0]["fb_pending"]["tries"]), (["p"], 1))

    def test_a_short_never_attempted_is_sent_once(self):
        post = {"id": "p", "status": "published", "publish_at": self.PAST, "published_at": self.PAST, "ig_id": "ig1",
                "fb_id": "fb1", "yt_pending": True}
        sent = []
        with mock.patch.object(pl, "_youtube_short", lambda label, p: sent.append(p["id"])):
            _, posts = self.run_with([post], refuse=None)
            _, posts = self.run_with(posts, refuse=None)
        self.assertEqual(sent, ["p"])
        self.assertNotIn("yt_pending", posts[0])

    def test_a_user_token_is_swapped_for_the_pages_own_and_masked(self):
        seen = []

        def fake(method, url, fields=None, files=None, timeout=60):
            seen.append(url)
            return {"id": "user-1"} if "/me?" in url else {"access_token": "PAGE-TOKEN", "id": "page"}
        out = io.StringIO()
        with mock.patch.object(pl, "http", fake), mock.patch.object(pl, "log", lambda m: None), \
                mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "USER-TOKEN", "META_PAGE_ID": "page", "GITHUB_ACTIONS": "true"}), \
                contextlib.redirect_stdout(out):
            self.assertTrue(USE_PAGE_TOKEN())
            self.assertEqual(os.environ["META_ACCESS_TOKEN"], "PAGE-TOKEN")
        self.assertIn("/page?fields=access_token", seen[1])
        self.assertIn("::add-mask::PAGE-TOKEN", out.getvalue())
        pl.STORED_TOKEN["kind"] = ""

    def test_a_page_token_or_a_failed_lookup_keeps_the_stored_token(self):
        for answer in ({"access_token": "SAME"}, {"id": "page"}, RuntimeError("400")):
            def fake(method, url, fields=None, files=None, timeout=60, answer=answer):
                if isinstance(answer, Exception):
                    raise answer
                return answer
            with mock.patch.object(pl, "http", fake), mock.patch.object(pl, "log", lambda m: None), \
                    mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "SAME", "META_PAGE_ID": "page"}):
                self.assertFalse(USE_PAGE_TOKEN())
                self.assertEqual(os.environ["META_ACCESS_TOKEN"], "SAME")

    def test_a_page_token_is_known_by_its_own_id_and_never_swapped(self):
        # 26 Nov: the new never-expiring Page token was called a user token, because the Page returned a fresh string
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            calls.append(url.split("?")[0].rsplit("/", 1)[-1])
            return {"id": "page"} if "/me?" in url else {"access_token": "OTHER"}
        try:
            with mock.patch.object(pl, "http", fake), mock.patch.object(pl, "log", lambda m: None), \
                    mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "PAGETOKEN", "META_PAGE_ID": "page"}):
                self.assertFalse(USE_PAGE_TOKEN())
                self.assertEqual(os.environ["META_ACCESS_TOKEN"], "PAGETOKEN")
            self.assertEqual((calls, pl.STORED_TOKEN.get("kind")), (["me"], "page"))
        finally:
            pl.STORED_TOKEN.pop("kind", None)

    def test_a_dead_token_makes_posts_wait_instead_of_failing(self):
        def fake(method, url, fields=None, files=None, timeout=60):
            raise RuntimeError('GET https://graph.facebook.com/v26.0/*** → 400: {"error":{"message":"Error validating '
                               'access token: Session has expired on Sunday, 22-Nov-26 05:00:00 PST. The current time is'
                               ' Sunday","type":"OAuthException","code":190}}')
        self.week([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "Hi"}])
        told = []
        try:
            with mock.patch.object(pl, "http", fake), mock.patch.object(pl, "log", lambda m: None):
                self.assertFalse(USE_PAGE_TOKEN())
                self.assertFalse(pl.meta_ready())
            with mock.patch.object(pl, "_notify", told.append), mock.patch.object(pl, "log", lambda m: None):
                pl.publish()
                pl.publish()
            post = pl.load_week("2026-W41")["posts"][0]
            self.assertEqual((post["status"], post.get("attempts")), ("approved", None))   # nothing used up
            self.assertEqual(len(told), 1)                                                  # told once
            self.assertIn("Session has expired on Sunday, 22-Nov-26 05:00:00 PST", told[0])
            self.assertFalse(pl.meta_check(dry_run=True))
        finally:
            pl.STORED_TOKEN.pop("dead", None)

    def test_a_youtube_catch_up_does_not_wait_for_meta(self):
        post = {"id": "p", "status": "published", "publish_at": self.PAST, "published_at": self.PAST, "ig_id": "ig1",
                "fb_pending": {"tries": 1, "error": "x"}, "yt_pending": True}
        self.week([post])
        sent = []
        try:
            pl.STORED_TOKEN["dead"] = "expired"
            with mock.patch.object(pl, "_youtube_short", lambda label, p: sent.append(p["id"])), \
                    mock.patch.object(pl, "_facebook_or_later", mock.Mock(side_effect=AssertionError("no Meta call"))), \
                    mock.patch.object(pl, "_notify", lambda m: None), mock.patch.object(pl, "log", lambda m: None):
                pl.publish()
        finally:
            pl.STORED_TOKEN.pop("dead", None)
        self.assertEqual(sent, ["p"])
        self.assertEqual(pl.load_week("2026-W41")["posts"][0]["fb_pending"]["tries"], 1)

    def test_a_reel_goes_to_youtube_and_tiktok_on_time_while_meta_is_down_and_never_twice(self):
        # 23 Nov: the token died and a day of approved Reels went nowhere, YouTube included
        self.week([{"id": "r", "status": "approved", "publish_at": self.PAST, "caption": "Hi", "reel": True},
                   {"id": "s", "status": "approved", "publish_at": self.PAST, "caption": "Hi", "size": "story"}])
        yt, tt = [], []
        # like the real ones, these do nothing for a post that is not a Reel
        hooks = lambda: (mock.patch.object(pl, "_youtube_short", lambda label, p: p.get("reel") and (yt.append(p["id"]), p.update(yt_id="Y"))),
                         mock.patch.object(pl, "_tiktok_post", lambda label, p: p.get("reel") and tt.append(p["id"]) or False),
                         mock.patch.object(pl, "_tiktok_package", lambda label, p: p.get("reel") and tt.append("pkg")),
                         mock.patch.object(pl, "_notify", lambda m: None), mock.patch.object(pl, "log", lambda m: None))
        try:
            pl.STORED_TOKEN["dead"] = "expired"
            with hooks()[0], hooks()[1], hooks()[2], hooks()[3], hooks()[4]:
                pl.publish()
                pl.publish()                                       # the next tick sends nothing again
        finally:
            pl.STORED_TOKEN.pop("dead", None)
        self.assertEqual((yt, tt), (["r"], ["r", "pkg"]))          # the Story waits: it is Instagram's alone
        r = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual((r["status"], r["yt_id"]), ("approved", "Y"))   # still waiting for Instagram
        calls = []

        def fake(method, url, fields=None, files=None, timeout=60):
            calls.append(url.split("/v26.0/")[-1].split("?")[0])
            return {"status_code": "FINISHED"} if method == "GET" else {"id": f"id{len(calls)}", "ok": True}
        with hooks()[0], hooks()[1], hooks()[2], hooks()[3], hooks()[4], mock.patch.object(pl, "http", fake), \
                mock.patch.object(pl, "already_on_instagram", lambda post: None):
            pl.publish()                                           # the token is back
        self.assertEqual(pl.load_week("2026-W41")["posts"][0].get("last_error"), None)
        self.assertIn("ig/media_publish", calls)
        self.assertEqual(pl.load_week("2026-W41")["posts"][0]["status"], "published")
        self.assertEqual((yt, tt), (["r"], ["r", "pkg"]))          # YouTube and TikTok are not sent twice

    def test_a_post_held_by_an_old_warning_is_checked_with_todays_rules(self):
        beats = ["KRA just waived *Sh64bn* in tax penalties for nearly one million people.",
                 "The amnesty covered penalties and interest on tax owed up to 2023.",
                 "Have you checked your iTax portal to see your new balance?"]
        old = ["closer: the last line is a slogan or states no action for the viewer: end on the one thing they can do"]
        p = {"id": "h", "template": "sauti", "reel": True, "hot": True, "beats": beats, "status": "awaiting",
             "source_links": [{"title": "KRA waives Sh64bn", "link": "https://k/1"}], "guard": {"errors": [], "warnings": old}}
        with mock.patch.object(pl, "log", lambda m: None):
            self.assertTrue(pl._recheck_warnings(p))
            self.assertNotIn("closer", " ".join(p["guard"]["warnings"]))
            weak = {**p, "guard": {"errors": ["weak: editor scored 6/10"], "warnings": old}}
            self.assertFalse(pl._recheck_warnings(weak))                   # the editor's verdict stands
            self.assertEqual(weak["guard"]["errors"], ["weak: editor scored 6/10"])

    def test_metacheck_says_when_the_token_cannot_post(self):
        def fake_get(path, fields):
            if path == "debug_token":
                return {"data": {"type": "USER", "scopes": ["instagram_basic", "instagram_content_publish", "pages_show_list"]}}
            return {"name": "Kenya on Record", "username": "kenyaonrecord", "instagram_business_account": {"id": "ig"}}
        with mock.patch.object(pl, "graph_get", fake_get), mock.patch.object(pl, "log", lambda m: None), \
                mock.patch.dict(os.environ, {"META_IG_USER_ID": "ig", "GITHUB_ACTIONS": ""}):
            self.assertFalse(pl.meta_check(dry_run=True))
        good = {"data": {"type": "PAGE", "scopes": list(pl.META_SCOPES)}}
        with mock.patch.object(pl, "graph_get", lambda path, f: good if path == "debug_token" else
                               {"instagram_business_account": {"id": "ig"}, "data": []}), \
                mock.patch.object(pl, "log", lambda m: None), mock.patch.dict(os.environ, {"META_IG_USER_ID": "ig", "GITHUB_ACTIONS": ""}):
            self.assertTrue(pl.meta_check(dry_run=True))

    def test_waits_quietly_until_instagram_is_connected(self):
        no_meta = {"META_ACCESS_TOKEN": "", "META_PAGE_ID": "", "META_IG_USER_ID": ""}
        with mock.patch.dict(os.environ, no_meta):
            calls, posts = self.run_publish([{"id": "p", "status": "approved", "publish_at": self.PAST}])
            self.assertEqual(posts[0]["status"], "approved")      # not failed, retries not used
            self.assertNotIn("attempts", posts[0])
            self.assertEqual(sum("sendMessage" in c[0] for c in calls), 1)   # owner told...
            self.assertFalse(any("/media" in c[0] for c in calls))
            calls, posts = self.run_publish(posts)
            self.assertEqual(calls, [])                                       # ...only once
        # Now connected (keys from setUp): it publishes, and the notice flag is cleared
        calls, posts = self.run_publish(posts)
        self.assertEqual(posts[0]["status"], "published")
        self.assertFalse((pl.STATE / "meta_missing_notified.txt").exists())

    def test_stale_post_is_missed_not_dumped(self):
        old = (pl.now() - dt.timedelta(hours=40)).isoformat()
        calls, posts = self.run_publish([{"id": "p", "status": "approved", "publish_at": old}])
        self.assertEqual(posts[0]["status"], "missed")
        self.assertFalse(any("/media" in c[0] for c in calls))


class LearnTests(TempWeeks):
    def test_reel_watch_time_is_learned_and_a_refusal_costs_nothing(self):
        self.week([{"id": "r1", "status": "published", "ig_id": "1", "reel": True, "template": "sauti",
                    "beats": ["KRA uncovers *Sh4bn* VAT fraud.", "b", "c"]},
                   {"id": "r2", "status": "published", "ig_id": "2", "reel": True, "template": "money", "beats": ["x", "y", "z"]}])

        def http(method, url, *a, **k):
            if "ig_reels_avg_watch_time" in url:
                if "/2/" in url:
                    raise RuntimeError("(#100) metric not supported")
                return {"data": [{"name": "ig_reels_avg_watch_time", "values": [{"value": 4300}]}]}
            return {"data": [{"name": "reach", "values": [{"value": 100}]}, {"name": "likes", "values": [{"value": 5}]}]}
        with mock.patch.object(pl, "http", http):
            out = pl.learn()
        rows = {r["id"]: r for r in out["all"]}
        self.assertEqual(rows["r1"]["avg_watch_s"], 4.3)
        self.assertEqual(rows["r1"]["opening"], "KRA uncovers Sh4bn VAT fraud.")
        self.assertNotIn("avg_watch_s", rows["r2"])
        self.assertEqual(rows["r2"]["reach"], 100)   # the main numbers survive the refused metric


class YouTubeDescriptionTests(unittest.TestCase):
    def test_short_description_says_where_to_subscribe(self):
        import types
        sent = {}
        fake = types.SimpleNamespace(ready=lambda: True,
                                     upload=lambda video, title, desc: sent.update(desc=desc) or {"id": "x", "privacy": "public"})
        post = {"id": "p", "reel": True, "beats": ["A fact."], "caption": "Cap #KenyaOnRecord"}
        with mock.patch.dict(sys.modules, {"youtube": fake}), mock.patch.object(pl, "_notify"):
            pl._youtube_short("2026-W45", post)
        self.assertIn("Subscribe to Kenya on Record", sent["desc"])
        self.assertTrue(sent["desc"].startswith("Cap"))


class LearnYouTubeTests(TempWeeks):
    def test_views_per_short_most_viewed_first_and_a_refusal_costs_nothing(self):
        import types
        self.week([{"id": "a", "status": "published", "yt_id": "ya", "template": "sauti", "beats": ["Small one."]},
                   {"id": "b", "status": "published", "yt_id": "yb", "template": "sauti", "beats": ["Big *one*."]},
                   {"id": "c", "status": "published", "template": "sauti"}])
        fake = types.SimpleNamespace(ready=lambda: True, stats=lambda ids: {"ya": {"views": 5, "likes": 0, "comments": 0},
                                                                          "yb": {"views": 900, "likes": 4, "comments": 1}})
        with mock.patch.dict(sys.modules, {"youtube": fake}):
            rows = pl.learn_youtube()
        self.assertEqual([r["id"] for r in rows], ["b", "a"])
        self.assertEqual(rows[0]["opening"], "Big one.")

        def refuse(ids):
            raise RuntimeError("quota")
        fake.stats = refuse
        with mock.patch.dict(sys.modules, {"youtube": fake}):
            self.assertEqual(pl.learn_youtube(), [])

    def test_no_youtube_keys_means_no_youtube_numbers(self):
        import types
        self.week([{"id": "a", "status": "published", "yt_id": "ya", "template": "sauti"}])
        with mock.patch.dict(sys.modules, {"youtube": types.SimpleNamespace(ready=lambda: False)}):
            self.assertEqual(pl.learn_youtube(), [])


class TvClipWorkTests(TempWeeks):
    def run_work(self, payload, photo=True):
        import photos
        import tazama
        import video
        made, sent = [], []

        def attach(posts, out):
            for p in posts:
                if photo:
                    p["photo_file"] = "/x/p.jpg"
        with mock.patch.object(tazama, "download", lambda *a: None), \
             mock.patch.object(tazama, "probe", lambda ff, src: {"duration": 120.0, "w": 1280, "h": 720, "audio": True}), \
             mock.patch.object(tazama, "transcribe", lambda src: [{"start": 30.0, "end": 36.0, "text": "sugar prices fall"}]), \
             mock.patch.object(pl, "cut_footage", lambda ff, src, a, b, out: True), \
             mock.patch.object(photos, "attach", attach), \
             mock.patch.object(video, "make_reels", lambda posts, out: made.append((dict(posts[0]), out))), \
             mock.patch.object(pl, "qa_sheets", lambda posts: None), \
             mock.patch.object(pl, "tg", lambda *a, **k: sent.append(a)), \
             mock.patch.object(pl, "need", lambda *k: {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
             mock.patch.object(pl, "same_event", lambda post, title: (title != "other", "")), \
             mock.patch.object(pl, "policy_on", lambda key: key == "station_footage" and self.footage_on):
            note = pl.tvclip_work(payload)
        return note, made, sent

    footage_on = True   # these tests exercise the path for when the owner allows station footage again

    def test_with_station_footage_switched_off_a_clip_is_deleted_and_never_used(self):
        self.week_with()
        self.footage_on = False
        note, made, sent = self.run_work({"post": "p", "file_id": "f", "channel": "Citizen TV", "title": "same",
                                          "message_id": 7})
        self.assertIn("switched off", note)
        self.assertEqual(made, [])                                   # no Reel made with it
        self.assertTrue(any(a and a[0] == "deleteMessage" for a in sent))   # the raw clip leaves the chat

    def test_footage_of_another_event_is_never_used(self):
        self.week_with()
        note, made, sent = self.run_work({"post": "p", "file_id": "F", "channel": "KTN", "title": "other", "message_id": 7})
        self.assertTrue(note.startswith("p: KTN's clip is not the same event"))
        self.assertEqual(made, [])
        self.assertEqual(sent[0][:1], ("deleteMessage",))   # the raw clip leaves the chat
        self.assertNotIn("tv_clip_used", pl.load_week("2026-W41")["posts"][0])

    def test_the_event_check_says_no_on_any_doubt(self):
        import draft
        with mock.patch.object(draft, "call_claude", lambda *a, **k: '{"same": true, "why": "both about the levy ruling"}'):
            self.assertEqual(pl.same_event({"message": "m"}, "Court suspends housing levy"), (True, "both about the levy ruling"))
        with mock.patch.object(draft, "call_claude", lambda *a, **k: '{"same": "maybe"}'):
            self.assertFalse(pl.same_event({"message": "m"}, "t")[0])
        with mock.patch.object(draft, "call_claude", side_effect=RuntimeError("down")):
            self.assertFalse(pl.same_event({"message": "m"}, "t")[0])
        self.assertFalse(pl.same_event({"message": "m"}, "")[0])

    def week_with(self):
        self.week([{"id": "p", "status": "approved", "publish_at": "2026-11-08T12:45:00+03:00", "template": "sauti",
                    "beats": ["Sugar just got *Sh32* cheaper.", "Factories milled 56.7% more.", "Has your shop dropped it?"],
                    "message": "Sugar is Sh32 cheaper.", "photo_query": "sugar"},
                   {"id": "q", "status": "published", "beats": ["a", "b", "c"], "publish_at": "2026-11-07T12:45:00+03:00"}])

    def test_the_footage_fills_the_screen_after_the_news_photo_and_nothing_else_changes(self):
        self.week_with()
        note, made, _ = self.run_work({"post": "p", "file_id": "F", "channel": "Citizen TV", "url": "https://youtu.be/x"})
        self.assertEqual(note, "p: Citizen TV footage 30.0-38.0s added")
        reel, out = made[0]
        self.assertEqual((reel["broll_label"], reel.get("video_file")), ("Footage: Citizen TV", None))
        self.assertTrue(reel["broll_file"].endswith("p-tv.mp4"))
        p = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual((p["status"], p["template"], p["tv_clip_used"]["window"]), ("approved", "sauti", [30.0, 38.0]))
        self.assertIn("📺 Clip: Citizen TV", pl.receipts_comment({**p, "source": "Capital FM, 2026-11-07"}))
        self.assertEqual(self.run_work({"post": "q", "file_id": "F"})[0], "q: published, left as it is")

    def test_without_a_photo_to_open_the_reel_a_station_clip_is_not_used(self):
        self.week_with()
        note, made, _ = self.run_work({"post": "p", "file_id": "F", "channel": "NTV Kenya"}, photo=False)
        self.assertEqual(note, "p: no photo of the story to open the Reel with, NTV Kenya's clip not used")
        self.assertEqual(made, [])
        self.assertNotIn("tv_clip_used", pl.load_week("2026-W41")["posts"][0])

    def test_a_station_clip_is_marked_so_the_composer_cuts_its_graphics(self):
        self.week_with()
        _, made, _ = self.run_work({"post": "p", "file_id": "F", "channel": "Citizen TV"})
        self.assertEqual(made[0][0]["footage_from"], "tv")

    def test_a_sample_on_a_published_post_is_sent_and_changes_nothing(self):
        import draft
        self.week_with()
        with mock.patch.object(draft, "rewrite_script", lambda p: None):
            note, made, sent = self.run_work({"post": "q", "file_id": "F", "channel": "NTV Kenya", "sample": True})
        self.assertEqual(note, "q: sample with NTV Kenya footage 2.0-10.0s sent")
        self.assertEqual((made[0][0]["id"], made[0][1]), ("q-tvsample", pl.SAMPLES))
        self.assertEqual(sent[0][0], "sendVideo")
        self.assertNotIn("tv_clip_used", pl.load_week("2026-W41")["posts"][1])   # the real post is untouched


class EditionTimeTests(TempWeeks):
    """A late edition must not take a later edition's time (22 Nov: the evening edition was skipped)."""

    def test_a_late_midday_post_keeps_off_the_evening_editions_time(self):
        at = dt.datetime(2026, 11, 22, 13, 3, tzinfo=pl.EAT)
        self.week([{"id": "2026-w41-hot-1122a", "status": "awaiting", "hot": True, "publish_at": "2026-11-22T15:32:00+03:00"},
                   {"id": "x-poll", "status": "approved", "publish_at": "2026-11-22T18:00:00+03:00"}])
        with mock.patch.object(pl, "now", lambda: at):
            posts = pl.load_week("2026-W41")["posts"]
            held = pl._reserved(posts, at.date(), "2026-W41", "midday")
            self.assertIn(dt.datetime(2026, 11, 22, 19, 30, tzinfo=pl.EAT), held)       # the evening's, not yet planned
            self.assertNotIn(dt.datetime(2026, 11, 22, 15, 30, tzinfo=pl.EAT), held)    # the afternoon's is planned
            when = pl._clear_of(at + pl.HOT["min_lead"], posts, also=held)
            if when.hour >= pl.QUIET_FROM:
                when = pl._earlier_slot(dt.datetime(2026, 11, 22, 12, 45, tzinfo=pl.EAT), posts, also=held)
        self.assertGreaterEqual(abs(when - dt.datetime(2026, 11, 22, 19, 30, tzinfo=pl.EAT)), dt.timedelta(minutes=45))
        self.assertLess(when.hour, pl.QUIET_FROM)
        # what happened on the day, without the hold: the evening's time was taken
        with mock.patch.object(pl, "now", lambda: at):
            unheld = pl._clear_of(at + pl.HOT["min_lead"], posts)
        self.assertLess(abs(unheld - dt.datetime(2026, 11, 22, 19, 30, tzinfo=pl.EAT)), dt.timedelta(minutes=45))


class PictureBackupTests(unittest.TestCase):
    """After Gemini's free quota, a free model that can see still checks pictures (22 Nov: none could)."""

    def setUp(self):
        import draft
        self.d = draft
        draft._SEE_MODELS.clear()
        self.addCleanup(draft._SEE_MODELS.clear)

    def test_openrouter_free_models_that_take_images_are_found_and_used(self):
        listed = {"data": [{"id": "x/text-only:free", "architecture": {"input_modalities": ["text"]}},
                           {"id": "y/vision:free", "architecture": {"input_modalities": ["text", "image"]}},
                           {"id": "z/vision-paid", "architecture": {"input_modalities": ["image"]}}]}
        sent = []

        class R:
            def __init__(self, body):
                self.body = body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps(self.body).encode()

        def opener(req, timeout=30):
            if req.get_method() == "GET":
                return R(listed if "openrouter" in req.full_url else {"data": []})
            sent.append(json.loads(req.data))
            return R({"choices": [{"message": {"content": "Red"}}]})
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k", "GROQ_API_KEY": "g", "MISTRAL_API_KEY": ""}), \
                mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(self.d.see_models(self.d.FREE_BACKUPS[2]), ["y/vision:free"])
            self.assertEqual(self.d.look_backup("QUJD", "What colour?"), "Red")
        self.assertEqual(sent[0]["model"], "y/vision:free")
        self.assertEqual(sent[0]["messages"][0]["content"][1]["image_url"]["url"], "data:image/jpeg;base64,QUJD")

    def test_no_backup_that_can_see_says_so(self):
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "", "GROQ_API_KEY": "", "MISTRAL_API_KEY": ""}):
            self.assertIsNone(self.d.look_backup("QUJD", "What colour?"))


class ExtractJsonTests(unittest.TestCase):
    def test_the_first_whole_object_wins_whatever_comes_after(self):
        import draft
        self.assertEqual(draft.extract_json('{"posts": [{"id": "a"}]}\n{"note": "second"}'), {"posts": [{"id": "a"}]})
        self.assertEqual(draft.extract_json('Here you go:\n```json\n{"a": 1,}\n```\nDone {ok}'), {"a": 1})
        self.assertEqual(draft.extract_json('{bad} then {"a": "\u201cquoted\u201d"}'), {"a": "\u201cquoted\u201d"})
        with self.assertRaises(ValueError):
            draft.extract_json("no json here")


class TvClipQueueTests(TempWeeks):
    """Clips your computer sends wait as files in state/tvclips until a tvclipwork run makes their Reel."""
    AT = dt.datetime(2026, 11, 22, 10, 0, tzinfo=dt.timezone.utc)

    def queue(self, post="2026-w41-p", at=None, **extra):
        import tvclip_queue
        path = tvclip_queue.add({"post": post, "file_id": "BAACAgQAAxkDAAIB", "message_id": 9, **extra},
                                now=at or self.AT, folder=pl.STATE / "tvclips")
        return path

    def work(self, behave, now=None):
        dropped = []
        with mock.patch.object(pl, "tvclip_work", behave), mock.patch.object(pl, "_drop_raw", dropped.append):
            notes = pl.tvclip_queue_work(now=now or self.AT + dt.timedelta(minutes=5))
        return notes, dropped

    def test_a_clip_is_made_once_then_its_file_goes(self):
        path = self.queue()
        notes, _ = self.work(lambda e: f"{e['post']}: Citizen TV footage 30.0-38.0s added")
        self.assertEqual(notes, ["2026-w41-p: Citizen TV footage 30.0-38.0s added"])
        self.assertFalse(path.exists())

    def test_a_clip_whose_run_errors_waits_for_another_then_gives_up(self):
        import tvclip_queue

        def boom(entry):
            raise RuntimeError("Telegram file not found")
        path = self.queue()
        for n in range(1, tvclip_queue.MAX_TRIES):
            notes, dropped = self.work(boom)
            self.assertIn(f"try {n} of {tvclip_queue.MAX_TRIES}", notes[0])
            self.assertEqual(json.loads(path.read_text())["tries"], n)   # kept: the listener starts another run
            self.assertEqual(dropped, [])
        notes, dropped = self.work(boom)
        self.assertFalse(path.exists())
        self.assertEqual(len(dropped), 1)                                 # the raw clip leaves the chat

    def test_a_clip_that_came_in_too_long_ago_is_dropped_unused(self):
        path = self.queue(at=self.AT - dt.timedelta(hours=13))
        ran = []
        notes, dropped = self.work(lambda e: ran.append(e) or "made")
        self.assertEqual(ran, [])
        self.assertIn("too old", notes[0])
        self.assertFalse(path.exists())
        self.assertEqual(dropped[0]["message_id"], 9)

    def test_an_unreadable_file_is_dropped_and_the_rest_still_run(self):
        bad = pl.STATE / "tvclips" / "20261122T000000-x.json"
        self.queue()
        bad.write_text("{not json")
        notes, _ = self.work(lambda e: f"{e['post']}: done")
        self.assertIn("unreadable", notes[0])
        self.assertEqual(notes[1], "2026-w41-p: done")
        self.assertEqual(list((pl.STATE / "tvclips").glob("*.json")), [])

    def test_nothing_waiting_is_quiet(self):
        self.assertEqual(self.work(lambda e: "made")[0], [])

    def test_a_clip_for_a_post_that_went_out_leaves_the_chat(self):
        self.week([{"id": "p", "status": "published", "beats": ["a", "b", "c"], "publish_at": "2026-11-08T12:45:00+03:00"}])
        sent = []
        with mock.patch.object(pl, "policy_on", lambda key: True), mock.patch.object(pl, "tg", lambda *a, **k: sent.append(a)), \
                mock.patch.object(pl, "need", lambda *k: {"TELEGRAM_CHAT_ID": "1"}):
            note = pl.tvclip_work({"post": "p", "file_id": "F", "message_id": 7})
        self.assertEqual(note, "p: published, left as it is")
        self.assertEqual(sent[0][0], "deleteMessage")


class SampleTests(TempWeeks):
    def test_samples_are_the_newest_published_reels_as_clean_copies(self):
        base = {"status": "published", "reel": True, "template": "sauti", "ig_id": "1", "yt_id": "y",
                "photo_file": "/old/runner/p.jpg", "photo_kind": "posted"}
        self.week([{**base, "id": "a", "publish_at": "2026-11-05T12:45:00+03:00", "beats": ["One.", "Two."]},
                   {**base, "id": "b", "publish_at": "2026-11-07T15:40:00+03:00", "caption": "Capital FM News reports: Sugar is cheaper.",
                    "beats": ["Capital FM News reports: Sugar is Sh32 cheaper.", "Two."]},
                   {**base, "id": "c", "publish_at": "2026-11-06T12:45:00+03:00", "beats": ["One."], "template": "tazama"},
                   {**base, "id": "d", "publish_at": "2026-11-07T19:00:00+03:00", "beats": ["One."], "status": "approved"}])
        got = pl.sample_posts(2)
        self.assertEqual([q["id"] for q in got], ["b-sample", "a-sample"])   # newest first, published Reels only
        self.assertFalse(any(k in got[0] for k in ("ig_id", "yt_id", "photo_file", "photo_kind", "status")))
        self.assertEqual(got[0]["beats"][0], "Sugar is Sh32 cheaper.")         # today's rules: no outlet opener
        self.assertEqual(got[0]["caption"], "Sugar is cheaper.")
        self.assertEqual(pl.load_week("2026-W41")["posts"][1]["id"], "b")         # the week itself is untouched


class LearnScheduleTests(unittest.TestCase):
    def test_learns_weekly_and_with_the_morning_news_run_only(self):
        import argparse
        ns = lambda command, **k: argparse.Namespace(**{"command": command, "mock": False, "dry_run": False,
                                                       "morning": False, **k})
        with mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "t"}):
            self.assertTrue(pl._learn_now(ns("week")))
            self.assertTrue(pl._learn_now(ns("hot", morning=True)))
            self.assertFalse(pl._learn_now(ns("hot")))                       # midday, afternoon, evening, breaking
            self.assertFalse(pl._learn_now(ns("hot", morning=True, dry_run=True)))
            self.assertFalse(pl._learn_now(ns("tick")))
        with mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": ""}):
            self.assertFalse(pl._learn_now(ns("hot", morning=True)))


class LearnScoreTests(TempWeeks):
    def run_learn(self, posts, reach_likes):
        self.week(posts)

        def http(method, url, *a, **k):
            if "ig_reels_avg_watch_time" in url:
                return {"data": []}
            r, l = reach_likes[url.split("/")[-2]]
            return {"data": [{"name": "reach", "values": [{"value": r}]}, {"name": "likes", "values": [{"value": l}]},
                             {"name": "comments", "values": [{"value": 1}]}]}
        with mock.patch.object(pl, "http", http):
            return pl.learn()

    def test_our_sources_comment_is_not_an_audience_comment(self):
        out = self.run_learn([{"id": "a", "status": "published", "ig_id": "1", "template": "sauti", "source": "PesaCheck, 30 Oct 2026"}],
                             {"1": (500, 0)})
        self.assertEqual(out["all"][0]["comments"], 0)
        self.assertEqual(out["all"][0]["score"], 0)

    def test_a_tiny_reach_cannot_outrank_a_real_one(self):
        out = self.run_learn([{"id": "small", "status": "published", "ig_id": "1", "template": "sauti", "source": "PesaCheck, 30 Oct 2026"},
                              {"id": "big", "status": "published", "ig_id": "2", "template": "sauti", "source": "PesaCheck, 30 Oct 2026"}],
                             {"1": (4, 1), "2": (400, 3)})
        self.assertEqual(out["top"][0]["id"], "big")

    def test_posts_under_a_day_old_are_left_out(self):
        fresh = (pl.now() - dt.timedelta(hours=5)).isoformat()
        out = self.run_learn([{"id": "new", "status": "published", "ig_id": "1", "template": "sauti", "publish_at": fresh}],
                             {"1": (9, 1)})
        self.assertEqual(out["all"], [])


class PruneTests(TempWeeks):
    def test_old_weeks_are_pruned_whatever_their_status(self):
        exports = Path(self.tmp.name) / "exports"
        with mock.patch.object(pl, "EXPORTS", exports):
            old = (pl.now() - dt.timedelta(weeks=7)).isoformat()
            recent = (pl.now() - dt.timedelta(days=3)).isoformat()
            self.week([{"id": "a", "status": "awaiting", "publish_at": old},
                       {"id": "b", "status": "missed", "publish_at": old}], label="2026-W30")
            self.week([{"id": "c", "status": "awaiting", "publish_at": recent}], label="2026-W39")
            for w in ("2026-W30", "2026-W39"):
                (exports / w).mkdir(parents=True)
                (exports / w / "x.png").write_bytes(b"x")
            self.assertEqual(pl.prune(), ["2026-W30"])
            self.assertFalse((exports / "2026-W30").exists())
            self.assertTrue((exports / "2026-W39" / "x.png").exists())


class RepairTests(unittest.TestCase):
    def test_repair_retries_until_the_post_passes(self):
        import draft
        slot = {"id": "2026-w40-d5-spotlight", "template": "spotlight", "bg": "usiku", "lane": "creator"}
        good = {"id": "2026-w40-d5-spotlight", "template": "spotlight", "kind": "Startup", "name": "Ushahidi", "country": "Kenya",
                "what": "Open-source crowdmapping born in Nairobi, used worldwide.",
                "why": "Proof that African tech can serve the whole world.",
                "cta": "Follow their story.", "source": "ushahidi.com/about",
                "caption": "Put Us On: Ushahidi. Share this with a comrade.\n\n#PutUsOn"}
        long = {**good, "cta": "Follow their story and see how far this build scales."}  # 53 chars
        replies = iter([json.dumps({"posts": [long]}), "no json here", json.dumps({"posts": [good]})])
        posts = draft._merge([slot], [long])
        reports = guard.check_all(posts)
        self.assertFalse(reports[0].ok)
        with mock.patch.object(draft, "call_claude", lambda system, user: next(replies)), \
                mock.patch.object(draft, "build_prompt", lambda *a: ("sys", "user")):
            posts, reports = draft.repair("2026-W40", [slot], {}, posts, reports)
        self.assertTrue(reports[0].ok, reports[0].errors)
        self.assertEqual(posts[0]["cta"], "Follow their story.")


class RedoTests(TempWeeks):
    def test_redo_resets_only_held_posts_and_whole_carousels(self):
        when = "2026-10-01T19:30:00+03:00"
        self.week([
            {"id": "a", "template": "hack", "bg": "usiku", "lane": "campus", "publish_at": when, "status": "awaiting", "title": "keep"},
            {"id": "b", "template": "spotlight", "bg": "usiku", "lane": "creator", "publish_at": when,
             "status": "needs_human", "cta": "x" * 53, "guard": {"errors": ["'cta' is 53 chars (max 50)"]}},
            {"id": "c", "template": "cover", "bg": "usiku", "lane": "all", "publish_at": when, "status": "awaiting", "group": "c"},
            {"id": "c-1", "template": "kesho", "bg": "usiku", "lane": "all", "publish_at": when, "status": "needs_human",
             "group": "c", "n": 1, "total": 1}], label="2026-W40")
        with mock.patch.object(pl, "tg", lambda *a, **k: {"ok": True}):
            note = pl.held_summary(pl.load_week("2026-W40"))
            self.assertIn("53 chars", note)
            with mock.patch.object(pl, "draft", lambda label, mock=False, **kw: None), \
                    mock.patch.object(pl, "render_week", lambda label: None), \
                    mock.patch.object(pl, "ask", lambda label, dry_run=False: None), \
                    mock.patch.object(pl, "current_week_label", lambda: "2026-W41"), \
                    mock.patch("news.collect", lambda: {"items": [], "series": [], "errors": {}}), \
                    mock.patch("trends.collect", lambda: {"safe": [], "dropped": [], "errors": {}}), \
                    mock.patch("radar.collect", lambda: {"x": [], "videos": [], "errors": {}}):
                pl.main(["redo"])   # finds W40 by itself, although "next week" is W41
        posts = {p["id"]: p for p in pl.load_week("2026-W40")["posts"]}
        self.assertEqual(posts["a"]["status"], "awaiting")      # untouched, still in your Telegram
        self.assertEqual(posts["a"]["title"], "keep")
        self.assertEqual(posts["b"], {"id": "b", "template": "spotlight", "bg": "usiku", "lane": "creator",
                                      "publish_at": when, "status": "planned", "version": 1})   # old content and errors cleared
        self.assertEqual(posts["c"]["status"], "planned")       # whole carousel redone together
        self.assertEqual(posts["c-1"]["n"], 1)


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class QualitySystemTests(unittest.TestCase):
    """Symbols, Set It Straight, photos, budget: the rules that keep quality high and spend flat."""

    def base_straight(self, **kw):
        post = {"id": "2026-w41-d2-straight", "template": "straight", "bg": "usiku", "symbol": "magnifier",
                "claim": "Africa is one country.", "who": "a viral post", "claim_source": "Viral X post, May 2026 (link)",
                "verdict": "false", "truth": "54 countries.", "proof": ["UN lists 54 African member states.", "Over 2,000 languages."],
                "pride": "One continent. 54 flags.", "source": "un.org member states",
                "caption": "Set It Straight. Send this to a friend.\n\n#KenyaOnRecord"}
        post.update(kw)
        return post

    def test_symbols_are_validated(self):
        self.assertTrue(guard.check(self.base_straight()).ok)
        r = guard.check(self.base_straight(symbol="dragon"))
        self.assertTrue(any("unknown symbol" in e for e in r.errors))

    def test_set_it_straight_needs_claim_source_and_never_attacks_people(self):
        self.assertTrue(any("claim_source" in e for e in guard.check(self.base_straight(claim_source="")).errors))
        r = guard.check(self.base_straight(pride="She is a liar and a fraud."))
        self.assertTrue(any("not the person" in e for e in r.errors))
        r = guard.check(self.base_straight(pride="The governor is a thief."))
        self.assertTrue(any("not the person" in e for e in r.errors))
        r = guard.check(self.base_straight(verdict="lies"))
        self.assertFalse(r.ok)

    def test_quoted_insults_are_still_blocked(self):
        r = guard.check(self.base_straight(claim="Kenyans are stupid and lazy people."))
        self.assertTrue(any("not clean" in e for e in r.errors))
        r = guard.check(self.base_straight(photo_query="drunk party crowd"))
        self.assertTrue(any("not clean" in e for e in r.errors))

    def test_photo_rules(self):
        ok = guard.check(self.base_straight(photo_query="Nairobi skyline at dusk"))
        self.assertTrue(ok.ok, ok.errors)
        people = guard.check(self.base_straight(photo_query="angry man shouting"))
        self.assertTrue(any("not people" in e for e in people.errors))
        logo = guard.check(self.base_straight(photo_query="safaricom logo"))
        self.assertTrue(any("logos" in e for e in logo.errors))

    def test_real_people_photos_need_rights(self):
        spot = {"id": "2026-w41-d5-spotlight", "template": "spotlight", "kind": "Artist", "name": "Amina", "country": "Kenya",
                "what": "Makes music.", "why": "Proof our sound travels.", "cta": "Stream her.", "source": "her site",
                "symbol": "music", "caption": "Put Us On. Share this.\n\n#KenyaOnRecord"}
        self.assertTrue(guard.check({**spot, "person_photo": "people/amina.jpg", "photo_rights": "permission from her manager, Oct 2026"}).ok)
        self.assertTrue(any("photo_rights" in e for e in guard.check({**spot, "person_photo": "people/amina.jpg"}).errors))
        self.assertTrue(any("must be" in e for e in guard.check({**spot, "person_photo": "https://instagram.com/x.jpg"}).errors))
        hack = {"id": "x-hack", "template": "hack", "hook": "h", "title": "t", "moves": ["a", "b"], "payoff": "p",
                "caption": "Save this.", "person_photo": "commons:File:X.jpg"}
        self.assertTrue(any("only on Put Us On" in e for e in guard.check(hack).errors))

    def test_public_office_holders_on_the_record(self):
        # Allowed: a named office holder's own public statement, their licensed photo, their office, sourced facts
        on_record = self.base_straight(who="A. Name, Cabinet Secretary (TV interview, 3 Oct 2026)",
                                       person_photo="commons:File:A_Name_official.jpg", person_role="Cabinet Secretary")
        self.assertTrue(guard.check(on_record).ok, guard.check(on_record).errors)
        self.assertTrue(any("person_role" in e for e in guard.check({**on_record, "person_role": ""}).errors))
        # Names of politicians are no longer banned; telling people how to vote is
        self.assertTrue(guard.check(self.base_straight(who="Ruto, State House statement, 3 Oct")).ok)
        self.assertTrue(any("party-campaigning" in e for e in guard.check(self.base_straight(pride="Vote them out in 2027.")).errors))
        # Serious allegations must be attributed to the record
        r = guard.check(self.base_straight(proof=["The Auditor-General found Sh2bn was looted.", "b", "c"]))
        self.assertTrue(any("allegation" in w for w in r.warnings))

    def test_nicknames_people_relate_to(self):
        post = self.base_straight(pride="The Botanist promised. The record says otherwise.")
        self.assertTrue(any("needs the real name" in e for e in guard.check(post).errors))
        self.assertTrue(guard.check({**post, "who": "William Ruto, President (State House, 3 Oct)"}).ok)
        mocking = self.base_straight(who="William Ruto, President", pride="Zakayo strikes again.")
        self.assertTrue(any("mocking nickname" in e for e in guard.check(mocking).errors))
        quoted = self.base_straight(who="William Ruto, President", pride='Kenyans call him "Zakayo". Here are the numbers.')
        self.assertTrue(guard.check(quoted).ok, guard.check(quoted).errors)
        slogan = self.base_straight(pride="Wantam!")
        self.assertTrue(any("campaign slogan" in e for e in guard.check(slogan).errors))
        checked = self.base_straight(claim="Wantam will fix the economy overnight.")
        self.assertFalse(any("campaign slogan" in e for e in guard.check(checked).errors))

    def test_campaigning_and_violence_blocked_civic_education_allowed(self):
        self.assertTrue(any("party-campaigning" in e for e in guard.check(self.base_straight(pride="Vote for Ruto.")).errors))
        self.assertTrue(guard.check(self.base_straight(pride="Register, then vote for six leaders.")).ok)
        self.assertTrue(any("violence" in e for e in guard.check(self.base_straight(pride="Storm parliament.")).errors))
        self.assertTrue(guard.check(self.base_straight(pride="Show up for public participation.")).ok)

    def test_promise_tracker_schema(self):
        import draft
        sample = {**draft.MOCK_SAMPLES["promise"], "id": "w-3"}
        self.assertTrue(guard.check(sample).ok, guard.check(sample).errors)
        self.assertFalse(guard.check({**sample, "verdict": "lies"}).ok)
        self.assertFalse(guard.check({**sample, "measure": "x" * 17}).ok)
        self.assertFalse(guard.check({**sample, "source": ""}).ok)

    def test_commons_scene_photos_licence_filtered_and_credited(self):
        import photos
        def page(i, lic, w=1600, mime="image/jpeg"):
            return {"index": i, "imageinfo": [{"mime": mime, "width": w, "height": 1100, "url": f"https://x.test/{i}.jpg",
                    "thumburl": f"https://x.test/{i}-t.jpg", "descriptionurl": f"https://c.test/{i}",
                    "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": f"<a>Artist {i}</a>"},
                                    "Categories": {"value": "Matatu stages in Nairobi"}}}]}
        api = {"query": {"pages": {"1": page(1, "CC BY-SA 4.0"), "2": page(2, "CC BY 4.0", w=600),
                                   "3": page(3, "CC BY 4.0"), "4": page(4, "CC BY-NC 2.0")}}}
        calls = []
        def fake_get(url, headers=None, timeout=30):
            calls.append(url)
            return json.dumps(api).encode() if "api.php" in url else b"JPEG"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(photos, "_get", fake_get), \
                mock.patch.object(photos, "faces_ok", lambda data: True), mock.patch.dict(os.environ, {"PEXELS_API_KEY": ""}):
            got = photos.fetch({"id": "w-1", "photo_query": "matatu stage Nairobi"}, Path(d))
            self.assertEqual(Path(got["file"]).read_bytes(), b"JPEG")
            # 1 (BY-SA) and 3 (BY) qualify; 2 is too small and 4 is non-commercial
            self.assertRegex(got["credit"], r"Artist [13] / Wikimedia Commons, CC BY(-SA)? 4.0")
            self.assertRegex(calls[-1], r"/[13]-t\.jpg$")
            again = photos.fetch({"id": "w-1", "photo_query": "matatu stage Nairobi"}, Path(d))
            self.assertEqual(again["credit"], got["credit"])   # cached: stable across re-renders
        with tempfile.TemporaryDirectory() as d, mock.patch.object(photos, "_get", side_effect=OSError("offline")):
            self.assertIsNone(photos.fetch({"id": "w-2", "photo_query": "Nairobi"}, Path(d)))   # never raises

    def test_kenyan_story_never_gets_a_foreign_photo(self):
        import photos
        def page(i, title, cats):
            return {"index": i, "title": title, "imageinfo": [{"mime": "image/jpeg", "width": 1600, "height": 1100,
                    "url": f"https://x.test/{i}.jpg", "thumburl": f"https://x.test/{i}.jpg",
                    "extmetadata": {"LicenseShortName": {"value": "CC BY 2.0"}, "Artist": {"value": f"A{i}"},
                                    "Categories": {"value": cats}}}]}
        api = {"query": {"pages": {"1": page(1, "File:Capitol riot tear gas.jpg", "Washington, D.C."),
                                   "2": page(2, "File:Nairobi protest 2024.jpg", "Protests in Kenya|Nairobi")}}}
        fake = lambda url, headers=None, timeout=30: json.dumps(api).encode() if "api.php" in url else b"JPEG"
        with mock.patch.object(photos, "_get", fake), mock.patch.object(photos, "faces_ok", lambda data: True):
            got = photos.commons("police tear gas protest Kenya", "x")
        self.assertIn("A2", got[1]["credit"])

    def test_marker_emphasis(self):
        import render
        self.assertEqual(str(render.mark("We pay *4.25%* & wait")), "We pay <mark>4.25%</mark> &amp; wait")
        self.assertTrue(any("unbalanced" in e for e in guard.check(self.base_straight(truth="*54 countries.")).errors))

    def test_divisive_politics_called_out_never_practised(self):
        callout = self.base_straight(claim="Our people must not let those people take this county.",
                                     who="A. Name, MP (rally, 3 Oct 2026)", truth="That is *tribal politics*, and hate speech is an offence.")
        self.assertTrue(guard.check(callout).ok, guard.check(callout).errors)
        # naming who was targeted is a plain fact; a callout shows what was said, as it was said
        named = self.base_straight(truth="He attacked the Kalenjins.")
        self.assertTrue(guard.check(named).ok, guard.check(named).errors)
        quoted = self.base_straight(claim="\"The Luos should not own land here,\" he told the crowd.",
                                    who="A. Name, MP (rally, 3 Oct 2026)", truth="That is hate speech, and it is an offence.")
        self.assertTrue(guard.check(quoted).ok, guard.check(quoted).errors)
        # what stays blocked: our own voice generalising about a people, or pinning a crime on one
        stereo = self.base_straight(truth="The Kalenjins are always like that.")
        self.assertTrue(any("generalises about a community" in e for e in guard.check(stereo).errors))
        crime = self.base_straight(truth="Kikuyu officials stole the funds.")
        self.assertTrue(any("ties a crime to a community" in e for e in guard.check(crime).errors))
        place = self.base_straight(truth="Lake Turkana and Turkana County got the grid.")
        self.assertTrue(guard.check(place).ok, guard.check(place).errors)
        hack = {"id": "x-hack", "template": "decode", "hook": "h", "word": "Tribe", "meaning": "m", "try_this": "t",
                "number": "1", "caption": "Save this."}
        self.assertTrue(any("tribe only comes up" in e for e in guard.check(hack).errors))

    def test_ai_sounding_copy_blocked(self):
        r = guard.check(self.base_straight(pride="Let's delve into it \u2014 a pivotal moment."))
        self.assertTrue(sum("sounds AI-written" in e for e in r.errors) >= 2)

    def test_evidence_log_on_publish(self):
        import pipeline
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pipeline, "STATE", Path(d)):
            pipeline.record_evidence([{"id": "w-1", "status": "published", "claim": "c", "source": "s", "ink": {"1": "#FFFFFF"}}])
            rows = [json.loads(l) for l in (Path(d) / "evidence.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows, [{"id": "w-1", "claim": "c", "source": "s"}])

    def test_hatutasahau_and_chapter_six_samples_pass(self):
        import draft
        for tpl in ("kumbuka", "scorecard"):
            sample = {**draft.MOCK_SAMPLES[tpl], "id": f"w-{tpl}"}
            self.assertTrue(guard.check(sample).ok, (tpl, guard.check(sample).errors))
        bad = {**draft.MOCK_SAMPLES["scorecard"], "id": "w-s", "checks": [{"test": "x", "result": "maybe", "note": "n"}]}
        self.assertFalse(guard.check(bad).ok)

    def test_anniversary_takes_the_nearest_weekday(self):
        import pipeline
        posts = [{"id": f"2025-w26-d{d}-hack", "template": "hack", "publish_at": f"2025-06-{22 + d:02d}T12:00:00+03:00"} for d in range(1, 8)]
        posts[6]["size"] = "story"
        with mock.patch.object(pipeline, "HERE", HERE):
            pipeline._anniversaries(posts, 2026, dt.date(2026, 6, 25).isocalendar()[1])   # 25 June 2026: anniversary week
        # the planner works on 2026 dates; rebuild posts for that week
        week = dt.date(2026, 6, 25).isocalendar()[1]
        posts = [{"id": f"2026-w{week}-d{d}-hack", "template": "hack",
                  "publish_at": dt.date.fromisocalendar(2026, week, d).isoformat() + "T12:00:00+03:00"} for d in range(1, 8)]
        posts[6]["size"] = "story"
        pipeline._anniversaries(posts, 2026, week)
        hit = [p for p in posts if p["template"] == "kumbuka"]
        self.assertTrue(hit)
        self.assertTrue(all(dt.date.fromisoformat(p["publish_at"][:10]).isoweekday() <= 5 for p in hit))
        self.assertTrue(any(p["remember"]["date"].endswith("-06-25") for p in hit))

    def test_reel_beats(self):
        import render, video
        ok = self.base_straight(beats=["The housing levy and SHIF take *4.25%* of gross pay.",
                                       "Both come off before your net pay.",
                                       "Kenyans are asking: what has the money *delivered?*"])
        self.assertTrue(guard.check(ok).ok, guard.check(ok).errors)
        long = self.base_straight(beats=["This line is far too long to read on a phone in the second or two it stays up",
                                         "Both come off before your net pay.", "What has the money delivered so far?"])
        self.assertTrue(any("too long" in e for e in guard.check(long).errors))
        self.assertTrue(any("3-5" in e for e in guard.check(self.base_straight(beats=["a"])).errors))
        # fragments and meme captions are sent back to the writer (real beats published in October 2026)
        for bad in ("Meanwhile in government offices...", "Yet their lights stay on.", "*Cap.*",
                    "The catch? *No ID cards*.", "Where is the money? *Read the report.*"):
            errs = guard.check(self.base_straight(beats=[bad, "Both come off before your net pay.",
                                                          "What has the money delivered so far?"])).errors
            self.assertTrue(any("complete, plain sentence" in e for e in errs), bad)
        self.assertEqual(guard.fragment('"You need coding for AI," they say.'), "")
        hard = guard.check(self.base_straight(beats=["IMF data puts nominal GDP at 115 billion dollars.",
                                                     "Both come off before your net pay.", "What has the money delivered so far?"]))
        self.assertTrue(any("everyday words" in e and "size of the economy" in e for e in hard.errors))
        self.assertEqual(render.beat_tokens("We pay *4.25% now* ok"), [("We", False), ("pay", False), ("4.25%", True), ("now", True), ("ok", False)])
        self.assertTrue(render.BEAT["min"] <= render.beat_seconds("one two three four five six seven eight") <= render.BEAT["max"])
        reel = video.beat_reel({**ok, "id": "x"})
        self.assertEqual((reel["template"], reel["size"], reel["kicker"]), ("reel", "story", "Set It Straight"))
        self.assertIsNone(video.beat_reel({"id": "y", "template": "hack", "beats": ["a", "b"]}))

    def test_music_picked_by_mood_only_with_rights(self):
        import video
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for f in ("drum.mp3", "song.mp3", "norights.mp3"):
                (d / f).write_bytes(b"x")
            (d / "tracks.json").write_text(json.dumps({"tracks": [
                {"file": "drum.mp3", "mood": "urgent", "rights": "Pixabay licence, page saved", "clean": True},
                {"file": "song.mp3", "mood": "uplifting", "rights": "permission by email 12 Oct", "clean": True},
                {"file": "norights.mp3", "mood": "any", "rights": "", "clean": True}]}))
            with mock.patch.object(video, "MUSIC", d):
                self.assertEqual(video.music_track({"id": "a", "template": "sauti"})["file"], "drum.mp3")
                self.assertEqual(video.music_track({"id": "b", "template": "africa"})["file"], "song.mp3")
                self.assertIsNone(video.music_track({"id": "c", "template": "africa", "track": "norights.mp3"}))

    def test_manual_post_decision(self):
        data = {"posts": [{"id": "r1", "status": "awaiting"}]}
        self.assertEqual(pl.apply_decision(data, "r1", "manual"), ["r1"])
        self.assertEqual(data["posts"][0]["status"], "manual")
        self.assertIn("m|w|r1", pl._buttons("w|r1", reel=True))
        self.assertNotIn("m|", pl._buttons("w|r1"))

    def test_news_feed_parsing_and_prompt(self):
        import news
        rss = b"""<rss><channel>
<item><title>MPs pass Finance Bill - Capital FM</title><link>https://x.test/1</link><source url="https://c.test">Capital FM</source>
<pubDate>Mon, 12 Oct 2026 10:00:00 GMT</pubDate></item>
<item><title>MPs pass the Finance Bill</title><link>https://x.test/2</link><pubDate>Mon, 12 Oct 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""
        items = news.parse(rss, "Feed")
        self.assertEqual(items[0]["title"], "MPs pass Finance Bill")
        self.assertEqual(items[0]["outlet"], "Capital FM")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(news, "OUT", Path(d) / "n.json"), \
                mock.patch.object(news, "_get", lambda url, timeout=20: rss), \
                mock.patch.object(news, "MAX_AGE", dt.timedelta(days=36500)):
            data = news.collect()
            self.assertEqual(len(data["items"]), 1)   # the same story from two feeds counts once
            self.assertIn("[n1] [Capital FM] MPs pass Finance Bill", news.prompt_block())
            for ok in ("Capital FM News", "Daily Nation", "The Standard", "Kenyans.co.ke", "Citizen Digital"):
                self.assertTrue(news.newsroom(ok), ok)
            for bad in ("Facebook", "SportPesa Blog", "Uzalendo News", "https://streamlinefeed.co.ke/"):
                self.assertFalse(news.newsroom(bad), bad)
            # the writer cites the id; the real link is recorded on the post, once
            post = news.resolve({"source": "n1", "template": "sauti"})
            self.assertEqual(post["source_links"][0]["link"], "https://x.test/1")
            self.assertTrue(post["source"].startswith("Capital FM, 2026-10-12"))
            self.assertEqual(guard.source_problem(post), "")
            self.assertIn("can't be checked", guard.source_problem({"source": "Political party announcements, October 2026"}))
            self.assertEqual(guard.source_problem({"source": "Affordable Housing Act, 2024 (s.4)"}), "")
            self.assertEqual(guard.source_problem({"source": "Kenya Wildlife Service (kws.go.ke)"}), "")
            tagged = guard.check({"id": "x", "template": "glasspoll", "caption": "Vote A or B. #YourSay #RutoDevelopmentRecord"})
            self.assertTrue(any("RutoDevelopmentRecord" in e for e in tagged.errors))   # published-to-be, 17 Oct
            with mock.patch.object(guard, "VERIFY_LINKS", True), mock.patch.object(guard, "link_opens", lambda u: False):
                self.assertIn("does not open", guard.source_problem({"source": "https://kws.go.ke/made-up-page"}))

    def test_commons_licences(self):
        import photos
        for ok in ("CC0", "Public domain", "CC BY 4.0", "CC BY 2.0", "CC BY-SA 4.0", "CC BY-SA 3.0"):
            self.assertTrue(photos._licence_ok(ok), ok)
        for bad in ("CC BY-NC 2.0", "CC BY-NC-SA 4.0", "CC BY-ND 4.0", "All rights reserved", "Fair use"):
            self.assertFalse(photos._licence_ok(bad), bad)

    def test_music_only_with_rights_and_credited(self):
        import video
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video, "MUSIC", Path(tmp)):
            Path(tmp, "a.mp3").write_bytes(b"x")
            Path(tmp, "tracks.json").write_text(json.dumps({"tracks": [
                {"file": "a.mp3", "artist": "Amina", "title": "Kesho", "rights": "permission by email, Oct 2026", "clean": True},
                {"file": "b.mp3", "artist": "X", "title": "Y", "rights": "", "clean": True},
                {"file": "d.mp3", "artist": "Z", "title": "W", "rights": "permission by email, Oct 2026"}]}))
            Path(tmp, "b.mp3").write_bytes(b"x")
            Path(tmp, "d.mp3").write_bytes(b"x")
            self.assertEqual(video.music_track({"track": "a.mp3"})["artist"], "Amina")
            self.assertIsNone(video.music_track({"track": "b.mp3"}))       # no rights recorded
            self.assertIsNone(video.music_track({"track": "d.mp3"}))       # lyrics not confirmed clean
            self.assertIsNone(video.music_track({"track": "c.mp3"}))       # not registered
        cap = pl.caption_for({"caption": "Hi", "photo_credit": "Photo: A / Pexels", "track_credit": "Amina - Kesho (used with permission)"},
                             credits=True)
        self.assertEqual(cap, "Hi\n\n📷 Photo: A / Pexels\n🎵 Amina - Kesho (used with permission)")
        self.assertTrue(any("track" in e for e in guard.check(self.base_straight(track="../../etc/passwd")).errors))

    def test_approval_card_escapes_html_and_never_cuts_a_tag(self):
        post = {"id": "p", "template": "hack", "lane": "campus", "publish_at": "2026-10-05T07:30:00+03:00",
                "caption": "Q&A <3 " + "x" * 2000, "message": "Use <b> & win", "symbol": "key",
                "critic": {"avg": 8, "hook": 8, "clarity": 9, "picture": 7, "send": 8, "fresh": 7, "note": "a < b"},
                "guard": {"warnings": ["w1 <x>"] * 10}, "source": "s & t"}
        text = pl._preview_text(post)
        self.assertLessEqual(len(text), 1024)
        self.assertIn("Q&amp;A &lt;3", text)
        self.assertNotIn("<3", text)
        import re
        self.assertEqual(re.findall(r"<(/?)(\w+)", text).count(("", "b")), re.findall(r"<(/?)(\w+)", text).count(("/", "b")))

    def test_photos_skip_quietly_when_no_source_answers(self):
        import photos
        post = {"id": "p1", "photo_query": "farm at sunrise"}
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": ""}), \
                mock.patch.object(photos, "_get", side_effect=OSError("offline")):   # no network in tests
            photos.attach([post], Path(tempfile.mkdtemp()))
        self.assertNotIn("photo_file", post)

    def test_caption_gets_photo_credit_once(self):
        self.assertEqual(pl.caption_for({"caption": "Hi"}), "Hi")
        self.assertEqual(pl.caption_for({"caption": "Hi", "photo_credit": "Photo: A / Pexels"}), "Hi")   # Instagram, Facebook
        c = pl.caption_for({"caption": "Hi", "photo_credit": "Photo: A / Pexels"}, credits=True)
        self.assertTrue(c.endswith("Photo: A / Pexels"))
        self.assertEqual(pl.caption_for({"caption": c, "photo_credit": "Photo: A / Pexels"}, credits=True), c)

    def test_cc0_and_public_domain_photos_carry_no_credit_anywhere(self):
        post = {"caption": "Hi", "photo_credit": "Photo: Aguahrz / Wikimedia Commons, CC0"}
        self.assertEqual(pl.caption_for(post, credits=True), "Hi")
        self.assertIsNone(pl.receipts_comment(post))

    def test_the_sources_comment_holds_sources_then_credits(self):
        c = pl.receipts_comment({"source": "Capital FM News, 2026-11-06", "photo_credit": "Photo: Kenyans.co.ke"})
        self.assertEqual(c, "Sources:\n• Capital FM News, 2026-11-06\n\n📷 Photo: Kenyans.co.ke")

    def test_what_it_means_for_you_is_never_said_twice(self):
        cap = pl.caption_for({"caption": "Sugar is Sh32 cheaper.\n\nWhat it means for you: you spend Sh32 less.\n\n#Sugar",
                              "impact": "A 2kg packet now costs Sh32 less on shelves."})
        self.assertEqual(cap.lower().count("what it means for you"), 1)

    def test_impact_is_added_as_a_plain_sentence_never_a_label(self):
        cap = pl.caption_for({"caption": "Sugar is Sh32 cheaper.\n\n#Sugar", "impact": "A 2kg packet now costs Sh32 less."})
        self.assertEqual(cap, "Sugar is Sh32 cheaper.\n\nA 2kg packet now costs Sh32 less.\n\n#Sugar")

    def test_free_square_avoids_every_obstacle(self):
        import render
        rects = [[0, 0, 1080, 500], [0, 500, 600, 1350]]          # top band and left column taken
        x, y, size = render.free_square(1080, 1350, rects)
        self.assertGreaterEqual(size, render.SYMBOL["min"])
        self.assertGreaterEqual(x, 600 + render.SYMBOL["pad"] - render.SYMBOL["cell"])
        self.assertGreaterEqual(y, 500 + render.SYMBOL["pad"] - render.SYMBOL["cell"])
        self.assertIsNone(render.free_square(1080, 1350, [[0, 0, 1080, 1350]]))

    def test_headline_fit_shrinks_for_a_long_single_word(self):
        import textfit
        short = textfit.fit_display("Prompt", 580, 1, 190)
        long = textfit.fit_display("Supercalifragilistic", 580, 2, 190)
        self.assertLess(long, short)
        self.assertLessEqual(textfit.width("Supercalifragilistic", long, *textfit.DISPLAY), 580)

    def test_budget_cap_blocks_optional_passes(self):
        import draft
        def no_call(*a, **k):
            raise AssertionError("the API must not be called once the budget (and the critic's slack) is spent")
        with mock.patch.dict(draft.SPEND, {"usd": 0.4999, "calls": 5}), mock.patch.object(draft, "call_claude", no_call), \
                mock.patch.dict(os.environ, {"JUA_WEEKLY_BUDGET_USD": "0.50", "JUA_PROVIDER": "anthropic"}):
            self.assertFalse(draft.can_afford(10000, 5000))
            self.assertTrue(draft.can_afford(2000, 600, draft.critic_model(), slack=draft.CRITIC_SLACK))  # the editor still runs
        with mock.patch.dict(draft.SPEND, {"usd": 0.80, "calls": 9}), mock.patch.object(draft, "call_claude", no_call), \
                mock.patch.dict(os.environ, {"JUA_WEEKLY_BUDGET_USD": "0.50", "JUA_PROVIDER": "anthropic"}):
            self.assertEqual(draft.critique([{"id": "x", "template": "hack"}]), {})   # past the slack too: skipped
        with mock.patch.dict(draft.SPEND, {"usd": 0.0, "calls": 0}):
            self.assertTrue(draft.can_afford(10000, 5000))

    def test_spend_is_counted_from_real_usage(self):
        import draft
        body = json.dumps({"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                           "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000}}).encode()
        resp = mock.MagicMock(); resp.read.return_value = body; resp.__enter__.return_value = resp
        with mock.patch.dict(draft.SPEND, {"usd": 0.0, "calls": 0}), \
                mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "JUA_MODEL": "", "JUA_PROVIDER": "anthropic"}), \
                mock.patch.object(draft.urllib.request, "urlopen", lambda req, timeout: resp):
            draft.call_claude("s", "u", model="claude-haiku-4-5-20251001")
            self.assertAlmostEqual(draft.SPEND["usd"], 1.0 + 0.5)   # $1/M in + $5/M out


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class FreeProviderTests(unittest.TestCase):
    """Gemini free tier: used when its key is set; small batches fit the free quota."""

    def setUp(self):
        import draft
        self.draft = draft
        self.patches = [mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gm-test", "ANTHROPIC_API_KEY": "a", "JUA_PROVIDER": "",
                                                     "JUA_GEMINI_MODEL": ""}),
                        mock.patch.object(draft.time, "sleep", lambda s: None),
                        mock.patch.dict(draft.SPEND, {"usd": 0.0, "calls": 0}), *fresh_writer_state(draft)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    @staticmethod
    def _reply(text="ok", finish="STOP"):
        resp = mock.MagicMock()
        resp.read.return_value = json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}]}).encode()
        resp.headers = {"Content-Type": "application/json"}
        resp.__enter__.return_value = resp
        return resp

    def test_free_writer_when_its_key_is_set(self):
        self.assertEqual(self.draft.provider(), "gemini")
        seen = []
        def fake(req, timeout):
            seen.append((req.full_url, req.get_header("X-goog-api-key"), json.loads(req.data)))
            return self._reply("hi")
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            self.assertEqual(self.draft.call_claude("sys", "user", max_tokens=99999), "hi")
        url, key, body = seen[0]
        self.assertEqual(url, self.draft.GEMINI_URL.format(model=self.draft.GEMINI_MODELS[0]))
        self.assertEqual(key, "gm-test")
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], self.draft.GEMINI_LIMITS["out"] + self.draft.GEMINI_THINK_ROOM)  # reply + room to think
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "sys"}]})
        self.assertEqual(self.draft._price(self.draft.GEMINI_MODELS[0]), (0.0, 0.0))      # costs nothing

    def test_provider_choice(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertEqual(self.draft.provider(), "anthropic")          # only the Claude key: Claude
        with mock.patch.dict(os.environ, {"JUA_PROVIDER": "anthropic"}):
            self.assertEqual(self.draft.provider(), "anthropic")          # forced
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
                self.draft.call_claude("s", "u")                          # no key: a clear message

    def test_falls_back_when_a_model_is_unavailable(self):
        import io, urllib.error
        tried = []
        def fake(req, timeout):
            m = req.full_url.split("/models/")[1].split(":")[0]
            tried.append(m)
            if m == self.draft.GEMINI_MODELS[0]:
                raise urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b'{"error":"model not found"}'))
            return self._reply("from fallback")
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            self.assertEqual(self.draft.call_claude("s", "u"), "from fallback")
        self.assertEqual(tried, self.draft.GEMINI_MODELS[:2])

    def test_cut_off_reply_non_json_and_call_cap(self):
        with mock.patch.object(self.draft.urllib.request, "urlopen", lambda req, timeout: self._reply("{", "MAX_TOKENS")):
            with self.assertRaisesRegex(RuntimeError, "cut off"):
                self.draft.call_claude("s", "u")
        bad = mock.MagicMock()
        bad.read.return_value = b"OK\r\n"
        bad.headers = {"Content-Type": "text/plain"}
        bad.__enter__.return_value = bad
        with mock.patch.object(self.draft.urllib.request, "urlopen", lambda req, timeout: bad):
            with self.assertRaisesRegex(RuntimeError, "not JSON"):
                self.draft.call_claude("s", "u")
        with mock.patch.dict(self.draft.SPEND, {"calls": self.draft.GEMINI_LIMITS["calls"]}), \
                mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "", "MISTRAL_API_KEY": "", "GROQ_API_KEY": "",
                                             "OPENROUTER_API_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "call cap"):   # no backup key: the cap is the reason given
                self.draft.call_claude("s", "u")

    def test_elevate_survives_a_skipped_critic_batch(self):
        posts = [{"id": "a", "template": "hack", "status": "drafted"}, {"id": "b", "template": "hack", "status": "drafted"}]
        with mock.patch.object(self.draft, "critique", lambda ps: {"a": {"avg": 8.0, "note": "good"}}), \
                mock.patch.object(self.draft, "call_claude", side_effect=AssertionError("no rewrite needed")):
            out = self.draft.elevate("2026-W42", [], {}, posts)   # "b" was never scored: not weak, no crash
        self.assertEqual(out[0]["critic"]["avg"], 8.0)
        self.assertNotIn("critic", out[1])

    def test_batches_keep_carousels_whole(self):
        slots = [{"id": f"s{i}"} for i in range(3)] + [{"id": f"c{i}", "group": "g"} for i in range(6)] + [{"id": "s9"}]
        out = self.draft.batches(slots)
        self.assertTrue(all(len(b) <= 4 or all(x.get("group") == "g" for x in b) for b in out))
        self.assertEqual(sum(len(b) for b in out), len(slots))
        self.assertTrue(any(len([x for x in b if x.get("group") == "g"]) == 6 for b in out))


class GuardTests(unittest.TestCase):
    def test_launch_posts_pass(self):
        posts = json.loads((HERE / "content" / "posts.json").read_text(encoding="utf-8"))["posts"]
        self.assertTrue(all(r.ok for r in guard.check_all(posts)))

    def test_blocks_unclean_and_banned(self):
        r = guard.check({"id": "bad-1", "template": "shosh", "question": "Shosh, bet on the jackpot?",
                         "answer": "Wewe ni mjinga.", "punch": "haha", "caption": "x"})
        self.assertTrue(any("betting" in e for e in r.errors))
        self.assertTrue(any("mjinga" in e for e in r.errors))

    def test_length_limits(self):
        r = guard.check({"id": "long-1", "template": "poll", "question": "x" * 80, "options": ["a", "b"], "cta": "go"})
        self.assertTrue(any("question" in e for e in r.errors))


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class ApiCallTests(unittest.TestCase):
    """call_claude: model id fallback, retries on temporary errors, no retry on real errors."""

    def setUp(self):
        import draft
        self.draft = draft
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key", "JUA_MODEL": "", "JUA_PROVIDER": "anthropic"})
        self.env.start()
        self.sleep = mock.patch.object(draft.time, "sleep")
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        self.env.stop()

    @staticmethod
    def _ok(text="hi", stop="end_turn"):
        body = json.dumps({"content": [{"type": "text", "text": text}], "stop_reason": stop}).encode()
        resp = mock.MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        return resp

    @staticmethod
    def _http(code):
        import io
        import urllib.error
        return urllib.error.HTTPError("u", code, "err", {}, io.BytesIO(b'{"error":"x"}'))

    def test_empty_env_var_falls_back_to_default_model(self):
        self.assertEqual(self.draft.model_id(), self.draft.DEFAULT_MODEL)
        sent = {}
        def fake(req, timeout):
            sent.update(json.loads(req.data))
            return self._ok()
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            self.assertEqual(self.draft.call_claude("s", "u"), "hi")
        self.assertEqual(sent["model"], self.draft.DEFAULT_MODEL)

    def test_workspace_header_only_when_set(self):
        seen = []
        def fake(req, timeout):
            seen.append({k.lower(): v for k, v in req.header_items()})
            return self._ok()
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            self.draft.call_claude("s", "u")
            with mock.patch.dict(os.environ, {"ANTHROPIC_WORKSPACE_ID": " wrkspc_123 "}):
                self.draft.call_claude("s", "u")
        self.assertNotIn("anthropic-workspace-id", seen[0])
        self.assertEqual(seen[1]["anthropic-workspace-id"], "wrkspc_123")

    def test_retries_overloaded_then_succeeds(self):
        calls = [self._http(529), self._http(429), self._ok("done")]
        def fake(req, timeout):
            c = calls.pop(0)
            if isinstance(c, Exception):
                raise c
            return c
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            self.assertEqual(self.draft.call_claude("s", "u"), "done")
        self.assertEqual(calls, [])

    def test_bad_request_is_not_retried(self):
        n = {"calls": 0}
        def fake(req, timeout):
            n["calls"] += 1
            raise self._http(400)
        with mock.patch.object(self.draft.urllib.request, "urlopen", fake):
            with self.assertRaisesRegex(RuntimeError, "400"):
                self.draft.call_claude("s", "u")
        self.assertEqual(n["calls"], 1)

    def test_cut_off_reply_is_an_error(self):
        with mock.patch.object(self.draft.urllib.request, "urlopen", lambda req, timeout: self._ok("{", "max_tokens")):
            with self.assertRaisesRegex(RuntimeError, "max_tokens"):
                self.draft.call_claude("s", "u")



class HttpRetryTests(unittest.TestCase):
    def test_timeout_is_retried_and_token_never_in_error(self):
        calls = []

        def boom(req, timeout):
            calls.append(timeout)
            raise TimeoutError("The read operation timed out")
        with mock.patch.object(pl.urllib.request, "urlopen", boom), mock.patch.object(pl.time, "sleep", lambda s: None):
            with self.assertRaises(RuntimeError) as cm:
                pl.http("POST", "https://api.telegram.org/botSECRET123/sendVideo", {"a": 1}, {"video": __file__})
        self.assertEqual(len(calls), 3)
        self.assertGreaterEqual(calls[0], 240)          # uploads get a long timeout
        self.assertNotIn("SECRET123", str(cm.exception))

    def test_failed_upload_keeps_the_rest_of_the_batch(self):
        sent = []

        def card(chat, label, p, out_dir):
            if p["id"] == "bad":
                raise RuntimeError("timeout")
            sent.append(p["id"])
        data = {"week": "2026-W42", "posts": [{"id": "bad", "status": "rendered"}, {"id": "good", "status": "rendered"}]}
        with mock.patch.object(pl, "load_week", lambda l: data), mock.patch.object(pl, "save_week", lambda d: None), \
                mock.patch.object(pl, "need", lambda k: {k: "1"}), mock.patch.object(pl, "_send_card", card), \
                mock.patch.object(pl, "_notify", lambda t: None), mock.patch.object(pl, "balance_note", lambda d: None):
            pl.ask("2026-W42")
        self.assertEqual(sent, ["good"])
        self.assertEqual([p["status"] for p in data["posts"]], ["rendered", "awaiting"])


class ExpiryTests(TempWeeks):
    def test_an_untapped_card_is_written_again_not_expired(self):
        # 26 Nov, James: "no post should expire"; he chose "fix it, then post"
        t = pl.now()
        weak = {"template": "sauti", "lane": "everyone", "bg": "usiku", "critic": {"avg": 6.1},
                "guard": {"errors": [], "warnings": []}, "source_links": [{"link": "https://n/1"}]}
        self.week([{**weak, "id": "old", "status": "awaiting", "publish_at": (t - pl.dt.timedelta(hours=5)).isoformat()},
                   {**weak, "id": "soon", "status": "awaiting", "publish_at": (t - pl.dt.timedelta(minutes=30)).isoformat()},
                   {**weak, "id": "ok", "status": "approved", "publish_at": (t - pl.dt.timedelta(hours=9)).isoformat()},
                   {**weak, "id": "gone-r3", "status": "awaiting", "publish_at": (t - pl.dt.timedelta(hours=5)).isoformat()},
                   {**weak, "id": "promise", "template": "promise", "status": "awaiting",
                    "publish_at": (t - pl.dt.timedelta(hours=50)).isoformat()}])
        notes = []
        with mock.patch.object(pl, "_notify", notes.append):
            self.assertEqual(pl.expire_unanswered(), ["gone-r3"])          # its third version: every one failed
        st = {p["id"]: p["status"] for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(st, {"old": "awaiting", "soon": "awaiting", "ok": "approved", "gone-r3": "dropped",
                              "promise": "awaiting"})
        self.assertEqual(len(notes), 1)
        self.assertEqual(pl.fix_planned("2026-W41"), ["old-r2", "soon-r2"])  # untapped past its slot: written again
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(posts["old-r2"]["status"], "planned")
        self.assertIn("editor's score", posts["old-r2"]["fix"])
        self.assertGreater(pl.dt.datetime.fromisoformat(posts["old-r2"]["publish_at"]), t)   # late, not never

    def test_an_untapped_card_is_fixed_in_time_for_its_slot(self):
        t = pl.now()
        weak = {"template": "sauti", "critic": {"avg": 6.1}, "guard": {"errors": [], "warnings": []},
                "source_links": [{"link": "https://n/1"}], "status": "awaiting"}
        self.week([{**weak, "id": "in80", "publish_at": (t + pl.dt.timedelta(minutes=80)).replace(second=0, microsecond=0).isoformat()},
                   {**weak, "id": "in3h", "publish_at": (t + pl.dt.timedelta(hours=3)).isoformat()}])
        self.assertEqual(pl.fix_planned("2026-W41"), ["in80-r2"])           # in3h: still yours to tap
        new = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual(new["publish_at"], (t + pl.dt.timedelta(minutes=80)).replace(second=0, microsecond=0).isoformat())

    def test_old_cards_cannot_approve_the_rewrites(self):
        t = pl.now()
        self.week([{"id": "old", "status": "awaiting", "template": "sauti", "critic": {"avg": 6.1},
                    "publish_at": (t - pl.dt.timedelta(hours=5)).isoformat(), "guard": {"errors": [], "warnings": []}},
                   {"id": "gone-r3", "status": "dropped", "publish_at": (t - pl.dt.timedelta(hours=5)).isoformat()}])
        pl.fix_planned("2026-W41")
        data = pl.load_week("2026-W41")
        self.assertEqual(pl.apply_decision(data, "old", True), [])   # the old card's ✅ can't approve the new words
        self.assertEqual(pl.apply_decision(data, "gone-r3", True), [])

    def test_one_version_per_run_and_none_without_material(self):
        import material
        t = pl.now()
        at = (t + pl.dt.timedelta(hours=6)).isoformat()
        self.week([{"id": "just", "status": "needs_human", "template": "sauti", "publish_at": at,
                    "drafted_at": (t - pl.dt.timedelta(minutes=5)).isoformat(), "guard": {"errors": ["x"]}},
                   {"id": "nofact", "status": "needs_human", "template": "kenya", "series": "Kenya at its best",
                    "publish_at": at, "guard": {"errors": [material.WHY["bank"]]}}])
        with mock.patch.object(material, "pick", lambda slot, taken, *a, **k: None):
            self.assertEqual(pl.fix_planned("2026-W41"), [])
        with mock.patch.object(material, "pick", lambda slot, taken, *a, **k: {"kind": "bank"}):
            self.assertEqual(pl.fix_planned("2026-W41"), ["nofact-r2"])

    def test_a_post_the_checks_held_back_is_written_again_by_itself(self):
        t = pl.now()
        self.week([{"id": "held", "status": "needs_human", "template": "kenya", "lane": "everyone", "bg": "usiku",
                    "publish_at": (t + pl.dt.timedelta(hours=6)).isoformat(),
                    "guard": {"errors": ["no real photo of this place or project was found: redraft with another one"]}},
                   {"id": "held-r3", "status": "needs_human", "template": "kenya",
                    "publish_at": (t + pl.dt.timedelta(hours=6)).isoformat(), "guard": {"errors": ["x"]}}])
        self.assertEqual(pl.fix_planned("2026-W41"), ["held-r2"])            # held-r3 was its last version
        new = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual(new["publish_at"], (t + pl.dt.timedelta(hours=6)).replace(second=0, microsecond=0).isoformat())
        self.assertIn("no real photo", new["fix"])


class HotSpacingTests(unittest.TestCase):
    def test_hot_post_moves_clear_of_a_planned_post(self):
        base = pl.dt.datetime(2026, 10, 14, 18, 30, tzinfo=pl.EAT)
        posts = [{"publish_at": base.isoformat(), "status": "approved"}]
        self.assertEqual(pl._clear_of(base, posts), base.replace(hour=20, minute=0))
        self.assertEqual(pl._clear_of(base, [{"publish_at": base.isoformat(), "status": "rejected"}]), base)


class PhotoSwapTests(TempWeeks):
    def setUp(self):
        super().setUp()
        t = pl.now() + pl.dt.timedelta(days=1)
        self.week([{"id": "p1-r3", "template": "sauti", "status": "awaiting", "publish_at": t.isoformat(), "tg_msg": 77,
                    "photo_file": "x.jpg", "photo_kind": "symbolic"}])
        self.sent = []
        self.root = Path(self.tmp.name)

    def intake(self, caption, reply_to=77, width=1600):
        msg = {"message_id": 5, "caption": caption, "photo": [{"file_id": "small", "width": 320}, {"file_id": "big", "width": width}],
               "chat": {"id": 42}}
        if reply_to:
            msg["reply_to_message"] = {"message_id": reply_to}

        def download(get_path, token, file_id, target):
            from PIL import Image
            Image.new("RGB", (width, 900), "red").save(target, "PNG")
        import tazama
        with mock.patch.object(pl, "tg", lambda m, f=None, files=None: self.sent.append((m, f)) or {"ok": True}), \
                mock.patch.object(pl, "ROOT", self.root), mock.patch.object(pl, "EXPORTS", self.root / "docs" / "exports"), \
                mock.patch.object(tazama, "download", download):
            pl._photo_intake(msg, "42")
        return pl.load_week("2026-W41")["posts"][0]

    def test_reply_with_own_photo_swaps_the_picture_and_resends(self):
        p = self.intake("yangu\nAt the Senate this morning")
        self.assertEqual((p["id"], p["status"]), ("p1-r4", "drafted"))
        self.assertTrue(p["photo"].startswith("sent:docs/exports/2026-W41/photos/p1-r4-sent.jpg"))
        self.assertEqual(p["photo_rights_credit"], "")   # yours: no credit line
        self.assertNotIn("photo_file", p)
        self.assertTrue((self.root / p["photo"][5:]).exists())

    def test_no_rights_line_no_swap(self):
        p = self.intake("nukuu Citizen TV")       # a TV station's photo needs their permission
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("can't use it yet", self.sent[-1][1]["text"])

    def test_photo_with_no_first_line_is_yours_with_no_credit(self):
        p = self.intake("At the Senate this morning")
        self.assertEqual((p["status"], p["photo_use"], p["photo_rights_credit"]), ("drafted", "owner", ""))

    def test_photo_not_replying_to_a_card_gets_the_how_to(self):
        p = self.intake("yangu", reply_to=None)
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("reply to that post", self.sent[-1][1]["text"])

    def test_posted_photo_is_credited_and_agency_photo_refused(self):
        p = self.intake("chanzo @StateHouseKenya https://x.com/StateHouseKenya/status/1")
        self.assertEqual((p["status"], p["photo_use"]), ("drafted", "posted"))
        self.assertEqual(p["photo_rights_credit"], "Photo: @StateHouseKenya")
        posted = {**p, "caption": "c", "photo_credit": p["photo_rights_credit"], "source": "State House, 2026-11-07"}
        self.assertNotIn("📷", pl.caption_for(posted))                            # not in the caption
        self.assertIn("📷 Photo: @StateHouseKenya", pl.receipts_comment(posted))   # in the Sources comment
        self.assertIn("📷 Photo: @StateHouseKenya", pl.caption_for(posted, credits=True))   # YouTube, TikTok

    def test_agency_photo_is_refused(self):
        p = self.intake("chanzo Reuters/Monicah Mwangi")
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("agency photo", self.sent[-1][1]["text"])

    def test_card_says_which_photo_it_carries(self):
        p = dict(pl.load_week("2026-W41")["posts"][0], caption="c")
        self.assertIn("Symbolic photo", pl._preview_text(p))
        self.assertIn("from the event", pl._preview_text({**p, "photo_kind": "event"}))


def fresh_writer_state(drafter):
    """What one run learns about the models (busy, used up, no Claude credit) never leaks into another test."""
    return [mock.patch.object(drafter, "BUSY", {}), mock.patch.object(drafter, "USED_UP", set()),
            mock.patch.object(drafter, "ANTHROPIC_DOWN", {}),
            # the free backups' keys are real secrets on the runner (22 Nov): a test chooses them itself
            mock.patch.dict(os.environ, {"MISTRAL_API_KEY": "", "GROQ_API_KEY": "", "OPENROUTER_API_KEY": ""})]


class FreshWriter(unittest.TestCase):
    def setUp(self):
        import draft as drafter
        self.fresh = fresh_writer_state(drafter)
        for p in self.fresh:
            p.start()

    def tearDown(self):
        for p in self.fresh:
            p.stop()


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class WriterFallbackTests(FreshWriter):
    def test_busy_gemini_tries_next_model_then_claude(self):
        import io
        import urllib.error
        import draft as drafter
        tried = []

        def busy(req, timeout=300):
            tried.append(req.full_url.split("/models/")[1].split(":")[0])
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b'{"error":"high demand"}'))
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a", "JUA_GEMINI_MODEL": "", "JUA_PROVIDER": ""}), \
                mock.patch.object(drafter.urllib.request, "urlopen", busy), mock.patch.object(drafter.time, "sleep", lambda s: None), \
                mock.patch.object(drafter, "_anthropic", lambda *a, **k: "from claude"), \
                mock.patch.dict(drafter.SPEND, {"calls": 0}):
            self.assertEqual(drafter.call_claude("s", "u", 100), "from claude")
        self.assertEqual(sorted(set(tried)), sorted(drafter.GEMINI_MODELS))


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class WriterOutageTests(FreshWriter):
    """19 Nov: gemini-flash-latest hung, the run died with flash-lite untried, and the Claude backup had no credit."""

    def _env(self):
        import draft as drafter
        return (mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a", "JUA_GEMINI_MODEL": "",
                                             "JUA_PROVIDER": ""}),
                mock.patch.object(drafter.time, "sleep", lambda s: None), mock.patch.dict(drafter.SPEND, {"calls": 0}))

    def test_a_hanging_model_hands_over_to_the_next(self):
        import io
        import draft as drafter
        tried = []

        def answer(req, timeout=300):
            m = req.full_url.split("/models/")[1].split(":")[0]
            tried.append(m)
            if m == drafter.GEMINI_MODELS[0]:
                raise TimeoutError("The read operation timed out")
            body = {"candidates": [{"content": {"parts": [{"text": "written"}]}, "finishReason": "STOP"}]}

            class R(io.BytesIO):
                headers = {"Content-Type": "application/json"}

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return R(json.dumps(body).encode())
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer):
            self.assertEqual(drafter.call_claude("s", "u", 100), "written")
        self.assertEqual(tried, [drafter.GEMINI_MODELS[0], drafter.GEMINI_MODELS[1]])   # five minutes hung: next
        self.assertIn(drafter.GEMINI_MODELS[0], drafter.BUSY)

    def test_a_used_up_daily_quota_is_skipped_at_once_for_the_rest_of_the_run(self):
        import io
        import urllib.error
        import draft as drafter
        tried = []

        def answer(req, timeout=300):
            m = req.full_url.split("/models/")[1].split(":")[0]
            tried.append(m)
            if m == drafter.GEMINI_MODELS[0]:
                raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, io.BytesIO(
                    b'{"error":{"code":429,"details":[{"violations":[{"quotaId":'
                    b'"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}'))

            class R(io.BytesIO):
                headers = {"Content-Type": "application/json"}

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return R(json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}).encode())
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer), \
                mock.patch.object(drafter, "USED_UP", set()):
            self.assertEqual(drafter.call_claude("s", "u", 100), "ok")
            self.assertEqual(drafter.call_claude("s", "u", 100), "ok")
        self.assertEqual(tried, [drafter.GEMINI_MODELS[0], drafter.GEMINI_MODELS[1], drafter.GEMINI_MODELS[1]])

    def _scripted(self, script):
        """urlopen that answers per model from `script` (model -> list of 'ok' | HTTP code | 'hang'); records calls."""
        import io
        import urllib.error
        tried = []

        def answer(req, timeout=300):
            m = req.full_url.split("/models/")[1].split(":")[0]
            tried.append(m)
            todo = script.get(m, ["ok"])
            what = todo.pop(0) if len(todo) > 1 else todo[0]
            if what == "hang":
                raise TimeoutError("The read operation timed out")
            if isinstance(what, tuple):
                code, body = what
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(body.encode()))

            class R(io.BytesIO):
                headers = {"Content-Type": "application/json"}

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return R(json.dumps({"candidates": [{"content": {"parts": [{"text": f"from {m}"}]}}]}).encode())
        return tried, answer

    def test_an_overloaded_model_gets_one_more_try_then_is_left_alone(self):
        import draft as drafter
        busy = (503, '{"error":{"code":503,"message":"This model is currently experiencing high demand."}}')
        tried, answer = self._scripted({"gemini-flash-latest": [busy]})
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer):
            self.assertEqual(drafter.call_claude("s", "u", 100), "from gemini-3.7-flash")
            self.assertEqual(drafter.call_claude("s", "u", 100), "from gemini-3.7-flash")
        self.assertEqual(tried, ["gemini-flash-latest", "gemini-flash-latest", "gemini-3.7-flash", "gemini-3.7-flash"])

    def test_the_per_minute_limit_is_waited_out_not_counted_as_the_day(self):
        import draft as drafter
        minute = (429, '{"error":{"code":429,"details":[{"violations":[{"quotaId":'
                       '"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},{"retryDelay":"31s"}]}}')
        tried, answer = self._scripted({"gemini-flash-latest": [minute, "ok"]})
        waits = []
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer), \
                mock.patch.object(drafter.time, "sleep", waits.append):
            self.assertEqual(drafter.call_claude("s", "u", 100), "from gemini-flash-latest")
        self.assertIn(31.0, waits)
        self.assertNotIn("gemini-flash-latest", drafter.USED_UP)

    def test_the_critic_falls_back_to_another_lite_model(self):
        import draft as drafter
        tried, answer = self._scripted({"gemini-flash-lite-latest": ["hang"]})
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer):
            self.assertEqual(drafter.call_claude("s", "u", 100, model="gemini-flash-lite-latest"),
                             "from gemini-3.5-flash-lite")
        self.assertTrue(all("lite" in m for m in tried))

    def test_the_second_look_uses_full_flash_models_in_turn(self):
        import draft as drafter
        day = (429, '{"error":{"details":[{"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},'
                    '{"retryDelay":"64642s"}]}}')
        tried, answer = self._scripted({"gemini-flash-latest": [day]})
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", answer), \
                mock.patch.dict(drafter.ANTHROPIC_DOWN, {"why": "no credit"}):
            self.assertEqual(drafter.look_at(_tiny_jpeg(), "q", strong=True), "from gemini-3.7-flash")
            self.assertEqual(drafter.look_at(_tiny_jpeg(), "q", strong=False), "from gemini-flash-lite-latest")
        self.assertEqual(tried, ["gemini-flash-latest", "gemini-3.7-flash", "gemini-flash-lite-latest"])

    def test_no_credit_is_learned_once_and_claude_is_skipped_after(self):
        import io
        import urllib.error
        import draft as drafter
        calls = []

        def broke(req, timeout=300):
            calls.append(req.full_url)
            if "anthropic" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(
                    b'{"error":{"message":"Your credit balance is too low to access the Anthropic API."}}'))
            raise TimeoutError("timed out")
        a, b, c = self._env()
        with a, b, c, mock.patch.object(drafter.urllib.request, "urlopen", broke), \
                mock.patch.dict(drafter.ANTHROPIC_DOWN, clear=True):
            with self.assertRaises(RuntimeError):
                drafter.call_claude("s", "u", 100)
            self.assertIn("no credit", drafter.ANTHROPIC_DOWN.get("why", ""))
            n = sum("anthropic" in u for u in calls)
            with self.assertRaises(RuntimeError) as err:
                drafter.call_claude("s", "u", 100)
            self.assertEqual(sum("anthropic" in u for u in calls), n)   # not asked again
            self.assertIn("no free writer answered", str(err.exception))
            with self.assertRaises(RuntimeError) as seen:   # the picture check skips Claude too
                drafter.look_at(_tiny_jpeg(), "what is it?", strong=True)
            self.assertIn("Claude skipped", str(seen.exception))
            self.assertEqual(sum("anthropic" in u for u in calls), n)

    def test_claude_used_as_backup_is_counted_as_spend(self):
        import draft as drafter
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "JUA_PROVIDER": ""}):
            self.assertEqual(drafter._price("gemini-flash-latest"), (0.0, 0.0))
            self.assertGreater(drafter._price("claude-sonnet-5")[1], 0)   # it used to be booked as free

    def test_a_writer_outage_does_not_read_like_a_job_for_the_owner(self):
        text = pl.failure_text(RuntimeError("Gemini unreachable (gemini-flash-lite-latest): timed out"))
        self.assertIn("Nothing for you to do", text)
        self.assertNotIn("Run workflow", text)
        self.assertIn("tries again", pl.failure_text(KeyError("posts")))


class FreeBackupTests(FreshWriter):
    """When every Gemini model is busy or used up, the free backups that have keys write instead (no paid Claude)."""

    def _run(self, keys, backup_answers, user="u", max_tokens=100):
        import io
        import urllib.error
        import draft as drafter
        seen = []

        def answer(req, timeout=300):
            url = req.full_url
            if "generativelanguage" in url:
                raise urllib.error.HTTPError(url, 503, "busy", {}, io.BytesIO(b'{"error":{"code":503}}'))
            if "anthropic" in url:
                raise AssertionError("Claude must not be called")
            body = json.loads(req.data)
            name = next(b["name"] for b in drafter.FREE_BACKUPS if b["url"] == url)
            seen.append((name, body["model"]))
            what = backup_answers.get(name, "ok")
            if isinstance(what, int):
                raise urllib.error.HTTPError(url, what, "x", {}, io.BytesIO(b'{"error":"x"}'))

            class R(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            finish = "length" if what == "cut" else "stop"
            return R(json.dumps({"choices": [{"message": {"content": f"from {name}"},
                                              "finish_reason": finish}]}).encode())
        env = {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "", "JUA_PROVIDER": "", "JUA_GEMINI_MODEL": "",
               "MISTRAL_API_KEY": "", "GROQ_API_KEY": "", "OPENROUTER_API_KEY": "", **keys}
        with mock.patch.dict(os.environ, env), mock.patch.object(drafter.time, "sleep", lambda s: None), \
                mock.patch.dict(drafter.SPEND, {"calls": 0}), \
                mock.patch.object(drafter.urllib.request, "urlopen", answer):
            try:
                return drafter.call_claude("s", user, max_tokens), seen
            except RuntimeError as e:
                return e, seen

    def test_mistral_writes_when_google_is_busy(self):
        got, seen = self._run({"MISTRAL_API_KEY": "m", "GROQ_API_KEY": "q"}, {})
        self.assertEqual(got, "from Mistral")
        self.assertEqual(seen, [("Mistral", "mistral-medium-latest")])

    def test_a_refused_key_or_cut_reply_moves_to_the_next_backup(self):
        got, seen = self._run({"MISTRAL_API_KEY": "m", "GROQ_API_KEY": "q", "OPENROUTER_API_KEY": "o"},
                              {"Mistral": 401, "Groq": "cut"})
        self.assertEqual(got, "from OpenRouter")
        self.assertEqual([n for n, _ in seen], ["Mistral", "Groq", "OpenRouter"])

    def test_groq_only_takes_calls_that_fit_its_free_minute(self):
        got, seen = self._run({"GROQ_API_KEY": "q"}, {}, user="x" * 30000, max_tokens=4000)
        self.assertIsInstance(got, RuntimeError)
        self.assertEqual(seen, [])
        self.assertIn("bigger than its free", str(got))
        got, seen = self._run({"GROQ_API_KEY": "q"}, {}, user="short")
        self.assertEqual(got, "from Groq")

    def test_without_backup_keys_the_error_says_no_free_writer_answered(self):
        got, seen = self._run({}, {})
        self.assertIsInstance(got, RuntimeError)
        self.assertIn("no free writer answered", str(got))
        self.assertIn("Nothing for you to do", pl.failure_text(got))


class ThinkingLevelTests(FreshWriter):
    def test_picture_checks_ask_for_little_thinking_and_survive_a_model_without_levels(self):
        import io
        import urllib.error
        import draft as drafter
        bodies = []

        def answer(req, timeout=180):
            body = json.loads(req.data)
            bodies.append(body["generationConfig"])
            if "thinkingConfig" in body["generationConfig"]:
                raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(
                    b'{"error":{"message":"Unknown name \\"thinkingLevel\\" at generation_config.thinking_config"}}'))

            class R(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return R(json.dumps({"candidates": [{"content": {"parts": [{"text": "plain"}]}}]}).encode())
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "JUA_PROVIDER": "", "JUA_PAID_OK": ""}), \
                mock.patch.object(drafter.time, "sleep", lambda s: None), \
                mock.patch.dict(drafter.SPEND, {"calls": 0}), mock.patch.object(drafter, "NO_THINK_LEVEL", set()), \
                mock.patch.object(drafter.urllib.request, "urlopen", answer):
            self.assertEqual(drafter.look_at(_tiny_jpeg(), "q"), "plain")
            self.assertEqual(drafter.look_at(_tiny_jpeg(), "q"), "plain")
        self.assertEqual(bodies[0]["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertEqual([("thinkingConfig" in b) for b in bodies], [True, False, False])   # learned once


class PassedDeadlineTests(unittest.TestCase):
    """A pre-written post whose own words are wrong on the day it goes out is held without asking any model."""

    def post(self, beats, out="2026-11-22T18:00:00+03:00", written="2026-11-16T10:00:00+03:00", **kw):
        return {"id": "x", "publish_at": out, "drafted_at": written, "beats": beats, **kw}

    def test_sundays_budget_poll(self):   # the real one, 19 Nov
        p = self.post(["Kenyans have only four days left to submit views on the budget.",
                       "Public participation is open until November 20 for the 2027/28 plans."])
        self.assertIn("countdown", pl.passed_deadline(p))
        p["beats"] = p["beats"][1:]
        self.assertIn("November 20", pl.passed_deadline(p))

    def test_dates_still_ahead_history_and_same_day_countdowns_pass(self):
        self.assertEqual(pl.passed_deadline(self.post(["Apply by 30th November 2026."])), "")
        self.assertEqual(pl.passed_deadline(self.post(["Kenya became independent on 12 December 1963."])), "")
        self.assertEqual(pl.passed_deadline(self.post(["The Bill was tabled on November 3."])), "")   # no deadline
        self.assertEqual(pl.passed_deadline(self.post(["Only two days left to register."],
                                                      written="2026-11-22T06:00:00+03:00")), "")

    def test_a_held_post_is_reported_once_and_redrafted(self):
        with tempfile.TemporaryDirectory() as d:
            weeks = Path(d) / "weeks"
            weeks.mkdir()
            data = {"collection": "2026-W47", "created": "2026-11-16T10:00:00+03:00",
                    "posts": [{**self.post(["Submissions close on November 20."]), "status": "approved",
                               "template": "glasspoll"}]}
            (weeks / "2026-W47.json").write_text(json.dumps(data))
            sent = []
            with mock.patch.object(pl, "WEEKS", weeks), mock.patch.object(pl, "_notify", sent.append), \
                    mock.patch.object(pl, "now", lambda: dt.datetime(2026, 11, 20, 1, 0, tzinfo=pl.EAT)), \
                    mock.patch.dict(sys.modules, {"news": mock.MagicMock(prompt_block=lambda: "")}), \
                    mock.patch("draft.call_claude", side_effect=AssertionError("no model needed")):
                self.assertEqual(pl.freshness_check(), ["x"])
                saved = json.loads((weeks / "2026-W47.json").read_text())["posts"][0]
        self.assertEqual(saved["status"], "needs_human")
        self.assertEqual(len(sent), 1)


class NoCostTests(FreshWriter):
    """19 Nov: "no cost". The paid Claude API is never called unless JUA_PAID_OK=yes, whatever keys exist."""

    def test_claude_is_never_called_without_the_owner_saying_yes(self):
        import io
        import urllib.error
        import draft as drafter
        called = []

        def answer(req, timeout=300):
            called.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b"{}"))
        env = {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a", "JUA_PAID_OK": "", "JUA_PROVIDER": "anthropic",
               "MISTRAL_API_KEY": "", "GROQ_API_KEY": "", "OPENROUTER_API_KEY": "", "JUA_GEMINI_MODEL": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(drafter.time, "sleep", lambda s: None), \
                mock.patch.dict(drafter.SPEND, {"calls": 0}), \
                mock.patch.object(drafter.urllib.request, "urlopen", answer):
            self.assertEqual(drafter.provider(), "gemini")          # asking for Claude is not enough
            with self.assertRaises(RuntimeError):
                drafter.call_claude("s", "u", 100)
            with self.assertRaises(RuntimeError):
                drafter.look_at(_tiny_jpeg(), "q", strong=True)
            with self.assertRaisesRegex(RuntimeError, "costs money"):
                drafter._anthropic("s", "u", 10, None)
        self.assertFalse([u for u in called if "anthropic" in u])
        with mock.patch.dict(os.environ, {**env, "GEMINI_API_KEY": ""}):
            self.assertEqual(drafter.provider(), "gemini")          # only a Claude key: still not used


def _tiny_jpeg() -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


class CatchUpTests(TempWeeks):
    """A news edition whose run never came (late schedule, cancelled while waiting, died halfway) is written by
    the next tick instead of being lost or going out hours late."""

    def at(self, h, m, day=19):
        return dt.datetime(2026, 11, day, h, m, tzinfo=pl.EAT)

    def test_editions_fall_due_in_order_and_stop_once_planned(self):
        with mock.patch.object(pl, "now", lambda: self.at(6, 0)):
            self.assertEqual(pl.due_editions(), [])                  # before 08:45 nothing is late
        with mock.patch.object(pl, "now", lambda: self.at(8, 30)):
            self.assertEqual(pl.due_editions(), [])                  # 06:35's news is no longer written for 09:45
        with mock.patch.object(pl, "now", lambda: self.at(12, 0)):
            self.assertEqual(pl.due_editions(), ["morning", "midday"])
            pl.hot_slot(mock=True, edition="morning")
            self.assertEqual(pl.due_editions(), ["midday"])
        with mock.patch.object(pl, "now", lambda: self.at(18, 40)):
            self.assertEqual(pl.due_editions(), ["midday", "afternoon", "evening"])

    def test_an_edition_tried_and_skipped_is_not_tried_again_today(self):
        with mock.patch.object(pl, "now", lambda: self.at(20, 30)):
            self.assertIsNone(pl.hot_slot(mock=True, edition="evening"))   # an hour's lead would land after 21:00
            self.assertNotIn("evening", pl.due_editions())
        with mock.patch.object(pl, "now", lambda: self.at(20, 30, day=20)):
            self.assertIn("evening", pl.due_editions())                     # a new day

    def test_a_schedule_that_fires_hours_late_does_not_write_tonights_post_at_midnight(self):
        with mock.patch.object(pl, "now", lambda: self.at(0, 21, day=20)):
            self.assertIsNone(pl.hot_slot(mock=True, edition="evening"))
            self.assertNotIn("evening", pl.due_editions())
        for edition, (h, m) in (("morning", (8, 25)), ("midday", (11, 25)), ("afternoon", (14, 10)), ("evening", (18, 10))):
            with mock.patch.object(pl, "now", lambda h=h, m=m: self.at(h, m, day=21)):   # the listener's times
                self.assertIsNotNone(pl.hot_slot(mock=True, edition=edition), edition)

    def test_an_edition_written_hours_early_is_written_again_on_time(self):
        self.week([{"id": "2026-w47-hot-1120e", "hot": True, "status": "awaiting", "template": "sauti",
                    "publish_at": "2026-11-20T19:30:00+03:00", "drafted_at": "2026-11-20T00:56:00+03:00"}],
                  label="2026-W47")
        with mock.patch.object(pl, "now", lambda: self.at(18, 10, day=20)):
            self.assertEqual(pl.hot_slot(mock=True, edition="evening"), "2026-W47")
        posts = {p["id"]: p for p in pl.load_week("2026-W47")["posts"]}
        self.assertEqual(posts["2026-w47-hot-1120e-early"]["status"], "superseded")
        self.assertEqual(posts["2026-w47-hot-1120e"]["status"], "planned")

    def test_an_early_edition_the_owner_approved_stays(self):
        self.week([{"id": "2026-w47-hot-1120e", "hot": True, "status": "approved", "template": "sauti",
                    "publish_at": "2026-11-20T19:30:00+03:00", "drafted_at": "2026-11-20T00:56:00+03:00"}],
                  label="2026-W47")
        with mock.patch.object(pl, "now", lambda: self.at(18, 10, day=20)):
            self.assertIsNone(pl.hot_slot(mock=True, edition="evening"))

    def test_a_post_whose_writing_failed_is_found(self):
        self.week([{"id": "2026-w47-hot-1119m", "hot": True, "status": "planned", "template": "sauti",
                    "publish_at": "2026-11-19T20:15:00+03:00"},
                   {"id": "2026-w47-hot-1119", "hot": True, "status": "published", "template": "sauti",
                    "publish_at": "2026-11-19T12:45:00+03:00"}], label="2026-W47")
        with mock.patch.object(pl, "now", lambda: self.at(16, 0)):
            self.assertEqual(pl.stuck_hot("2026-W47"), ["2026-w47-hot-1119m"])
        with mock.patch.object(pl, "now", lambda: self.at(20, 30)):
            self.assertEqual(pl.stuck_hot("2026-W47"), [])                  # its time has passed

    def test_a_writer_outage_does_not_stop_the_run(self):
        # 25 Nov 19:01: every free writer was busy and the whole news run failed: nothing rendered, sent or published
        done = []

        def busy(*a, **k):
            raise RuntimeError("no free writer answered: Gemini high demand; Groq too big; OpenRouter 429")
        with mock.patch.object(pl, "now", lambda: self.at(10, 0)), mock.patch.object(pl, "draft", busy), \
                mock.patch.object(pl, "render_week", lambda *a: done.append("render")), \
                mock.patch.object(pl, "ask", lambda *a, **k: done.append("ask")), \
                mock.patch.object(pl, "auto_approve", lambda **k: done.append("approve")):
            pl.main(["hot", "--due", "--mock", "--dry-run"])
        self.assertEqual(done, ["render", "ask", "approve"])

    def test_hot_due_plans_every_waiting_edition(self):
        with mock.patch.object(pl, "now", lambda: self.at(12, 0)), \
                mock.patch.object(pl, "draft", lambda *a, **k: None), mock.patch.object(pl, "render_week", lambda *a: None), \
                mock.patch.object(pl, "ask", lambda *a, **k: None), mock.patch.object(pl, "auto_approve", lambda **k: None):
            pl.main(["hot", "--due", "--mock", "--dry-run"])
            ids = {p["id"] for p in pl.load_week("2026-W47")["posts"]}
        self.assertTrue({"2026-w47-hot-1119m", "2026-w47-hot-1119"} <= ids)


class TrackerTests(TempWeeks):
    def test_tracker_turns_next_week_into_project_checks(self):
        ids = pl.tracker("2026-W43")
        posts = pl.load_week("2026-W43")["posts"]
        checks = [p for p in posts if p["template"] == "promise"]
        polls = [p for p in posts if p["template"] == "glasspoll"]
        self.assertEqual(len(ids), len(posts))
        self.assertEqual({p["angle"] for p in checks}, {"done", "stalled", "ignored", "diverted"})
        self.assertTrue(all(p["series"] == "Development Tracker" and p["status"] == "planned" for p in posts))
        self.assertTrue(polls and all(p["angle"] == "tracker_poll" for p in polls))
        self.assertEqual(len({p["id"] for p in posts}), len(posts))

    def test_tracker_never_replans_a_week_with_decisions(self):
        pl.tracker("2026-W43")
        data = pl.load_week("2026-W43")
        data["posts"][0]["status"] = "approved"
        pl.save_week(data)
        self.assertEqual(pl.tracker("2026-W43"), [])

    def test_new_verdicts_pass_the_guard(self):
        import guard
        for v in ("ignored", "diverted"):
            errs = guard.check({"template": "promise", "verdict": v}).errors
            self.assertFalse(any(e.startswith("'verdict' must be one of") for e in errs), errs)
        self.assertTrue(any(e.startswith("'verdict' must be one of") for e in guard.check({"template": "promise", "verdict": "x"}).errors))


class TimelinessTests(TempWeeks):
    def test_weekly_run_writes_only_the_next_few_days(self):
        t = pl.now()
        self.week([{"id": "soon", "template": "sauti", "status": "planned", "publish_at": (t + pl.dt.timedelta(days=2)).isoformat()},
                   {"id": "later", "template": "sauti", "status": "planned", "publish_at": (t + pl.dt.timedelta(days=6)).isoformat()}])
        import draft as drafter
        seen = []
        with mock.patch.object(drafter, "draft_week", lambda label, todo, lanes, mock=False: (seen.extend(p["id"] for p in todo) or
                                                                                          [dict(p, status="drafted") for p in todo], {})):
            pl.draft("2026-W41")
        self.assertEqual(seen, ["soon"])
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual((posts["soon"]["status"], posts["later"]["status"]), ("drafted", "planned"))
        self.assertIn("drafted_at", posts["soon"])

    def test_stale_post_is_held_before_it_goes_out(self):
        t = pl.now()
        old = (t - pl.dt.timedelta(days=5)).isoformat()
        self.week([{"id": "a", "template": "promise", "status": "approved", "publish_at": (t + pl.dt.timedelta(hours=10)).isoformat(),
                    "drafted_at": old, "message": "The Kitale market is still stalled."},
                   {"id": "b", "template": "sauti", "status": "approved", "publish_at": (t + pl.dt.timedelta(hours=12)).isoformat(),
                    "drafted_at": old, "message": "Still true."},
                   {"id": "c", "template": "sauti", "status": "approved", "publish_at": (t + pl.dt.timedelta(days=3)).isoformat(),
                    "drafted_at": old, "message": "Not due yet."}])
        import draft as drafter
        answers = {"The Kitale": '{"verdict": "outdated", "reason": "The market was opened on 20 Oct."}'}
        calls = []

        def judge(system, user, max_tokens=400, model=None):
            calls.append(user)
            return next((v for k, v in answers.items() if k in user), '{"verdict": "ok", "reason": ""}')
        with mock.patch.object(drafter, "call_claude", judge), mock.patch.object(pl, "_notify", lambda t: None):
            self.assertEqual(pl.freshness_check(), ["a"])
            self.assertEqual(pl.freshness_check(), [])   # each post is checked once
        posts = {p["id"]: p for p in pl.load_week("2026-W41")["posts"]}
        self.assertEqual(posts["a"]["status"], "needs_human")
        self.assertTrue(posts["a"]["guard"]["errors"][-1].startswith("outdated:"))
        self.assertEqual(posts["b"]["status"], "approved")
        self.assertEqual(len(calls), 2)   # c is not due yet

    def test_written_ahead_post_cannot_say_today(self):
        import guard
        errs = guard.check({"template": "sauti", "message": "MPs vote today on the fuel levy."}).errors
        self.assertTrue(any("'today'" in e for e in errs))
        self.assertFalse(any("'today'" in e for e in guard.check({"template": "sauti", "hot": True,
                                                                    "message": "MPs vote today on the fuel levy."}).errors))


class FalsePositiveTests(unittest.TestCase):
    def test_fuel_pump_is_not_crypto(self):
        import guard
        ok = guard.check({"template": "sauti", "line": "Pump prices go up again", "caption": "Pump prices rose on 14 Oct."})
        self.assertFalse(any("crypto" in e for e in ok.errors))
        bad = guard.check({"template": "sauti", "line": "Pump and dump this token", "caption": "x"})
        self.assertTrue(any("crypto" in e for e in bad.errors))

    def test_betting_news_is_not_betting_promotion(self):
        import guard
        news = guard.check({"template": "money", "what": "Treasury raised the betting tax; MPs are at odds over it",
                            "caption": "Excise on betting rose to 20%."})
        self.assertFalse(any("betting" in e for e in news.errors))
        promo = guard.check({"template": "sauti", "line": "Place your bets on the mega jackpot", "caption": "x"})
        self.assertTrue(any("betting" in e for e in promo.errors))

if __name__ == "__main__":
    unittest.main()


class ComicTests(unittest.TestCase):
    PANELS = [
        {"bg": "pwani", "left": {"who": "mama_mboga", "pose": "phone", "say": "Eh!", "sms": "Send it back"}},
        {"bg": "jua", "left": {"who": "shosh", "pose": "think", "say": "Hmm?"},
         "right": {"who": "makanga", "pose": "point", "say": "Check first!"}},
        {"bg": "waridi", "right": {"who": "jua", "say": "Usiibiwe!"}},
    ]

    def test_sms_points_at_the_phone_and_speech_at_the_head(self):
        import render
        import brandkit as bk
        layout = render.comic_layout(self.PANELS, 1080, 7)
        first = layout[0]
        speech, sms = sorted(first["bubbles"], key=lambda b: b["sms"])
        j = bk.skeleton(185, first["top"] + 330 - 34, "phone", 1.12)
        self.assertAlmostEqual(speech["target"][1], j["head"][1])
        self.assertLess(sms["target"][1], j["r_hand"][1])  # just above the hand, where the phone is
        self.assertNotEqual(speech["slot"], sms["slot"])

    def test_overlapping_bubbles_are_rejected(self):
        import render
        bad = [{"bg": "jua", "left": {"who": "boda", "say": "a"}, "right": {"who": "pro", "sms": "b"}}] + self.PANELS[1:]
        with self.assertRaises(ValueError):
            render.comic_layout(bad, 1080, 1)
        r = guard.check({"id": "c-1", "template": "vichekesho", "title": "t", "punch": "p", "caption": "x", "panels": bad})
        self.assertTrue(any("overlap" in e for e in r.errors))

    def test_bubbles_that_cannot_fit_are_rejected_at_draft_time(self):
        long = "Manze, hii CV imeandikwa na AI na bado haijaniletea kazi hata moja wiki hii."
        panels = [{"bg": "jua", "left": {"who": "student", "pose": "phone", "say": long, "sms": long[:88]},
                   "right": {"who": "techie", "pose": "think"}}] + self.PANELS[1:]
        r = guard.check({"id": "c-3", "template": "vichekesho", "title": "t", "punch": "p", "caption": "x", "panels": panels})
        self.assertTrue(any("too long to fit" in e for e in r.errors), r.errors)
        ok = guard.check({"id": "c-4", "template": "vichekesho", "title": "t", "punch": "p", "caption": "x",
                          "panels": self.PANELS})
        self.assertFalse(any("fit" in e for e in ok.errors), ok.errors)

    def test_comic_speech_is_checked_for_clean_content(self):
        panels = [dict(self.PANELS[0], left={"who": "boda", "say": "Wewe mjinga!"})] + self.PANELS[1:]
        r = guard.check({"id": "c-2", "template": "vichekesho", "title": "t", "punch": "p", "caption": "x", "panels": panels})
        self.assertTrue(any("mjinga" in e for e in r.errors))


SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss"><channel>
<item><title>man utd vs west ham</title><ht:approx_traffic>1000+</ht:approx_traffic>
 <ht:news_item><ht:news_item_title>Team news and live text</ht:news_item_title><ht:news_item_url>https://x.test/a</ht:news_item_url><ht:news_item_source>BBC</ht:news_item_source></ht:news_item></item>
<item><title>edwin sifuna presidential bid 2027</title><ht:approx_traffic>2000+</ht:approx_traffic></item>
<item><title>new phone launch</title><ht:approx_traffic>5,000+</ht:approx_traffic>
 <ht:news_item><ht:news_item_title>Tragic accident at launch venue</ht:news_item_title></ht:news_item></item>
</channel></rss>"""


class TrendTests(unittest.TestCase):
    def test_parse_filter_and_prompt(self):
        import trends

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return SAMPLE_RSS

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(trends, "OUT", Path(d) / "trends.json"), \
                mock.patch.object(trends.urllib.request, "urlopen", lambda *a, **k: Resp()):
            data = trends.collect(("KE",))
            titles = [t["title"] for t in data["safe"]]
            # tragedy dropped; politics kept and flagged civic (sorted by traffic)
            self.assertEqual(titles, ["edwin sifuna presidential bid 2027", "man utd vs west ham"])
            self.assertTrue(data["safe"][0].get("civic"))
            self.assertFalse(data["safe"][1].get("civic"))
            self.assertEqual(len(data["dropped"]), 1)
            block = trends.prompt_block()
            self.assertIn("man utd vs west ham", block)
            self.assertIn("Team news", block)

    def test_fetch_failure_never_blocks(self):
        import trends
        with tempfile.TemporaryDirectory() as d, mock.patch.object(trends, "OUT", Path(d) / "t.json"), \
                mock.patch.object(trends.urllib.request, "urlopen", side_effect=OSError("offline")):
            data = trends.collect(("KE",))
        self.assertEqual(data["safe"], [])
        self.assertIn("KE", data["errors"])


def _has_browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@unittest.skipUnless(_has_browser(), "needs Playwright Chromium")
class VisualQATests(unittest.TestCase):
    def test_qa_passes_launch_posts_and_catches_a_broken_layout(self):
        import render
        posts = json.loads((HERE / "content" / "posts.json").read_text(encoding="utf-8"))["posts"]
        good = next(p for p in posts if p["template"] == "hack")
        # far more text than the guard allows: even after auto-fit shrinks it, it overflows, and QA must catch it
        broken = {**good, "id": "qa-broken", "moves": ["Record the whole lecture on your phone and keep it safe " * 5] * 4}
        with tempfile.TemporaryDirectory() as d:
            qa = {}
            render.render([good, broken], Path(d), qa=qa)
        self.assertEqual(qa[good["id"]], [])
        self.assertTrue(any(k in i["what"] for i in qa["qa-broken"] for k in ("collides", "off the canvas", "wider than its box")))


class CriticTests(unittest.TestCase):
    def test_weak_post_is_rewritten_only_if_it_scores_higher(self):
        import draft
        base = json.loads((HERE / "content" / "posts.json").read_text(encoding="utf-8"))["posts"]
        hack = next(p for p in base if p["template"] == "hack")
        strong = next(p for p in base if p["template"] == "cap")
        slots = [{"id": "w-1", "template": "hack", "bg": "usiku", "lane": "campus", "publish_at": "2026-10-05T07:30:00+03:00"},
                 {"id": "w-2", "template": "cap", "bg": "usiku", "lane": "campus", "publish_at": "2026-10-06T12:45:00+03:00"}]
        posts = [{**hack, "id": "w-1", "status": "drafted"}, {**strong, "id": "w-2", "status": "drafted"}]
        better_title = "Your lecture as notes before the matatu hits town"
        calls = []

        def fake_claude(system, user, max_tokens=12000, **_kw):
            calls.append(system[:30])
            if system.startswith("You are the toughest editor"):
                weak_round = "matatu" not in user
                s1 = 5 if weak_round else 9
                return json.dumps({"scores": [
                    {"id": "w-1", "hook": s1, "send": s1, "clarity": s1, "fresh": s1, "voice": s1, "craft": s1, "note": "Generic hook."},
                    {"id": "w-2", "hook": 8, "send": 8, "clarity": 8, "fresh": 8, "voice": 8, "craft": 8, "note": "Fine."}]})
            return json.dumps({"posts": [{**hack, "id": "w-1", "title": better_title}]})

        with mock.patch.object(draft, "call_claude", fake_claude):
            out = draft.elevate("2026-W41", slots, {}, posts)
        by = {p["id"]: p for p in out}
        self.assertEqual(by["w-1"]["title"], better_title)
        self.assertEqual(by["w-1"]["critic"]["avg"], 9.0)
        self.assertEqual(by["w-2"]["critic"]["avg"], 8.0)
        self.assertEqual(len(calls), 3)  # score, rewrite, re-score


class NeverTwice(TempWeeks):
    """16 Oct and 8 Nov: a second run, started from the state saved before the first run marked the post published,
    posted the same Reel again everywhere. Before posting, the system looks at its own newest Instagram posts."""

    def test_a_post_already_on_instagram_is_not_posted_again(self):
        past = (pl.now() - dt.timedelta(minutes=5)).isoformat()
        self.week([{"id": "d7", "status": "approved", "publish_at": past, "caption": "MPs approved changes. #KenyaOnRecord",
                    "reel": True}])
        stamp = (pl.now() - dt.timedelta(minutes=4)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        posted = []
        with mock.patch.dict(os.environ, {"META_IG_USER_ID": "ig"}), \
                mock.patch.object(pl, "graph_get", lambda path, fields: {"data": [
                    {"id": "180", "caption": "MPs approved changes. #KenyaOnRecord", "timestamp": stamp}]}), \
                mock.patch.object(pl, "meta_ready", lambda: True), \
                mock.patch.object(pl, "publish_instagram", lambda label, members: posted.append(1) or "new"):
            pl.publish()
        self.assertEqual(posted, [])
        post = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual((post["status"], post["ig_id"], post["duplicate_avoided"]), ("published", "180", True))

    def test_an_old_post_with_the_same_words_does_not_block(self):
        stamp = (pl.now() - dt.timedelta(days=5)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        with mock.patch.dict(os.environ, {"META_IG_USER_ID": "ig"}), \
                mock.patch.object(pl, "graph_get", lambda path, fields: {"data": [{"id": "1", "caption": "Same", "timestamp": stamp}]}):
            self.assertIsNone(pl.already_on_instagram({"id": "x", "caption": "Same", "reel": True}))


class ReelPublishTests(TempWeeks):
    @property
    def PAST(self):
        return (pl.now() - dt.timedelta(hours=1)).isoformat()

    def test_reel_waits_for_processing_and_checks_media_types(self):
        self.week([{"id": "r", "status": "approved", "publish_at": self.PAST, "caption": "c", "reel": True}])
        calls, statuses = [], iter(["IN_PROGRESS", "FINISHED", "FINISHED"])

        def fake_http(method, url, fields=None, files=None, timeout=60):
            calls.append((method, url.split("/v26.0/")[-1].split("?")[0], dict(fields or {})))
            if method == "GET":
                return {"status_code": next(statuses)}
            return {"id": f"id{len(calls)}"}

        checked = []
        with mock.patch.object(pl, "http", fake_http), mock.patch.object(pl, "already_on_instagram", lambda post: None), \
                mock.patch.object(pl, "preflight", lambda url, kind: checked.append((url.rsplit(".", 1)[-1], kind))):
            pl.publish()
        media = next(f for m, p, f in calls if p == "ig/media")
        self.assertEqual(media["media_type"], "REELS")
        self.assertTrue(media["video_url"].endswith("/exports/2026-W41/r.mp4"))
        self.assertEqual(sum(1 for m, p, f in calls if m == "GET"), 3)  # Reel polled until FINISHED, then its Story
        self.assertIn(("mp4", "video"), checked)
        story = [f for m, p, f in calls if p == "ig/media" and f.get("media_type") == "STORIES"]
        self.assertTrue(story and story[0]["video_url"].endswith("/r.mp4"))   # the Reel also went to the Story
        post = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual(post["status"], "published")
        self.assertTrue(post.get("story_id"))

    def test_a_failed_story_never_undoes_the_post(self):
        self.week([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "c"}])

        def fake_http(method, url, fields=None, files=None, timeout=60):
            if (fields or {}).get("media_type") == "STORIES":
                raise RuntimeError("stories not allowed")
            return {"id": "x1"}
        with mock.patch.object(pl, "http", fake_http), mock.patch.object(pl, "preflight", lambda u, k: None):
            pl.publish()
        post = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual(post["status"], "published")
        self.assertNotIn("story_id", post)

    def test_every_post_also_goes_on_the_facebook_story(self):
        self.week([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "c"},
                   {"id": "r", "status": "approved", "publish_at": self.PAST, "caption": "c", "reel": True}])
        calls = []

        def fake_http(method, url, fields=None, files=None, timeout=60):
            calls.append((url.split("/v26.0/")[-1].split("?")[0], dict(fields or {})))
            return {"id": f"id{len(calls)}", "status_code": "FINISHED"}
        with mock.patch.object(pl, "http", fake_http), mock.patch.object(pl, "preflight", lambda u, k: None), \
                mock.patch.object(pl, "FEED_GAP", dt.timedelta(0)):   # both in one run here; spacing is tested on its own
            pl.publish()
        unpublished = [f for p, f in calls if p.endswith("/photos") and f.get("published") == "false"]
        self.assertEqual(len(unpublished), 2)
        self.assertTrue(any(f["url"].endswith("/p.jpg") for f in unpublished))
        self.assertTrue(any(f["url"].endswith("/r-cover.jpg") for f in unpublished))   # a Reel's story is its cover
        self.assertEqual(sum(1 for p, f in calls if p.endswith("/photo_stories")), 2)
        posts = {x["id"]: x for x in pl.load_week("2026-W41")["posts"]}
        self.assertTrue(posts["p"].get("fb_story_id"))

    def test_a_failed_facebook_story_never_undoes_the_post(self):
        self.week([{"id": "p", "status": "approved", "publish_at": self.PAST, "caption": "c"}])

        def fake_http(method, url, fields=None, files=None, timeout=60):
            if "photo_stories" in url:
                raise RuntimeError("not allowed")
            return {"id": "x1"}
        with mock.patch.object(pl, "http", fake_http), mock.patch.object(pl, "preflight", lambda u, k: None):
            pl.publish()
        post = pl.load_week("2026-W41")["posts"][0]
        self.assertEqual(post["status"], "published")
        self.assertNotIn("fb_story_id", post)

    def test_wrong_content_type_blocks_publishing(self):
        class Resp:
            headers = {"Content-Type": "text/plain; charset=utf-8"}
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.object(pl.urllib.request, "urlopen", lambda *a, **k: Resp()):
            with self.assertRaises(RuntimeError) as ctx:
                REAL_PREFLIGHT("https://x.test/a.mp4", "video")
        self.assertIn("text/plain", str(ctx.exception))


@mock.patch.dict(os.environ, {"JUA_PAID_OK": "yes"})   # these test the paid Claude path itself
class WriterNetworkDrops(unittest.TestCase):
    def test_a_dropped_connection_is_retried_not_fatal(self):
        import http.client
        import draft
        calls = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps({"content": [{"type": "text", "text": "ok"}], "usage": {}}).encode()

        def fake_open(req, timeout=0):
            calls.append(1)
            if len(calls) == 1:
                raise http.client.RemoteDisconnected("Remote end closed connection without response")
            return Resp()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), mock.patch.object(draft.urllib.request, "urlopen", fake_open), \
                mock.patch.object(draft.time, "sleep", lambda s: None):
            out = draft._anthropic("s", "u")
        self.assertEqual(len(calls), 2)
        self.assertEqual(out, "ok")
