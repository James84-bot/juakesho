"""The reviewer's check of 29 Nov: four flaws found by reading the day's code and tracing the week's posts.
No network: the writer, the editor and the news list are replaced."""
import datetime as dt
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
import marks  # noqa: E402
import news  # noqa: E402
import pipeline as pl  # noqa: E402

EAT = dt.timezone(dt.timedelta(hours=3))
NOW = dt.datetime(2026, 11, 28, 15, 34, tzinfo=EAT)
PEOPLE_DAILY = {"outlet": "People Daily", "title": "Maraga revisits Nyandarua potato crisis, links farmers’ losses to corruption",
                "link": "https://news.google.com/rss/articles/pd-maraga", "published": "2026-11-27T08:00:00+00:00"}
SLOT = {"id": "2026-w48-hot-1129-r4", "template": "sauti", "bg": "usiku", "lane": "everyone", "hot": True,
        "publish_at": "2026-11-29T12:45:00+03:00"}


def news_post(pid, line, **extra):
    return {"id": pid, "template": "sauti", "bg": "usiku", "lane": "everyone", "hot": True, "beat": "life",
            "publish_at": "2026-11-28T15:32:00+03:00", "status": "approved", "drafted_at": "2026-11-28T12:39:00+03:00",
            "message": line, "line": line, "beats": [line, "b", "c"], "caption": line, "source": "Kenyans.co.ke, 2026-11-28",
            "guard": {"errors": [], "warnings": []}, **extra}


class Sources(unittest.TestCase):
    def merged(self, source, listed):
        written = {"id": SLOT["id"], "template": "sauti", "line": "Former CJ Maraga blames *corruption* for losses.",
                   "beats": ["Maraga links potato losses to corruption.", "Potatoes rot in Nyandarua.",
                             "What did you pay for a kilo?"], "source": source, "source_links": listed}
        with mock.patch.object(news, "refs", lambda *a, **k: {"n7": PEOPLE_DAILY}):
            return draft._merge([SLOT], [written])[0]

    def test_an_invented_source_cannot_ride_on_a_collected_reports_link(self):
        # the writer names a report nobody collected and gives it the real People Daily link
        got = self.merged("Auditor-General report, 2026", [
            {"outlet": "Auditor-General", "title": "Auditor-General report on Nyandarua potato losses", "link": PEOPLE_DAILY["link"]}])
        self.assertEqual(got["source_links"], [{"outlet": "People Daily", "title": PEOPLE_DAILY["title"],
                                                "link": PEOPLE_DAILY["link"], "published": "2026-11-27"}])
        self.assertIn("Auditor-General", guard.source_problem(got))   # held, so the Sources comment never prints it

    def test_the_real_outlet_is_not_blamed_when_the_writer_relabels_its_link(self):
        got = self.merged("n7", [{"outlet": "Auditor-General", "title": "x", "link": PEOPLE_DAILY["link"]}])
        self.assertEqual(guard.source_problem(got), "")
        self.assertEqual(got["source"], "People Daily, 2026-11-27")

    def test_a_report_listed_twice_is_kept_once(self):
        got = self.merged("n7", [dict(PEOPLE_DAILY), dict(PEOPLE_DAILY)])
        self.assertEqual(len(got["source_links"]), 1)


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


class ScoredOnlyWhenTheScoreDecides(TempWeeks):
    CLIP = {"id": "2026-w48-tazama-1", "template": "tazama", "status": "awaiting", "hook": ["Watch this."],
            "verdict": ["One.", "Two."], "caption": "A clip you sent.", "publish_at": "2026-11-28T18:00:00+03:00",
            "rights_kind": "owner", "guard": {"errors": [], "warnings": []}}

    def test_a_clip_you_sent_is_never_sent_to_the_editor(self):
        self.week([dict(self.CLIP)])
        self.assertEqual(pl.auto_ok(self.CLIP), "")   # your clip is the decision: it goes out by itself
        asked = []   # (rescore() catches every error from the editor, so a failing stand-in would not show)

        def weak(posts):
            asked.extend(p["id"] for p in posts)
            return {p["id"]: {"avg": 5.0, "note": "Weak hook."} for p in posts}
        with mock.patch.object(draft, "critique", weak):
            self.assertEqual(pl.rescore(), [])
        self.assertEqual(asked, [])
        self.assertEqual(pl.auto_ok(self.posts()["2026-w48-tazama-1"]), "")

    def test_words_you_approved_are_not_scored_again(self):
        post = news_post("2026-w48-hot-1128", "KRA will audit every till.", status="awaiting", words_approved=True)
        self.assertFalse(pl.unscored(post))

    def test_a_news_post_the_editor_never_read_still_is(self):
        self.assertTrue(pl.unscored(news_post("2026-w48-hot-1128", "KRA will audit every till.", status="awaiting")))


