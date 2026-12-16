"""Sponsor slots: a paid partner's name on a post, only where it can never touch the news.

Off unless content/policy.json has "sponsors": true AND content/sponsors.json holds a deal whose dates cover the
post's day. A deal can only ever reach the series in ALLOWED_TEMPLATES (the positive Kenya stories). News, fact
checks, missing-person appeals, quizzes about politicians and anything marked hot never carry a sponsor, whatever
the deal file says: an advertiser beside a news story makes the whole page look bought.

Every sponsored caption opens with "Paid partnership with <name>." so the reader sees it before "more". Meta also
asks for its own paid-partnership label; that label is added in the app by hand (see the plan doc).

content/sponsors.json:
{"deals": [{"name": "Acme Coffee", "start": "2027-01-06", "end": "2027-02-02",
            "templates": ["kenya"], "line": "Proudly grown in Nyeri."}]}
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

ALLOWED_TEMPLATES = frozenset({"kenya"})   # Kenya at its best, Built in Kenya: nothing about the news or a person
NAME_MAX = 40
LINE_MAX = 120
_LINK = re.compile(r"(https?://|www\.|\.[a-z]{2,4}/|@\w)", re.I)   # no links or tags in our own words


def _day(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def problems(deal: dict) -> list[str]:
    """What is wrong with one deal. A deal with any problem is never used."""
    out = []
    name = str(deal.get("name") or "").strip()
    if not name:
        out.append("no name")
    elif len(name) > NAME_MAX:
        out.append(f"name longer than {NAME_MAX} characters")
    elif _LINK.search(name):
        out.append("name has a link or a tag")
    start, end = _day(deal.get("start")), _day(deal.get("end"))
    if not start or not end:
        out.append("start and end must be dates like 2027-01-06")
    elif end < start:
        out.append("end is before start")
    temps = deal.get("templates") or []
    if not isinstance(temps, list) or not temps:
        out.append("no templates")
    else:
        bad = sorted(set(map(str, temps)) - ALLOWED_TEMPLATES)
        if bad:
            out.append("not allowed to carry a sponsor: " + ", ".join(bad))
    line = str(deal.get("line") or "").strip()
    if len(line) > LINE_MAX:
        out.append(f"line longer than {LINE_MAX} characters")
    if line and _LINK.search(line):
        out.append("line has a link or a tag")
    return out


def load(path: Path) -> list[dict]:
    """The deals in the file, each with its problems. A missing or broken file means no deals."""
    try:
        deals = json.loads(Path(path).read_text(encoding="utf-8")).get("deals") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [dict(d, problems=problems(d)) for d in deals if isinstance(d, dict)]


def eligible(post: dict) -> bool:
    """Only a planned, non-news post of an allowed series. Hot (news) posts never qualify."""
    return (post.get("template") in ALLOWED_TEMPLATES and not post.get("hot") and not post.get("angle")
            and not post.get("rights_kind"))


def deal_for(post: dict, deals: list[dict], on: dt.date) -> dict | None:
    """The first valid deal running on that day that covers this post, or None."""
    if not eligible(post):
        return None
    for d in deals:
        if d.get("problems"):
            continue
        if _day(d["start"]) <= on <= _day(d["end"]) and post.get("template") in d["templates"]:
            return d
    return None


def disclosure(deal: dict) -> str:
    line = str(deal.get("line") or "").strip()
    head = f"Paid partnership with {deal['name'].strip()}."
    return f"{head} {line}" if line else head


def apply(caption: str, post: dict, deals: list[dict], on: dt.date) -> str:
    """The caption with the disclosure as its first line, or unchanged when no deal covers the post."""
    deal = deal_for(post, deals, on)
    if not deal:
        return caption
    first = disclosure(deal)
    if caption.startswith(first):
        return caption
    return f"{first}\n\n{caption}"


def post_day(post: dict, today: dt.date) -> dt.date:
    """The day a post goes out: its slot's date, or today when it has none."""
    return _day(post.get("publish_at")) or today


if __name__ == "__main__":   # python automation/sponsors.py: checks the deal file and prints what is wrong
    import brands
    found = load(brands.CONTENT / "sponsors.json")
    if not found:
        print("no deals (content/sponsors.json missing or empty)")
    for d in found:
        print(f"{d.get('name')!r} {d.get('start')} to {d.get('end')}: " + ("; ".join(d["problems"]) or "ok"))
