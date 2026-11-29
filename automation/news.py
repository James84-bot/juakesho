"""
news.py — what Kenya is talking about this week, so the writer reacts to real stories (with links).

Reads free RSS feeds (Google News searches for Kenyan politics, plus Kenyan outlets) listed in
content/news_feeds.json, keeps the last few days, removes duplicates, and hands the writer a short list
of headlines with their outlet and link. Every claim drawn from them must cite that link in `source`.

    python news.py            # fetch now and print the list
"""
from __future__ import annotations

import datetime as dt
import email.utils
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
FEEDS = brands.CONTENT / "news_feeds.json"
OUT = brands.STATE / "news.json"
MAX_AGE = dt.timedelta(days=4)
SERIES_TOPICS = {"prices", "factcheck", "scams", "future"}   # feeds read only for material.py


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (jua-kesho news reader)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _when(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    try:
        d = email.utils.parsedate_to_datetime(text)
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def parse(xml: bytes, feed_name: str) -> list[dict]:
    root = ET.fromstring(xml)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src = it.find("source")
        outlet = (src.text.strip() if src is not None and src.text else feed_name)
        # Google News titles end with " - Outlet": keep the headline clean
        if outlet and title.endswith(f" - {outlet}"):
            title = title[: -len(outlet) - 3]
        if title and link:
            items.append({"title": title, "link": link, "outlet": outlet, "published": _when(it.findtext("pubDate"))})
    return items


def _key(title: str) -> str:
    return " ".join(sorted(set(re.findall(r"[a-z0-9]{4,}", title.lower())))[:8])


# Only established newsrooms: a fact we publish must come from an outlet with editors and a corrections policy.
# Google News also lists Facebook pages, betting-site blogs and aggregators; those never become a source.
NEWSROOMS = re.compile(r"^(capital fm|people daily|the star|daily nation|nation|the standard|standard digital|"
                       r"kbc|kenya news agency|citizen digital|citizen tv|k24|tv47|kenyans\.co\.ke|tuko|"
                       r"the eastafrican|business daily|ntv|ktn|the eastleigh voice|nairobi law monthly|"
                       r"africa check|pesacheck|reuters|bbc|associated press|ap news|al jazeera|bloomberg|"
                       # sport: newsrooms with editors, and the governing bodies' own sites (results are their record)
                       r"sky sports|espn|the athletic|the guardian|supersport|world athletics|caf online|cafonline|"
                       r"premier league|uefa|fifa|"
                       # technology and the world's business pages (The World Is Building, 29 Nov)
                       r"cnbc|cnn|techcrunch|the verge|wired|ars technica|rest of world|techcabal|techweez|"
                       r"financial times|the economist|nikkei asia|south china morning post|semafor|axios|"
                       r"data center dynamics|datacenter dynamics)", re.I)


# Live blogs and previews change after we read them, and a prediction is not a fact: neither becomes a source.
MOVING = re.compile(r"\bLIVE\b[!:]|\blive (updates|blog|commentary)\b|\bpredictions?\b|\bodds\b", re.I)


def newsroom(outlet: str) -> bool:
    return bool(NEWSROOMS.match((outlet or "").strip()))


PER_TOPIC = 8   # newest headlines kept per topic, so sport or health never get crowded out by politics


def _per_topic(items: list[dict], cap: int) -> list[dict]:
    """Keeps the `cap` newest items of each topic; `items` arrive newest first and leave newest first."""
    seen: dict[str, int] = {}
    out = []
    for x in items:
        n = seen.get(x["topic"], 0)
        if n < cap:
            seen[x["topic"]] = n + 1
            out.append(x)
    return out


def _spread(items: list[dict], limit: int) -> list[dict]:
    """Takes turns across topics, newest first within each, so the writer's headline list is a mix of what
    Kenyans talk about (politics, money, sport, music, health, jobs, wins) and not just the newest politics."""
    queues: dict[str, list[dict]] = {}
    for x in items:
        queues.setdefault(x.get("topic", "politics"), []).append(x)
    out = []
    while len(out) < limit and any(queues.values()):
        for q in queues.values():
            if q and len(out) < limit:
                out.append(q.pop(0))
    return out


def _read(feeds: list[dict], now: dt.datetime, series: bool = True) -> tuple[list[dict], dict]:
    """Every feed's items, newest first, and the feeds that failed. series=False leaves out the feeds read only for
    the everyday series' material."""
    seen, items, errors = set(), [], {}
    for feed in feeds:
        if not series and feed.get("topic", "politics") in SERIES_TOPICS:
            continue
        try:
            for it in parse(_get(feed["url"]), feed["name"]):
                if it["published"] and now - it["published"] > dt.timedelta(days=feed.get("days", MAX_AGE.days)):
                    continue
                k = _key(it["title"])
                if k in seen or not newsroom(it.get("outlet", "")) or MOVING.search(it["title"]):
                    continue
                seen.add(k)
                items.append({**it, "published": it["published"].isoformat() if it["published"] else "",
                              "topic": feed.get("topic", "politics")})
        except Exception as e:   # one feed down never stops the week
            errors[feed["name"]] = str(e)[:160]
    items.sort(key=lambda x: x["published"], reverse=True)
    return items, errors


def collect() -> dict:
    cfg = json.loads(FEEDS.read_text(encoding="utf-8"))
    now = dt.datetime.now(dt.timezone.utc)
    items, errors = _read(cfg["feeds"], now)
    # material for the everyday series (material.py) is kept apart, so it never crowds the writer's headlines
    series = [x for x in items if x["topic"] in SERIES_TOPICS][:90]
    general = [x for x in items if x["topic"] not in SERIES_TOPICS]
    general = _per_topic(general, PER_TOPIC)
    data = {"fetched": now.isoformat(), "items": general, "series": series, "errors": errors}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def watch(now: dt.datetime | None = None) -> list[dict]:
    """The stories breaking right now, read straight from the feeds and saved nowhere: what a breaking run would find
    if it started this minute (the same feeds, the same eight newest per topic, the same three newsrooms within three
    hours). The listener asks every ten minutes, so a story is written minutes after its third newsroom reports it;
    the two-hourly check wrote it a median 39 minutes after (17-29 Nov, nine stories: 12 to 111 minutes)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    items, _ = _read(json.loads(FEEDS.read_text(encoding="utf-8"))["feeds"], now, series=False)
    return breaking(_per_topic(items, PER_TOPIC), now=now)


MAX_ITEMS = 18


SPORT_TOPICS = ("sport", "sport_world")   # and any topic named sport_* (a sport brand splits its feeds that way)


def is_sport(topic: str | None) -> bool:
    return str(topic or "") in SPORT_TOPICS or str(topic or "").startswith("sport_")
SPORT_EXTRA = 6   # sport headlines added beyond the mix, so the daily sport edition has real stories to pick from


def refs(max_items: int = MAX_ITEMS) -> dict[str, dict]:
    """The headlines the writer sees, by the short id it cites them with: {"n1": item, ...}. The mix across all
    topics, then up to SPORT_EXTRA more sport headlines (Kenyan and international, taking turns). The same list
    for every caller, so an id means the same story in the prompt and when it is resolved to a link."""
    if not OUT.exists():
        return {}
    data = json.loads(OUT.read_text(encoding="utf-8"))
    items = data.get("items", [])
    mix = _spread(items, max_items)
    extra = _spread([x for x in items if is_sport(x.get("topic")) and x not in mix], SPORT_EXTRA)
    return {f"n{i + 1}": x for i, x in enumerate(mix + extra)}


def prompt_block(max_items: int = MAX_ITEMS, max_age_hours: int = 30) -> str:
    """Headlines for the writer; empty if there's no fresh data."""
    if not OUT.exists():
        return ""
    data = json.loads(OUT.read_text(encoding="utf-8"))
    age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(data["fetched"])
    if age > dt.timedelta(hours=max_age_hours) or not data.get("items"):
        return ""
    lines = [f"- [{k}] [{x['outlet']}] {'[sport] ' if is_sport(x.get('topic')) else ''}{x['title']} "
             f"({x['published'][:10]})" for k, x in refs(max_items).items()]
    return ("\nTHIS WEEK IN KENYA (real headlines, newest first, each with its id in brackets)\n" + "\n".join(lines) +
            "\nBuild most posts on these stories: what Kenyans are already talking about. Use only facts these "
            "headlines state or that an official record states. In `source` (and `claim_source` for quotes) write "
            "the headline id(s) you used, e.g. \"n3\" or \"n3, n7\"; the system replaces them with the article "
            "links. Never invent a detail a headline doesn't give; if a story is unclear, pick another. Prefer "
            "stories that touch people's pockets, rights, safety and votes.\n")


def _stems(title: str) -> set[str]:
    import posted
    words = re.findall(r"[a-z][a-z'-]{3,}", title.lower().replace("’", "'"))
    return {w[:6] for w in words if w not in posted.STOP and w not in posted.GENERIC}


def same_story(a: str, b: str) -> bool:
    """Two headlines about one story: at least three shared content words (stems: 'convicted' ~ 'conviction')."""
    return len(_stems(a) & _stems(b)) >= 3


def breaking(items: list[dict] | None = None, hours: float = 3.0, min_outlets: int = 3,
             now: dt.datetime | None = None) -> list[dict]:
    """Stories several newsrooms are reporting at once: the moment to be first with the facts.
    Returns clusters ({"title", "outlets", "items"}), the most widely reported first."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if items is None:
        items = json.loads(OUT.read_text(encoding="utf-8")).get("items", []) if OUT.exists() else []
    fresh = [x for x in items if x.get("published")
             and now - dt.datetime.fromisoformat(x["published"]) <= dt.timedelta(hours=hours)]
    clusters: list[list[dict]] = []
    for x in sorted(fresh, key=lambda x: x["published"]):
        home = next((c for c in clusters if any(same_story(x["title"], y["title"]) for y in c)), None)
        (home.append(x) if home is not None else clusters.append([x]))
    out = []
    for c in clusters:
        outlets = sorted({y["outlet"] for y in c})
        if len(outlets) >= min_outlets:
            out.append({"title": c[-1]["title"], "outlets": outlets, "items": c})
    return sorted(out, key=lambda c: -len(c["outlets"]))


def world_sport(cluster: dict) -> bool:
    """A breaking story that only the world-sport feed carries (a foreign club's manager, a red card in England).
    Those are for the afternoon sport post. The two foreign-club posts measured so far (one breaking, one afternoon)
    drew 46 and 24 views on YouTube and 3.0 and 2.7 seconds of watching; breaking Kenyan news drew 204 to 1,205
    (learnings.json, 29 Nov)."""
    items = cluster.get("items") or []
    return bool(items) and all(str(x.get("topic") or "") == "sport_world" for x in items)


def resolve(post: dict, table: dict[str, dict] | None = None) -> dict:
    """Turns headline ids in `source` / `claim_source` ("n3") into the outlet and date, and records the real
    article links in `source_links`, once, at drafting: later news can't change what an id meant."""
    table = refs() if table is None else table
    links = list(post.get("source_links") or [])
    for field in ("source", "claim_source"):
        text = str(post.get(field) or "")
        def sub(m):
            x = table.get(m.group(0).lower())
            if not x:
                return m.group(0)
            if x["link"] not in [l["link"] for l in links]:
                links.append({"outlet": x["outlet"], "title": x["title"], "link": x["link"],
                              "published": x.get("published", "")[:10]})
            return f"{x['outlet']}, {x.get('published', '')[:10]}"
        new = re.sub(r"\b[nN]\d{1,2}\b", sub, text)
        if new != text:
            post[field] = new
    if links:
        post["source_links"] = links
    return post


if __name__ == "__main__":
    d = collect()
    print(f"{len(d['items'])} stories, errors: {d['errors'] or 'none'}")
    for x in d["items"][:20]:
        print(f"  [{x['outlet']}] {x['title']}")