class OneStoryADay(TempWeeks):
    AFTERNOON = "FKF warns parents not to pay any fee for unauthorised football trials across five counties."
    MIDDAY_AGAIN = "FKF warns parents against paying for fake football trials in 5 counties."

    def test_the_same_story_as_another_of_todays_news_posts(self):
        first = news_post("2026-w48-hot-1128a", self.AFTERNOON)
        again = news_post("2026-w48-hot-1128-r5", self.MIDDAY_AGAIN, status="drafted")
        self.assertEqual(pl.told_today(again, [first])["id"], "2026-w48-hot-1128a")
        other = news_post("2026-w48-hot-1128-r5", "Kenya Airways warns that its earnings will fall by 25%.", status="drafted")
        self.assertIsNone(pl.told_today(other, [first]))
        # a version that was replaced or closed is not going out, another day's post is another day's, and a planned
        # series post is not a news post
        self.assertIsNone(pl.told_today(again, [{**first, "status": "awaiting", "replaced_by": "x"}]))
        self.assertIsNone(pl.told_today(again, [{**first, "status": "dropped"}]))
        self.assertIsNone(pl.told_today(again, [{**first, "publish_at": "2026-11-27T15:32:00+03:00"}]))
        self.assertIsNone(pl.told_today({**again, "hot": False}, [first]))

    def test_a_replacement_on_a_story_already_written_today_is_held(self):
        first = news_post("2026-w48-hot-1128a", self.AFTERNOON)
        slot = {"id": "2026-w48-hot-1128-r5", "template": "sauti", "bg": "usiku", "lane": "everyone", "hot": True,
                "publish_at": "2026-11-28T15:52:00+03:00", "status": "planned", "version": 4}
        self.week([first, slot])
        written = news_post("2026-w48-hot-1128-r5", self.MIDDAY_AGAIN, status="drafted",
                            publish_at="2026-11-28T15:52:00+03:00")
        with mock.patch.object(draft, "draft_week", lambda *a, **k: ([written], {})):
            pl.draft("2026-W48", horizon=None)
        p = self.posts()["2026-w48-hot-1128-r5"]
        self.assertIn("same story as 2026-w48-hot-1128a", p["guard"]["errors"][0])
        self.assertEqual(pl.auto_ok(p), "failed a guard rule")   # never out by itself; the next run writes another


class FlagsOnlyForACountryNamedByName(unittest.TestCase):
    def flags(self, line):
        return marks.countries({"line": line})

    def test_people_cities_and_gangs_at_home_get_no_foreign_flag(self):
        for line in ("Somali traders in Eastleigh protest new county levy.",
                     "Kenyan Somali elders in Garissa demand new ID vetting rules.",
                     "Indian community in Kisumu donates dialysis machines to county hospital.",
                     "Police arrest suspected Gaza gang members in Kayole.",
                     "Taliban boda boda group clashes with police in Kayole.",
                     "Congo residents in Kawangware protest demolitions.",
                     "Ruto meets EU envoys in Brussels over the trade deal.",
                     "AU summit in Addis Ababa backs the reform plan.",
                     "French beans farmers in Kirinyaga count losses after export ban.",
                     "London Distillers ordered to stop polluting Athi River.",
                     "China Square reopens at Unicity Mall after traders' protest."):
            self.assertEqual(self.flags(line), [], line)

    def test_a_country_named_by_name_still_gets_its_flag(self):
        self.assertEqual(self.flags("Indonesia and Kenya launch negotiations for a preferential trade agreement."),
                         ["Kenya", "Indonesia"])
        self.assertEqual(self.flags("DR Congo and Türkiye joined the talks in Nairobi."), ["Kenya", "DRC", "Türkiye"])
        self.assertEqual(self.flags("The US and the United Kingdom sign a new trade deal."), ["US", "UK"])
        self.assertEqual(self.flags("Somalia and Kenya reopen the Mandera border."), ["Kenya", "Somalia"])


class TheEditorScoresDemandItself(unittest.TestCase):
    def test_the_writers_own_demand_field_is_not_shown_to_the_editor(self):
        post = news_post("2026-w48-hot-1129e", "President Ruto defended SHA.", demand=2)
        seen = draft.critic_view(post)
        self.assertNotIn("demand", seen)
        self.assertEqual(seen["message"], "President Ruto defended SHA.")   # its words still are


class BodiesAreNotShouting(unittest.TestCase):
    def test_the_names_of_bodies_in_the_news_are_not_capitals_for_effect(self):
        # the 29 Nov afternoon version that was held with no score: a deal between football bodies
        self.assertEqual(guard._shouting("FKF and KEFWA signed an MOU backed by FIFPRO to protect player rights."), "")
        self.assertEqual(guard._shouting("CAF and FIFA condemned the scenes at the FKF meeting before AFCON 2027."), "")
        self.assertIn("words in capitals", guard._shouting("This is HUGE and you MUST see it NOW."))


