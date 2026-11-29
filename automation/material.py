"""
material.py — the real thing each everyday series is built on, chosen by the system, never by the writer.

The writer (a free AI model) kept citing whatever headline came first, and invented prices and "viral
messages". So for the series that must never be made up, the system picks the material before anything is
written and locks it into the post:

    Kenya at its best / Built in Kenya   one verified entry from content/facts.json (fact + its page)
    The Real Price                       a newsroom report about a price
    Guess the Price                      a newsroom headline that states the price (so the answer is real)
    Myth or Fact                         a fact-check, or a report on a rumour or fake
    Usiibiwe!                            a report or warning about a scam
    The World Is Building                a report of another country or company building the future (AI, data
                                         centres, chips, robots, space), and a Kenyan report on the same thing if one
                                         exists (29 Nov, James: "why dont we invest in ai and datacenters")

A slot with no honest material is held with the reason, instead of being written around nothing.
Used material is remembered (state/material_used.json) so a fact or a report is not reused.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
BANK = brands.CONTENT / "facts.json"
PRICES = brands.CONTENT / "prices.json"   # verified prices for Guess the Price, each valid for one review
NEWS = brands.STATE / "news.json"
USED = brands.STATE / "material_used.json"
BANK_REST = dt.timedelta(days=120)   # a showcase fact comes back at most three times a year
BANK_REST_MIN = dt.timedelta(days=28)   # ...unless every fact is resting: then the longest-rested one, after a month
                                        # (26 Nov: the 17 facts ran out and a Saturday showcase had nothing to show)

PRICE = re.compile(r"\b(price|prices|priced|cost|costs|cheaper|costlier|unga|maize flour|fuel|petrol|diesel|"
                   r"kerosene|fares?|rent|fees?|tariffs?|sugar|bread|milk|cooking gas|lpg|electricity|tokens|"
                   r"bundles?|inflation|epra)\b", re.I)
FIGURE = re.compile(r"\b(?:k?sh\.?|kes)\s?\d[\d,]*(?:\.\d+)?\b", re.I)
# A myth needs a claim that is being checked. "Fake" or "false" alone also names crimes ("fake invoices",
# "false pretences"), which are news, not rumours: those count only next to a word for something being passed around.
_MYTH_STRONG = re.compile(r"\b(hoax|fact.?check\w*|misleading|debunk\w*|not true|doctored|fabricated|fake news|"
                          r"misinformation|disinformation|rumou?rs?)\b|pesacheck|africa check", re.I)
_MYTH_WEAK = re.compile(r"\b(fake|false)\b", re.I)
_PASSED_AROUND = re.compile(r"\b(claims?|claimed|viral|circulating|social media|photos?|images?|videos?|clips?|"
                            r"audio|messages?|posts?|whatsapp|tiktok|screenshots?|letters?)\b", re.I)


class _Myth:
    @staticmethod
    def search(title: str):
        return _MYTH_STRONG.search(title) or (_MYTH_WEAK.search(title) and _PASSED_AROUND.search(title))


MYTH = _Myth()
SCAM = re.compile(r"\b(scams?|scammers?|fraudsters|conm[ae]n|con artists?|phishing|swindl\w*)\b", re.I)
# a price the reader can guess: an item's price stated as a fact ("unga at Sh160", "Sh217 per litre"),
# not a proposed cut, a subsidy or a fraud total
PRICE_STATED = re.compile(r"\b(?:to|at|now|costs?|sells?(?: at)?|retail(?:s|ing)? at)\s+(?:k?sh\.?|kes)\s?\d[\d,.]*\b"
                          r"|\b(?:k?sh\.?|kes)\s?\d[\d,.]*\s*(?:per|a|for)\s+(?:litre|kg|kilo|packet|unit|bag|loaf|kwh)", re.I)
DATE = re.compile(r"\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?(?:\s+\d{4})?\b", re.I)
NOT_A_TIP = re.compile(r"\b(charged|court|arraigned|sentenced|warrants?|convicted|jailed|trial)\b", re.I)
# claims a writer likes to add that no source gave: each must be in the material to be used
UNSOURCED = re.compile(r"\b(thousands|hundreds|millions|every day|daily|in minutes|fastest|largest|biggest|record|"
                       r"nationwide|crackdown|sparking panic|panic)\b", re.I)
NOT_A_PRICE = re.compile(r"\b(cut|subsidy|billion|bn|million|fraud|loss|budget|tax)\b", re.I)

WORLD_SERIES = "The World Is Building"
FUTURE = re.compile(r"\b(AI|artificial intelligence|data cent(?:re|er)s?|AI factor(?:y|ies)|supercomputers?|chips?|"
                    r"semiconductors?|chipmakers?|robots?|robotics|humanoids?|quantum|electric vehicles?|EVs?|"
                    r"batter(?:y|ies)|gigafactor(?:y|ies)|satellites?|space agency|space station|rockets?|"
                    r"undersea cables?|subsea cables?|5G|6G|digital ID|fusion|nuclear power)\b", re.I)
BUILDS = re.compile(r"\b(invest\w*|billions?|bn|trillions?|builds?|building|built|launch\w*|plans?|deals?|strateg\w*|"
                    r"factor(?:y|ies)|plants?|campus|unveil\w*|opens?|first|race|bets?|funding|partnership|agreement|"
                    r"expands?|expansion|gigawatts?|GW|MW)\b", re.I)
# the thing a Kenyan report would be about, to find where Kenya stands on the same subject
SUBJECTS = [(r"data cent(?:re|er)|AI factor|supercomputer", "data centre"),
            (r"chips?\b|semiconductor|chipmaker", "semiconductor"), (r"robot|humanoid", "robotics"),
            (r"quantum", "quantum computing"), (r"electric vehicle|\bEVs?\b|batter|gigafactor", "electric vehicles"),
            (r"satellite|space|rocket", "space agency"), (r"undersea cable|subsea cable", "undersea cable"),
            (r"\b[56]G\b", "5G"), (r"digital ID", "digital ID"), (r"nuclear|fusion", "nuclear power"),
            (r"\bAI\b|artificial intelligence", "artificial intelligence")]


def abroad(title: str) -> bool:
    """A report about somewhere else: it names another country or one of the world's tech companies, not Kenya."""
    import marks
    import posted
    if re.search(r"\bKenya", title):
        return False
    return bool(posted.countries_in(title)) or any(not home and re.search(rx, title) for rx, _, home in marks.ORGS)


KENYA_SIDE_DAYS = 180   # where Kenya stands goes stale: an undated report, or an older one, is not used


def kenya_side(title: str, search=None, skip: set | frozenset = frozenset()) -> dict | None:
    """A Kenyan newsroom's dated report on the same subject (a data centre, AI, chips...) from the past six months,
    so the post can say where Kenya stands from a report and not from a guess. None when there is none. `skip`: links
    another post already stands on (29 Nov review: the Monday and Wednesday posts both used Vodafone's data centres)."""
    hit = next(((rx, q) for rx, q in SUBJECTS if re.search(rx, title, re.I)), None)
    if not hit:
        return None
    rx, subject = hit
    try:
        items = search(f"Kenya {subject}") if search else _gnews(f"Kenya {subject}")
    except Exception:
        return None
    now = dt.datetime.now(dt.timezone.utc)
    for x in items:
        when = x.get("published")
        when = dt.datetime.fromisoformat(when) if isinstance(when, str) and when else when
        if not when or now - when > dt.timedelta(days=KENYA_SIDE_DAYS) or x.get("link") in skip:
            continue
        if re.search(r"\bKenya", x["title"]) and re.search(rx, x["title"], re.I):
            return {"title": x["title"], "outlet": x["outlet"], "link": x["link"], "published": when.isoformat()[:10]}
    return None


def world_place(title: str) -> str:
    """The country a world report is about, by its own name as the headline gives it ('' when it names none)."""
    import marks
    import posted
    for m in posted._COUNTRY.finditer(posted.NOT_A_COUNTRY.sub(" ", title)):
        country = posted._ALIAS[m.group(0)]
        if m.group(0) == country or m.group(0) in marks.ALSO_NAMED:
            return country
    return ""


def _future_feeds() -> list[dict]:
    """The World Is Building's feeds (topic future in news_feeds.json), read now: newsrooms only, newest first."""
    import news
    out = []
    now = dt.datetime.now(dt.timezone.utc)
    try:
        feeds = [f for f in json.loads(news.FEEDS.read_text(encoding="utf-8"))["feeds"] if f.get("topic") == "future"]
    except (OSError, ValueError):
        return []
    for f in feeds:
        try:
            for x in news.parse(news._get(f["url"]), f["name"]):
                if not news.newsroom(x.get("outlet", "")) or news.MOVING.search(x["title"]):
                    continue
                if x["published"] and now - x["published"] > dt.timedelta(days=f.get("days", 7)):
                    continue
                out.append({**x, "published": x["published"].isoformat() if x["published"] else ""})
        except Exception:   # one feed down never stops the series
            continue
    return sorted(out, key=lambda x: x["published"], reverse=True)