# ---------------------------------------------------------------------------------------------------------------
# Reach (29 Nov, second pass): what the numbers in state/learnings.json and state/stats.jsonl showed
# ---------------------------------------------------------------------------------------------------------------
class NewsKeepsItsTime(TempWeeks):
    WRITTEN = {"morning": (8, 25), "midday": (11, 25), "afternoon": (14, 10), "evening": (18, 10)}   # the listener's clock

    def lands(self, day: dt.date) -> dict:
        """Where each of the day's four editions is planned, written at its usual time, in a week planned from the
        calendar as it stands."""
        out = {}
        for edition, (h, m) in self.WRITTEN.items():
            at = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=EAT)
            with mock.patch.object(pl, "now", lambda at=at: at):
                label = pl.hot_slot(mock=True, edition=edition)
                self.assertIsNotNone(label, f"{day} {edition} was skipped")
                out[edition] = pl.load_week(label)["posts"][-1]["publish_at"][11:16]
        return out

    def test_every_edition_of_the_week_goes_out_at_its_own_time(self):
        with mock.patch.object(pl, "now", lambda: dt.datetime(2026, 12, 6, 17, 0, tzinfo=EAT)):
            pl.plan("2026-W50")
        own = {name: "%02d:%02d" % e["time"] for name, e in pl.EDITIONS.items()}
        for d in range(7):   # Mon 7 Dec .. Sun 13 Dec 2026
            day = dt.date(2026, 12, 7) + dt.timedelta(days=d)
            self.assertEqual(self.lands(day), own, f"{day:%A}")

    def test_a_post_on_the_editions_own_time_moves_it_an_hour_not_to_the_evening(self):
        # 24 Nov: "Kenya at its best" sat on the midday edition's 12:45 and the news went to 17:15
        self.week([{"id": "2026-w50-d2-kenya", "template": "kenya", "status": "approved",
                    "publish_at": "2026-12-08T12:45:00+03:00"}], label="2026-W50")
        got = self.lands(dt.date(2026, 12, 8))
        self.assertEqual(got["midday"], "13:45")
        self.assertEqual((got["morning"], got["afternoon"], got["evening"]), ("09:45", "15:30", "19:30"))


class BreakingIsForNewsThatGoesOut(TempWeeks):
    NOW = dt.datetime(2026, 11, 19, 18, 41, tzinfo=EAT)

    def cluster(self, title, topic=""):
        items = [{"title": title, "outlet": o, "link": f"https://n.test/{o}/{abs(hash(title))}", "topic": topic,
                  "published": "2026-11-19T15:00:00+00:00"} for o in ("Daily Nation", "The Star, Kenya", "Tuko News")]
        return {"title": title, "outlets": sorted(x["outlet"] for x in items), "items": items}

    def breaking(self, pid, status, errors=()):
        return news_post(pid, f"Story {pid}", status=status, breaking={"title": f"Story {pid}", "outlets": []},
                         publish_at="2026-11-19T18:00:00+03:00", guard={"errors": list(errors), "warnings": []})

    def plan(self, posts, clusters):
        self.week(posts, label="2026-W47")
        with mock.patch.object(pl, "now", lambda: self.NOW), mock.patch.object(news, "breaking", lambda: clusters):
            return pl.hot_slot(edition="breaking")

    def test_a_held_breaking_post_does_not_use_up_the_day(self):
        court = self.cluster("High Court suspends the new housing levy rate for all workers")
        went_out = self.breaking("2026-w47-hot-1119b1743", "published")
        held = self.breaking("2026-w47-hot-1119b1811", "awaiting", ["weak: editor scored 3.1/10. Not what Kenya is on."])
        self.assertEqual(self.plan([went_out, held], [court]), "2026-W47")
        self.assertEqual(pl.load_week("2026-W47")["posts"][-1]["breaking"]["title"], court["title"])

    def test_two_that_went_out_are_the_days_two(self):
        court = self.cluster("High Court suspends the new housing levy rate for all workers")
        posts = [self.breaking("2026-w47-hot-1119b1743", "published"), self.breaking("2026-w47-hot-1119b1811", "approved")]
        self.assertIsNone(self.plan(posts, [court]))

    def test_and_no_more_than_four_are_written_in_a_day(self):
        court = self.cluster("High Court suspends the new housing levy rate for all workers")
        posts = [self.breaking(f"2026-w47-hot-1119b0{n}40", "needs_human", ["weak"]) for n in range(pl.BREAKING_TRIES)]
        self.assertIsNone(self.plan(posts, [court]))

    def test_kenyan_news_comes_before_a_foreign_clubs(self):
        club = self.cluster("Manchester United sack manager after derby defeat at Old Trafford", topic="sport_world")
        court = self.cluster("High Court suspends the new housing levy rate for all workers", topic="news")
        self.assertTrue(news.world_sport(club))
        self.assertFalse(news.world_sport(court))
        self.assertEqual(self.plan([], [club, court]), "2026-W47")   # the club story is listed first: more newsrooms
        self.assertEqual(pl.load_week("2026-W47")["posts"][-1]["breaking"]["title"], court["title"])

    def test_a_foreign_clubs_story_is_still_taken_when_it_is_the_only_one(self):
        club = self.cluster("Manchester United sack manager after derby defeat at Old Trafford", topic="sport_world")
        self.assertEqual(self.plan([], [club]), "2026-W47")