def _gnews(query: str) -> list[dict]:
    import urllib.parse
    import news
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, "hl": "en-KE", "gl": "KE",
                                                                          "ceid": "KE:en"})
    return [x for x in news.parse(news._get(url), "Google News") if news.newsroom(x.get("outlet", ""))]


WHY = {
    "bank": "no verified fact left in content/facts.json for this series (all used recently): add entries",
    "price": "no newsroom report about a price in this week's news, so there is nothing real to build The Real "
             "Price on",
    "price_figure": "no headline this week states a price, so Guess the Price would have no real answer",
    "myth": "no fact-check or report on a rumour this week, so Myth or Fact would have to invent the rumour",
    "scam": "no report or warning about a scam this week",
    "future": "no report this week of another country or company building the future (AI, data centres, chips, "
              "robots, space), so The World Is Building has nothing real to show",
}


def kind(slot: dict) -> str | None:
    """What real material this slot needs, or None if the writer works from the news list as usual."""
    series, angle, tpl = slot.get("series") or "", slot.get("angle") or "", slot.get("template")
    if slot.get("hot") or slot.get("breaking"):
        return None
    if tpl == "kenya" and series in {"Kenya at its best", "Built in Kenya"}:
        return "bank"
    if angle == "price_quiz" or series == "Guess the Price":
        return "price_figure"
    if angle == "real_price" or series == "The Real Price":
        return "price"
    if angle == "myth" or series == "Myth or Fact":
        return "myth"
    if angle == "future" or series == WORLD_SERIES:
        return "future"
    if tpl == "usiibiwe":
        return "scam"
    return None