class TheWriterLearnsFromNumbersThatMean_Something(unittest.TestCase):
    YOUTUBE = [{"id": f"y{n}", "series": "sauti", "opening": f"Opening {n}", "views": v}
               for n, v in enumerate((1205, 992, 440, 120, 30, 12))]

    def told(self, rows):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(draft.brands, "STATE", Path(tmp)):
            (Path(tmp) / "learnings.json").write_text(__import__("json").dumps(
                {"top": rows[:5], "bottom": rows[-3:], "all": rows, "youtube": self.YOUTUBE}), encoding="utf-8")
            return draft.learnings_text()

    def row(self, n, **acts):
        return {"id": f"p{n}", "series": "sauti", "lane": "everyone", "score": 10.0 - n, "opening": f"Instagram opening {n}",
                "reach": 30, "saved": 0, "shares": 0, "comments": 0, "likes": 1, "avg_watch_s": 9.0 - n, **acts}

    def test_instagrams_ranking_is_left_out_when_almost_nobody_acted(self):
        # 29 Nov: 62 posts, 4 saves, 8 shares, no comments; the top post led on 6 shares from a reach of 30
        said = self.told([self.row(0, shares=6), self.row(1, shares=2), *(self.row(n) for n in range(2, 8))])
        self.assertNotIn("WHAT WORKED LATELY ON INSTAGRAM", said)
        self.assertNotIn("Lean into what worked", said)
        self.assertIn("REEL OPENINGS THAT HELD VIEWERS", said)       # watch time still teaches
        self.assertIn("MOST VIEWED ON YOUTUBE SHORTS\n- 1205 views: Opening 0", said)

    def test_and_shown_again_once_people_do(self):
        said = self.told([self.row(n, shares=3, saved=2) for n in range(8)])   # 40 saves and shares
        self.assertIn("WHAT WORKED LATELY ON INSTAGRAM", said)


# ---------------------------------------------------------------------------------------------------------------
# Nothing false or mismatched goes out (29 Nov, third pass)
# ---------------------------------------------------------------------------------------------------------------
SHA = {"id": "2026-w48-hot-1129e", "template": "sauti", "hot": True, "beat": "politics",
       "line": "President Ruto defended *SHA* as critics called it a registration agency.",
       "message": "President Ruto defended SHA after Sifuna called it a registration agency.",
       "beats": ["President Ruto defended SHA against Sifuna's criticism.",
                 "President Ruto: “Matters of social health insurance is no longer a privilege for those who have jobs.”",
                 "Has your local clinic accepted your *SHA* cover this month?"],
       "caption": "President Ruto defended SHA and challenged critics to bring alternatives.",
       "action": "Tell us whether your clinic accepted your SHA cover.",
       "source_links": [{"outlet": "Capital FM News", "link": "https://c.test/1", "title":
                         "President Ruto challenges opposition to offer policy alternatives, defends SHA amid Sifuna criticism"}],
       "quotes": [{"speaker": "Ruto", "outlet": "Citizen Digital", "text": "Matters of social health insurance is no longer "
                   "a privilege for those who have jobs. Today mama mbogas with KSh.800 will get health insurance and "
                   "their bills will be paid up to a million shillings", "context": "Ruto added."}]}


class NumbersComeFromTheReports(unittest.TestCase):
    def test_a_phone_number_from_the_writers_memory(self):
        # the post that was auto-approved for 19:30 on 29 Nov: 719 is the Ministry's outbreak line, SHA's is 147
        post = {**SHA, "action": "Report any hospital denying SHA services to the Ministry of Health hotline 719."}
        self.assertEqual(guard.loose_phones(post), ["719"])
        self.assertEqual(guard.loose_phones({**SHA, "action": "Dial *147# to check your SHA cover."}), ["*147#"])
        self.assertEqual(guard.loose_phones({**SHA, "caption": "Call 0800 720 601 or SMS your ID number to 70000."}),
                         ["0800 720 601", "70000"])
        self.assertEqual(guard.loose_phones(SHA), [])
        self.assertTrue(any("719" in e for e in guard.check(post).errors))

    def test_a_number_the_report_gives_is_fine(self):
        told = {**SHA, "quotes": [{"speaker": "Duale", "text": "The number to call is 147, it is toll-free", "context": ""}],
                "action": "Call SHA's toll-free line 147 if a clinic turns you away."}
        self.assertEqual(guard.loose_phones(told), [])

    def test_money_and_shares_on_screen_must_be_in_a_headline_or_a_quote(self):
        post = {**SHA, "line": "President Ruto defended *SHA* as workers pay 2.75% of monthly wages."}
        self.assertEqual(guard.loose_figures(post), ["2.75%"])
        self.assertTrue(any("2.75%" in e for e in guard.check(post).errors))
        # the figure the quote gives, in the report's own form or ours
        self.assertEqual(guard.loose_figures({**SHA, "beats": [*SHA["beats"][:2], "Mama mbogas will pay Sh800."]}), [])
        # money glued to its currency is read too ("Sh514.33 billion" was skipped by the first draft of this rule)
        paye = {**SHA, "fact": "Workers paid Sh514.33 billion in PAYE while companies paid Sh281.39 billion."}
        self.assertEqual(guard.loose_figures(paye), ["Sh514.33 billion", "Sh281.39 billion"])

    def test_counts_dates_and_years_are_left_alone(self):
        calm = {**SHA, "beats": ["All 47 counties got the 2026/27 circular on 29 Nov 2026.", "Three officials signed it at 9am.",
                                 "Did your county act in 2027?"], "when": "29 Nov 2026"}
        self.assertEqual(guard.loose_figures(calm), [])

    def test_only_news_posts_with_their_reports_are_held_to_it(self):
        self.assertEqual(guard.loose_figures({**SHA, "hot": False, "line": "Workers pay 2.75% of wages."}), [])
        self.assertEqual(guard.loose_figures({**SHA, "source_links": [], "line": "Workers pay 2.75% of wages."}), [])