def _used() -> dict:
    try:
        return json.loads(USED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _news() -> list[dict]:
    try:
        data = json.loads(NEWS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(data.get("series") or []) + list(data.get("items") or [])


def _fits(k: str, title: str) -> bool:
    if k == "price":
        return bool(PRICE.search(title))
    if k == "price_figure":
        return bool(PRICE.search(title) and PRICE_STATED.search(title) and not NOT_A_PRICE.search(title))
    if k == "myth":
        return bool(MYTH.search(title))
    if k == "scam":   # a scam readers can spot, not a court case about one
        return bool(SCAM.search(title) and not NOT_A_TIP.search(title))
    if k == "future":   # something being built or bet on, somewhere else
        return bool(FUTURE.search(title) and BUILDS.search(title) and abroad(title))
    return False


def pick(slot: dict, taken: set[str], used: dict | None = None, today: dt.date | None = None,
         bank: list[dict] | None = None, news: list[dict] | None = None, search=None) -> dict | None:
    """The material for one slot (None if nothing honest is available). `taken`: keys already given out."""
    k = kind(slot)
    if not k:
        return None
    used = _used() if used is None else used
    today = today or dt.date.today()
    if k == "bank":
        entries = json.loads(BANK.read_text(encoding="utf-8"))["entries"] if bank is None else bank
        def rested(e):
            when = used.get("bank:" + e["id"])
            return not when or today - dt.date.fromisoformat(when) >= BANK_REST
        fresh = [e for e in entries if e["series"] == slot.get("series") and "bank:" + e["id"] not in taken
                 and rested(e)]
        if not fresh:
            def rested_a_month(e):
                when = used.get("bank:" + e["id"])
                return not when or today - dt.date.fromisoformat(when) >= BANK_REST_MIN
            fresh = [e for e in entries if e["series"] == slot.get("series") and "bank:" + e["id"] not in taken
                     and rested_a_month(e)]
        if not fresh:
            return None
        fresh.sort(key=lambda e: used.get("bank:" + e["id"], ""))   # never used first, then the longest rested
        e = fresh[0]
        return {"kind": "bank", "key": "bank:" + e["id"], **e}
    if k == "price_figure":   # a verified price for the day the post goes out, if no headline states one
        try:
            prices = json.loads(PRICES.read_text(encoding="utf-8"))["entries"]
        except (OSError, ValueError):
            prices = []
        day = str(slot.get("publish_at") or today.isoformat())[:10]
        for e in prices:
            key = "price:" + e["id"]
            if key not in taken and key not in used and e["valid_from"] <= day <= e["valid_until"]:
                break
        else:
            e = None
    pool = _news() if news is None else news
    if k == "future" and news is None and not any(_fits(k, x["title"]) for x in pool):
        pool = pool + _future_feeds()   # the week was planned before a tick had read the series' feeds
    for x in pool:
        key = "news:" + x["link"]
        if key in taken or key in used or not _fits(k, x["title"]):
            continue
        m = {"kind": k, "key": key, "title": x["title"], "outlet": x["outlet"], "link": x["link"],
             "published": (x.get("published") or "")[:10]}
        if k == "future":
            skip = {key[6:] for key in set(taken) | set(used) if key.startswith("kenya:")}
            m["kenya"] = kenya_side(x["title"], search, skip)
            if m["kenya"]:
                m["kenya_key"] = "kenya:" + m["kenya"]["link"]
        return m
    if k == "price_figure" and e:
        return {"kind": k, "key": "price:" + e["id"], "title": e["fact"], "outlet": e["outlet"], "link": e["source"],
                "published": e["valid_from"], "wrong_hint": e.get("wrong_hint", "")}
    return None


def attach(slots: list[dict]) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Gives each series slot its material. Returns (slots to write, [(slot, why it is held)])."""
    used, taken = _used(), set()
    ready, held = [], []
    for s in slots:
        k = kind(s)
        if not k:
            ready.append(s)
            continue
        m = pick(s, taken, used)
        if not m:
            held.append((s, WHY[k]))
            continue
        taken.add(m["key"])
        if m.get("kenya_key"):
            taken.add(m["kenya_key"])
        s = {**s, "material": m}
        if m["kind"] == "bank":
            s.update(place=m["place"], fact=m["fact"], source=m["source"], photo_query=m["photo_query"],
                     source_links=[{"outlet": m["outlet"], "title": f"{m['name']}: {m['fact']}", "link": m["source"],
                                    "published": ""}])
        else:
            if m["kind"] == "future":   # its pictures are searched for by the world report, not by the Kenyan side's
                s["event_query"] = search_words(m["title"])   # names (29 Nov: 'vodafone earth' for a Starlink story)
                # the place and day on the card are the world report's (the first card read "NAIROBI · 25 NOV" on
                # a story about Japan), and no `impact`: what it changes for Kenyans is the question the post asks,
                # not a claim (29 Nov: "Kenyan businesses pay higher fees to host data abroad" was in no report)
                day = dt.date.fromisoformat(m["published"][:10]) if m.get("published") else None
                s.update(where=world_place(m["title"]), when=f"{day.day} {day:%b %Y}" if day else "", impact="")
            both = [m] + ([m["kenya"]] if m.get("kenya") else [])
            s.update(source="; ".join(f"{x['outlet']}, {x['published']}" for x in both),
                     source_links=[{k2: x[k2] for k2 in ("outlet", "title", "link", "published")} for x in both])
        ready.append(s)
    return ready, held


LOCKED = ("material", "place", "fact", "source", "photo_query", "source_links", "event_query", "where", "when", "impact")


def search_words(title: str, limit: int = 50) -> str:
    """A headline as a news search: its names and nouns, without the small words, at most `limit` characters."""
    small = {"the", "a", "an", "to", "for", "of", "and", "in", "on", "with", "at", "by", "from", "into", "its", "their",
             "aims", "other", "near", "will", "plans", "says", "said", "is", "are", "be", "as", "new", "up", "over"}
    out = ""
    for w in re.findall(r"[A-Za-z0-9][\w-]*", title.replace("'s", "").replace("’s", "")):
        if w.lower() in small:
            continue
        if len(out) + len(w) + 1 > limit:
            break
        out = f"{out} {w}".strip()
    return out


def lock(post: dict, slot: dict) -> dict:
    """After writing: the material's fields are the system's, whatever the writer put there."""
    if slot.get("material"):
        for k in LOCKED:
            if k in slot:
                post[k] = slot[k]
    return post


def brief(m: dict) -> str:
    """What the writer is told about its material."""
    if m["kind"] == "bank":
        return (f"VERIFIED MATERIAL (write from this only): {m['name']} ({m['place']}). Fact: {m['fact']} "
                f"`place`, `fact`, `source` and `photo_query` are filled in for you. Use no other number, year or "
                f"size than the ones in this fact; describe the place in plain words.")
    base = (f"MATERIAL: build this post on THIS report only: [{m['outlet']}] {m['title']} ({m['published']}). "
            f"Every fact and every number must come from this headline; `source` is filled in for you.")
    if m["kind"] == "price_figure":
        base += (" The correct option is the price in this headline (same item, same size); the other option is a "
                 "plausible wrong price" + (f" ({m['wrong_hint']})" if m.get("wrong_hint") else "") +
                 ". The last beat reveals the answer with that price.")
    if m["kind"] == "myth":
        base += " The claim is the rumour this report checks; the verdict is what the report found."
    if m["kind"] == "scam":
        base += " Explain THIS scam and how to spot it; never a different one."
    if m["kind"] == "future":
        k = m.get("kenya")
        base = (f"MATERIAL: the world report: [{m['outlet']}] {m['title']} ({m['published']}). "
                + (f"THE KENYA SIDE, from this Kenyan report: [{k['outlet']}] {k['title']} ({k['published']}). "
                   if k else "There is NO Kenyan report on this: say nothing about what Kenya has or has not done; "
                             "ask Kenyans instead. ")
                + "Every fact and every number must come from these headlines; `source` is filled in for you.")
    return base


def numbers_problem(post: dict) -> str:
    """Every figure in the post must be in its material (the fact, or the headline)."""
    m = post.get("material")
    if not isinstance(m, dict):
        return ""
    allowed = m.get("fact") if m.get("kind") == "bank" else m.get("title")
    if isinstance(m.get("kenya"), dict):   # The World Is Building: the Kenyan report's figures count too
        allowed = f"{allowed} | {m['kenya'].get('title', '')}"
    keys = ("line", "message", "headline", "claim", "truth", "question", "hook", "number", "what", "verdict")
    body = " ".join(str(post.get(k) or "") for k in keys)
    body += " " + " ".join(str(b) for b in post.get("beats") or [])
    body += " " + " ".join(str(o) for o in post.get("options") or [])
    claims = [w for w in UNSOURCED.findall(body + " " + str(post.get("caption") or ""))
              if w.lower() not in str(allowed or "").lower()]
    if claims:
        return (f"'{claims[0]}' is not in this post's material ({str(allowed)[:90]}): say only what it states")
    body += " " + str(post.get("caption") or "").split("\n")[0]
    body = DATE.sub(" ", body)   # "on 16 Oct 2026": naming when is not a claim
    num = re.compile(r"\d[\d,]*(?:\.\d+)?")
    norm = lambda s: re.sub(r"[,\s]", "", s.lower()).rstrip(".")
    have = {norm(n) for n in num.findall(str(allowed or ""))}
    exact = set(have)
    if m.get("published"):   # "on 17 Oct": the report's own date may be named
        have |= {str(int(x)) for x in str(m["published"]).split("-") if x.isdigit()}
    if m.get("kind") == "price_figure":
        have = exact | {str(int(x)) for x in str(m.get("published") or "").split("-") if x.isdigit()}
        # the wrong option is meant to differ from the headline; the answer in the last beat must not
        last = {norm(n) for n in num.findall(str((post.get("beats") or [""])[-1]))}
        if not last & exact:
            return f"Guess the Price: the last beat must give the price in the headline ({str(allowed)[:90]})"
        options = [num.findall(str(o)) for o in post.get("options") or []]
        if sum(1 for o in options if {norm(n) for n in o} & exact) != 1:
            return "Guess the Price: exactly one option must be the price in the headline"
        have |= {norm(n) for o in options for n in o}
    bad = [n for n in num.findall(body) if norm(n) not in have]
    if bad:
        return (f"'{bad[0]}' is not in this post's material ({str(allowed)[:90]}): use only the numbers it gives")
    return ""


def mark(posts: list[dict], today: dt.date | None = None) -> None:
    """Remember the material of posts that were written, so it is not used again."""
    keys = [k for p in posts if isinstance(p.get("material"), dict)
            for k in (p["material"].get("key"), p["material"].get("kenya_key")) if k]
    if not keys:
        return
    used = _used()
    for k in keys:
        used[k] = (today or dt.date.today()).isoformat()
    USED.parent.mkdir(exist_ok=True)
    USED.write_text(json.dumps(used, indent=1, sort_keys=True), encoding="utf-8")