class ANewsPostRestsOnAReport(unittest.TestCase):
    def test_a_home_page_is_not_enough_for_a_news_post_to_go_out_by_itself(self):
        # 29 Nov: cited only https://www.cafonline.com and scored 6.9, 0.1 under the bar
        post = {"id": "2026-w48-hot-1129a-r5", "template": "sauti", "hot": True, "status": "awaiting",
                "source": "https://www.cafonline.com", "guard": {"errors": [], "warnings": []}, "critic": {"avg": 8.4}}
        self.assertEqual(pl.auto_ok(post), "a news post with no collected report behind it")
        self.assertEqual(pl.auto_ok({**post, "source_links": [{"outlet": "KBC", "title": "t", "link": "https://k.test"}]}), "")


class PicturesAndQuotesFromTheSameStory(unittest.TestCase):
    import posted as _posted
    LIVESTOCK = {"id": "2026-w48-hot-1129-r2", "template": "sauti", "hot": True,
                 "line": "Proposed Livestock Bill could weaken Kenya’s animal *disease* control across counties.",
                 "source_links": [{"outlet": "Citizen Digital", "link": "https://c.test/kva",
                                   "title": "KVA warns Livestock Bill could weaken Kenya’s animal disease control"}]}

    def test_a_report_on_another_story_is_not_this_posts_own(self):
        own = self._posted.own_story(self.LIVESTOCK)
        self.assertEqual(own({"title": "Senate committee calls for additional funding to strengthen livestock sector"}),
                         "another story")
        self.assertEqual(own({"title": "Vets warn Livestock Bill will weaken animal disease control"}), "")

    def test_a_series_post_and_a_post_with_no_report_are_not_held_to_it(self):
        other = {"title": "Senate committee calls for additional funding to strengthen livestock sector"}
        self.assertEqual(self._posted.own_story({**self.LIVESTOCK, "hot": False})(other), "")
        self.assertEqual(self._posted.own_story({**self.LIVESTOCK, "source_links": []})(other), "")

    def test_the_news_search_keeps_only_this_story(self):
        posted = self._posted
        paye = {"id": "2026-w48-hot-1126e", "template": "sauti", "hot": True, "event_query": "PAYE workers companies",
                "line": "Kenyan workers paid nearly *twice* as much income tax as companies in 2023/24.",
                "source_links": [{"outlet": "Capital FM Africa", "link": "https://c.test/paye", "title":
                                  "Kenyan workers paid nearly twice as much income tax as companies in 2023/24, report"}]}
        found = [{"link": "https://www.contractoruk.com/x", "outlet": "Contractor UK", "credit": "", "text": "",
                  "title": "The government wants substitution to count for less. Should contractors worry?"},
                 {"link": "https://s.test/paye", "outlet": "The Standard", "credit": "", "text": "",
                  "title": "Workers paid twice the income tax companies did, KRA report shows"}]
        with mock.patch.object(posted, "_note", lambda *a, **k: None):
            self.assertEqual([x["outlet"] for x in posted._same_story_only(paye, found)], ["The Standard"])


if __name__ == "__main__":
    unittest.main()


class ANewsSlotTakesItsBestVersion(TempWeeks):
    """29 Nov: the afternoon post was written five times, the fifth scored 6.9, and 15:30 went out empty; a bribery
    arrest six newsrooms carried scored 4.7 and never went out."""
    AT = dt.datetime(2026, 11, 29, 13, 20, tzinfo=EAT)
    LINK = [{"outlet": "KBC", "title": "Kenya Cup: Oilers and Kabras lead after Week Two", "link": "https://k.test/1"}]

    def version(self, n, avg, status="awaiting", voice=7, fair=7, errors=None, **extra):
        pid = "2026-w48-hot-1129a" + (f"-r{n + 1}" if n else "")
        return news_post(pid, f"Version {n}", **{
            "status": status, "version": n, "publish_at": "2026-11-29T15:32:00+03:00",
            "drafted_at": "2026-11-29T12:40:00+03:00", "source_links": self.LINK,
            "critic": {"avg": avg, "voice": voice, "fair": fair, "note": "n"},
            "guard": {"errors": [f"weak: editor scored {avg}/10. n"] if errors is None else errors, "warnings": []},
            **extra})

    def run_it(self, posts, at=None):
        self.week(posts)
        with mock.patch.object(pl, "now", lambda: at or self.AT), mock.patch.object(pl, "auto_approve_on", lambda: True):
            got = pl.auto_approve()
        return got, self.posts()

    def test_the_best_of_five_goes_out_and_the_rest_are_closed(self):
        got, after = self.run_it([self.version(0, 4.2), self.version(1, 3.2), self.version(2, 6.6), self.version(3, 5.0),
                                  self.version(4, 6.1)])
        self.assertEqual([p["id"] for p in after.values() if p["status"] == "approved"], ["2026-w48-hot-1129a-r3"])
        best = after["2026-w48-hot-1129a-r3"]
        self.assertTrue(best["auto"])
        self.assertIn("best of 5", best["auto_why"])
        self.assertEqual(best["publish_at"], "2026-11-29T15:32:00+03:00")
        self.assertEqual({p["status"] for i, p in after.items() if i != best["id"]}, {"replaced"})
        self.assertEqual(len(got), 1)

    def test_not_while_another_version_can_still_be_written(self):
        _, after = self.run_it([self.version(0, 6.6)])   # 13:20, slot 15:32, four rewrites left
        self.assertEqual(after["2026-w48-hot-1129a"]["status"], "awaiting")

    def test_half_an_hour_before_its_time_it_takes_what_it_has(self):
        _, after = self.run_it([self.version(0, 6.6)], at=dt.datetime(2026, 11, 29, 15, 5, tzinfo=EAT))
        self.assertEqual(after["2026-w48-hot-1129a"]["status"], "approved")

    def test_two_hours_late_is_no_longer_news(self):
        _, after = self.run_it([self.version(0, 6.6)], at=dt.datetime(2026, 11, 29, 17, 40, tzinfo=EAT))
        self.assertEqual(after["2026-w48-hot-1129a"]["status"], "awaiting")

    def test_a_failed_fact_or_picture_check_never_goes_out_this_way(self):
        figure = "'2.75%' is in none of this post's reports (their headlines and what people said in them): use only the figures they give"
        _, after = self.run_it([self.version(4, 6.9, errors=["weak: editor scored 6.9/10. n", figure]),
                                self.version(3, 6.8, errors=["visual QA: low contrast 2.1:1 (needs 3:1) on 'x'"])])
        self.assertEqual({p["status"] for p in after.values()}, {"awaiting"})

    def test_nor_a_post_with_no_collected_report(self):
        _, after = self.run_it([self.version(4, 6.9, source_links=[], source="https://www.cafonline.com")])
        self.assertEqual(after["2026-w48-hot-1129a-r5"]["status"], "awaiting")

    def test_nor_writing_the_editor_called_unreadable_or_unfair(self):
        _, after = self.run_it([self.version(4, 4.2, voice=4), self.version(3, 5.5, fair=4)])
        self.assertEqual({p["status"] for p in after.values()}, {"awaiting"})

    def test_nor_one_the_editor_never_read(self):
        unread = self.version(4, 0, errors=[])
        unread["critic"] = {}
        _, after = self.run_it([unread])
        self.assertEqual(after["2026-w48-hot-1129a-r5"]["status"], "awaiting")

    def test_a_slot_that_already_has_its_post_is_left_alone(self):
        _, after = self.run_it([self.version(0, 6.6), self.version(4, 7.4, status="published", errors=[])])
        self.assertEqual(after["2026-w48-hot-1129a"]["status"], "awaiting")

    def test_a_version_that_passes_the_bar_wins_outright(self):
        _, after = self.run_it([self.version(3, 6.9), self.version(4, 7.2, errors=[])])
        self.assertEqual(after["2026-w48-hot-1129a-r5"]["status"], "approved")
        self.assertNotIn("auto_why", after["2026-w48-hot-1129a-r5"])
        self.assertEqual(after["2026-w48-hot-1129a-r4"]["status"], "awaiting")   # closed by the tick once the other is out

    def breaking(self, avg, **b):
        return news_post("2026-w48-hot-1129b1337", "EACC arrested two suspects.", status="awaiting",
                         publish_at="2026-11-29T13:57:00+03:00", drafted_at="2026-11-29T13:43:00+03:00",
                         source_links=self.LINK, critic={"avg": avg, "voice": 5, "fair": 5, "demand": 1},
                         guard={"errors": [f"weak: editor scored {avg}/10. Match the post to the current week's top stories"],
                                "warnings": []},
                         breaking={"title": "2 arrested over alleged hefty bribe", "outlets": ["a", "b", "c"], **b})

    def test_a_kenyan_breaking_story_goes_out_at_once(self):
        _, after = self.run_it([self.breaking(4.7)], at=dt.datetime(2026, 11, 29, 13, 50, tzinfo=EAT))
        post = after["2026-w48-hot-1129b1337"]
        self.assertEqual((post["status"], post["publish_at"]), ("approved", "2026-11-29T13:57:00+03:00"))

    def test_a_foreign_clubs_breaking_story_still_needs_the_editor(self):
        _, after = self.run_it([self.breaking(4.5, world_sport=True)], at=dt.datetime(2026, 11, 29, 13, 50, tzinfo=EAT))
        self.assertEqual(after["2026-w48-hot-1129b1337"]["status"], "awaiting")

    def test_a_breaking_post_remembers_that_only_the_world_sport_feed_has_it(self):
        t = BreakingIsForNewsThatGoesOut
        club = t.cluster(self, "Arsenal head coach Slegers leaves by mutual consent", topic="sport_world")
        home = t.cluster(self, "Opposition leaders storm out of IEBC meeting")
        for cluster, flagged in ((club, True), (home, False)):
            self.week([], label="2026-W47")
            with mock.patch.object(pl, "now", lambda: t.NOW), mock.patch.object(news, "breaking", lambda c=cluster: [c]):
                pl.hot_slot(edition="breaking")
            post = next(iter(self.posts("2026-W47").values()))
            self.assertEqual(bool(post["breaking"].get("world_sport")), flagged)

    def test_a_late_start_moves_the_time_five_minutes_on_not_into_the_past(self):
        _, after = self.run_it([self.version(4, 6.6)], at=dt.datetime(2026, 11, 29, 15, 40, 20, tzinfo=EAT))
        self.assertEqual(after["2026-w48-hot-1129a-r5"]["publish_at"], "2026-11-29T15:45:00+03:00")


class TheListenerWatchesTheNews(unittest.TestCase):
    """17-29 Nov: a breaking story was written a median 39 minutes after its third newsroom reported it (nine stories,
    12 to 111 minutes), because the check ran every two hours."""

    def cluster(self, *titles, topic="politics"):
        items = [{"title": t, "outlet": f"Outlet {i}", "topic": topic} for i, t in enumerate(titles)]
        return {"title": titles[-1], "outlets": [x["outlet"] for x in items], "items": items}

    def setUp(self):
        import listener
        self.listener = listener
        self.walkout = self.cluster("Opposition leaders storm out of IEBC meeting on 2027 elections",
                                    "IEBC meeting: opposition leaders walk out in protest over elections",
                                    "'Mockery and trickery': Opposition leaders storm out of IEBC meeting")
        self.club = self.cluster("Arsenal head coach Slegers leaves by mutual consent",
                                 "Slegers leaves Arsenal by mutual consent after coach talks",
                                 "Arsenal confirm head coach Slegers leaves by mutual consent", topic="sport_world")

    def found(self, clusters, told):
        return self.listener.new_story(clusters, told, news.same_story, news.world_sport)

    def test_a_story_three_newsrooms_carry_is_found_once(self):
        told = []
        self.assertEqual(self.found([self.walkout], told), self.walkout["title"])
        self.assertIsNone(self.found([self.walkout], told))

    def test_the_same_story_under_a_newer_headline_is_not_a_new_one(self):
        told = []
        self.found([self.walkout], told)
        later = self.cluster(*[x["title"] for x in self.walkout["items"]],
                             "Kalonzo explains why opposition leaders left the IEBC elections meeting")
        self.assertIsNone(self.found([later], told))

    def test_a_foreign_clubs_story_starts_no_run(self):
        self.assertIsNone(self.found([self.club], []))
        self.assertEqual(self.found([self.club, self.walkout], []), self.walkout["title"])

    def test_the_watch_reads_the_feeds_and_saves_nothing(self):
        now = dt.datetime(2026, 11, 19, 14, 30, tzinfo=dt.timezone.utc)
        words = {"Daily Nation": "Opposition leaders storm out of IEBC meeting on 2027 elections",
                 "The Star": "IEBC meeting: opposition leaders walk out in protest over elections",
                 "Capital FM": "'Mockery and trickery': Opposition leaders storm out of IEBC meeting",
                 "series": "Unga prices this week"}
        rss = lambda outlet: ("<rss><channel><item><title>%s - %s</title><link>https://n.test/%s</link><source>%s</source>"
                              "<pubDate>Thu, 19 Nov 2026 14:%02d:00 GMT</pubDate></item></channel></rss>"
                              % (words[outlet], outlet, outlet.replace(" ", ""), outlet, 5 + len(outlet))).encode()
        feeds = {"feeds": [{"name": "A", "url": "https://f.test/Daily Nation", "topic": "politics"},
                           {"name": "B", "url": "https://f.test/The Star", "topic": "news"},
                           {"name": "C", "url": "https://f.test/Capital FM", "topic": "elections"},
                           {"name": "D", "url": "https://f.test/series", "topic": "prices"}]}
        asked = []

        def get(url, timeout=20):
            asked.append(url)
            return rss(url.rsplit("/", 1)[1])

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news_feeds.json"
            path.write_text(__import__("json").dumps(feeds), encoding="utf-8")
            out = Path(tmp) / "news.json"
            with mock.patch.object(news, "FEEDS", path), mock.patch.object(news, "OUT", out), \
                    mock.patch.object(news, "_get", get):
                got = news.watch(now=now)
            self.assertFalse(out.exists())
        self.assertEqual(len(asked), 3)   # the series feed is not read
        self.assertEqual([len(c["outlets"]) for c in got], [3])

    def run_listener(self, env, hits_to_give):
        listener = self.listener
        runs, started = [], []

        def start(hits, stop):
            started.append(1)
            hits.extend(hits_to_give)

        # 01:05 UTC: no clock command is due, so every run started here is the watch's
        clock = iter(range(int(dt.datetime(2026, 11, 19, 1, 5, tzinfo=dt.timezone.utc).timestamp()), 10 ** 12, 5))
        with mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": "1", **env}), \
                mock.patch.object(listener, "tg", lambda m, f: {"result": []}), \
                mock.patch.object(listener, "dispatch", lambda c: runs.append(c) or True), \
                mock.patch.object(listener.time, "sleep", lambda s: None), \
                mock.patch.object(listener, "schedule", lambda: []), \
                mock.patch.object(listener, "clips_waiting", lambda: []), \
                mock.patch.object(listener, "waiting_runs", lambda: 0), \
                mock.patch.object(listener, "start_watch", start), \
                mock.patch.object(listener.time, "time", lambda: next(clock)):
            if "NEWS_WATCH" not in env:
                os.environ.pop("NEWS_WATCH", None)
            listener.run(minutes=3)
        return runs, started

    def test_a_story_the_watch_finds_starts_one_breaking_run(self):
        runs, started = self.run_listener({"NEWS_WATCH": "1"}, ["IEBC walkout", "IEBC walkout again"])
        self.assertEqual((runs, started), (["hot --breaking"], [1]))

    def test_the_watch_is_off_unless_the_workflow_turns_it_on(self):
        runs, started = self.run_listener({}, ["IEBC walkout"])
        self.assertEqual((runs, started), ([], []))

    def test_the_workflow_turns_it_on_and_fetches_what_it_reads(self):
        text = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "listener.yml").read_text(encoding="utf-8")
        self.assertIn('NEWS_WATCH: "1"', text)
        for needed in ("automation/listener.py", "automation/news.py", "automation/posted.py", "automation/brands.py",
                       "automation/content/news_feeds.json"):
            self.assertIn(needed, text)


class NewsIsWrittenCloseToItsTime(TempWeeks):
    """W45-W48: the 47 editions that went out left a median 214 minutes after they were written (09:45 carried 06:35's
    news). A run needs a median 13 minutes from its start to an approved post."""

    def test_each_edition_is_written_eighty_minutes_before_it_goes_out(self):
        import listener
        starts = {c: (h + 3, m) for c, _, h, m in listener.CLOCK if c.startswith("hot") and "breaking" not in c}
        flags = {"morning": "hot --morning", "midday": "hot", "afternoon": "hot --afternoon", "evening": "hot --evening"}
        for name, e in pl.EDITIONS.items():
            slot = dt.datetime(2026, 12, 8, *e["time"], tzinfo=EAT)
            start = dt.datetime(2026, 12, 8, *starts[flags[name]], tzinfo=EAT)
            self.assertEqual(slot - start, dt.timedelta(minutes=80), name)
            self.assertGreaterEqual(slot - start, pl.HOT["min_lead"])   # started on time, the post keeps its own time
            with mock.patch.object(pl, "now", lambda start=start: start - dt.timedelta(minutes=40)):
                self.assertIsNone(pl.hot_slot(mock=True, edition=name))   # two hours ahead is too early: older news

    def test_no_edition_run_starts_just_before_a_planned_post_is_due(self):
        # 29 Nov: the 12:45 post went out at 13:25, waiting behind the 12:30 run that was writing the afternoon post
        import json as _json
        import listener
        cal = _json.loads((Path(pl.__file__).parent / "calendar.json").read_text(encoding="utf-8"))
        times = set()

        def walk(x):
            if isinstance(x, dict):
                if "time" in x and isinstance(x["time"], str):
                    times.add(x["time"])
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)

        walk(cal["slots"])
        due = [int(t[:2]) * 60 + int(t[3:]) for t in times] + [h * 60 + m for h, m in (e["time"] for e in pl.EDITIONS.values())]
        for c, _, h, m in listener.CLOCK:
            if c.startswith("hot") and "breaking" not in c:
                start = (h + 3) * 60 + m
                self.assertFalse([t for t in due if 0 <= t - start < 60], f"{c} starts within an hour before a post is due")

    def test_the_backup_schedule_keeps_the_same_times(self):
        import listener
        text = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "autopilot.yml").read_text(encoding="utf-8")
        for c, _, h, m in listener.CLOCK:
            if c.startswith("hot") and "breaking" not in c:
                cron = f'"{m} {h} * * *"'
                self.assertIn(f"- cron: {cron}", text, c)
                self.assertIn(f'= {cron} ]; then echo "c={c}"', text, c)

    def test_the_quiz_keeps_its_own_three_hours(self):
        sat = dt.datetime(2026, 11, 28, 15, 30, tzinfo=EAT)   # two hours before 17:30: next Saturday, as before
        self.assertEqual(pl.whosaid_slot(sat).date(), dt.date(2026, 12, 5))
        self.assertEqual(pl.whosaid_slot(sat.replace(hour=14, minute=0)).date(), dt.date(2026, 11, 28))
