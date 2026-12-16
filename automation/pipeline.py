"""
pipeline.py — the Kenya on Record autopilot.

    python pipeline.py week   [--week 2026-W40] [--mock]   plan → draft → check → render → ask for approval
    python pipeline.py hot                                  today's extra post on the biggest Kenyan story (daily)
    python pipeline.py tick   [--dry-run]                   collect approvals → publish what's due
    python pipeline.py learn                                score recent posts from Instagram insights
    python pipeline.py status [--week 2026-W40]             show every post's state

Individual steps: plan, draft, render, ask, collect, publish.

Every post moves through:
  planned → drafted → rendered → awaiting → approved → published
                 ↘ needs_human (guard failed)   ↘ rejected   ↘ manual (you post it in the app, with a trending sound)
                                                              ↘ publish_failed (retried up to 3x)

State lives in content/weeks/<week>.json, so every step is safe to re-run.
Nothing is published without a human tap on ✅ in Telegram.

Environment (.env next to this file or real env vars):
  ANTHROPIC_API_KEY, JUA_MODEL                     drafting
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID             approval
  META_ACCESS_TOKEN, META_PAGE_ID, META_IG_USER_ID publishing (Page token)
  META_GRAPH_VERSION                               default v26.0
  PUBLIC_BASE_URL                                  where exports/ is publicly served, e.g.
                                                   https://raw.githubusercontent.com/<user>/<repo>/main
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import mimetypes
import os
import re
import shutil
import tempfile
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
import sponsors  # noqa: E402  (paid partner lines on the positive Kenya series, off by default)
import receipt  # noqa: E402  (the document itself on screen in a Reel, off by default)
ROOT = HERE.parent
WEEKS = brands.CONTENT / "weeks"
STATE = brands.STATE
EXPORTS = brands.EXPORTS
EAT = dt.timezone(dt.timedelta(hours=3))
BRAND = brands.brand()
MAX_PUBLISH_ATTEMPTS = 3
EXPIRE_AFTER = dt.timedelta(hours=4)  # a card nobody tapped this long after its slot is dropped: no tap = no post
LATE_LIMIT = dt.timedelta(hours=36)  # a post this late is marked "missed", never dumped out as a backlog
META_KEYS = ("META_ACCESS_TOKEN", "META_PAGE_ID", "META_IG_USER_ID")


# ---------------------------------------------------------------------------
# Config and small utilities
# ---------------------------------------------------------------------------
def load_env() -> None:
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def need(*names: str) -> dict:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise SystemExit(f"Missing settings: {', '.join(missing)} (see .env.example)")
    return {n: os.environ[n] for n in names}


def now() -> dt.datetime:
    return dt.datetime.now(EAT)


def current_week_label(d: dt.date | None = None, ahead: int = 1) -> str:
    """The week being prepared. On Sunday we prepare next week, hence ahead=1."""
    d = (d or now().date()) + dt.timedelta(weeks=ahead)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def week_file(label: str) -> Path:
    return WEEKS / f"{label}.json"


def load_week(label: str) -> dict:
    f = week_file(label)
    if not f.exists():
        raise SystemExit(f"No plan for {label}. Run: python pipeline.py plan --week {label}")
    return json.loads(f.read_text(encoding="utf-8"))


def save_week(data: dict) -> None:
    ids = [p["id"] for p in data["posts"]]
    if len(ids) != len(set(ids)):   # one approve button would match two posts: say so loudly in the run log
        log(f"::error::two posts share an id in {data['collection']}: {sorted({i for i in ids if ids.count(i) > 1})}")
    WEEKS.mkdir(parents=True, exist_ok=True)
    tmp = week_file(data["collection"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(week_file(data["collection"]))  # atomic: a crash never leaves half a file


def log(msg: str) -> None:
    print(f"[{now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# HTTP (plain urllib so the pipeline has no extra dependencies)
# ---------------------------------------------------------------------------
def http(method: str, url: str, fields: dict | None = None, files: dict | None = None, timeout: int = 60) -> dict:
    data, headers = None, {}
    if files:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (fields or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, path in files.items():
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{Path(path).name}"\r\n'
                         f"Content-Type: {ctype}\r\n\r\n".encode() + Path(path).read_bytes() + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif fields is not None:
        data = urllib.parse.urlencode(fields).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if files:   # uploads (Reels, albums) need far longer than a plain API call
        timeout = max(timeout, 240)
    where = url.split("?")[0].split("/bot")[0]   # never put a bot token in an error message
    last: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:600]
            if e.code in (409, 429, 500, 502, 503, 504) and attempt < 2:   # 409: another getUpdates reader
                last = e
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"{method} {where} → {e.code}: {detail}") from e
        except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
            last = e
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"{method} {where} failed after 3 tries: {last!r}")


# ---------------------------------------------------------------------------
# 1. Plan
# ---------------------------------------------------------------------------
def _pick(value, week_no: int):
    return value[week_no % len(value)] if isinstance(value, list) else value


EVIDENCE_SKIP = {"status", "guard", "critic", "ink", "symbol_box", "seed", "attempts", "last_error", "photo_file", "person_file", "tg_msg"}


def record_evidence(members: list[dict]) -> None:
    """The defence file: exactly what went out, when, and on what sources. Append-only, one JSON line per post,
    committed with the state. If anyone challenges a post, this is the record of what was said and why."""
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "evidence.jsonl").open("a", encoding="utf-8") as f:
        for m in members:
            f.write(json.dumps({k: v for k, v in m.items() if k not in EVIDENCE_SKIP}, ensure_ascii=False) + "\n")


def _anniversaries(posts: list[dict], year: int, wk: int) -> None:
    """Hatutasahau: in the week of an anniversary, the nearest Mon-Fri single post becomes a remembrance post."""
    path = brands.CONTENT / "remember.json"
    if not path.exists():
        return
    for item in json.loads(path.read_text(encoding="utf-8"))["dates"]:
        when = dt.date.fromisoformat(item["date"])
        try:
            this_year = when.replace(year=year)
        except ValueError:   # 29 February
            continue
        iso = this_year.isocalendar()
        if (iso[0], iso[1]) != (year, wk) or this_year.year <= when.year:
            continue
        singles = [p for p in posts if not p.get("group") and p.get("size") != "story"
                   and dt.date.fromisoformat(p["publish_at"][:10]).isoweekday() <= 5 and p["template"] != "kumbuka"]
        if not singles:
            continue
        target = min(singles, key=lambda p: abs(dt.date.fromisoformat(p["publish_at"][:10]) - this_year))
        target.update(template="kumbuka", remember={"date": item["date"], "event": item["event"],
                                                    "years": this_year.year - when.year},
                      id=target["id"].rsplit("-", 1)[0] + "-kumbuka")
        target.pop("series", None)


# min_lead: how long before its time a news edition is written. It was three hours, so that you had time to tap ✅; the
# 09:45 post carried 06:35's news, and W45-W48 the 47 editions that went out left a median 214 minutes after they were
# written. Posts approve themselves now, and a run needs far less: the first draft is written a median 8 minutes after
# the run starts (nine in ten within 31), approved 5 minutes later, and even a fifth version by minute 63 (W47-W48,
# 53 runs). An hour, with the runs started 80 minutes before each time.
HOT = {"time": (12, 45), "template": "sauti", "min_lead": dt.timedelta(minutes=60)}
# News posts every day, each on a different story: morning, lunchtime and evening editions, plus "breaking" posts
# when several newsrooms report one story at once. A breaking post is due 20 minutes after drafting (time to
# render), so it goes out on the run your ✅ triggers; unapproved, it expires as usual. At most BREAKING_MAX a day.
EDITIONS = {"morning": {"time": (9, 45), "suffix": "m", "beat": "life"},
            "midday": {"time": (12, 45), "suffix": "", "beat": "life"},
            "afternoon": {"time": (15, 30), "suffix": "a", "beat": "sport"},   # Kenyan and world sport
            "evening": {"time": (19, 30), "suffix": "e", "beat": "politics"}}   # three in four are not politics
if not brands.MAIN and "editions" in BRAND:   # another brand's own news slots; {} = no news posts at all
    EDITIONS = {k: {"time": tuple(v["time"]), "suffix": v.get("suffix", ""), "beat": v["beat"]}
                for k, v in BRAND["editions"].items()}
BREAKING_LEAD, BREAKING_MAX = dt.timedelta(minutes=20), 2
HOT_PUSH_MAX = dt.timedelta(minutes=60)   # the most a news post is moved later to stand 90 minutes clear of others
BREAKING_TRIES = 4   # breaking posts written in a day whatever became of them: each one costs the free writer and editor
QUIET_FROM = 21   # no news post is planned for 21:00 EAT or later (last week four went out between 22:30 and 01:16 and expired)


def _breaking_spent(p: dict) -> bool:
    """A breaking post that uses one of the day's BREAKING_MAX: it went out, or it can still go out by itself. One a
    check held back does not: in W45-W48 eight of eighteen breaking drafts were English club football, the editor
    turned five of them down, and each still used up half the day's allowance (19 Nov: the IEBC walkout, 1,205 views
    on YouTube, then a held Pochettino post, and the day was full)."""
    if p["status"] in {"published", "approved", "manual", "removed"}:
        return True
    return p["status"] in {"planned", "drafted", "rendered", "awaiting"} and not (p.get("guard") or {}).get("errors")


def _taken(posts: list[dict], also: tuple = ()) -> list[dt.datetime]:
    return [dt.datetime.fromisoformat(p["publish_at"]) for p in posts
            if p.get("publish_at") and p.get("status") not in {"rejected", "expired", "missed", "superseded", "removed", "dropped"}] \
        + list(also)


def _reserved(posts: list[dict], day: dt.date, label: str, edition: str) -> tuple:
    """The times of today's other editions not planned yet: held for them. On 22 Nov the midday edition, written
    late, was moved to 19:59; at 16:05 the evening edition found no time left and was skipped."""
    ids = {p["id"] for p in posts}
    return tuple(dt.datetime(day.year, day.month, day.day, *e["time"], tzinfo=EAT) for name, e in EDITIONS.items()
                 if name != edition and f"{label.lower()}-hot-{day:%m%d}{e['suffix']}" not in ids
                 and dt.datetime(day.year, day.month, day.day, *e["time"], tzinfo=EAT) > now())


def _clear_of(when: dt.datetime, posts: list[dict], gap: dt.timedelta = dt.timedelta(minutes=90),
              also: tuple = ()) -> dt.datetime:
    """Two posts close together split the audience: move the hot post until it is `gap` from every other post
    (and from the times in `also`)."""
    taken = _taken(posts, also)
    while any(abs(when - t) < gap for t in taken):
        when += dt.timedelta(minutes=30)
    return when


def _earlier_slot(want: dt.datetime, posts: list[dict], gap: dt.timedelta = dt.timedelta(minutes=45),
                  also: tuple = ()) -> dt.datetime | None:
    """The free time nearest to `want` (earlier or later) between 07:00 and QUIET_FROM that is still ahead of now and
    `gap` from every other post: a news post goes out in waking hours, never dropped just because the day is busy."""
    taken = _taken(posts, also)
    lo = max(want.replace(hour=7, minute=0), now() + HOT["min_lead"])
    hi = want.replace(hour=QUIET_FROM - 1, minute=30)
    candidates = sorted((want + dt.timedelta(minutes=30 * k) for k in range(-26, 27)),
                        key=lambda t: abs(t - want))
    return next((t for t in candidates if lo <= t <= hi and all(abs(t - x) >= gap for x in taken)), None)


EDITION_EARLY = dt.timedelta(minutes=45)   # an edition is written from its slot minus the approval lead minus this
SKIPPED_EDITIONS = "editions_skipped.json"   # {date: [edition, ...]}: tried today, nothing to post; not retried


def _skip_edition(edition: str) -> None:
    path = STATE / SKIPPED_EDITIONS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    today = str(now().date())
    data = {today: sorted(set(data.get(today, [])) | {edition})}   # only today matters
    STATE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def due_editions(at: dt.datetime | None = None) -> list[str]:
    """News editions whose run should have happened by now and never did. GitHub's schedule is best-effort (19 Nov:
    the 06:35 morning run started at 15:04), a newer queued run cancels an older waiting one, and a run can die
    halfway, so the tick looks for these and writes them itself: a missed run costs minutes, not the post.
    An edition is due from its slot minus the lead (morning 08:45, midday 11:45, afternoon 14:30, evening 18:30 EAT;
    the listener starts each 20 minutes earlier) until it is planned, or tried and skipped."""
    at = at or now()
    label = current_week_label(ahead=0)
    ids = {p["id"] for p in load_week(label)["posts"]} if week_file(label).exists() else set()
    try:
        skipped = json.loads((STATE / SKIPPED_EDITIONS).read_text(encoding="utf-8")).get(str(at.date()), [])
    except (OSError, ValueError):
        skipped = []
    out = []
    for edition, e in EDITIONS.items():
        slot = dt.datetime(at.year, at.month, at.day, *e["time"], tzinfo=EAT)
        if at >= slot - HOT["min_lead"] and f"{label.lower()}-hot-{at:%m%d}{e['suffix']}" not in ids \
                and edition not in skipped:
            out.append(edition)
    return out


def unrendered_hot(label: str, at: dt.datetime | None = None) -> list[str]:
    """Today's news posts that were written but never made into a Reel or sent (the run stopped after writing),
    with their time still ahead."""
    if not week_file(label).exists():
        return []
    at = at or now()
    return [p["id"] for p in load_week(label)["posts"]
            if p.get("hot") and p["status"] == "drafted" and dt.datetime.fromisoformat(p["publish_at"]) > at]


def stuck_hot(label: str, at: dt.datetime | None = None) -> list[str]:
    """Today's news posts that were planned but never written (the writer failed mid-run) and whose time is still
    ahead: the next news run writes them instead of leaving an empty slot."""
    if not week_file(label).exists():
        return []
    at = at or now()
    return [p["id"] for p in load_week(label)["posts"]
            if p.get("hot") and p["status"] == "planned" and dt.datetime.fromisoformat(p["publish_at"]) > at]


def hot_slot(mock: bool = False, evening: bool = False, edition: str | None = None) -> str | None:
    """A news post on the biggest Kenyan story right now, never one already covered today.
    Editions: morning, midday (lunchtime), afternoon and evening, written 80 minutes before they go out; and
    "breaking", only when three or more newsrooms report one story within three hours and we haven't covered it,
    out as soon as you approve it, at most BREAKING_MAX a day.
    Adds a planned Sauti post to this week's file (made if missing); returns the week label, or None if there is
    nothing to do (this edition exists, no fresh news, or no breaking story)."""
    edition = edition or ("evening" if evening else "midday")
    label = current_week_label(ahead=0)
    today = now().date()
    if week_file(label).exists():
        data = load_week(label)
    else:
        data = {"collection": label, "created": now().isoformat(), "posts": [], "scripts": {}}
    todays = [p for p in data["posts"] if p.get("hot") and p["publish_at"][:10] == today.isoformat()]
    covered = [str(p.get("message") or p.get("line") or p.get("breaking", {}).get("title") or "") for p in todays]
    covered = [c for c in covered if c]
    extra: dict = {}
    if edition == "breaking":
        if BRAND.get("breaking") is False:
            return None
        import news
        mine = [p for p in todays if p.get("breaking")]
        if sum(1 for p in mine if _breaking_spent(p)) >= BREAKING_MAX or len(mine) >= BREAKING_TRIES:
            log("breaking: today's limit reached")
            return None
        # Kenyan stories first, world sport last (the order within each is news.breaking's: most newsrooms first)
        found = sorted(news.breaking(), key=news.world_sport)
        story = next((c for c in found if not any(news.same_story(c["title"], x) for x in covered)), None)
        if not story:
            log("breaking: nothing new is being reported by several newsrooms at once")
            return None
        hot_id = f"{label.lower()}-hot-{today:%m%d}b{now():%H%M}"
        when = (now() + BREAKING_LEAD).replace(second=0, microsecond=0)
        extra = {"breaking": {"title": story["title"], "outlets": story["outlets"],
                              **({"world_sport": True} if news.world_sport(story) else {})},
                 "source_links": [{"outlet": x["outlet"], "title": x["title"], "link": x["link"],
                                   "published": x.get("published", "")[:10]} for x in story["items"][:4]]}
    else:
        if edition not in EDITIONS:
            log(f"hot: {BRAND.get('name')} has no {edition} edition")
            return None
        hot_id = f"{label.lower()}-hot-{today:%m%d}{EDITIONS[edition]['suffix']}"
        opens = dt.datetime(today.year, today.month, today.day, *EDITIONS[edition]["time"], tzinfo=EAT) \
            - HOT["min_lead"] - EDITION_EARLY
        old = next((p for p in data["posts"] if p["id"] == hot_id), None)
        if old and now() >= opens and old.get("drafted_at") \
                and dt.datetime.fromisoformat(old["drafted_at"]) < opens - dt.timedelta(hours=2) \
                and (old["status"] in {"planned", "drafted", "rendered", "awaiting", "needs_human"}
                     or (old["status"] == "approved" and old.get("auto"))):
            # written hours early by a schedule that fired late, and no person approved it: today's news replaces it
            old["id"], old["status"] = f"{hot_id}-early", "superseded"
            log(f"hot ({edition}): {hot_id} was written at {old['drafted_at'][11:16]} with that hour's news; "
                "writing it again now (its card no longer does anything)")
        elif old:
            log(f"today's {edition} news post {hot_id} already exists")
            return None
        if now() < opens:   # a schedule that fired hours late (19 Nov: the 16:05 run came at 00:21) would write
            log(f"hot ({edition}): too early, this edition is written from {opens:%H:%M} EAT with that hour's news")
            return None   # the evening post from midnight's news; the listener starts it on time instead
        if not mock:
            import news
            if not news.prompt_block():
                log("hot: no fresh news to react to, skipping")
                _skip_edition(edition)
                return None
        when = dt.datetime(today.year, today.month, today.day, *EDITIONS[edition]["time"], tzinfo=EAT)
        if when - now() < HOT["min_lead"]:   # late start: time to write it again if the first draft is held, and to stop it
            when = (now() + HOT["min_lead"]).replace(second=0, microsecond=0)
        held = _reserved(data["posts"], today, label, edition)
        want = when
        when = _clear_of(when, data["posts"], also=held)
        # pushed into the night (nobody is awake to approve it), or hours past its own time: _clear_of only looks
        # later, in half-hour steps, for 90 clear minutes. 28 Nov: the morning post, written 06:43, went out 17:19
        # because Saturday's 11:00 post was 75 minutes away; 24 Nov: the midday post was planned for 17:15. News that
        # old is not news: the nearest free time is taken instead, 45 minutes clear.
        if when - want > HOT_PUSH_MAX or when.date() != today or when.hour >= QUIET_FROM:
            when = _earlier_slot(dt.datetime(today.year, today.month, today.day, *EDITIONS[edition]["time"], tzinfo=EAT),
                                 data["posts"], also=held)
            if when is None:
                log(f"hot ({edition}): no free slot between 07:00 and {QUIET_FROM}:00 EAT today, skipping this edition")
                _skip_edition(edition)
                return None
    post = {"id": hot_id, "template": HOT["template"], "bg": "usiku", "lane": "everyone",
            "publish_at": when.isoformat(), "status": "planned", "hot": True, **extra}
    if edition != "breaking":
        post["beat"] = EDITIONS[edition]["beat"]
    if covered:   # never two posts on the same story in one day
        post["avoid"] = covered[:4]
    data["posts"].append(post)
    save_week(data)
    log(f"hot ({edition}): planned {hot_id} for {when:%a %H:%M} EAT")
    return label


def _calendar_posts(label: str) -> list[dict]:
    """The week's slots from calendar.json, planned (not yet drafted)."""
    cal = json.loads((brands.HOME / "calendar.json").read_text(encoding="utf-8"))
    year, wk = int(label[:4]), int(label.split("W")[1])
    posts = []
    for slot in cal["slots"]:
        day = dt.date.fromisocalendar(year, wk, slot["day"])
        hh, mm = map(int, slot["time"].split(":"))
        when = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=EAT).isoformat()
        template = _pick(slot["template"], wk)
        lane = _pick(slot["lanes"], wk)
        bg = _pick(slot["bg"], wk)
        base_id = f"{label.lower()}-d{slot['day']}-{template}"
        if any(x["id"] == base_id for x in posts):   # a second slot of the same kind that day: its own id
            base_id = f"{base_id}-{hh:02d}{mm:02d}"
        post = {"id": base_id, "template": template, "bg": bg, "lane": lane, "publish_at": when, "status": "planned"}
        if slot.get("size"):
            post["size"] = slot["size"]
        angle = slot.get("angle")
        if isinstance(angle, dict):   # {"money": "real_price"}: an angle for one of the slot's templates
            angle = angle.get(template)
        if angle:
            post["angle"] = angle
        series = slot.get("series")
        if isinstance(series, dict):   # {"hack": "Civic 101"}: a series name for one of the slot's templates
            series = series.get(template)
        if series:
            post["series"] = _pick(series, wk)
        if slot.get("carousel"):
            group = base_id
            post["group"] = group
            posts.append(post)
            c = slot["carousel"]
            for n in range(1, c["slides"] + 1):
                posts.append({"id": f"{label.lower()}-d{slot['day']}-{c['template']}-{n}", "template": c["template"], "bg": bg, "lane": lane,
                              "publish_at": when, "status": "planned", "group": group, "n": n, "total": c["slides"]})
            continue
        posts.append(post)
    _anniversaries(posts, year, wk)
    return posts


TRACKER_ANGLES = ["done", "stalled", "ignored", "diverted", "stalled"]   # one of each, plus a second stalled


QUIET_HOURS = 18   # no post for this long during the day means something is stuck, not that there is no news


def quiet_check(at: dt.datetime | None = None, notify=None) -> str | None:
    """Tells you on Telegram when nothing has gone out for QUIET_HOURS, and why the newest posts were held.
    A silent run of green checks once hid three days without a post. One alert per 12 hours; none at night."""
    at = at or now()
    if not 8 <= at.hour < 22:
        return None
    last, held = None, []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if p.get("published_at"):
                t = dt.datetime.fromisoformat(p["published_at"])
                last = t if last is None or t > last else last
            elif p.get("status") == "needs_human":
                held.append(p)
    if last is None or at - last < dt.timedelta(hours=QUIET_HOURS):
        return None
    marker = STATE / "quiet_alert.json"
    try:
        prev = dt.datetime.fromisoformat(json.loads(marker.read_text(encoding="utf-8"))["at"])
        if at - prev < dt.timedelta(hours=12):
            return None
    except (OSError, ValueError, KeyError):
        pass
    hours = int((at - last).total_seconds() // 3600)
    reasons: dict[str, int] = {}
    for p in held[-12:]:
        for e in (p.get("guard") or {}).get("errors", [])[:1]:
            key = re.sub(r"\d+(\.\d+)?", "N", e)[:70]
            reasons[key] = reasons.get(key, 0) + 1
    top = "; ".join(f"{k} (x{n})" for k, n in sorted(reasons.items(), key=lambda kv: -kv[1])[:3]) or "no held posts on record"
    msg = f"⏸ Nothing has been posted for {hours} hours. Held posts: {len(held)}. Main reasons: {top}."
    STATE.mkdir(exist_ok=True)
    marker.write_text(json.dumps({"at": at.isoformat()}), encoding="utf-8")
    (notify or _notify)(_esc(msg))
    return msg


def tracker(label: str) -> list[str]:
    """Development Tracker week: every planned post becomes a project check (done, stalled, ignored or money
    diverted), the polls ask about a project people can see. Only a week nobody has decided anything in."""
    data = load_week(label) if week_file(label).exists() else {"collection": label, "created": now().isoformat(),
                                                                "posts": _calendar_posts(label), "scripts": {}}
    if any(p["status"] not in {"planned", "drafted", "rendered", "needs_human"} for p in data["posts"]):
        log(f"tracker {label}: posts already sent or decided; not replanning")
        return []
    angles = iter(TRACKER_ANGLES)
    out = []
    for p in data["posts"]:
        if p.get("group"):
            continue
        if p["template"] == "glasspoll":
            p.update(angle="tracker_poll", series="Development Tracker")
        else:
            new_id = re.sub(r"-d(\d)-[a-z]+(?:-\d{4})?$", r"-d\1-promise", p["id"])
            if new_id in {q["id"] for q in out}:   # two posts that day (The World Is Building joined Monday's money post)
                new_id += "-" + dt.datetime.fromisoformat(p["publish_at"]).strftime("%H%M")
            p.update(template="promise", angle=next(angles, "stalled"), series="Development Tracker", id=new_id)
        p["status"] = "planned"
        out.append(p)
    data["posts"] = out
    save_week(data)
    log(f"tracker {label}: {[(p['id'], p.get('angle')) for p in out]}")
    return [p["id"] for p in out]


def fresh_due(label: str) -> bool:
    """A post built close to its slot (mtaa.FRESH_LEAD: the music chart) is due within its lead now."""
    import mtaa
    if not week_file(label).exists():
        return False
    for p in load_week(label)["posts"]:
        lead = mtaa.FRESH_LEAD.get(p["template"])
        if lead and p["status"] == "planned" and dt.timedelta(0) < dt.datetime.fromisoformat(p["publish_at"]) - now() <= lead:
            return True
    return False


def plan(label: str) -> dict:
    if week_file(label).exists():
        log(f"{label} already planned, keeping it")
        return load_week(label)
    posts = _calendar_posts(label)
    data = {"collection": label, "created": now().isoformat(), "posts": posts, "scripts": {}}
    save_week(data)
    log(f"planned {len(posts)} designs for {label}")
    return data


# ---------------------------------------------------------------------------
# 2. Draft
# ---------------------------------------------------------------------------
DRAFT_AHEAD = dt.timedelta(days=4, hours=12)   # Sunday writes Mon-Thu; Wednesday writes Fri-Sun: news stays fresh


def told_today(p: dict, posts: list[dict]) -> dict | None:
    """Another news post of the same day, out or still going out, that tells news post `p`'s story (None if none).
    28 Nov: the midday slot's fifth version and the afternoon edition both told the FKF football-trials warning and
    went out ten minutes apart. A replacement's `avoid` list carries only its own slot's earlier stories, and the
    writer is asked for a different story but nothing checked that it wrote one."""
    import news
    line = str(p.get("message") or p.get("line") or "")
    day = str(p.get("publish_at") or "")[:10]
    if not p.get("hot") or not line:
        return None
    for q in posts:
        if q["id"] == p["id"] or not q.get("hot") or str(q.get("publish_at") or "")[:10] != day:
            continue
        going = q["status"] in {"published", "approved"} or \
            (q["status"] in {"drafted", "rendered", "awaiting"} and not q.get("replaced_by"))
        other = str(q.get("message") or q.get("line") or "")
        if going and other and news.same_story(line, other):
            return q
    return None


def draft(label: str, mock: bool = False, horizon: dt.timedelta | None = DRAFT_AHEAD) -> dict:
    import draft as drafter
    data = load_week(label)
    todo = [p for p in data["posts"] if p["status"] == "planned"]
    if horizon is not None and not mock:   # a carousel's slides share one slot, so they stay together
        later = [p["id"] for p in todo if dt.datetime.fromisoformat(p["publish_at"]) - now() > horizon]
        todo = [p for p in todo if p["id"] not in later]
        if later:
            log(f"written closer to their slot (midweek run): {later}")
    import mtaa
    early = [p["id"] for p in todo if p["template"] in mtaa.FRESH_LEAD and not mock
             and dt.datetime.fromisoformat(p["publish_at"]) - now() > mtaa.FRESH_LEAD[p["template"]]]
    if early:   # the chart's views must be hours old at its slot, not days: the day runs build it
        todo = [p for p in todo if p["id"] not in early]
        log(f"built closer to their slot: {early}")
    if not todo:
        log("nothing to draft")
        return data
    lanes = json.loads((brands.HOME / "calendar.json").read_text(encoding="utf-8"))["lanes"]
    drafter.TAKEN = [p for p in data["posts"] if p["status"] not in {"planned", "rejected", "missed", "dropped"}]
    drafted, scripts = drafter.draft_week(label, todo, lanes, mock=mock)
    data_spend = round(drafter.SPEND["usd"], 4)
    new_ids = {p["id"] for p in drafted}
    for i, p in enumerate(drafted):
        p.setdefault("drafted_at", now().isoformat())
        others = [q for q in data["posts"] if q["id"] not in new_ids] + drafted[:i]   # and the ones just written
        twin = None if mock or p.get("status") != "drafted" else told_today(p, others)
        if twin:   # held like any failed check: the next news run writes this slot on another story
            g = p.setdefault("guard", {"errors": [], "warnings": []})
            g["errors"] = list(g.get("errors") or []) + [f"same story as {twin['id']}, already written for today: "
                                                         "pick a different story"]
            log(f"{p['id']}: the same story as {twin['id']}; held")
    by_id = {p["id"]: p for p in drafted}
    data["posts"] = [by_id.get(p["id"], p) for p in data["posts"]]
    data["scripts"] = scripts or data.get("scripts", {})
    data["spend_usd"] = round(data.get("spend_usd", 0) + data_spend, 4)   # this week's AI cost, for the owner
    save_week(data)
    log(f"AI spend this week: ${data['spend_usd']:.3f} (cap ${drafter.budget():.2f})")
    bad = [p["id"] for p in drafted if p["status"] == "needs_human"]
    log(f"drafted {len(drafted)}; needs a human: {bad or 'none'}")
    return data


# ---------------------------------------------------------------------------
# 3. Render (PNG for Telegram/WhatsApp, JPEG for Instagram)
# ---------------------------------------------------------------------------
PLAN_KEYS = {"id", "template", "bg", "lane", "publish_at", "size", "group", "n", "total", "series", "remember", "hot", "angle",
             "version"}


def redo(label: str) -> list[str]:
    """Held posts (status needs_human) go back to 'planned' so draft → render → ask runs again for them only.
    A carousel is redone as a whole, so its slides stay consistent."""
    data = load_week(label)
    groups = {p["group"] for p in data["posts"] if p["status"] == "needs_human" and p.get("group")}
    reset = []
    for i, p in enumerate(data["posts"]):
        if p["status"] == "needs_human" or (p.get("group") in groups and p["status"] != "published"):
            data["posts"][i] = {k: v for k, v in p.items() if k in PLAN_KEYS} | {"status": "planned"}
            data["posts"][i]["version"] = _version(p) + 1
            if p.get("tg_msg"):   # its card is in Telegram: a new id, so that old card can't approve new words
                data["posts"][i]["id"] = _next_rev(p["id"], _ids(data))
            reset.append(data["posts"][i]["id"])
    save_week(data)
    log(f"redo {label}: {reset or 'nothing held'}")
    return reset


def _next_rev(pid: str, taken=()) -> str:
    """The next revision of an id ('x' -> 'x-r2', 'x-r2' -> 'x-r3'), never one already in `taken`: on 25 Nov a new
    photo turned 'hot-1125-r2' into 'hot-1125-r3' while the replacement draft already had that id, and two cards
    carried the same approve button."""
    m = re.match(r"^(.*)-r(\d+)$", pid)
    base, n = (m.group(1), int(m.group(2)) + 1) if m else (pid, 2)
    while f"{base}-r{n}" in taken:
        n += 1
    return f"{base}-r{n}"


def _relink(data: dict, old: str, new: str) -> None:
    """A post renamed old -> new (new photos): an earlier version that names it as its replacement follows it.
    26 Nov: renames left 'replaced_by' pointing at ids that no longer existed, and the midday drafts waited all day."""
    for q in data["posts"]:
        if q.get("replaced_by") == old:
            q["replaced_by"] = new


def _latest(by_id: dict, p: dict) -> dict | None:
    """The last version along a post's replaced_by chain; None when its replacement can't be found."""
    seen, cur = {p["id"]}, p
    while cur.get("replaced_by"):
        nxt = by_id.get(cur["replaced_by"])
        if nxt is None or nxt["id"] in seen:
            return None if cur is p else cur
        seen.add(nxt["id"])
        cur = nxt
    return cur


def _ids(data: dict) -> set[str]:
    return {p["id"] for p in data["posts"]} | {p["group"] for p in data["posts"] if p.get("group")}


AUDIT_PER_RUN = 6   # posts whose photos are fetched again and judged in one run


def _used_pictures(p: dict) -> tuple[list[dict], int]:
    """The news reports whose pictures a post shows, as items to fetch again: the lead (photo_source) and each
    extra photo (its report found in the archive by headline). Also how many extras could not be found."""
    import posted
    items = []
    if str(p.get("photo_source") or "").startswith("http"):
        items.append({"link": p["photo_source"], "outlet": p.get("photo_outlet") or "outlet", "credit": "", "img": ""})
    titles = [str(x.get("title")) for x in (p.get("shot_info") or [])[1:] if x.get("title")]
    by_title = {x.get("title"): x for x in posted.feed_items()} if titles else {}
    items += [by_title[t] for t in titles if t in by_title]
    return items, sum(t not in by_title for t in titles)


def takedown(pid: str, why: str, dry_run: bool = False) -> dict:
    """Takes a published post down everywhere we put it: Instagram (Reel and Story), the Facebook Page (Reel and
    Story) and YouTube. Only on James's word: on 22 Nov he asked for every post with wrong details (a picture that
    does not match the story) to come down. The post stays in the week file as "removed", with the reason and,
    per platform, what was removed or why it could not be, so nothing is lost from the record."""
    import youtube
    f = next((f for f in sorted(WEEKS.glob("*.json")) if f'"{pid}"' in f.read_text(encoding="utf-8")), None)
    if not f:
        raise SystemExit(f"takedown: no post {pid}")
    data = load_week(f.stem)
    p = next(x for x in data["posts"] if x["id"] == pid)
    retry = p["status"] == "removed"   # already down somewhere: try again only where it failed (e.g. Instagram
    # before the token could delete there, 22 Nov); what was removed stays as it was
    if p["status"] != "published" and not retry:
        raise SystemExit(f"takedown: {pid} is {p['status']}, not published")
    before = dict(p.get("removed") or {}) if retry else {}
    done: dict[str, str] = {}
    token = os.environ.get("META_ACCESS_TOKEN", "")
    version = os.environ.get("META_GRAPH_VERSION", "v26.0")
    for key, where in (("ig_id", "Instagram"), ("story_id", "Instagram story"), ("fb_id", "Facebook"),
                       ("fb_story_id", "Facebook story")):
        if not p.get(key) or str(before.get(where, "")).startswith("removed") or (retry and where not in before):
            continue
        if dry_run:
            done[where] = "would be removed"
            continue
        try:
            http("DELETE", f"https://graph.facebook.com/{version}/{p[key]}?access_token={token}")
            done[where] = "removed"
        except Exception as e:
            done[where] = f"not removed: {str(e)[:160]}"
    if p.get("yt_id") and not (retry and (str(before.get("YouTube", "")).startswith("removed") or "YouTube" not in before)):
        try:
            if not dry_run:
                youtube.delete(p["yt_id"])
            done["YouTube"] = "would be removed" if dry_run else "removed"
        except Exception as e:
            done["YouTube"] = f"not removed: {str(e)[:160]}"
    for where, what in done.items():
        log(f"takedown {pid}: {where} {what}")
    if not dry_run and retry:
        p["removed"] = {**before, **done}
        save_week(data)
        _notify(f"🗑 Retried <b>{_esc(pid)}</b>: " + ", ".join(f"{w} {'✓' if x.startswith('removed') else '✗'}"
                                                            for w, x in done.items()))
        return done
    if not dry_run:
        p["status"], p["removed_at"], p["removed_why"], p["removed"] = "removed", now().isoformat(), why, done
        save_week(data)
        left = [w for w, x in done.items() if not x.startswith("removed")]
        _notify(f"🗑 Taken down <b>{_esc(pid)}</b> ({_esc(why)}): "
                + ", ".join(f"{w} {'✓' if x.startswith('removed') else '✗'}" for w, x in done.items())
                + (f"\nStill up, remove by hand: {_esc(', '.join(left))}" if left else ""))
    return done


def rephoto_waiting() -> list[str]:
    """Weeks with a post the photo audit re-photographed that still needs rendering."""
    out = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        if any(p["status"] == "drafted" and p.get("rephoto_reason") for p in data["posts"]):
            out.append(data["collection"])
    return out


def photo_audit(dry_run: bool = False) -> list[str]:
    """Posts not yet out whose pictures came from news sites, approved ones included, are checked once for the
    outlet's own graphics (picture.outlet_edit: labels, headlines, inset pictures, two photos joined) and for
    whether each picture fits the story (picture.fits). A post that fails gets new photos and the same words
    (rephoto), and the reason is kept for its card. Returns the weeks that
    need rendering. A picture that can't be fetched or judged is tried again next run."""
    import picture
    import posted
    checked, redo = 0, {}
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        changed = False
        for p in data["posts"]:
            if checked >= AUDIT_PER_RUN:
                break
            if p["status"] not in {"approved", "awaiting"} or (p.get("photo_checked") and p.get("photo_fit")) \
                    or p.get("photo_kind") not in {"posted", "file", "topic"} or p.get("group") \
                    or dt.datetime.fromisoformat(p["publish_at"]) <= now():
                continue
            items, missing = _used_pictures(p)
            if not items:
                continue
            checked += 1
            verdicts, fit = [], []   # outlet graphic per picture; does each picture fit this story (22 Nov)
            for item in items:
                try:
                    got = posted._photo_of(item, check=False)
                except Exception as e:
                    log(f"photo audit: {p['id']} picture not fetched ({str(e)[:80]})")
                    got = None
                verdicts.append(("" if p.get("photo_checked") else picture.outlet_edit(got[0])) if got else None)
                fit.append(picture.fits(got[0], posted.story_line(p)) if got else None)
            edits, misfits = [v for v in verdicts if v], [v for v in fit if v]
            if edits:
                outlet = p.get("photo_outlet") or "the news site"
                redo.setdefault(data["collection"], []).append((p["id"], f"{outlet}'s own edit ({edits[0].rstrip('.')})"))
                log(f"photo audit: {p['id']} uses {outlet}'s own edit: {edits[0]}")
            elif misfits:
                redo.setdefault(data["collection"], []).append((p["id"], f"a picture that does not fit ({misfits[0]})"))
                log(f"photo audit: {p['id']} has a picture that does not fit the story: {misfits[0]}")
            elif all(v == "" for v in verdicts + fit):
                p["photo_checked"] = p.get("photo_checked") or now().isoformat()
                p["photo_fit"] = now().isoformat()
                changed = True
                log(f"photo audit: {p['id']} clean" + (f" ({missing} extra photo(s) no longer in the archive)" if missing else ""))
        if changed and not dry_run:
            save_week(data)
    for label, hits in redo.items():
        if dry_run:
            continue
        data = load_week(label)
        for pid, why in hits:
            p = next(x for x in data["posts"] if x["id"] == pid)
            p["rephoto_reason"] = why
            if p["status"] == "approved" and not p.get("auto"):
                p["words_approved"] = True   # you approved these words: only the picture changes
        save_week(data)
        for pid, _ in hits:
            rephoto(label, only=pid)
    log(f"photo audit: {checked} post(s) checked, {sum(len(h) for h in redo.values())} get new photos")
    return [] if dry_run else list(redo)


HOT_RETRIES = 4   # extra attempts per held news post, so one rejected draft does not cost the whole slot
FIX_TRIES = 3     # versions of a planned (not news) post written before its slot is given up: the first + 2 rewrites
FIX_LEAD = dt.timedelta(minutes=90)   # an untapped card this close to its slot is written again, so the fix is on time
FIX_GAP = dt.timedelta(minutes=40)    # a version written this recently is not rewritten yet (one per hourly run)


def _revision(pid: str) -> int:
    m = re.match(r"^.*-r(\d+)$", pid)
    return int(m.group(1)) - 1 if m else 0


def _version(p: dict) -> int:
    """How many times the post's words were written again (0 = the first draft). Not its id's -rN: a new photo also
    gives a new id (so an old card can't approve it), and on 26 Nov photo swaps took the midday slot from -r2 to -r8,
    using up its rewrites before the writer got them."""
    return p["version"] if isinstance(p.get("version"), int) else _revision(p["id"])


def quality_hold(p: dict) -> str:
    """Why a news post can't go out by itself because of the draft ('' if nothing): a check it failed, or the editor's
    score missing or under the bar. (A political story or a portrait waits for you whatever the draft: another draft
    would not change that, but a better one is still worth having.)"""
    if (p.get("guard") or {}).get("errors"):
        return "failed a check"
    crit = (p.get("critic") or {}).get("avg")
    return "" if crit is not None and crit >= score_bar(p) else "the editor's score is missing or under the bar"


def fix_reason(p: dict) -> str:
    """Why a post can't go out by itself that another version could fix ('' = nothing to fix): every reason auto_ok
    gives, except the series a person always decides (the Promise Tracker and scorecards judge someone's record)."""
    return "" if p.get("template") in AUTO_NEVER else auto_ok(p)


RESCORE_TRIES = 6   # runs that ask the editor again for a post it never read; after that it waits for your tap


def unscored(p: dict) -> bool:
    """Waiting only because the editor never read it (every free model was busy or used up), not for anything in
    the post: no failed check and no score. Never a post that goes out without the editor's score by design (auto_ok):
    a clip you sent (Tazama Hii), words you approved, a Mtaa Mode post. Scoring those could only hold them back."""
    import mtaa
    if p.get("template") == "tazama" or p.get("words_approved") or p.get("template") in mtaa.TEMPLATES:
        return False
    return not (p.get("guard") or {}).get("errors") and (p.get("critic") or {}).get("avg") is None \
        and not p.get("hand") and p.get("template") not in AUTO_NEVER


def rescore(dry_run: bool = False) -> list[str]:
    """Posts the editor never scored are scored as they are, in the next run. 29 Nov: the midday Indonesia post had no
    failed check and no score (the editor's call was too big for Groq and cut off at OpenRouter), so the system wrote
    a different story three more times, none of which the editor could score either, and four cards reached your
    phone; all four went out within six minutes. Now the score decides: good enough and it goes out by itself, weak
    and it is rewritten as before. Returns 'id score' for each post scored."""
    import draft as drafter
    done: list[str] = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        t = now()
        todo = [p for p in data["posts"] if p["status"] in {"drafted", "rendered", "awaiting"} and unscored(p)
                and int(p.get("score_tries") or 0) < RESCORE_TRIES and drafter.has_content(p)
                and t - dt.datetime.fromisoformat(p["publish_at"]) < LATE_LIMIT]
        if not todo or dry_run:
            continue
        try:
            scores = drafter.critique(todo)
        except Exception as e:   # the next run asks again
            log(f"scoring again skipped: {str(e)[:200]}")
            continue
        for p in todo:
            p["score_tries"] = int(p.get("score_tries") or 0) + 1
            got = scores.get(p["id"])
            if not got:
                continue
            p["critic"] = got
            if got["avg"] < drafter.WEAK_FLOOR:
                g = p.setdefault("guard", {"errors": [], "warnings": []})
                g["errors"] = list(g.get("errors") or []) + [f"weak: editor scored {got['avg']}/10. {got.get('note', '')}"]
            done.append(f"{p['id']} {got['avg']}")
        save_week(data)
    if done:
        log(f"scored now (the editor could not read them when they were written): {', '.join(done)}")
    return done


def retry_held_hot(label: str, mock: bool = False, tries: int = HOT_RETRIES) -> list[str]:
    """A news post that can't go out by itself (a check failed, or the editor found it weak) used to cost its slot:
    on 21 Nov all four editions expired waiting for a tap. Now each one from today gets a fresh draft on a different
    story for the same slot, up to `tries` times. A held one (needs_human) is closed; one that was sent to you stays
    on Telegram (31 Oct: "send them to Telegram for my approval"), so if you approve it as well, both go out.
    A post the editor never read (unscored) is not replaced: rescore() scores it in the next run, since another
    story could not be scored either (29 Nov). Returns the ids of the replacements."""
    made = []
    for _ in range(tries):
        data = load_week(label)
        today = now().date().isoformat()
        held = [p for p in data["posts"] if p.get("hot") and not p.get("breaking") and not p.get("replaced_by")
                and str(p.get("drafted_at", ""))[:10] == today and _version(p) < tries and not unscored(p)
                and (p["status"] == "needs_human" or (p["status"] in {"drafted", "rendered", "awaiting"} and fix_reason(p)))]
        if not held:
            break
        for p in held:
            story = str(p.get("message") or p.get("line") or "")[:120]
            new = {k: v for k, v in p.items() if k in PLAN_KEYS | {"beat"}}
            new["id"] = _next_rev(p["id"], _ids(data))
            new["version"] = _version(p) + 1
            new["status"] = "planned"
            new["avoid"] = [x for x in [*(p.get("avoid") or []), story] if x]
            new["fix"] = fix_reason(p) or "; ".join((p.get("guard") or {}).get("errors") or [])[:300]
            slot = dt.datetime.fromisoformat(p["publish_at"])
            new["publish_at"] = max(slot, now() + dt.timedelta(minutes=20)).replace(second=0, microsecond=0).isoformat()
            if p["status"] == "needs_human":
                p["status"] = "rejected"
            p["replaced_by"] = new["id"]
            data["posts"].append(new)
            made.append(new["id"])
        save_week(data)
        log(f"held news post replaced: {made[-len(held):]}")
        try:
            draft(label, mock=mock, horizon=None)
        except Exception as e:   # what was written stays; the tick's catch-up writes a planned one later
            log(f"replacement draft failed: {str(e)[:200]}")
            break
    return made


def fix_planned(label: str) -> list[str]:
    """26 Nov, James: "no post should expire"; he chose "fix it, then post". A planned post (not news) that the checks
    held back, or that went to Telegram for a tap and is still untapped FIX_LEAD before its slot, is written again,
    told what was wrong (`fix`), up to FIX_TRIES versions. One that passes every check goes out by itself, late if
    need be (within LATE_LIMIT). New ids, so an older card can't approve the new words unseen. The Promise Tracker
    and scorecards wait for a person however long. Returns the new ids: the run that called this drafts them."""
    if not week_file(label).exists():
        return []
    data, t = load_week(label), now()

    def due(p: dict) -> bool:
        if p.get("hot") or p.get("template") in AUTO_NEVER | {"tazama"} or _version(p) + 1 >= FIX_TRIES:
            return False
        slot = dt.datetime.fromisoformat(p["publish_at"])
        if t - slot > LATE_LIMIT - dt.timedelta(hours=2):   # past saving: settle_unanswered closes it
            return False
        try:   # one version per hourly run at most: the news and the material change between runs, a minute doesn't
            if t - dt.datetime.fromisoformat(p.get("drafted_at") or "") < FIX_GAP:
                return False
        except ValueError:
            pass
        if p["status"] == "needs_human" and not _material_now(p):
            return False   # the series has nothing real to build on yet: another version would fail the same way
        return p["status"] == "needs_human" or (p["status"] == "awaiting" and t >= slot - FIX_LEAD and bool(fix_reason(p))
                                                and not unscored(p))   # unscored: rescore() reads it, words stay
    targets = {p["id"] for p in data["posts"] if due(p)}
    groups = {p["group"] for p in data["posts"] if p["id"] in targets and p.get("group")}
    new_groups: dict[str, str] = {}
    fixed = []
    for i, p in enumerate(data["posts"]):
        if not (p["id"] in targets or (p.get("group") in groups and p["status"] not in {"published", "manual", "approved"})):
            continue
        new = {k: v for k, v in p.items() if k in PLAN_KEYS} | {"status": "planned"}
        new["id"] = _next_rev(p["id"], _ids(data))
        new["version"] = _version(p) + 1
        if p.get("group"):
            new["group"] = new_groups.setdefault(p["group"], _next_rev(p["group"], _ids(data)))
        slot = dt.datetime.fromisoformat(p["publish_at"])
        new["publish_at"] = max(slot, t + dt.timedelta(minutes=45)).replace(second=0, microsecond=0).isoformat()
        new["fix"] = (fix_reason(p) if p["status"] == "awaiting" else "") or \
            "; ".join((p.get("guard") or {}).get("errors") or [])[:300] or "the editor found it weak"
        data["posts"][i] = new
        fixed.append(new["id"])
    if fixed:
        save_week(data)
        log(f"fix {label}: written again for their slots: {fixed}")
    return fixed


def _material_now(p: dict) -> bool:
    """False when the post was held for lack of real material (material.WHY) and there still is none."""
    import material
    errs = (p.get("guard") or {}).get("errors") or []
    if not any(e in material.WHY.values() for e in errs):
        return True
    try:
        return material.pick({k: v for k, v in p.items() if k in PLAN_KEYS | {"series", "angle"}}, set()) is not None
    except Exception:
        return True


def remake(label: str, replace_approved: bool = False) -> list[str]:
    """Re-plans the rest of the week from the CURRENT calendar and drafts it from scratch with the current rules.
    Kept: published, approved and hand-posted posts, hot posts and Tazama Hii clips. Everything else still waiting
    is dropped; slots already past (or under two hours away) are not refilled. New ids carry a revision (…-r2),
    so a tap on an older Telegram card can never approve the new version unseen.
    replace_approved (the `renew` command): approved posts that haven't gone out yet are redrafted too, for when
    the rules change after you approved a batch; they come back to you for approval."""
    data = load_week(label)
    keep = {"published", "manual"} if replace_approved else {"published", "approved", "manual"}
    kept = [p for p in data["posts"] if p["status"] in keep or p.get("hot") or p.get("template") == "tazama"]
    rev = int(data.get("revision", 1)) + 1
    taken = {p["id"] for p in data["posts"]}
    decided_days = {p["publish_at"][:10] for p in kept if not p.get("hot") and p.get("template") != "tazama"}
    soon = now() + dt.timedelta(hours=2)
    fresh = []
    for p in _calendar_posts(label):
        if dt.datetime.fromisoformat(p["publish_at"]) < soon or p["publish_at"][:10] in decided_days:
            continue
        p["id"] = f"{p['id']}-r{rev}"
        if p.get("group"):
            p["group"] = f"{p['group']}-r{rev}"
        while p["id"] in taken:
            p["id"] += "x"
        fresh.append(p)
    data["posts"] = kept + fresh
    data["revision"] = rev
    save_week(data)
    ids = [p["id"] for p in fresh if not p.get("n")]
    log(f"remake {label}: kept {len(kept)}, {len(ids)} new post(s) from the current calendar")
    return ids


def rephoto(label: str, only: str | None = None) -> list[str]:
    """Keeps the words, finds the photos again (after the photo rules change) and re-sends the posts.
    New ids, as in remake, so an older card can't approve the new picture unseen. Decided posts are kept.
    `only`: one post, made again even when already approved (not once published); it goes through approval again."""
    data = load_week(label)
    groups: dict[str, str] = {}
    changed = []
    allowed = {"awaiting", "drafted", "rendered"} | ({"approved"} if only else set())
    for p in data["posts"]:
        if only and p["id"] != only:
            continue
        if p["status"] not in allowed or not (p.get("photo_query") or p.get("photo")):
            continue
        old = p["id"]
        p["version"] = _version(p)   # new photos, same words: not another version
        p["id"] = _next_rev(old, _ids(data))
        _relink(data, old, p["id"])
        if p.get("group"):
            p["group"] = groups.setdefault(p["group"], _next_rev(p["group"], _ids(data)))
        for k in ("photo_file", "photo_credit", "photo_kind", "photo_outlet", "video_file", "video_credit", "video_source",
                  "extra_photos", "shot_info", "broll_file", "broll_credit", "track_credit", "decided_at", "auto", "tg_msg",
                  "photo_checked", "photo_fit", "speaker_shot", "footage_quote"):
            p.pop(k, None)
        p["status"] = "drafted"
        changed.append(p["id"])
    # a carousel goes out whole: slides without a photo query still need the new group and a re-send
    for p in data["posts"]:
        if p.get("group") in groups and p["id"] not in changed and p["status"] in {"awaiting", "drafted", "rendered"}:
            p["version"] = _version(p)
            p["group"], p["id"], p["status"] = groups[p["group"]], _next_rev(p["id"], _ids(data)), "drafted"
            changed.append(p["id"])
    save_week(data)
    log(f"rephoto {label}: {len(changed)} post(s) get new photos")
    return changed


PHOTO_HOW_TO = ("📷 To put a photo on a post: <b>reply to that post's card</b> with the photo, and make the caption's "
                 "first line say where it came from:\n<code>yangu</code>  we took it\n"
                 "<code>ruhusa @who (how they said yes)</code>  the photographer agreed\n"
                 "<code>chanzo @StateHouseKenya https://link</code>  a photo already posted online, credited to "
                 "whoever posted it (news and commentary use, with credit)\n"
                 "Photo agencies (Getty, AFP, Reuters, AP...) are the exception: they sell their photos and bill for reuse.")
SOURCE_LINE = re.compile(r"^\s*(chanzo|source|via|kutoka|credit)\b[\s:,-]*(.+)$", re.I)
# Agencies and stock libraries license photos for money and file claims; a credit is not enough for them
PAID_PHOTOS = re.compile(r"\b(getty|afp|reuters|associated press|\bap\b|ap photo|shutterstock|alamy|xinhua|anadolu|"
                         r"epa|istock|adobe stock|dreamstime|bloomberg)\b", re.I)


def _posted_source(caption: str) -> dict | None:
    """'chanzo @StateHouseKenya https://x.com/...' -> the credit for a photo already posted online."""
    first = next((ln.strip() for ln in (caption or "").splitlines() if ln.strip()), "")
    m = SOURCE_LINE.match(first)
    if not m:
        return None
    url = re.search(r"https?://\S+", m.group(2))
    credit = re.sub(r"https?://\S+", "", m.group(2)).strip(" ,;-")
    if len(credit) < 2 and url:
        credit = urllib.parse.urlsplit(url.group(0)).netloc.removeprefix("www.")
    if len(credit) < 2:
        return None
    return {"rights": "posted", "credit": credit[:60], "source": url.group(0) if url else "", "evidence": first[:160]}


def _is_image(msg: dict) -> bool:
    doc = msg.get("document") or {}
    return bool(msg.get("photo")) or str(doc.get("mime_type", "")).startswith("image/")


def _voice_of(msg: dict) -> dict | None:
    """A voice note, an audio message or an audio file sent as a document."""
    doc = msg.get("document") or {}
    if str(doc.get("mime_type", "")).startswith("audio/"):
        return doc
    return msg.get("voice") or msg.get("audio")


def _voice_note(msg: dict, chat: str) -> None:
    """A voice note is a note to the team, like a text: kept (Telegram's file id) so Claude can listen and act."""
    v = _voice_of(msg) or {}
    STATE.mkdir(exist_ok=True)
    with (STATE / "inbox.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": now().isoformat(), "voice_file_id": v.get("file_id"),
                            "duration": v.get("duration")}) + "\n")
    try:
        tg("sendMessage", {"chat_id": chat, "reply_to_message_id": msg["message_id"],
                           "text": "📝 Noted. Your voice note is saved for Claude to listen to and act on."})
    except Exception as e:
        log(f"voice note reply skipped: {e}")


DOC_HOW_TO = ("🧾 To show a document in a post's Reel: <b>reply to that post's card</b> with the PDF, sent as a file. "
              "The caption's first line is the exact words to highlight, copied from the document "
              f"({receipt.MIN_WORDS} to {receipt.MAX_WORDS} words). A second line can say what it is, e.g. "
              "<code>Kenya Gazette, 12 Dec 2026, Notice 1234</code>.\n"
              "The page shows from the Reel's second line, zoomed in on your words. Only the page with your words is "
              "kept, and it is seen by everyone who watches.")
DOC_MAX_BYTES = 20 * 1024 * 1024   # the most a Telegram bot may download


def _is_pdf(msg: dict) -> bool:
    doc = msg.get("document") or {}
    return doc.get("mime_type") == "application/pdf" or str(doc.get("file_name", "")).lower().endswith(".pdf")


def _card_post(msg: dict) -> tuple[dict, dict] | None:
    """(week, post) whose Telegram card this message replies to, in the newest three weeks."""
    target = (msg.get("reply_to_message") or {}).get("message_id")
    for f in sorted(WEEKS.glob("*.json"), reverse=True)[:3] if target else []:
        data = json.loads(f.read_text(encoding="utf-8"))
        post = next((p for p in data["posts"] if p.get("tg_msg") == target), None)
        if post:
            return data, post
    return None


def _doc_intake(msg: dict, chat: str) -> None:
    """You replied to a card with a PDF: that post's Reel shows the page with your words highlighted (receipt.py),
    under a new id with a fresh card. The words are checked against the PDF when the Reel is made."""
    import tazama

    def reply(text: str) -> None:
        try:
            tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_to_message_id": msg["message_id"]})
        except Exception as e:
            log(f"document reply skipped: {e}")

    if not policy_on("receipts"):
        return reply("🧾 Document videos are switched off (policy.json, \"receipts\"), so nothing changed.")
    hit = _card_post(msg)
    if not hit:
        return reply(DOC_HOW_TO)
    data, post = hit
    if post["status"] not in {"awaiting", "approved"} or post.get("group"):
        return reply(f"🧾 <b>{_esc(post['id'])}</b> can't take a document now ({_esc(post['status'])}).")
    if not is_reel(post) or len(post.get("beats") or []) < 2:
        return reply(f"🧾 <b>{_esc(post['id'])}</b> isn't a Reel with lines, so there is nowhere to show a document.")
    lines = [ln.strip() for ln in (msg.get("caption") or "").splitlines() if ln.strip()]
    n = len(receipt.words_of(lines[0])) if lines else 0
    if not receipt.MIN_WORDS <= n <= receipt.MAX_WORDS:
        return reply(f"🧾 Got the PDF, but the caption's first line needs {receipt.MIN_WORDS} to {receipt.MAX_WORDS} "
                     f"words copied from it (it has {n}).\n\n" + DOC_HOW_TO)
    doc = msg["document"]
    if int(doc.get("file_size") or 0) > DOC_MAX_BYTES:
        return reply("🧾 That PDF is over 20 MB, the most the bot can download. Send just the pages you need.")
    label = data["collection"]
    new_id = _next_rev(post["id"], _ids(data))
    target = EXPORTS / label / "docs" / f"{new_id}.pdf"   # the whole PDF never leaves this run (.gitignore)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tazama.download(_tg_file_path, need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"], doc["file_id"], target)
        with target.open("rb") as f:
            if not f.read(5).startswith(b"%PDF"):
                raise ValueError("that file isn't a PDF")
    except Exception as e:
        target.unlink(missing_ok=True)
        return reply(f"🧾 Couldn't take that document ({_esc(str(e)[:120])}). Try again.")
    post["version"] = _version(post)   # same words, a document added
    for k in ("tg_msg", "decided_at", "auto"):
        post.pop(k, None)
    _relink(data, post["id"], new_id)
    post.update(id=new_id, status="drafted",
                receipt={"pdf": str(target), "words": lines[0][:600], "label": lines[1][:80] if len(lines) > 1 else ""})
    save_week(data)
    log(f"document: {new_id}")
    reply(f"🧾 Got it. <b>{_esc(new_id)}</b> gets the document in its Reel; the new card comes back here in a few "
          "minutes for ✅. If your words aren't in the PDF's text, I'll say so and the Reel stays as it was. "
          "The old card's buttons no longer do anything.")


def _photo_intake(msg: dict, chat: str) -> None:
    """You replied to a card with a photo: that post gets your picture, a new id and a fresh card. With no first
    line it is yours (no credit); "ruhusa @who" or "chanzo @page link" credit someone; agency photos are refused."""
    import tazama

    def reply(text: str) -> None:
        try:
            tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_to_message_id": msg["message_id"]})
        except Exception as e:
            log(f"photo reply skipped: {e}")

    target = (msg.get("reply_to_message") or {}).get("message_id")
    hit = None
    for f in sorted(WEEKS.glob("*.json"), reverse=True)[:3] if target else []:
        data = json.loads(f.read_text(encoding="utf-8"))
        post = next((p for p in data["posts"] if p.get("tg_msg") == target), None)
        if post:
            hit = (data, post)
            break
    if not hit:
        return reply(PHOTO_HOW_TO)
    data, post = hit
    if post["status"] not in {"awaiting", "approved"} or post.get("group"):
        return reply(f"📷 <b>{_esc(post['id'])}</b> can't take a new photo now ({_esc(post['status'])}).")
    rights = _posted_source(msg.get("caption", "")) or tazama.parse_caption(msg.get("caption", ""))
    if rights and rights["rights"] not in {"own", "permission", "owner", "posted"}:
        rights = None   # "nukuu": a TV station's photo needs their permission
    if not rights:
        return reply("📷 Got the photo, but I can't use it yet.\n\n" + PHOTO_HOW_TO)
    if rights["rights"] == "posted" and PAID_PHOTOS.search(rights["evidence"]):
        return reply("📷 That's an agency photo: agencies sell their photos and bill for reuse, so a credit isn't "
                     "enough. Use the same moment from the office's or politician's own page instead.")
    photo = (msg.get("document") if not msg.get("photo") else max(msg["photo"], key=lambda x: x.get("width", 0)))
    if not msg.get("document") and photo.get("width", 0) < 800:
        return reply("📷 That photo is too small (under 800 px wide). Send the original, or send it as a file.")
    label = data["collection"]
    post["version"] = _version(post)   # your photo, same words
    new_id = _next_rev(post["id"], _ids(data))
    target = EXPORTS / label / "photos" / f"{new_id}-sent.jpg"
    rel = target.relative_to(ROOT) if ROOT in target.parents else target   # kept relative to the repo when inside it
    try:
        (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
        tazama.download(_tg_file_path, need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"], photo["file_id"], ROOT / rel)
        from PIL import Image
        with Image.open(ROOT / rel) as im:   # whatever arrived (PNG, HEIC-as-JPEG...), store a clean JPEG
            im.convert("RGB").save(ROOT / rel, "JPEG", quality=92)
    except Exception as e:
        return reply(f"📷 Couldn't download that photo ({_esc(str(e)[:120])}). Try again.")
    credit = {"own": "", "owner": "", "permission": f"Photo: {rights['credit']} (with permission)",
              "posted": f"Photo: {rights['credit']}"}[rights["rights"]]   # yours: no credit line
    for k in ("photo_file", "photo_credit", "photo_kind", "tg_msg", "decided_at", "video_file", "video_credit", "video_source"):
        post.pop(k, None)
    _relink(data, post["id"], new_id)
    post.update(id=new_id, photo=f"sent:{rel.as_posix()}", photo_rights_credit=credit, photo_rights=rights["evidence"],
                photo_source=rights.get("source", ""), photo_use=rights["rights"], status="drafted")
    save_week(data)
    log(f"photo swap: {new_id} ({rights['rights']})")
    reply(f"📷 Got it. <b>{_esc(new_id)}</b> gets your photo; the new card comes back here in a few minutes for ✅. "
          "The old card's buttons no longer do anything.")


def swapwork() -> int:
    """Renders and re-sends posts whose photo you swapped or that you sent a document for (status drafted)."""
    done = 0
    for f in sorted(WEEKS.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        if any(p["status"] == "drafted" and (str(p.get("photo", "")).startswith("sent:") or p.get("receipt"))
               for p in data["posts"]):
            render_week(data["collection"])
            ask(data["collection"])
            done += 1
    return done


def _clip_intake(msg: dict, chat: str) -> None:
    import tazama
    reply, clip = tazama.intake(msg, now())
    if clip:
        data = tazama.load()
        data["clips"].append(clip)
        tazama.save(data)
        log(f"clip queued: {clip['id']} ({clip['rights']})")
    if reply:
        try:
            tg("sendMessage", {"chat_id": chat, "text": reply, "parse_mode": "HTML", "reply_to_message_id": msg["message_id"]})
        except Exception as e:
            log(f"clip reply skipped: {e}")


def _tg_file_path(file_id: str) -> str:
    return tg("getFile", {"file_id": file_id})["result"]["file_path"]


def _next_slot(min_lead: dt.timedelta = dt.timedelta(hours=2)) -> dt.datetime:
    """The next prime-time slot (12:30 or 19:00 EAT) at least two hours away."""
    t = now()
    for day in range(3):
        d = (t + dt.timedelta(days=day)).date()
        for hh, mm in ((12, 30), (19, 0)):
            slot = dt.datetime(d.year, d.month, d.day, hh, mm, tzinfo=EAT)
            if slot - t >= min_lead:
                return slot
    return t + min_lead


def _clip_slot(label: str) -> dt.datetime:
    """Your clip goes out at the next prime-time slot, moved clear of the day's other posts (they would split the
    audience) and never into the night."""
    posts = load_week(label)["posts"] if week_file(label).exists() else []
    when = _clear_of(_next_slot(), posts, gap=dt.timedelta(minutes=60))
    if when.hour >= QUIET_FROM or when.hour < 7:
        nxt = (when + dt.timedelta(days=1 if when.hour >= QUIET_FROM else 0)).replace(hour=9, minute=0)
        when = _clear_of(nxt, posts, gap=dt.timedelta(minutes=60))
    return when


def clip_moment(segments: list[dict], post: dict, length: float, span: float = 8.0) -> tuple[float, float]:
    """The QUOTE window of a TV clip that says what the post says: the span whose speech shares the most words with
    the post's message and lines (stems, as in the photo matching). No usable speech: 2 s in, past the station ident."""
    import posted
    want = set(posted.terms_for(post)[1]) | {w[:6] for w in re.findall(r"[a-z]{4,}", " ".join(
        [str(post.get("message") or "")] + [str(b) for b in post.get("beats") or []]).lower().replace("*", ""))}
    best, best_at = 0, min(2.0, max(0.0, length - span))
    for seg in segments:
        a = max(0.0, min(seg["start"], length - span))
        words = " ".join(x["text"] for x in segments if x["end"] > a and x["start"] < a + span).lower()
        hits = sum(1 for w in want if w and w[:6] in words)
        if hits > best:
            best, best_at = hits, a
    return round(best_at, 2), round(min(length, best_at + span), 2)


def quote_moment(segments: list[dict], words: str, length: float, span: float = 8.0) -> tuple[float, float] | None:
    """Where in a TV clip the speaker says the quoted words: the window, from the start of the segment where they
    begin, whose speech holds at least 60% of the quote's words (4 at least). None when the clip doesn't carry them:
    then the footage shows what the story is about, not them saying it."""
    want = [w[:6] for w in re.findall(r"[a-z']{3,}", str(words or "").lower())]
    if len(set(want)) < 4:
        return None
    best, best_at = 0.0, None
    for seg in segments:
        a = max(0.0, min(seg["start"], length - span))
        said = " ".join(x["text"] for x in segments if x["end"] > a and x["start"] < a + span).lower()
        heard = {w[:6] for w in re.findall(r"[a-z']{3,}", said)}
        share = sum(1 for w in set(want) if w in heard) / len(set(want))
        if share > best:
            best, best_at = share, a
    if best_at is None or best < 0.6:
        return None
    return round(best_at, 2), round(min(length, best_at + span), 2)


def cut_footage(ff: str, src: Path, a: float, b: float, out: Path) -> bool:
    """The TV window as silent, full-screen-ready footage (the composer crops it to 9:16 and lays our lines over it)."""
    import subprocess
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{a:.2f}", "-i", str(src), "-t", f"{b - a:.2f}", "-an",
                        "-vf", "scale='min(1920,iw)':-2,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "medium",
                        "-crf", "20", "-movflags", "+faststart", str(out)], capture_output=True, text=True)
    return r.returncode == 0 and out.exists() and out.stat().st_size > 10_000


SAME_EVENT_RULES = """You check whether a TV news clip shows the SAME EVENT as a social media post, so its footage can play
behind the post's lines. Same event means the same happening: the same announcement, ruling, incident or figure,
not just the same topic. "Kenya confirms first Ebola case, patient dies" is NOT the same event as "Kenya marks 18
days without a new Ebola case": same topic, different and opposite news. When unsure, say false.
Return ONLY JSON: {"same": true or false, "why": "one short sentence"}"""


def same_event(post: dict, title: str) -> tuple[bool, str]:
    """The writer reads the TV headline next to the post. (False, reason) on any doubt or error: a wrong clip is worse
    than none."""
    import draft as drafter
    if not title.strip():
        return False, "no TV headline to compare"
    body = json.dumps({"tv_headline": title, "post": {k: post.get(k) for k in ("message", "beats", "caption", "when")
                                                         if post.get(k)}}, ensure_ascii=False)
    try:
        got = drafter.extract_json(drafter.call_claude(SAME_EVENT_RULES, body, max_tokens=200))
    except Exception as e:
        return False, f"check failed: {str(e)[:100]}"
    return got.get("same") is True, str(got.get("why") or "")[:160]


def _drop_raw(payload: dict) -> None:
    """Deletes the raw TV clip your computer sent to the chat, once it's no longer needed. Never fatal."""
    try:
        if payload.get("message_id"):
            tg("deleteMessage", {"chat_id": need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"], "message_id": str(payload["message_id"])})
    except Exception as e:
        log(f"raw clip message left in the chat: {str(e)[:120]}")


def tvclip_work(payload: dict) -> str:
    """A TV clip your computer fetched for a news post (tvclip_local.py): it was sent to the bot, this takes it by
    its Telegram file id and makes the post's Reel again in the house design: the real news photo on the first line,
    then the station's footage filling the screen behind the next lines (up to 8 s of it, labelled with the station),
    with the music, motion and sound of every Reel. The post's status and slot don't change. Returns one line."""
    import photos
    import tazama
    import video
    pid, file_id = str(payload.get("post", "")), str(payload.get("file_id", ""))
    channel = re.sub(r"[^\w .&'-]", "", str(payload.get("channel") or "TV"))[:40] or "TV"
    sample = bool(payload.get("sample"))   # a demo on a post that already went out: made in _samples, sent, not saved
    if not (pid and file_id):
        return "nothing to do: no post or file"
    if not policy_on("station_footage"):   # a station's broadcast edit is not ours: never under our lines
        _drop_raw(payload)
        return f"{pid}: station footage is switched off (policy.json station_footage), the clip was deleted unused"
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        post = next((p for p in data["posts"] if p["id"] == pid), None)
        if post:
            break
    else:
        _drop_raw(payload)
        return f"{pid}: not in this or last week"
    if not post.get("beats") or (not sample and post["status"] not in {"rendered", "awaiting", "approved"}):
        _drop_raw(payload)   # gone out or held: the raw clip leaves the chat unused
        return f"{pid}: {post['status']}, left as it is"
    same, why = same_event(post, str(payload.get("title") or ""))
    if not same:   # the photo Reel stays: footage of another event under our lines would be a false picture
        _drop_raw(payload)
        return f"{pid}: {channel}'s clip is not the same event, not used ({why})"
    label = data["collection"]
    out_dir = SAMPLES if sample else EXPORTS / label
    if sample:
        import draft as drafter
        post = drafter.tidy_beats(drafter.attribute_single_source({k: v for k, v in post.items() if k not in SAMPLE_DROP}))
        post["id"] = f"{pid}-tvsample"
        post = drafter.rewrite_script(post) or post   # today's writing rules, as a new post would get them
    out_dir.mkdir(parents=True, exist_ok=True)
    ff = video.ffmpeg_bin()
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "tv.mp4"
        tazama.download(_tg_file_path, need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"], file_id, src)
        meta = tazama.probe(ff, src)
        segments = tazama.transcribe(src)
        import guard
        _, qi = photos.quoted_speaker(post)
        said = guard.quote_beat(str(post["beats"][qi])) if qi >= 0 else None
        said_at = quote_moment(segments, said[1], meta["duration"]) if said else None
        a, b = said_at or clip_moment(segments, post, meta["duration"])
        _drop_raw(payload)   # we have the file: the raw clip leaves the chat
        footage = out_dir / "videos" / f"{post['id']}-tv.mp4"
        footage.parent.mkdir(parents=True, exist_ok=True)
        if not cut_footage(ff, src, a, b, footage):
            return f"{pid}: the TV clip could not be cut"
    photos.attach([post], out_dir)   # this runner's copy of the story's photos (the lead one opens the Reel)
    for k in ("video_file", "video_credit", "video_source"):
        post.pop(k, None)
    if not post.get("photo_file"):   # the news photo opens every Reel and is its cover: a whole Reel of a station's
        footage.unlink(missing_ok=True)   # broadcast under our lines is not one of ours
        return f"{pid}: no photo of the story to open the Reel with, {channel}'s clip not used"
    # photo first, then the station's footage in the photo's place on the lines that follow (its graphics cut off)
    post.update(broll_file=str(footage), broll_credit="", broll_label=f"Footage: {channel}", footage_from="tv")
    post.pop("footage_quote", None)
    if said_at and qi >= 1:   # the clip has them saying the quoted words: it plays on that line (the first line
        post["footage_quote"] = qi   # stays the news photo, the cover)
    log(f"{pid}: {channel}'s clip {a:.1f}-{b:.1f}s" + (" (the speaker saying the quote)" if said_at else ""))
    post["clip_credit"] = f"Clip: {channel}, short excerpt for news reporting"
    video.make_reels([post], out_dir)
    if sample:
        qa_sheets([post])   # a contact sheet in exports/_qa, to check by eye
        tg("sendVideo", {"chat_id": need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"], "parse_mode": "HTML",
                         "supports_streaming": "true",
                         "caption": f"🧪 <b>Sample, not posted</b>: {_esc(pid)} with {_esc(channel)}'s footage behind "
                                    f"the lines ({b - a:.0f} s of their clip)"}, {"video": out_dir / f"{post['id']}.mp4"})
        return f"{pid}: sample with {channel} footage {a:.1f}-{b:.1f}s sent"
    post["tv_clip_used"] = {"channel": channel, "url": str(payload.get("url") or ""), "window": [a, b]}
    save_week(data)
    return f"{pid}: {channel} footage {a:.1f}-{b:.1f}s added"


def tvclip_queue_work(now: dt.datetime | None = None, folder: Path | None = None) -> list[str]:
    """Every TV clip waiting in state/tvclips (tvclip_queue.py), oldest first: tvclip_work makes the Reel, then the
    file is deleted. A clip whose work errors stays for the next run, up to MAX_TRIES; one older than MAX_AGE (its
    post has gone out) is dropped. Returns one line per clip."""
    import tvclip_queue as q
    now = now or dt.datetime.now(dt.timezone.utc)
    notes = []
    for path in q.pending(folder or STATE / "tvclips"):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            queued = dt.datetime.fromisoformat(str(entry["queued_at"]))
        except (ValueError, KeyError, TypeError) as e:
            path.unlink(missing_ok=True)
            notes.append(f"{path.name}: unreadable, dropped ({str(e)[:80]})")
            continue
        if now - queued > q.MAX_AGE:
            _drop_raw(entry)
            path.unlink(missing_ok=True)
            notes.append(f"{entry.get('post', '?')}: clip came in {queued:%d %b %H:%M} UTC, too old, dropped")
            continue
        try:
            note = tvclip_work(entry)
        except Exception as e:
            entry["tries"] = int(entry.get("tries") or 0) + 1
            note = f"{entry.get('post', '?')}: failed (try {entry['tries']} of {q.MAX_TRIES}): {str(e)[:200]}"
            if entry["tries"] < q.MAX_TRIES:   # kept: the listener starts another run for it
                path.write_text(json.dumps(entry, indent=1), encoding="utf-8")
                notes.append(note)
                continue
            _drop_raw(entry)
        path.unlink(missing_ok=True)
        notes.append(note)
    return notes


def process_clips(dry_run: bool = False) -> int:
    """Turns queued clips into Tazama Hii Reels and sends their cards (auto-approved when the guard passes; ❌ stops
    one). Raw clips stay in a temp folder."""
    import draft as drafter
    import guard
    import news
    import radar
    import tazama
    data = tazama.load()
    queued = [c for c in data["clips"] if c["status"] == "queued"]
    if not queued or dry_run:
        log(f"clips: {len(queued)} queued{' (dry run)' if dry_run else ''}")
        return 0
    token = need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"]
    label = current_week_label(ahead=0)
    made = 0
    for c in queued:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "clip.mp4"
                tazama.download(_tg_file_path, token, c["file_id"], src)
                import video
                meta = tazama.probe(video.ffmpeg_bin(), src)
                segments = tazama.transcribe(src)
                post = tazama.write(drafter.call_claude, c, meta["duration"], segments,
                                    news.prompt_block() + radar.prompt_block())
                post.update(id=f"{label.lower()}-tazama-{c['id'][5:]}", publish_at=_clip_slot(label).isoformat(), clip=c["id"])
                a, b = tazama.window(post, c, meta["duration"])
                post["clip_window"] = [a, b]
                report = guard.check(post)
                post["guard"] = {"errors": report.errors, "warnings": report.warnings}
                if not report.ok:
                    raise RuntimeError("; ".join(report.errors)[:300])
                tazama.make(post, c, src, segments, EXPORTS / label)
            post["status"] = "rendered"
            week = load_week(label) if week_file(label).exists() else {"collection": label, "created": now().isoformat(),
                                                                        "posts": [], "scripts": {}}
            week["posts"].append(post)
            save_week(week)
            c.update(status="made", post=post["id"])
            made += 1
        except Exception as e:
            c.update(status="failed", error=str(e)[:300])
            log(f"clip {c['id']} failed: {e}")
            _notify(f"🎬 Couldn't make the Reel from your clip ({_esc(c['id'])}): {_esc(str(e)[:250])}")
        tazama.save(data)
    if made:
        ask(label)
    return made


def send_reels(label: str, dry_run: bool = False) -> int:
    """Re-sends this week's Reels that still wait for your decision, each with its ✅/❌/🎵 buttons."""
    data = load_week(label)
    fresh = {p["id"] for p in data["posts"] if p["status"] == "rendered"}
    if fresh:   # cards whose upload failed last time: send them once, with buttons
        data = ask(label, dry_run=dry_run)
    chat = "dry-run" if dry_run else need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
    sent = 0
    for p in data["posts"]:
        video = EXPORTS / label / f"{p['id']}.mp4"
        if p["status"] != "awaiting" or p.get("n") or not video.exists() or p["id"] in fresh:
            continue
        if dry_run:
            log(f"[dry-run] would send reel {p['id']}")
        else:
            tg("sendVideo", {"chat_id": chat, "caption": _preview_text(p), "parse_mode": "HTML", "supports_streaming": "true",
                             "reply_markup": _buttons(f"{label}|{p['id']}", reel=True)}, {"video": video})
        sent += 1
    log(f"reels sent: {sent}")
    return sent


def balance_note(data: dict) -> str | None:
    """Fairness check for the week: who we held to account and who we credited, so no side gets a free pass."""
    posts = [p for p in data["posts"] if not p.get("n") and p["status"] in {"awaiting", "approved", "published", "manual"}]
    if len(posts) < 3:
        return None
    count = lambda side, tone: sum(1 for p in posts if p.get("side") in {side, "both"} and p.get("tone") == tone)
    g_c, g_k, o_c, o_k = count("government", "criticism"), count("government", "credit"), count("opposition", "criticism"), count("opposition", "credit")
    lines = [f"⚖️ <b>Balance this week</b>: government {g_c} criticised · {g_k} credited; opposition {o_c} criticised · {o_k} credited."]
    if g_c + o_c >= 3 and (g_c == 0 or o_c == 0):
        lines.append("Every criticism is on one side. If the other side did wrong this week, a post on it keeps us fair.")
    if g_k + o_k == 0:
        lines.append("No credit yet. If someone delivered something real, one sourced line of credit makes our criticism believable.")
    return "\n".join(lines)


def held_summary(data: dict) -> str | None:
    held = [p for p in data["posts"] if p["status"] == "needs_human"]
    if not held:
        return None
    from html import escape as esc
    lines = [f"• <b>{esc(p['id'])}</b>: {esc('; '.join((p.get('guard') or {}).get('errors') or ['check needed'])[:160])}" for p in held]
    return (f"🛠 {len(held)} post(s) held back by the checks:\n" + "\n".join(lines) +
            "\n\nEach is written again for its slot by itself; a version that passes goes out without you.")


def render_week(label: str) -> dict:
    import render as renderer
    from PIL import Image

    data = load_week(label)
    todo = [p for p in data["posts"] if p["status"] == "drafted"]
    if not todo:
        log("nothing to render")
        return data
    out_dir = EXPORTS / label
    import photos
    photos.attach(todo, out_dir)   # real photos where the writer asked for one (skipped quietly without a key)
    try:   # the TV clip of the story, for the card (only while station footage is allowed: policy.json)
        import radar
        for p in (todo if policy_on("station_footage") else []):
            if p["template"] in CLIP_TEMPLATES or p.get("hot"):
                clip = radar.clip_for(p)
                if clip:
                    p["tv_clip"] = clip
    except Exception as e:
        log(f"TV clip match skipped: {e}")
    import videos
    try:   # real moving footage for showcase Reels and posts that only have a symbolic photo
        videos.attach([p for p in todo if is_reel(p)], out_dir)
    except Exception as e:   # footage is a bonus: the photo Reel still goes out
        log(f"footage skipped: {e}")
    held = [p for p in todo if p.get("receipt")]
    if held and policy_on("receipts"):   # a document you sent: its page, your words highlighted, after the first line
        told = receipt.attach([p for p in held if is_reel(p)], out_dir, log=log, root=ROOT)
        for p in held:
            if p.get("footage_from") == "document" and (p.get("receipt") or {}).get("label"):
                p["doc_credit"] = f"Document: {p['receipt']['label']}"
        if told:
            _notify("🧾 " + "\n🧾 ".join(_esc(t) for t in told))
    qa: dict = {}
    renderer.render(todo, out_dir, qa=qa)
    for p in todo:
        png = out_dir / f"{p['id']}.png"
        Image.open(png).convert("RGB").save(out_dir / f"{p['id']}.jpg", "JPEG", quality=90, optimize=True)
        if p["template"] == "kenya" and not p.get("photo_file"):   # a showcase without the real place is nothing
            p["status"] = "needs_human"
            p.setdefault("guard", {}).setdefault("errors", []).append(
                "no real photo of this place or project was found: redraft with another one")
        elif qa.get(p["id"]):  # visual QA found overflow or collisions: a human must look first
            p["status"] = "needs_human"
            p.setdefault("guard", {}).setdefault("errors", []).extend(f"visual QA: {i['what']}" for i in qa[p["id"]])
        else:
            p["status"] = "rendered"
    reel_posts = [p for p in todo if p["status"] == "rendered" and is_reel(p)]
    if reel_posts:
        import video
        video.make_reels(reel_posts, out_dir)
        for p in reel_posts:
            p["reel"] = True
    save_week(data)
    log(f"rendered {len(todo)} designs ({len(reel_posts)} reels) → {out_dir}")
    return data


CLIP_TEMPLATES = {"sauti", "straight", "promise", "kumbuka", "scorecard", "money", "glasspoll"}


def is_reel(p: dict) -> bool:
    cal = json.loads((brands.HOME / "calendar.json").read_text(encoding="utf-8"))
    # polls are 9:16 already: as a Reel they reach the feed, and comments (the votes) push them further
    import mtaa   # Mtaa Mode's designs are drawn 9:16 and animate themselves
    return (p["template"] in set(cal.get("reel_templates", [])) and not p.get("group")
            and (p.get("size", "post") == "post" or p["template"] == "glasspoll" or p["template"] in mtaa.TEMPLATES))


# ---------------------------------------------------------------------------
# 4. Ask for approval (Telegram)
# ---------------------------------------------------------------------------
def tg(method: str, fields: dict | None = None, files: dict | None = None) -> dict:
    token = need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"]
    res = http("POST", f"https://api.telegram.org/bot{token}/{method}", fields=fields or {}, files=files)
    if not res.get("ok", True):
        raise RuntimeError(f"Telegram {method}: {res}")
    return res


def _buttons(key: str, reel: bool = False) -> str:
    row = [{"text": "✅ Approve", "callback_data": f"a|{key}"}, {"text": "❌ Reject", "callback_data": f"r|{key}"}]
    if reel:   # real, trending music only exists inside the apps: post it by hand and pick the sound there
        row.append({"text": "🎵 I'll post it", "callback_data": f"m|{key}"})
    return json.dumps({"inline_keyboard": [row]})


def decision_line(p: dict) -> str:
    """The system's own call on a card, with its reason, in one line: it goes out by itself, or why it needs you
    and what the system would do."""
    from html import escape as esc
    when = dt.datetime.fromisoformat(p["publish_at"]).strftime("%a %H:%M")
    why = auto_ok(p)
    if not why and auto_approve_on():
        return f"🤖 <b>Passes every check: goes out by itself {when}.</b> Tap ❌ only to stop it."
    fixing = (" Untapped, it is written again by itself and a version that passes goes out."
              if fix_reason(p) and not p.get("hot") else
              " Untapped, a new draft takes its slot by itself." if fix_reason(p) else "")
    return _call_line(p, why, when) + fixing


def _call_line(p: dict, why: str, when: str) -> str:
    from html import escape as esc
    errs = (p.get("guard") or {}).get("errors") or []
    if errs:
        return f"🧭 <b>My call: ❌ don't post.</b> It failed {len(errs)} of our checks (listed below)."
    crit = (p.get("critic") or {}).get("avg")
    if crit is None and p.get("template") != "tazama":
        return "🧭 <b>No call:</b> the editor didn't score it this run. Read it before you approve."
    if crit is not None and crit < score_bar(p):
        return f"🧭 <b>My call: ❌ too weak.</b> The editor gave it {crit}/10; our bar is {score_bar(p)}."
    reason = why or "auto-approval is paused in policy.json"
    score = f", editor {crit}/10" if crit is not None else ""
    return f"🧭 <b>My call: ✅ post it</b> (passed every check{score}). It needs your tap because {esc(reason)}."


def _preview_text(p: dict) -> str:
    """Approval card text (Telegram HTML). Everything from the post is escaped: a caption with '&' or '<3'
    must never break the message. The caption is trimmed on its own so no HTML tag is ever cut in half."""
    from html import escape as esc
    warn = p.get("guard", {}).get("warnings", [])
    when = dt.datetime.fromisoformat(p["publish_at"]).strftime("%a %d %b, %H:%M")
    cap = brand_tags(p.get("caption", ""))
    cap = cap if len(cap) <= 420 else cap[:417].rstrip() + "..."
    lines = [decision_line(p), f"<b>{esc(p['id'])}</b> · {esc(p['template'])} · lane: {esc(str(p.get('lane', '-')))}",
             f"🕒 {when} EAT"]
    if p.get("rephoto_reason"):
        lines.insert(1, f"🔁 New photo, same words: the old one was {esc(str(p['rephoto_reason']))}.")
    if p.get("breaking"):   # several newsrooms are on it now: approve fast and it goes out on the next run
        b = p["breaking"]
        lines = [f"🔴 <b>BREAKING</b>: {esc(b['title'][:120])} ({esc(', '.join(b['outlets'][:4]))}). "
                 "Approve now and it goes out within minutes."] + lines
    errs = (p.get("guard") or {}).get("errors") or []
    if errs:   # it failed our checks: it is here because you decide, never because it passed
        lines += ["⛔ <b>Did not pass our checks. Approve only if you are sure:</b>"] + [f"• {esc(str(e)[:170])}" for e in errs[:4]]
    if p.get("message"):
        lines += [f"🎯 <i>{esc(p['message'])}</i>" + (f"  ({esc(p['symbol'])})" if p.get("symbol") else "")]
    if p.get("impact"):
        lines += [f"💡 {esc(p['impact'])}"]
    if p.get("action"):
        lines += [f"👉 <b>{esc(p['action'])}</b>"]
    if p.get("side") or p.get("tone"):
        lines += [f"⚖️ {esc(str(p.get('tone', '?')))} · {esc(str(p.get('side', '?')))}"]
    lines += ["", esc(cap)]
    if p.get("trend"):
        lines += ["", f"📈 Riding trend: {esc(str(p['trend']))}"]
    if not p.get("critic") and p.get("template") not in {"tazama"}:
        lines += ["", "⚠️ Not scored by the editor this run: judge it yourself."]
    if p.get("critic"):
        c = p["critic"]
        parts = " · ".join(f"{k} {c[k]}" for k in ("hook", "clarity", "picture", "send", "fresh", "human", "funny", "true", "voice", "clean")
                           if c.get(k) is not None)
        lines += ["", f"⭐ {c.get('avg')}/10  {parts}", f"✏️ {esc(str(c.get('note', '')))}"]
    if p.get("video_file"):
        lines += [f"🎥 Real footage behind the Reel ({esc(str(p.get('video_credit') or ''))})"]
    if p.get("footage_from") == "document":
        r = p.get("receipt") or {}
        lines += [f"🧾 The document on screen from the second line, your words highlighted (page {r.get('page', '?')})"]
    clip = p.get("tv_clip") if policy_on("station_footage") else None
    if clip:
        lines += [f"🎬 TV clip of this story: <a href=\"{esc(clip['url'])}\">{esc(clip['channel'])}: {esc(clip['title'][:80])}</a>",
                  "Up to 8 s of it goes behind the lines automatically if it shows the same event."]
    kind = p.get("photo_kind")
    if kind == "event":
        lines += ["📷 Photo from the event itself (licensed)"]
    elif kind == "posted":
        lines += [f"📷 The day's photo, from {esc(str(p.get('photo_outlet') or 'the news report'))} (credited)"]
    elif kind == "place":
        lines += ["📷 A real photo of the place itself (licensed, credited)"]
    elif kind == "topic":
        lines += [f"📷 File photo of the same subject from {esc(str(p.get('photo_outlet') or 'another report'))} (credited): "
                  "the story's own picture was the outlet's edit or missing"]
    elif kind == "mark":
        lines += [f"🏳️ {esc(str(p.get('photo_credit') or 'Flags or a logo'))}: no photo of the story fitted, so the "
                  "countries' flags or the body's logo stand in"]
    elif p.get("template") == "kenya" and not p.get("photo_file"):
        lines += ["⚠️ No photo of this place was found. Reply to this card with a real photo, or reject it."]
    elif kind == "file":
        lines += [f"📷 File photo of who the post is about ({esc(str(p.get('photo_outlet') or 'Wikimedia Commons'))}, credited). "
                  "Reply with the day's photo to swap it."]
    elif kind == "yours":
        lines += ["📷 Posted photo, credited (news and commentary use)" if p.get("photo_use") == "posted" else "📷 Your photo"]
    elif p.get("photo_file") and p.get("template") != "tazama" and not p.get("group"):
        lines += ["🖼 Symbolic photo: no licensed photo of the day was found. Reply to this card with the day's photo to swap it."]
    for credit in (p.get("person_credit") or p.get("photo_credit"), p.get("track_credit")):
        if credit:
            lines += [f"©️ {esc(credit)}"]
    if p.get("source"):
        lines += ["", f"📎 Source: {esc(str(p['source']))[:200]}"]
    if warn:
        lines += ["", "⚠️ " + "\n⚠️ ".join(esc(w) for w in warn[:4])]
    if p.get("replaced_by"):
        lines += ["🔁 Another story was written for this slot and goes out if it passes. Approve this one too and both go out."]
    text = "\n".join(lines)
    while len(text) > 1024 and len(lines) > 4:   # Telegram caption limit: drop whole lines from the end, never cut a tag
        lines.pop()
        text = "\n".join(lines)
    return text[:1024]


def ask(label: str, dry_run: bool = False) -> dict:
    data = load_week(label)
    chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"] if not dry_run else "dry-run"
    out_dir = EXPORTS / label
    sent_groups: set = set()
    failed: list[str] = []
    for p in data["posts"]:
        if p["status"] != "rendered":
            continue
        group = p.get("group")
        if group:
            if group in sent_groups:
                continue
            members = [m for m in data["posts"] if m.get("group") == group and m["status"] == "rendered"]
            if dry_run:
                log(f"[dry-run] would send carousel {group} ({len(members)} slides)")
            else:
                media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(members))]
                try:
                    tg("sendMediaGroup", {"chat_id": chat, "media": json.dumps(media[:10])},
                       {f"f{i}": out_dir / f"{m['id']}.png" for i, m in enumerate(members[:10])})
                    tg("sendMessage", {"chat_id": chat, "text": _preview_text(members[0]), "parse_mode": "HTML",
                                       "reply_markup": _buttons(f"{label}|{group}")})
                except Exception as e:   # one bad upload must not lose the rest of the batch
                    failed.append(group)
                    log(f"send failed for carousel {group}: {e}")
                    sent_groups.add(group)
                    continue
            for m in members:
                m["status"] = "awaiting"
            sent_groups.add(group)
            save_week(data)
            continue
        if dry_run:
            log(f"[dry-run] would send {p['id']}{' (reel)' if p.get('reel') else ''}")
        else:
            try:
                _send_card(chat, label, p, out_dir)
            except Exception as e:
                failed.append(p["id"])
                log(f"send failed for {p['id']}: {e}")
                continue   # stays "rendered", so the next ask/reels run sends it again
        p["status"] = "awaiting"
        save_week(data)
    save_week(data)
    balance = balance_note(data)
    if balance and not dry_run:
        try:
            tg("sendMessage", {"chat_id": chat, "text": balance, "parse_mode": "HTML"})
        except Exception as e:
            log(f"balance note skipped: {e}")
    note = held_summary(data)
    if note:
        log(note.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
        if not dry_run:
            _notify(note)
    if failed and not dry_run:
        _notify(f"📶 {len(failed)} card(s) didn't upload ({', '.join(failed)[:300]}). "
                "They're kept: Run workflow → <code>reels</code> sends them again.")
    return data


def _send_card(chat: str, label: str, p: dict, out_dir: Path) -> None:
    """One approval card. A Reel that won't upload falls back to its still image, so you still get to decide.
    The card's message id is kept on the post: replying to the card with a photo swaps the picture."""
    res = None
    if p.get("reel") and (out_dir / f"{p['id']}.mp4").exists():
        try:
            res = tg("sendVideo", {"chat_id": chat, "caption": _preview_text(p), "parse_mode": "HTML", "supports_streaming": "true",
                                   "reply_markup": _buttons(f"{label}|{p['id']}", reel=True)},
                     {"video": out_dir / f"{p['id']}.mp4"})
        except Exception as e:
            log(f"reel upload failed for {p['id']}, sending the still: {e}")
    if res is None:
        res = tg("sendPhoto", {"chat_id": chat, "caption": _preview_text(p), "parse_mode": "HTML",
                               "reply_markup": _buttons(f"{label}|{p['id']}", reel=bool(p.get("reel")))},
                 {"photo": out_dir / f"{p['id']}.png"})
    msg_id = ((res or {}).get("result") or {}).get("message_id")
    if msg_id:
        p["tg_msg"] = msg_id


# ---------------------------------------------------------------------------
# 5. Collect approvals
# ---------------------------------------------------------------------------
POLICY = brands.CONTENT / "policy.json"
SPONSORS = brands.CONTENT / "sponsors.json"   # paid partners: read only while policy.json "sponsors" is true
AUTO_NEVER = {"promise", "scorecard"}   # a real person's record: a human decides
AUTO_PHOTO_NEVER = {"file", "event"}              # a named person's portrait on a story


def policy_on(key: str) -> bool:
    """A switch in content/policy.json; missing or unreadable means off."""
    try:
        return bool(json.loads(POLICY.read_text(encoding="utf-8")).get(key))
    except (OSError, ValueError):
        return False


def auto_approve_on() -> bool:
    try:
        return bool(json.loads(POLICY.read_text(encoding="utf-8")).get("auto_approve"))
    except (OSError, ValueError):
        return False   # no readable policy: you approve


def auto_ok(p: dict) -> str:
    """"" when the system may approve this post by itself; otherwise the reason it waits for your tap."""
    if p.get("template") in AUTO_NEVER:
        return f"{p.get('template')} posts are always decided by a person"
    g = p.get("guard") or {}
    if g.get("errors"):
        return "failed a guard rule"
    if p.get("receipt"):   # a document you sent: you see the page and the highlighted words in the Reel before it goes
        return "a document on screen is checked by you first"
    if p.get("words_approved"):   # you approved these words; the system only swapped an outlet's graphic for a photo
        return "a face beside an allegation" if _face_beside_allegation(p) else ""
    if p.get("template") == "tazama":   # you sent the clip: that is the decision; the guard passed when it was made
        return ""
    if any("named person" in str(w) for w in g.get("warnings") or []):
        import guard
        words = " ".join(str(x) for x in [p.get("message"), p.get("caption"), *(p.get("beats") or [])])
        # a warning stored before 26 Nov flagged any two capitalised words ('Easy Coach'); today's rule only holds
        # a name beside an allegation
        if any("beside an allegation" in str(w) for w in g.get("warnings") or []) or guard.CRIME_WORDS.search(words):
            return "may name a person"
    import mtaa
    if p.get("template") in mtaa.TEMPLATES:   # Mtaa Mode: the chart is YouTube's numbers; a skit needs its editor's pass
        return mtaa.auto_problem(p)
    crit = (p.get("critic") or {}).get("avg")
    bar = score_bar(p)
    if not p.get("hand") and (crit is None or crit < bar):
        return "the editor's score is missing or under the bar"
    if p.get("hand") and crit is not None and crit < bar:
        return "the editor's score is under the bar"
    if not (p.get("source_links") or isinstance(p.get("material"), dict) or str(p.get("source") or "").startswith("http")):
        return "no collected report or official page behind it"
    if p.get("hot") and not (p.get("source_links") or isinstance(p.get("material"), dict)):
        # 29 Nov: a news post cited only https://www.cafonline.com (a home page opens whatever the post says) and
        # scored 6.9, 0.1 under the bar. Every one of the 67 news posts that went out in W45-W48 had a collected report.
        return "a news post with no collected report behind it"
    if _face_beside_allegation(p):
        return "a face beside an allegation"
    # 26 Nov, James: "no post should expire", and he chose "fix it, then post": a political story, or a person's
    # face beside their own story (22 Nov: posts about a person show that person), goes out once it passes every
    # check. They used to wait for a tap that often never came (23-25 Nov: 1123e, 1124e expired).
    return ""


BEST_FLOOR = 5      # the editor's own scale: voice at 4 or lower "reads half-literate or like a meme caption"
BEST_MUST = ("voice", "fair")   # the writing itself and its fairness: under BEST_FLOOR on either, a person decides
LAST_CALL = dt.timedelta(minutes=30)   # this close to its time a news slot takes the best version it has
BEST_LATE = dt.timedelta(hours=2)      # and no later than this after it: news older than that is not news


def weak_only(p: dict) -> bool:
    """A news post held by nothing but the editor's average. Every other check passed (its facts are in its reports,
    its links open, its picture fits, no face beside an allegation), the editor read it, and did not mark the writing
    itself unreadable or unfair. Never a breaking story only the world-sport feed carries: there the editor's doubt
    was right (the two foreign-club posts that went out drew 46 and 24 views; Kenyan news, median 152)."""
    g, crit = p.get("guard") or {}, p.get("critic") or {}
    errors = [str(e) for e in g.get("errors") or []]
    if not p.get("hot") or crit.get("avg") is None or any(not e.startswith("weak:") for e in errors):
        return False
    if (p.get("breaking") or {}).get("world_sport"):
        return False
    if any(not isinstance(crit.get(k), (int, float)) or crit[k] < BEST_FLOOR for k in BEST_MUST):
        return False
    return auto_ok({**p, "guard": {**g, "errors": []}, "critic": {**crit, "avg": 10.0}}) == ""


def _news_chains(posts: list[dict]) -> list[list[dict]]:
    """Each news slot's versions, first draft to newest. By id, not by the replaced_by links: a rewrite and a photo swap
    both add -rN to the slot's id, and on 26 Nov the midday slot's links broke into three runs (…-1126, -r6, -r8), any
    of which could have been taken for a slot of its own."""
    slots: dict[str, list[dict]] = {}
    for p in posts:
        if p.get("hot") and p.get("status") != "superseded":
            slots.setdefault(re.sub(r"-r\d+$", "", p["id"]), []).append(p)
    return [sorted(chain, key=lambda q: (_revision(q["id"]), _version(q))) for chain in slots.values()]


def best_of_slot(data: dict, dry_run: bool = False) -> list[tuple[dict, int]]:
    """A news slot must not sit empty because the editor liked no version enough. W45-W48: 62 of 127 news drafts
    scored under 7 and 18 of 80 news slots went out empty, yet the score does not tell which posts get watched: the
    ones under 7 that you tapped through drew a median 129 views on YouTube, the ones at 8 or more 120 (three of the
    ten most-viewed news posts scored 4.5, 5.8 and 6.0). 29 Nov: a bribery arrest six newsrooms carried scored 4.7
    ("match the post to the current week's top stories") and never went out; the afternoon post was written five
    times, the fifth scored 6.9, and 15:30 stayed empty.
    So the score now chooses between versions instead of emptying the slot. Once no further version is coming (the
    rewrites are used up, or it is a breaking post, or the slot is LAST_CALL away), the best-scored version that
    weak_only() passes is approved; the others are closed. A version that passes the bar outright still wins before
    this (auto_ok). Nothing that failed a fact, source or picture check goes out this way.
    Returns [(post approved, versions in its slot)]."""
    done = []
    t = now()
    for chain in _news_chains(data["posts"]):
        if any(q["status"] in {"approved", "published", "manual", "publish_failed"} for q in chain):
            continue   # the slot has its post
        last = chain[-1]
        if last["status"] in {"planned", "drafted", "rendered"}:
            continue   # the newest version is still being written or made
        slot = dt.datetime.fromisoformat(last["publish_at"])
        if t - slot > BEST_LATE or str(last.get("drafted_at") or "")[:10] != t.date().isoformat():
            continue
        no_more = bool(last.get("breaking")) or _version(last) >= HOT_RETRIES or slot - t <= LAST_CALL
        fit = [q for q in chain if q["status"] == "awaiting" and not unscored(q) and weak_only(q)]
        if not no_more or not fit:
            continue
        best = max(fit, key=lambda q: (q["critic"]["avg"], _version(q)))
        if not dry_run:
            best.update(status="approved", auto=True, decided_at=t.isoformat(),
                        auto_why=f"best of {len(chain)} version(s): editor {best['critic']['avg']}/10, every other check passed")
            best["publish_at"] = max(slot, t + dt.timedelta(minutes=5)).replace(second=0, microsecond=0).isoformat()
            for q in chain:
                if q is not best and q["status"] in {"awaiting", "needs_human"}:
                    q["status"], q["closed_why"] = "replaced", f"{best['id']} went out for this slot"
        done.append((best, len(chain)))
    return done


def _face_beside_allegation(p: dict) -> bool:
    """A named person's portrait on a post that carries an allegation (James's rule: no face beside one). The photo
    step never fetches one for such a post; this stops one that slipped through from going out by itself."""
    import photos
    return p.get("photo_kind") in AUTO_PHOTO_NEVER and not p.get("whosaid") and photos._accused(p)


def drafter_bar() -> float:
    import draft as drafter
    return drafter.CRITIC_BAR


def score_bar(p: dict) -> float:
    """The editor's score a post needs to go out by itself. A news post: 7, what the editor's own scale calls good
    (WEAK_FLOOR; under it the draft is marked weak). A news slot is the day's story: at 8 it sat empty instead (21 Nov:
    four editions, none out; the editor gives 8+ rarely). Planned posts, written days ahead, keep the higher bar."""
    import draft as drafter
    return drafter.WEAK_FLOOR if p.get("hot") else drafter.CRITIC_BAR


def _recheck_warnings(p: dict) -> bool:
    """A post held only by guard warnings is checked again with today's rules, so a rule fixed since it was drafted
    (23 Nov: 'Have you checked your iTax portal...?' read as no action) frees it, and a rule added since can hold it.
    Errors from anywhere else (the editor's score) are never touched. True if the stored result changed."""
    import guard
    g = p.get("guard") or {}
    if g.get("errors") or not g.get("warnings"):
        return False
    rep = guard.check(p)
    new = {"errors": rep.errors, "warnings": rep.warnings}
    if new == {"errors": [], "warnings": g["warnings"]}:
        return False
    p["guard"] = new
    log(f"{p['id']}: checked again: {'; '.join(rep.errors + rep.warnings) or 'no warnings left'}")
    return True


def auto_approve(dry_run: bool = False) -> list[str]:
    """Approves every awaiting post that passes auto_ok (when the policy allows), and every carousel whose slides
    all pass. Anything else waits for you."""
    if not auto_approve_on():
        return []
    done: list[str] = []
    picked: list[str] = []   # news slots that took the editor's best version (best_of_slot)
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        changed = False
        groups: dict[str, list[dict]] = {}
        for p in data["posts"]:
            if p.get("group"):
                groups.setdefault(p["group"], []).append(p)
        for p in data["posts"]:
            if p["status"] != "awaiting" or p.get("group"):
                continue
            if _recheck_warnings(p):
                changed = True
            why = auto_ok(p)
            if why:
                continue
            if not dry_run:
                p.update(status="approved", auto=True, decided_at=now().isoformat())
            done.append(f"{p['id']} ({p['publish_at'][5:16].replace('T', ' ')})")
            changed = True
        for gid, members in groups.items():   # a carousel goes out when every slide passes, as one post
            if not all(m["status"] == "awaiting" for m in members) or any(auto_ok(m) for m in members):
                continue
            if not dry_run:
                for m in members:
                    m.update(status="approved", auto=True, decided_at=now().isoformat())
            done.append(f"{gid} (carousel of {len(members)}, {members[0]['publish_at'][5:16].replace('T', ' ')})")
            changed = True
        for best, n in best_of_slot(data, dry_run=dry_run):
            picked.append(f"{best['id']} ({best['publish_at'][5:16].replace('T', ' ')}, editor {best['critic']['avg']}/10, "
                          f"best of {n})")
            changed = True
        if changed and not dry_run:
            save_week(data)
    if done and not dry_run:
        _notify("🤖 <b>Auto-approved</b> (passed every check): " + "; ".join(_esc(x) for x in done)
                + ". Tap ❌ on a card before its time to stop it.")
    if picked and not dry_run:
        _notify("🤖 <b>Going out: the editor's best version</b> (facts, sources and picture passed; only the editor's "
                "score was under 7): " + "; ".join(_esc(x) for x in picked) + ". Tap ❌ on its card to stop it.")
    return done + picked


def apply_decision(data: dict, key: str, approve: bool | str) -> list[str]:
    """key = post id or carousel group id; approve = True / False / "manual" (you post it in the app).
    Returns the ids changed."""
    changed = []
    for p in data["posts"]:
        stoppable = p["status"] == "awaiting" or (p["status"] == "approved" and p.get("auto") and not approve)
        if (p["id"] == key or p.get("group") == key) and stoppable:
            p["status"] = "manual" if approve == "manual" else "approved" if approve else "rejected"
            p["decided_at"] = now().isoformat()
            changed.append(p["id"])
    return changed


FRESH_WINDOW = dt.timedelta(hours=30)   # check a post this long before its slot
FRESH_RULES = """You check whether a social media post written days ago is still true and still timely TODAY,
against today's Kenyan headlines. Outdated means: the story moved on (the project was finished, the bill passed or
was withdrawn, the official resigned, a court ruled, the deadline passed), a number or date in it is now wrong, or
it reads as old news next to what Kenyans are talking about now. A post that is still accurate is fine even if the
story is quiet. Return ONLY JSON: {"verdict": "ok" | "outdated", "reason": "one sentence, specific"}"""


MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"), 1)}
MONTH_RX = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
           r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DATE_RX = re.compile(rf"\b(?:{MONTH_RX}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?|(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_RX})\b"
                     rf"(?:,?\s+(20\d\d))?", re.I)
DEADLINE_RX = re.compile(r"\b(until|till|by|before|deadline|closes?|closing|ends?|ending|open|left|due|last day|"
                         r"remaining|to go|submit|register|apply)\b", re.I)
COUNTDOWN_RX = re.compile(r"\b(\w+|\d+)\s+(days?|hours?|weeks?)\s+(left|to go|remaining)\b", re.I)


def passed_deadline(p: dict) -> str:
    """'' or why the post's own words are wrong on the day it goes out, with no AI needed: a deadline date in it
    has passed by then, or a countdown ("four days left") written on another day. 19 Nov: Sunday's poll said
    "only four days left... open until November 20"."""
    out = dt.datetime.fromisoformat(p["publish_at"]).date()
    written = dt.datetime.fromisoformat(p["drafted_at"]).date() if p.get("drafted_at") else None
    texts = [str(v) for k, v in p.items() if isinstance(v, str) and k in {
        "message", "impact", "action", "caption", "question", "line", "verdict", "fact", "claim", "promise",
        "reality", "when", "headline"}] + [str(b) for b in p.get("beats") or []]
    for text in texts:
        for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
            if COUNTDOWN_RX.search(sentence) and written != out:
                return f"a countdown written on another day: \"{COUNTDOWN_RX.search(sentence).group(0)}\""
            if not DEADLINE_RX.search(sentence):
                continue
            for m in DATE_RX.finditer(sentence):
                month = MONTHS[next(k for k in MONTHS if k.startswith((m.group(1) or m.group(4)).lower()[:3]))]
                day = int(m.group(2) or m.group(3))
                try:
                    when = dt.date(int(m.group(5) or out.year), month, day)
                except ValueError:
                    continue
                if when < out and (out - when).days < 200:   # a date long past is history, not a deadline
                    return f"the deadline in it ({m.group(0).strip()}) has passed by {out:%A %d %B}"
    return ""


def freshness_check(dry_run: bool = False) -> list[str]:
    """Posts written ahead get one check against today's news ~a day before they go out. Outdated ones are held
    (never published stale) and redrafted by the run that follows, so a fresh card reaches you in time."""
    import draft as drafter
    try:
        import news
        headlines = news.prompt_block()
    except Exception:
        headlines = ""
    held = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        data = json.loads(f.read_text(encoding="utf-8"))
        changed = False
        for p in data["posts"]:
            if p["status"] in {"approved", "awaiting"} and dt.datetime.fromisoformat(p["publish_at"]) > now() \
                    and not p.get("hot") and (why := passed_deadline(p)):
                if not dry_run:   # certain from the words alone: no model asked, no window waited for
                    p["status"] = "needs_human"
                    p.setdefault("guard", {}).setdefault("errors", []).append(f"outdated: {why}")
                    changed = True
                    _notify(f"⏱ <b>{_esc(p['id'])}</b> was held: {_esc(why)}. "
                            "A fresh version is being written now and comes back for ✅.")
                held.append(p["id"])
                continue
            if p["status"] not in {"approved", "awaiting"} or p.get("hot") or p.get("n") or p.get("fresh_checked") \
                    or p.get("template") in {"tazama", "scene", "chart"}:
                continue
            due = dt.datetime.fromisoformat(p["publish_at"]) - now()
            written = dt.datetime.fromisoformat(p.get("drafted_at") or data.get("created") or now().isoformat())
            if not (dt.timedelta(0) < due <= FRESH_WINDOW) or now() - written < dt.timedelta(hours=20):
                continue
            body = json.dumps({k: p.get(k) for k in ("message", "impact", "action", "caption", "who", "where", "when",
                                                        "promise", "reality", "claim", "fact", "line", "question", "verdict")
                               if p.get(k)}, ensure_ascii=False)
            try:
                reply = drafter.extract_json(drafter.call_claude(FRESH_RULES, f"TODAY: {now():%A %d %B %Y}\n{headlines}\n\nPOST:\n{body}",
                                                                 max_tokens=400))
            except Exception as e:
                log(f"freshness check skipped for {p['id']}: {str(e)[:120]}")
                continue
            p["fresh_checked"] = now().isoformat()
            changed = True
            if str(reply.get("verdict", "ok")).lower() == "outdated" and not dry_run:
                why = str(reply.get("reason", "the story has moved on"))[:200]
                p["status"] = "needs_human"
                p.setdefault("guard", {}).setdefault("errors", []).append(f"outdated: {why}")
                held.append(p["id"])
                _notify(f"⏱ <b>{_esc(p['id'])}</b> was held: it went stale since it was written ({_esc(why)}). "
                        "A fresh version is being written now and comes back for ✅.")
        if changed:
            save_week(data)
    log(f"freshness: {held or 'all still current'}")
    return held


def expire_unanswered() -> list[str]:
    """26 Nov, James: "no post should expire". A card nobody tapped is no longer dropped after its slot:
    - one a later version replaced is closed quietly once that version is approved or out (status "replaced"), so
      the old words can't go out beside it;
    - one another version can still fix is left to be fixed (retry_held_hot for news, fix_planned for the rest);
    - a Promise Tracker or scorecard post waits for you however long;
    - only a post whose every version failed a check (or the news edition that is past saving, LATE_LIMIT) is
      closed, status "dropped" with the reason, and you get one line about it. Nothing goes out unchecked.
    Returns the ids closed."""
    closed, told = [], []
    for f in sorted(WEEKS.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        by_id = {p["id"]: p for p in data["posts"]}
        changed = False
        # twice over: closing the last of a chain of versions lets the ones before it close in the same tick
        for p in [q for _ in range(2) for q in data["posts"]]:
            if p["status"] != "awaiting":
                continue
            late = now() - dt.datetime.fromisoformat(p["publish_at"])
            if late <= EXPIRE_AFTER or p.get("template") in AUTO_NEVER:
                continue
            nxt = _latest(by_id, p) if p.get("replaced_by") else None
            if nxt and nxt["status"] in {"approved", "published", "manual"}:
                p["status"], p["closed_why"] = "replaced", f"{nxt['id']} went out for this slot"
            elif nxt and nxt["status"] not in {"rejected", "dropped", "missed", "replaced", "expired"} and late <= LATE_LIMIT:
                continue   # its replacement is still being written or checked
            elif p.get("replaced_by"):   # replaced, and the versions after it failed or are gone: nothing more is coming
                p["status"] = "dropped"
                p["closed_why"] = f"every version failed a check ({fix_reason(p) or 'held'})"
                told.append(p)
            elif fix_reason(p) and late <= LATE_LIMIT and (
                    (p.get("hot") and _version(p) < HOT_RETRIES) or (not p.get("hot") and _version(p) + 1 < FIX_TRIES)):
                continue   # another version is due (retry_held_hot / fix_planned)
            else:
                p["status"] = "dropped"
                p["closed_why"] = (f"{int(late.total_seconds() // 3600)} h past its slot: the story is old" if late > LATE_LIMIT
                                   else f"every version failed a check ({fix_reason(p)})" if fix_reason(p) else "no tap")
                told.append(p)
            closed.append(p["id"])
            changed = True
        if changed:
            save_week(data)
    if told:
        log(f"dropped: {[(q['id'], q['closed_why']) for q in told]}")
        slots: dict[str, list] = {}
        for q in told:   # one line per slot, however many versions it had
            slots.setdefault(q.get("group") or q["publish_at"], []).append(q)
        lines = []
        for qs in slots.values():
            at = dt.datetime.fromisoformat(qs[0]["publish_at"])
            what = "news post" if qs[0].get("hot") else str(qs[0].get("template") or "post")
            n = f"none of {len(qs)} versions passed" if len(qs) > 1 else qs[0]["closed_why"]
            lines.append(f"• {at:%a %H:%M} {what}: {n}")
        _notify("🗂 Not posted (nothing goes out unchecked):\n" + "\n".join(_esc(x) for x in sorted(lines)))
    return closed


def _answer(cq_id: str, text: str) -> None:
    """Stops the button spinner. Telegram refuses answers to taps older than a few minutes; the decision
    still counts, so a refused answer is never an error (the listener usually answered it already)."""
    try:
        tg("answerCallbackQuery", {"callback_query_id": cq_id, "text": text})
    except Exception as e:
        log(f"tap answer skipped: {str(e)[:120]}")


def collect() -> None:
    STATE.mkdir(exist_ok=True)
    offset_file = STATE / "telegram_offset.txt"
    offset = int(offset_file.read_text()) if offset_file.exists() else 0
    allowed_chat = str(need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"])
    updates = tg("getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": json.dumps(["callback_query", "message"])})
    weeks: dict[str, dict] = {}
    for u in updates.get("result", []):
        offset = max(offset, u["update_id"] + 1)
        msg = u.get("message")
        if msg and str(msg.get("chat", {}).get("id")) == allowed_chat:
            text = str(msg.get("text", "")).strip()
            if text and not text.startswith("/"):   # a note to the team: kept so Claude can read it, never lost
                with (STATE / "inbox.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"at": now().isoformat(), "text": text[:4000]}, ensure_ascii=False) + "\n")
                try:
                    tg("sendMessage", {"chat_id": allowed_chat, "reply_to_message_id": msg["message_id"],
                                       "text": "📝 Noted. Your message is saved for Claude to read and act on."})
                except Exception as e:
                    log(f"note reply skipped: {e}")
                continue
            if _voice_of(msg):            # a part of the weekly show, or else a note to the team, like a text
                if not _weekly_voice(msg, allowed_chat):
                    _voice_note(msg, allowed_chat)
            elif _is_image(msg):          # a photo you replied to a card with: swaps that post's picture
                _photo_intake(msg, allowed_chat)
            elif _is_pdf(msg):            # a PDF you replied to a card with: the page shows in that post's Reel
                _doc_intake(msg, allowed_chat)
            else:                         # a clip you sent for a Tazama Hii Reel
                _clip_intake(msg, allowed_chat)
            continue
        cq = u.get("callback_query")
        if not cq:
            continue
        if str(cq.get("message", {}).get("chat", {}).get("id")) != allowed_chat:
            continue  # only the owner's chat can approve
        try:
            action, label, key = cq["data"].split("|", 2)
        except ValueError:
            continue
        if action == "c":   # a comment card: c|r|cid reply, c|h|cid hide, c|s|cid skip
            import engage
            if key.startswith("sample-"):
                result = "Sample only: nothing was posted"
            else:
                result = engage.act(STATE, graph, label, key) if meta_ready() else "Instagram isn't connected"
            _answer(cq["id"], result[:190])
            log(f"comment {key}: {result}")
            continue
        if not week_file(label).exists():
            continue
        data = weeks.setdefault(label, load_week(label))
        changed = apply_decision(data, key, "manual" if action == "m" else action == "a")
        verdict = {"a": "Approved ✅", "m": "Yours to post 🎵"}.get(action, "Rejected ❌")
        if not changed:   # an expired, replaced or already-decided card
            _answer(cq["id"], "This card is no longer active (expired or already decided).")
            if action == "a":
                _notify(f"ℹ️ That ✅ was on <b>{_esc(key)}</b>, which is no longer active (expired or already decided). Nothing was posted.")
            continue
        _answer(cq["id"], f"{verdict} ({len(changed)})")
        if action == "a" and changed:   # TikTok, YouTube Shorts and WhatsApp: ready-to-paste, posted from your phone
            post = next(q for q in data["posts"] if q["id"] == changed[0])
            try:
                tg("sendMessage", {"chat_id": allowed_chat, "parse_mode": "HTML", "text": crosspost_text(post)})
            except Exception as e:
                log(f"cross-post package skipped: {e}")
        if action == "m" and changed:
            post = next(q for q in data["posts"] if q["id"] == changed[0])
            from html import escape as esc
            _notify((
                "🎵 <b>Post this Reel yourself</b> (the bot won't): save the video above, then in Instagram or TikTok "
                "tap <b>Add audio</b>, pick a trending Kenyan sound, and turn <b>Original audio</b> down to 0. "
                "The platform licenses that music, so it won't be muted. Caption to paste:\n\n"
                f"<code>{esc(caption_for(post, credits=True))[:3500]}</code>"))
        log(f"{verdict}: {key}")
    for data in weeks.values():
        save_week(data)
    offset_file.write_text(str(offset))


# ---------------------------------------------------------------------------
# 6. Publish (Instagram + Facebook Page via Graph API)
# ---------------------------------------------------------------------------
def graph(path: str, fields: dict) -> dict:
    cfg = need("META_ACCESS_TOKEN")
    version = os.environ.get("META_GRAPH_VERSION", "v26.0")
    return http("POST", f"https://graph.facebook.com/{version}/{path}", {**fields, "access_token": cfg["META_ACCESS_TOKEN"]})


def public_url(label: str, post_id: str, ext: str = "jpg") -> str:
    base = need("PUBLIC_BASE_URL")["PUBLIC_BASE_URL"].rstrip("/")
    return f"{base}/{brands.URL_PATH}/{label}/{post_id}.{ext}"


def graph_get(path: str, fields: dict) -> dict:
    cfg = need("META_ACCESS_TOKEN")
    version = os.environ.get("META_GRAPH_VERSION", "v26.0")
    q = urllib.parse.urlencode({**fields, "access_token": cfg["META_ACCESS_TOKEN"]})
    return http("GET", f"https://graph.facebook.com/{version}/{path}?{q}")


def quote_check(n: int = 6) -> bool:
    """Reads only: for our newest news posts, the quotes their reports print (speaker and exact words), and the
    script the quote pass would make from them (nothing is saved or sent)."""
    import copy
    import draft as drafter
    found = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        found += [p for p in json.loads(f.read_text(encoding="utf-8"))["posts"]
                  if p.get("hot") and p.get("source_links") and isinstance(p.get("beats"), list)]
    found.sort(key=lambda p: p["publish_at"], reverse=True)
    any_quote = False
    for p in found[:n]:
        post = copy.deepcopy(p)
        drafter.add_voices([post])
        qs = post.get("quotes") or []
        any_quote = any_quote or bool(qs)
        log(f"quotecheck {p['id']}: {len(qs)} quote(s) in {len(p['source_links'])} report(s)")
        for q in qs:
            log(f"    {q['speaker']} ({q['outlet']}): “{q['text'][:150]}”")
        if post["beats"] != p["beats"]:
            for b in post["beats"]:
                log(f"    beat: {b}")
    return bool(found)


def dup_check() -> bool:
    """Reads (never posts or deletes) our newest items on Instagram, the Facebook Page and YouTube, prints them,
    and flags any text that appears more than once on the same platform, with the time of each copy."""
    def key(text: str) -> str:
        return re.sub(r"[^a-z0-9 ]", "", str(text or "").lower().replace("*", ""))[:60].strip()

    found: dict[str, list[tuple[str, str, str]]] = {}
    try:
        ig = need("META_IG_USER_ID")["META_IG_USER_ID"]
        for m in graph_get(f"{ig}/media", {"fields": "caption,timestamp,media_product_type,permalink", "limit": 50}).get("data", []):
            found.setdefault("instagram", []).append((m.get("timestamp", ""), str(m.get("media_product_type", "")), m.get("caption") or ""))
    except Exception as e:
        log(f"dupcheck instagram: not read ({str(e)[:160]})")
    try:
        page = need("META_PAGE_ID")["META_PAGE_ID"]
        for m in graph_get(f"{page}/published_posts", {"fields": "message,created_time", "limit": 50}).get("data", []):
            found.setdefault("facebook posts", []).append((m.get("created_time", ""), "post", m.get("message") or ""))
        for m in graph_get(f"{page}/videos", {"fields": "description,created_time", "limit": 50}).get("data", []):
            found.setdefault("facebook videos", []).append((m.get("created_time", ""), "video", m.get("description") or ""))
    except Exception as e:
        log(f"dupcheck facebook: not read ({str(e)[:160]})")
    try:
        import youtube
        for v in youtube.uploads():
            found.setdefault("youtube", []).append((v["published"], v["id"], v["title"]))
    except Exception as e:
        log(f"dupcheck youtube: not read ({str(e)[:160]})")
    twice = 0
    for where, items in found.items():
        log(f"dupcheck {where}: {len(items)} item(s)")
        seen: dict[str, list[str]] = {}
        for when, kind, text in items:
            log(f"  {when[:16]} {kind[:10]:10} {text[:70]!r}")
            if key(text):
                seen.setdefault(key(text), []).append(f"{when[:16]} {kind}")
        for k, times in seen.items():
            if len(times) > 1:
                twice += 1
                log(f"TWICE on {where}: {k!r} at {', '.join(times)}")
    log(f"dupcheck: {twice} text(s) found more than once")
    return bool(found)


STORED_TOKEN = {"kind": ""}   # "user" when META_ACCESS_TOKEN is a user token and this run swapped in the Page's own


def use_page_token() -> bool:
    """Makes every Graph call this run use the Page's own token. Page videos need one (Meta's docs); on 22 Nov the
    stored token became a user token (with every permission) and Facebook refused the AFCON video. A user token
    that manages the Page can read the Page's token: GET /{page}?fields=access_token. The Page token carries the same
    permissions, and the Instagram calls work with it as they did before. Masked in the log; never stored.
    Returns True if it swapped. A Page token, or any failure, leaves the stored one in place."""
    raw = os.environ.get("META_ACCESS_TOKEN", "").strip()
    page = os.environ.get("META_PAGE_ID", "").strip()
    if not raw or not page:
        return False
    version = os.environ.get("META_GRAPH_VERSION", "v26.0")
    try:
        # a Page token's /me is the Page itself (26 Nov: the stored token became a never-expiring Page token, and
        # asking the Page for its token gave back a different string, so the run called it a user token)
        me = str((http("GET", f"https://graph.facebook.com/{version}/me?" +
                       urllib.parse.urlencode({"fields": "id", "access_token": raw})) or {}).get("id") or "")
        if me == page:
            STORED_TOKEN["kind"] = "page"
            return False
        q = urllib.parse.urlencode({"fields": "access_token", "access_token": raw})
        got = str((http("GET", f"https://graph.facebook.com/{version}/{page}?{q}") or {}).get("access_token") or "")
    except Exception as e:
        if re.search(r"Error validating access token|\"code\":\s*190", str(e)):
            # expired or revoked (22 Nov: a Graph Explorer token, which lasts an hour or two, died at 16:00 EAT).
            # Every Meta call would fail; posts wait instead of using up their attempts, and you're told once.
            STORED_TOKEN["dead"] = (re.search(r"Session has expired on [^.]*", str(e)) or [None])[0] or "invalid"
            log(f"Meta: the stored token no longer works ({STORED_TOKEN['dead']}); Instagram and Facebook wait")
            return False
        log(f"Meta: kept the stored token (couldn't read the Page's own: {str(e)[:120]})")
        return False
    if not got or got == raw:
        return False
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{got}", flush=True)
    os.environ["META_ACCESS_TOKEN"] = got
    STORED_TOKEN["kind"] = "user"
    log("Meta: the stored token is a user token; this run posts with the Page's own token")
    return True


# What posting needs (Meta's docs): a Page video needs a Page token and pages_manage_posts, pages_read_engagement,
# pages_show_list; Instagram publishing needs instagram_basic and instagram_content_publish.
META_SCOPES = ("pages_manage_posts", "pages_read_engagement", "pages_show_list", "instagram_basic",
               "instagram_content_publish")


def meta_check(dry_run: bool = False) -> bool:
    """Reads (never posts) the Page and the Instagram account with the stored token, and says what works."""
    lines, ok = [], True
    if STORED_TOKEN.get("dead"):
        lines.append(f"❌ Token: it no longer works ({STORED_TOKEN['dead']}). Set a Page token made from a "
                     "long-lived user token (TEAM.md has the steps)")
        ok = False
    elif not meta_ready():
        lines.append("❌ Missing secrets: " + ", ".join(k for k in META_KEYS if not os.environ.get(k)))
        ok = False
    else:
        checks = [("Facebook Page", lambda: graph_get(os.environ["META_PAGE_ID"], {"fields": "name,followers_count"}),
                   lambda r: f"{r.get('name')} ({r.get('followers_count', '?')} followers)"),
                  ("Instagram", lambda: graph_get(os.environ["META_IG_USER_ID"], {"fields": "username,followers_count,media_count"}),
                   lambda r: f"@{r.get('username')} ({r.get('followers_count', '?')} followers)"),
                  ("Page link", lambda: graph_get(os.environ["META_PAGE_ID"], {"fields": "instagram_business_account"}),
                   lambda r: "Instagram is linked to the Page" if (r.get("instagram_business_account") or {}).get("id") == os.environ["META_IG_USER_ID"]
                   else "⚠️ the Page links a different Instagram account (check META_IG_USER_ID)")]
        for name, call, show in checks:
            try:
                lines.append(f"✅ {name}: {show(call())}")
            except Exception as e:
                ok = False
                lines.append(f"❌ {name}: {str(e)[:200]}")
        try:   # reading worked; can it post? (22 Nov: a new token read fine and then couldn't post a Facebook video)
            info = graph_get("debug_token", {"input_token": os.environ["META_ACCESS_TOKEN"]}).get("data") or {}
            scopes = set(info.get("scopes") or [])
            lack = [s for s in META_SCOPES if s not in scopes]
            kind = str(info.get("type") or "?").lower()
            lines.append(("✅" if not lack and kind == "page" else "❌") + f" Token: a {kind} token"
                         + (f", missing {', '.join(lack)}" if lack else ", every permission posting needs")
                         + ("" if kind == "page" else " (Facebook Page videos need a Page token)")
                         + (" (the stored one is a user token: each run swaps in the Page's own)"
                            if STORED_TOKEN["kind"] == "user" else ""))
            ok = ok and not lack and kind == "page"
        except Exception as e:
            lines.append(f"⚠️ Couldn't read the token's permissions: {str(e)[:150]}")
        if ok:   # what Instagram actually shows: the latest posts, their type and whether they're live
            try:
                media = graph_get(f"{os.environ['META_IG_USER_ID']}/media", {
                    "fields": "timestamp,media_product_type,media_type,permalink,caption", "limit": "6"}).get("data", [])
                lines.append(f"📸 Latest on Instagram ({len(media)}):")
                for m in media:
                    when = dt.datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00")).astimezone(EAT)
                    lines.append(f"  {when:%a %d %b %H:%M} · {m.get('media_product_type', '?')} · "
                                 f"{(m.get('caption') or '')[:50]!s} · {m.get('permalink', '')}")
            except Exception as e:
                lines.append(f"⚠️ Couldn't list Instagram posts: {str(e)[:150]}")
    text = "🔌 <b>Meta connection check</b> (nothing was posted)\n" + "\n".join(_esc(x) for x in lines)
    log(text.replace("<b>", "").replace("</b>", ""))
    if os.environ.get("GITHUB_ACTIONS"):   # readable from the run page and the API, not only the raw log
        print("::notice title=metacheck::" + " | ".join(lines).replace("\n", " ")[:3500])
    if not dry_run:
        _notify(text + ("\n\nAll set: approved posts will publish at their times." if ok else ""))
    return ok


STATS_LOG = STATE / "stats.jsonl"   # one line per reading, so growth can be seen over weeks


def platform_stats(days: int = 21) -> dict:
    """Reads (never posts) where the brand stands on every platform: Page and Instagram followers, the YouTube
    channel's totals, and each Facebook Reel's insights from the last `days` days. Appends one line to
    state/stats.jsonl and prints a summary on the run page."""
    out: dict = {"at": now().isoformat(timespec="minutes")}
    try:
        page = graph_get(os.environ["META_PAGE_ID"], {"fields": "name,followers_count,fan_count"})
        out["facebook"] = {"followers": page.get("followers_count"), "likes": page.get("fan_count")}
    except Exception as e:
        out["facebook"] = {"error": str(e)[:160]}
    try:
        ig = graph_get(os.environ["META_IG_USER_ID"], {"fields": "username,followers_count,media_count"})
        out["instagram"] = {"followers": ig.get("followers_count"), "posts": ig.get("media_count")}
    except Exception as e:
        out["instagram"] = {"error": str(e)[:160]}
    try:
        import youtube
        out["youtube"] = youtube.channel_stats() if youtube.ready() else {"error": "not connected"}
    except Exception as e:
        out["youtube"] = {"error": str(e)[:160]}
    reels, names = [], None
    cutoff = now() - dt.timedelta(days=days)
    for f in sorted(WEEKS.glob("*.json"))[-4:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if p.get("status") != "published" or not p.get("fb_id") or not p.get("reel"):
                continue
            if dt.datetime.fromisoformat(p["publish_at"]) < cutoff:
                continue
            try:
                data = graph_get(f"{p['fb_id']}/video_insights", {}).get("data", [])
            except Exception as e:
                reels.append({"id": p["id"], "error": str(e)[:120]})
                continue
            vals = {d.get("name"): (d.get("values") or [{}])[0].get("value") for d in data}
            names = names or sorted(vals)
            reels.append({"id": p["id"], "at": p["publish_at"][:16], **{k: v for k, v in vals.items() if isinstance(v, (int, float))}})
    out["facebook_reels"] = reels
    STATS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with STATS_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(out, ensure_ascii=False) + "\n")
    print("::notice title=stats::" + json.dumps({k: v for k, v in out.items() if k != "facebook_reels"}, ensure_ascii=False)[:900])
    if names:
        print("::notice title=facebook reel metrics::" + ", ".join(names)[:900])
    for r in reels:
        print("  fb reel " + json.dumps(r, ensure_ascii=False)[:400])
    return out


def growth_text(rows: list[dict], learned: dict, days: int = 7) -> str:
    """The week's growth from state/stats.jsonl: each platform's followers (and YouTube views) now against the line
    nearest `days` ago, and the best post of the last weeks per platform from learnings.json. "" without data."""
    rows = [r for r in rows if r.get("at")]
    if len(rows) < 2:
        return ""
    last = rows[-1]
    t = dt.datetime.fromisoformat(last["at"]) - dt.timedelta(days=days)
    then = min(rows[:-1], key=lambda r: abs((dt.datetime.fromisoformat(r["at"]) - t).total_seconds()))
    span = (dt.datetime.fromisoformat(last["at"]) - dt.datetime.fromisoformat(then["at"])).days

    def num(r: dict, plat: str, key: str):
        v = (r.get(plat) or {}).get(key)
        return v if isinstance(v, (int, float)) else None

    lines = [f"📈 <b>Growth, last {span} days</b>"]
    for plat, key, label in (("instagram", "followers", "Instagram followers"), ("facebook", "followers", "Facebook followers"),
                             ("youtube", "subscribers", "YouTube subscribers"), ("youtube", "views", "YouTube views")):
        a, b = num(then, plat, key), num(last, plat, key)
        if a is None or b is None:
            continue
        lines.append(f"{label}: {b:,} ({b - a:+,})")
    best_ig = max(learned.get("all") or [], key=lambda x: x.get("reach") or 0, default=None)
    best_yt = max(learned.get("youtube") or [], key=lambda x: x.get("views") or 0, default=None)
    if best_ig:
        lines.append(f"Best on Instagram: {_esc(str(best_ig.get('opening', ''))[:90])} (reach {best_ig.get('reach') or 0})")
    if best_yt:
        lines.append(f"Best on YouTube: {_esc(str(best_yt.get('opening', ''))[:90])} ({best_yt.get('views') or 0} views)")
    return "\n".join(lines) if len(lines) > 1 else ""


def growth_note(force: bool = False) -> bool:
    """Sends growth_text to Telegram on Mondays, once per week (state/growth_sent.txt keeps the week)."""
    week = now().strftime("%G-W%V")
    mark = STATE / "growth_sent.txt"
    if not force and (now().weekday() != 0 or (mark.exists() and mark.read_text(encoding="utf-8").strip() == week)):
        return False
    rows = [json.loads(x) for x in STATS_LOG.read_text(encoding="utf-8").splitlines() if x.strip()] if STATS_LOG.exists() else []
    learned_path = STATE / "learnings.json"
    learned = json.loads(learned_path.read_text(encoding="utf-8")) if learned_path.exists() else {}
    text = growth_text(rows, learned)
    if not text:
        return False
    _notify(text)
    mark.write_text(week, encoding="utf-8")
    return True


def preflight(url: str, kind: str) -> None:
    """Instagram only accepts media it can fetch with the right Content-Type. Check before we ask it to."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "jua-kesho/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"media not reachable ({e.code}): {url}. Has GitHub Pages finished deploying?") from e
    if not ctype.startswith(kind + "/"):
        raise RuntimeError(f"{url} is served as '{ctype}', Instagram needs {kind}/*. Use GitHub Pages for PUBLIC_BASE_URL.")


def wait_until_ready(container: str, timeout_s: int = 300, every_s: int = 10) -> None:
    """Video containers must finish processing before media_publish."""
    waited = 0
    while waited <= timeout_s:
        status = graph_get(container, {"fields": "status_code"}).get("status_code")
        if status == "FINISHED":
            return
        if status in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Instagram could not process the video (status {status})")
        time.sleep(every_s)
        waited += every_s
    raise RuntimeError("Instagram video processing timed out")


def share_story(label: str, members: list[dict]) -> str | None:
    """Puts a post that just went out on the Instagram Story too: followers see Stories first, and a Story
    of every post keeps the account in their top row. Same content you approved; never blocks publishing.
    (The API can't add interactive stickers, so polls are voted on in the post's comments.)"""
    first = members[0]
    if first.get("size") == "story" and not first.get("reel"):
        return None   # it already was a Story
    try:
        ig = need("META_IG_USER_ID")["META_IG_USER_ID"]
        if first.get("reel"):
            container = graph(f"{ig}/media", {"media_type": "STORIES", "video_url": public_url(label, first["id"], "mp4")})["id"]
            wait_until_ready(container)
        else:
            container = graph(f"{ig}/media", {"media_type": "STORIES", "image_url": public_url(label, first["id"])})["id"]
            time.sleep(3)
        sid = graph(f"{ig}/media_publish", {"creation_id": container})["id"]
        log(f"story {first['id']}: {sid}")
        return sid
    except Exception as e:
        log(f"story skipped for {first['id']}: {str(e)[:200]}")
        return None


def share_facebook_story(label: str, members: list[dict]) -> str | None:
    """The same post on the Facebook Page Story. The Stories row is the first thing Kenyans see when they open
    Facebook and it is where newsrooms like Kenyans.co.ke put out 20 cards a day, so every post of ours goes there
    too. Photo stories only (a Reel uses its cover); a Page Story is a two-step call: upload the photo unpublished,
    then attach it as a story. Never blocks or undoes the post."""
    first = members[0]
    try:
        page = need("META_PAGE_ID")["META_PAGE_ID"]
        image = public_url(label, f"{first['id']}-cover" if first.get("reel") else first["id"])
        photo = graph(f"{page}/photos", {"url": image, "published": "false"})["id"]
        res = graph(f"{page}/photo_stories", {"photo_id": photo})
        sid = str(res.get("post_id") or res.get("id") or photo)
        log(f"facebook story {first['id']}: {sid}")
        return sid
    except Exception as e:
        log(f"facebook story skipped for {first['id']}: {str(e)[:200]}")
        return None


OLD_TAGS = ("#JuaKesho", "#KenyansAreAsking")   # drafts written before a rename carry an old tag


def brand_tags(cap: str) -> str:
    tag = BRAND.get("hashtag", "")
    for old in OLD_TAGS + (() if brands.MAIN else ("#KenyaOnRecord",)):   # another brand never carries ours
        if tag and old != tag:
            cap = cap.replace(old, tag)
    return cap


NO_CREDIT_NEEDED = re.compile(r"\bCC0\b|public domain|\bPDM\b", re.I)   # these licences ask for no credit at all


def credit_lines(post: dict) -> list[str]:
    """Credits a licence or the owner of a photo asks for: the real footage, the photo, a licensed track. They go
    in the Sources comment (Instagram, Facebook) or at the end of the text where there is no comment of ours
    (YouTube, TikTok), never in the middle of the caption. CC0 and public-domain media need none."""
    out = []
    for icon, c in (("📺", post.get("clip_credit")), ("🧾", post.get("doc_credit")), ("🎥", post.get("video_credit")),
                    ("🎥", post.get("broll_credit")),
                    ("📷", post.get("person_credit") or post.get("photo_credit")), ("🎵", post.get("track_credit"))):
        if c and not NO_CREDIT_NEEDED.search(str(c)):
            out.append(f"{icon} {c}")
    return out


def caption_for(post: dict, credits: bool = False) -> str:
    """The approved caption, plus what it means for you and the action when the writer left them out. Credits are
    added only with credits=True (where we post no Sources comment); a clip someone gave us keeps its credit."""
    cap = brand_tags(post.get("caption", ""))
    imp = str(post.get("impact") or "").strip()
    if imp and imp.lower()[:30] not in cap.lower() and "what it means for you" not in cap.lower():   # (older captions)
        tags = re.search(r"(\s*(#\w+\s*)+)$", cap)
        body, tail = (cap[:tags.start()], cap[tags.start():]) if tags else (cap, "")
        cap = f"{body.rstrip()}\n\n{imp}{tail}"   # a plain sentence: a label on every post reads as machine-made
    act = str(post.get("action") or "").strip()
    if act and act.lower()[:30] not in cap.lower():
        tags = re.search(r"(\s*(#\w+\s*)+)$", cap)
        body, tail = (cap[:tags.start()], cap[tags.start():]) if tags else (cap, "")
        cap = f"{body.rstrip()}\n\n👉 {act}{tail}"
    clip = post.get("credit") if post.get("template") == "tazama" and post.get("rights_kind") not in {"own", "owner"} else None
    lines = ([f"📹 Video: {clip}"] if clip and clip not in cap else []) + \
            ([c for c in credit_lines(post) if c[2:] not in cap] if credits else [])
    cap = f"{cap}\n\n" + "\n".join(lines) if lines else cap
    if policy_on("sponsors"):   # a paid partner's line, only on the positive Kenya series (sponsors.py)
        cap = sponsors.apply(cap, post, sponsors.load(SPONSORS), sponsors.post_day(post, now().date()))
    return cap


def _same_text(a: str, b: str) -> bool:
    def k(t: str) -> str:
        return re.sub(r"[^a-z0-9]", "", str(t or "").lower())[:80]
    return bool(k(a)) and k(a) == k(b)


def already_on_instagram(post: dict) -> str | None:
    """The id of our Instagram post with this post's caption from the last two days, if there is one. On 16 Oct
    and 8 Nov a second run started from the state as it was before the first run saved "published" (GitHub checks
    out the commit the run was queued on) and posted the same Reel again on every platform. A Story has no caption:
    nothing to compare, so None."""
    cap = caption_for(post)
    if not cap.strip() or (post.get("size") == "story" and not post.get("reel")):
        return None
    try:
        ig = need("META_IG_USER_ID")["META_IG_USER_ID"]
        recent = graph_get(f"{ig}/media", {"fields": "caption,timestamp", "limit": 15}).get("data", [])
    except Exception as e:   # can't look: post as usual (the checkout fix in the workflow is the main guard)
        log(f"duplicate check skipped for {post.get('id')}: {str(e)[:120]}")
        return None
    cut = now() - dt.timedelta(days=2)
    for m in recent:
        try:
            when = dt.datetime.strptime(m.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            continue
        if when >= cut and _same_text(m.get("caption") or "", cap):
            return str(m.get("id") or "") or "on instagram"
    return None


def publish_instagram(label: str, members: list[dict]) -> str:
    ig = need("META_IG_USER_ID")["META_IG_USER_ID"]
    first = members[0]
    if first.get("reel"):
        preflight(public_url(label, first["id"], "mp4"), "video")
    for m in members:
        preflight(public_url(label, m["id"]), "image")
    if len(members) > 1:
        children = [graph(f"{ig}/media", {"image_url": public_url(label, m["id"]), "is_carousel_item": "true"})["id"]
                    for m in members[:10]]
        container = graph(f"{ig}/media", {"media_type": "CAROUSEL", "children": ",".join(children),
                                          "caption": caption_for(first)})["id"]
    elif first.get("reel"):   # before the Story check: a 9:16 poll with a video goes out as a Reel
        container = graph(f"{ig}/media", {"media_type": "REELS", "video_url": public_url(label, first["id"], "mp4"),
                                          "cover_url": public_url(label, f"{first['id']}-cover"),
                                          "caption": caption_for(first), "share_to_feed": "true"})["id"]
        wait_until_ready(container)
    elif first.get("size") == "story":
        container = graph(f"{ig}/media", {"media_type": "STORIES", "image_url": public_url(label, first["id"])})["id"]
    else:
        container = graph(f"{ig}/media", {"image_url": public_url(label, first["id"]), "caption": caption_for(first)})["id"]
    time.sleep(3)  # give Instagram a moment to fetch the image before publishing
    return graph(f"{ig}/media_publish", {"creation_id": container})["id"]


def publish_facebook(label: str, members: list[dict]) -> str | None:
    page = need("META_PAGE_ID")["META_PAGE_ID"]
    first = members[0]
    if first.get("size") == "story" and not first.get("reel"):
        return None  # Page stories use a different API; Instagram story only
    if first.get("reel"):   # video is what Facebook pushes (and pays for in Kenya): post the Reel as a Page video
        return graph(f"{page}/videos", {"file_url": public_url(label, first["id"], "mp4"), "description": caption_for(first)})["id"]
    if len(members) == 1:
        return graph(f"{page}/photos", {"url": public_url(label, first["id"]), "caption": caption_for(first)})["id"]
    ids = [graph(f"{page}/photos", {"url": public_url(label, m["id"]), "published": "false"})["id"] for m in members[:10]]
    fields = {"message": caption_for(first)}
    for i, fbid in enumerate(ids):
        fields[f"attached_media[{i}]"] = json.dumps({"media_fbid": fbid})
    return graph(f"{page}/feed", fields)["id"]


def receipts_comment(post: dict) -> str | None:
    """The first comment under every post: the sources, so anyone can check us (links aren't clickable in Instagram
    captions, and Kenyans ask for receipts), and the credits a photo or track needs. One place, out of the caption."""
    parts = [str(post.get(k) or "").strip() for k in ("claim_source", "source")]
    parts = [x for x in dict.fromkeys(parts) if len(x) >= 8 and "sample" not in x.lower()]
    credits = credit_lines(post)
    if not parts and not credits:
        return None
    text = ("Sources:\n" + "\n".join(f"• {x}" for x in parts)) if parts else ""
    return (text + ("\n\n" if text and credits else "") + "\n".join(credits))[:2000]


def post_receipts(post: dict, ig_id: str | None, fb_id: str | None) -> None:
    text = receipts_comment(post)
    if not text or (post.get("size") == "story" and not post.get("reel")):
        return   # a Story takes no comments (the API refuses them); its sources are on the Story itself
    for target in (ig_id, fb_id):
        if not target:
            continue
        try:
            graph(f"{target}/comments", {"message": text})
        except Exception as e:   # a missing comment never undoes a published post
            log(f"receipts comment skipped on {target}: {e}")


def shorts_title(post: dict) -> str:
    """YouTube Shorts title: the news line itself (YouTube allows 100 characters), with #Shorts."""
    if post.get("shorts_title"):
        return str(post["shorts_title"])[:100]
    first = str((post.get("beats") or [post.get("message") or ""])[0]).replace("*", "").strip()
    return (first[:90].rsplit(" ", 1)[0] if len(first) > 90 else first) + " #Shorts"


def crosspost_text(post: dict) -> str:
    """One Telegram message with everything to post the approved Reel where the API can't: TikTok (with a trending
    sound, which only the app can add), YouTube Shorts and WhatsApp. TikTok and Facebook hold Kenya's largest
    audiences; WhatsApp is where people forward what they trust."""
    from html import escape as esc
    cap = caption_for(post, credits=True)
    parts = ["📲 <b>Post it everywhere</b> (save the video from the card above):"]
    if post.get("reel"):
        parts += ["", "<b>TikTok</b>: upload, tap <b>Add sound</b>, pick a trending Kenyan sound at low volume. Caption:",
                  f"<code>{esc(cap[:1500])}</code>",
                  ]
        import youtube
        if not youtube.ready():   # with the YouTube keys set, publishing uploads the Short itself
            parts += ["", "<b>YouTube Shorts</b>: title, then the caption as the description:",
                      f"<code>{esc(shorts_title(post))}</code>"]
    parts += ["", "<b>WhatsApp</b> (Channel, Status, your groups), with the image:",
              f"<code>{esc(whatsapp_text(post))[:1200]}</code>"]
    return "\n".join(parts)   # caption 1,500 + WhatsApp 1,200 + labels stay under Telegram's 4,096


def whatsapp_text(post: dict) -> str:
    """A short version for the WhatsApp Channel and Status: the hook, the receipt, where to follow."""
    beats = [b.replace("*", "") for b in (post.get("beats") or [])]
    body = " ".join(beats[:3]) if beats else str(post.get("message") or "")
    src = str(post.get("source") or "").split(";")[0].strip()
    return (body + (f"\n\nSource: {src}" if len(src) >= 8 else "") + "\n\nFollow Kenya on Record for more.").strip()


SUBSCRIBE_LINE = f"\n\nSubscribe to {BRAND.get('name', 'Kenya on Record')} for {BRAND.get('subscribe_for', 'a sourced Kenyan fact every day')}."


def latest_show(within: dt.timedelta = dt.timedelta(days=8)) -> str | None:
    """The link of the newest weekly show that is already public (Kenya This Week), or None."""
    import weekly
    if not brands.MAIN or not weekly.DIR.exists():
        return None
    t = now()
    for f in sorted(weekly.DIR.glob("*.json"), reverse=True)[:2]:
        st = weekly.load(f.stem)
        try:
            out = dt.datetime.fromisoformat(st.get("publish_at") or "")
        except ValueError:
            continue
        if st.get("status") == "uploaded" and st.get("yt_id") and out <= t <= out + within:
            return f"https://youtu.be/{st['yt_id']}"
    return None


def _youtube_short(label: str, post: dict) -> None:
    """Send the approved Reel to YouTube Shorts as well. Optional and never fatal: Instagram and Facebook are
    already out by now, so a YouTube problem is reported, not retried into a duplicate."""
    import youtube
    if not (post.get("reel") and youtube.ready()):
        return
    video = EXPORTS / label / f"{post['id']}.mp4"
    try:
        desc = caption_for(post, credits=True) + SUBSCRIBE_LINE   # a Short that lands on a new viewer should say where more comes from
        show = latest_show()
        if show:   # Shorts viewers into the long show: that is where the watch hours are
            desc += f"\n\nThis week's full show, Kenya This Week: {show}"
        res = youtube.upload(video, shorts_title(post), desc)
        post["yt_id"] = res["id"]
        note = "" if res["privacy"] == "public" else (
            f" ⚠️ YouTube set it to <b>{_esc(res['privacy'])}</b>, not public: the API project may need Google's audit.")
        _notify(f"▶️ YouTube Shorts: https://youtube.com/shorts/{res['id']}{note}")
    except Exception as e:
        log(f"youtube skipped for {post['id']}: {e}")
        _notify(f"⚠️ YouTube Shorts upload failed for <b>{_esc(post['id'])}</b> (the Instagram and Facebook posts are fine): {_esc(str(e)[:250])}")


def _tiktok_post(label: str, post: dict) -> bool:
    """Posts the Reel to TikTok through the Content Posting API when the three TIKTOK_* secrets exist.
    Returns True only when TikTok accepted it as a public post. Until the app is audited, TikTok keeps API posts
    private, so the caller still sends the Telegram package then. Optional and never fatal."""
    import tiktok
    if not (post.get("reel") and tiktok.ready()):
        return False
    video = EXPORTS / label / f"{post['id']}.mp4"
    try:
        res = tiktok.upload(video, caption_for(post, credits=True))
        post["tt_id"] = res["publish_id"]
        post["tt_status"] = f"{res['status']} {res['fail_reason']}".strip() + f" ({res['privacy']})"
        public = res["privacy"] == "PUBLIC_TO_EVERYONE" and res["status"] != "FAILED"
        if res["status"] == "FAILED":
            _notify(f"⚠️ TikTok rejected <b>{_esc(post['id'])}</b>: {_esc(res['fail_reason'] or 'no reason given')}")
        elif not public:
            _notify("🎵 TikTok accepted the video as <b>private</b> (the app is not audited yet). "
                    "The public copy comes to you here to upload by hand.")
        return public
    except Exception as e:
        log(f"tiktok skipped for {post['id']}: {e}")
        post["tt_error"] = str(e)[:400]
        _notify(f"⚠️ TikTok upload failed for <b>{_esc(post['id'])}</b>: {_esc(str(e)[:250])}")
        return False


def tiktok_packages_on() -> bool:
    try:
        return bool(json.loads(POLICY.read_text(encoding="utf-8")).get("tiktok_packages"))
    except (OSError, ValueError):
        return False


def _tiktok_package(label: str, post: dict) -> None:
    """Sends the published Reel and its caption to your Telegram, ready to save and upload to TikTok in the app.
    TikTok only lets an audited developer app post publicly, so until that audit passes this is the way across.
    Optional and never fatal."""
    if not (post.get("reel") and tiktok_packages_on()):
        return
    video = EXPORTS / label / f"{post['id']}.mp4"
    try:
        cap = caption_for(post, credits=True)
        cap = "🎵 TikTok: save this video, upload it in the app, paste this caption.\n\n" + cap
        cap = cap if len(cap) <= 1000 else cap[:997].rstrip() + "..."
        chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
        tg("sendVideo", {"chat_id": chat, "caption": cap, "supports_streaming": "true"}, {"video": video})
    except Exception as e:
        log(f"tiktok package skipped for {post['id']}: {e}")


def fb_link(fb_id: str | None) -> str | None:
    """A link to the published Facebook post, so it can be shared to the owner's own profile (no API can post there)."""
    if not fb_id:
        return None
    if "_" in str(fb_id):
        page, post = str(fb_id).split("_", 1)
        return f"https://www.facebook.com/{page}/posts/{post}"
    return f"https://www.facebook.com/{fb_id}"


def fb_digest(dry_run: bool = False, force: bool = False) -> str | None:
    """The evening Facebook digest (fbdigest.py) and the owner's daily share kit. Returns the digest text, or None
    when it is not time yet, already done today, or nothing went out today. force: any time of day (testing)."""
    import fbdigest
    st_file = STATE / "fb_digest.json"
    state = fbdigest.load(st_file)
    t = now()
    if not force and not fbdigest.due(t, state):
        return None
    if state.get("date") == t.date().isoformat() and not dry_run:
        return None
    weeks = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(WEEKS.glob("*.json"))[-2:]]
    posts = fbdigest.today_posts(weeks, t)
    if not posts:
        return None
    text = fbdigest.message(posts, t, BRAND) if len(posts) >= fbdigest.MIN_POSTS else None
    show = latest_show(dt.timedelta(hours=30))
    if text and show:   # the day the weekly show comes out, the evening digest points to it
        text = text.replace("\n\nThe sources", f"\n\n🎬 This week's full show, Kenya This Week, is on YouTube: {show}\n\nThe sources", 1)
    if dry_run:
        log(f"fb digest ({len(posts)} posts), not posted (dry run):\n{text or '(one post: share kit only)'}")
        return text
    fb_id = None
    if text:
        page = need("META_PAGE_ID")["META_PAGE_ID"]
        ids = [graph(f"{page}/photos", {"url": public_url(p["_label"], p["id"]), "published": "false"})["id"]
               for p in posts[:fbdigest.MAX_ITEMS]]
        fields = {"message": text}
        for i, fbid in enumerate(ids):
            fields[f"attached_media[{i}]"] = json.dumps({"media_fbid": fbid})
        fb_id = graph(f"{page}/feed", fields)["id"]
        log(f"fb digest: {fb_id} ({len(ids)} pictures)")
    link = fb_link(fb_id) or fb_link(posts[-1]["fb_id"])
    if link:
        _notify(fbdigest.share_text(link, digest=bool(fb_id)))
    STATE.mkdir(parents=True, exist_ok=True)
    st_file.write_text(json.dumps({"date": t.date().isoformat(), "fb_id": fb_id, "posts": [p["id"] for p in posts]}),
                       encoding="utf-8")
    return text


# ---------------------------------------------------------------------------
# Kenya This Week: the weekly long-form YouTube show, narrated by the owner (weekly.py)
# ---------------------------------------------------------------------------
def weekly_script(dry_run: bool = False) -> bool:
    """Saturday: the week's biggest stories, the script, and one Telegram message per part to record."""
    import weekly
    t = now()
    label = current_week_label(ahead=0)
    state = weekly.load(label)
    if state.get("status") in {"recording", "ready", "building", "uploaded"}:
        log(f"weekly show {label}: already {state['status']}")
        return False
    weeks = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(WEEKS.glob("*.json"))[-2:]]
    posts = weekly.candidates(weeks, t - dt.timedelta(days=7), t)
    try:
        learned = json.loads((STATE / "learnings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        learned = {}
    chosen = weekly.pick(posts, learned)
    if len(chosen) < 4:
        log(f"weekly show {label}: only {len(chosen)} stories went out this week, skipped")
        if not dry_run:
            _notify(f"🎬 No <b>{weekly.SHOW}</b> this week: only {len(chosen)} stories went out (it needs 4).")
        return False
    first = t - dt.timedelta(days=6)   # the day without a leading zero, on Windows too (%-d is Linux-only)
    week_name = f"{first.day} {first:%b} to {t.day} {t:%b %Y}"
    script, problems = weekly.write(chosen, week_name)
    if not script:
        log(f"weekly show {label}: script failed its checks: {problems}")
        if not dry_run:
            _notify(f"🎬 <b>{weekly.SHOW}</b>: the script failed its checks three times, so there is no show this "
                    f"week. {_esc('; '.join(problems)[:600])}")
        return False
    state = {"label": label, "week_name": week_name, "status": "recording", "script": script,
             "posts": [p["id"] for p in chosen], "parts": weekly.parts(script), "made_at": t.isoformat()}
    if dry_run:
        log(f"weekly show {label} (dry run): {script['title']}\n" + "\n\n".join(f"[{p['title']}] {p['text']}" for p in state["parts"]))
        return True
    chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
    _notify(f"🎬 <b>{weekly.SHOW}</b> is written: {_esc(script['title'])}\n\n{len(state['parts'])} parts follow. Reply to "
            f"each one with a voice note reading it (about {sum(len(p['text'].split()) for p in state['parts']) // 150 + 1} "
            "minutes in all). When every part is in, the video is made and goes up on YouTube on Sunday at 18:00.")
    for i, part in enumerate(state["parts"], 1):
        res = tg("sendMessage", {"chat_id": chat, "text": weekly.part_message(i, len(state["parts"]), part), "parse_mode": "HTML"})
        part["msg"] = res["result"]["message_id"]
    weekly.save(label, state)
    return True


def _weekly_voice(msg: dict, chat: str) -> bool:
    """A voice note that replies to a part of the weekly show: filed under that part. False if it isn't one."""
    import weekly
    reply = (msg.get("reply_to_message") or {}).get("message_id")
    if not reply or not weekly.DIR.exists():
        return False
    for f in sorted(weekly.DIR.glob("*.json"))[-2:]:
        state = weekly.load(f.stem)
        if state.get("status") not in {"recording", "ready"}:
            continue
        part = weekly.file_voice(state, reply, _voice_of(msg) or {})
        if part:
            weekly.save(f.stem, state)
            have = sum(1 for p in state["parts"] if p.get("voice"))
            text = (f"🎙 Got <b>{_esc(part['title'])}</b>. {have} of {len(state['parts'])} parts in."
                    + (" All in: the video is being made now and goes up on YouTube on Sunday at 18:00." if state["status"] == "ready" else ""))
            try:
                tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "reply_to_message_id": msg["message_id"]})
            except Exception as e:
                log(f"weekly reply skipped: {e}")
            return True
    return False


def weekly_nudge() -> None:
    """Sunday from 10:00: one reminder of the parts still to record. Monday: a week with no voice is dropped."""
    import weekly
    t = now()
    for f in sorted(weekly.DIR.glob("*.json"))[-2:] if weekly.DIR.exists() else []:
        state = weekly.load(f.stem)
        if state.get("status") != "recording":
            continue
        missing = [p["title"] for p in state["parts"] if not p.get("voice")]
        made = dt.datetime.fromisoformat(state["made_at"])
        if t - made > dt.timedelta(days=2, hours=12):
            state["status"] = "skipped"
            weekly.save(f.stem, state)
            _notify(f"🎬 <b>{weekly.SHOW}</b> {state['week_name']}: not recorded, so it was dropped. Next one on Saturday.")
        elif t.weekday() == 6 and t.hour >= 10 and not state.get("nudged") and t - made > dt.timedelta(hours=6):
            state["nudged"] = t.isoformat()
            weekly.save(f.stem, state)
            _notify(f"🎬 <b>{weekly.SHOW}</b> goes up at 18:00 once it's recorded. Still to record: "
                    + ", ".join(_esc(m) for m in missing) + ". Reply to each part's message with a voice note.")


def weekly_work(dry_run: bool = False) -> list[str]:
    """Builds every recorded show and uploads it for Sunday 18:00 (straight away if that has passed)."""
    import tazama
    import weekly
    import youtube
    done = []
    for f in sorted(weekly.DIR.glob("*.json"))[-2:] if weekly.DIR.exists() else []:
        state = weekly.load(f.stem)
        if state.get("status") != "ready":
            continue
        label = f.stem
        state["status"] = "building"
        weekly.save(label, state)
        try:
            weeks = [json.loads(w.read_text(encoding="utf-8")) for w in sorted(WEEKS.glob("*.json"))[-3:]]
            posts = {p["id"]: p for d in weeks for p in d.get("posts", []) if p["id"] in state["posts"]}
            work = EXPORTS / "_weekly" / label
            work.mkdir(parents=True, exist_ok=True)
            token = need("TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"]
            audio = {}
            for i, part in enumerate(state["parts"]):
                src = work / f"voice-{i}.ogg"
                tazama.download(_tg_file_path, token, part["voice"]["file_id"], src)
                audio[part["key"]] = src
            made = weekly.build(state, posts, audio, work)
            state.update(made=made)
            desc = weekly.description(state["script"], [posts[i] for i in state["posts"] if i in posts], made["chapters"])
            if dry_run or not youtube.ready():
                state["status"] = "built"
                log(f"weekly show {label} built ({made['seconds']} s), not uploaded"
                    + (" (dry run)" if dry_run else " (YouTube not connected)"))
            else:
                when = weekly.publish_at(now())
                up = youtube.upload(Path(made["video"]), state["script"]["title"], desc,
                                    publish_at=when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if when else None,
                                    tags=["Kenya news", "Kenya This Week", "Kenya on Record", "Kenya"])
                state.update(status="uploaded", yt_id=up["id"], publish_at=when.isoformat() if when else now().isoformat())
                try:
                    youtube.thumbnail(up["id"], Path(made["thumbnail"]))
                except Exception as e:   # custom thumbnails need a phone-verified channel; the video still goes out
                    state["thumbnail_error"] = str(e)[:300]
                link = f"https://youtu.be/{up['id']}"
                _notify(f"🎬 <b>{weekly.SHOW}</b> is on YouTube ({made['seconds'] // 60:.0f} min), "
                        + (f"public {when:%a %H:%M}" if when else "public now") + f": {link}"
                        + ("\n⚠️ The custom thumbnail was refused: verify the channel by phone at youtube.com/verify, "
                           "then it works from next week." if state.get("thumbnail_error") else ""))
            done.append(label)
        except Exception as e:
            state["attempts"] = state.get("attempts", 0) + 1
            state["status"] = "ready" if state["attempts"] < 2 else "failed"
            state["last_error"] = str(e)[:400]
            log(f"weekly show {label} failed: {e}")
            _notify(f"⚠️ <b>{weekly.SHOW}</b> build failed (attempt {state['attempts']}): {_esc(str(e)[:300])}")
        weekly.save(label, state)
    return done


def first_of(members: list[dict]) -> dict:
    return next((m for m in members if not m.get("n")), members[0])


def meta_ready() -> bool:
    return all(os.environ.get(k) for k in META_KEYS) and not STORED_TOKEN.get("dead")


FB_RETRIES = 6                          # a Facebook post that failed after Instagram went out: tried this often,
FB_GAP = dt.timedelta(hours=2)          # this far apart (a refused permission isn't fixed in minutes),
FB_LATE = dt.timedelta(hours=24)        # and only this long after Instagram; later it would be old news there


def _facebook_or_later(label: str, members: list[dict]) -> str | None:
    """Posts to the Facebook Page. On failure it records `fb_pending` (the error, the tries) instead of failing the
    post: on 22 Nov a Facebook permission error marked the AFCON post failed after Instagram had it, and the retry
    then skipped Facebook, YouTube and the Stories. retry_pending picks it up on the next runs."""
    first = first_of(members)
    try:
        fb_id = publish_facebook(label, members)
    except Exception as e:
        pend = first.get("fb_pending") or {}
        tries = int(pend.get("tries") or 0) + 1
        for m in members:
            m["fb_pending"] = {"tries": tries, "error": str(e)[:300], "at": now().isoformat(timespec="seconds")}
        log(f"Facebook failed for {first.get('group') or first['id']} (try {tries} of {FB_RETRIES}): {str(e)[:200]}")
        if tries == 1:
            _notify(f"⚠️ <b>{_esc(first.get('group') or first['id'])}</b> is on Instagram, but Facebook refused it: "
                    f"{_esc(str(e)[:250])}\nI'll try Facebook again on the next runs.")
        return None
    for m in members:
        m["fb_id"] = fb_id
        m.pop("fb_pending", None)
    return fb_id


def _without_meta(label: str, post: dict) -> bool:
    """23 Nov: the Meta token died and a whole day of approved Reels went nowhere, YouTube included, because
    publishing waited for Instagram. A Reel due while Meta is down goes to YouTube Shorts and TikTok on time; Instagram
    and Facebook follow when the token is back (within LATE_LIMIT), and those two are never sent again. Each is tried
    once (`yt_tried`, `tt_done`), so a failure is reported once, not every tick. True if the post changed."""
    if not post.get("reel") or (post.get("yt_tried") and post.get("tt_done")):
        return False
    if not post.get("yt_tried"):
        post["yt_tried"] = now().isoformat()
        _youtube_short(label, post)
    if not post.get("tt_done"):
        post["tt_done"] = now().isoformat()
        if not _tiktok_post(label, post):
            _tiktok_package(label, post)
    log(f"{post['id']}: out on YouTube/TikTok while Instagram waits for the Meta token" +
        (f" (yt {post['yt_id']})" if post.get("yt_id") else ""))
    return True


def retry_pending(data: dict, label: str, meta: bool = True) -> bool:
    """Published posts still missing a platform: Facebook (fb_pending, up to FB_RETRIES tries within FB_LATE of going
    out) and YouTube (yt_pending: a Short never attempted, tried once). Returns True if anything changed."""
    changed, seen = False, set()
    for p in data["posts"]:
        key = p.get("group") or p["id"]
        if key in seen or p["status"] != "published":
            continue
        seen.add(key)
        members = [m for m in data["posts"] if (m.get("group") or m["id"]) == key]
        first = first_of(members)
        out = dt.datetime.fromisoformat(first.get("published_at") or first["publish_at"])
        pend = first.get("fb_pending")
        if meta and pend and not first.get("fb_id") and not pend.get("gave_up"):
            if int(pend.get("tries") or 0) >= FB_RETRIES or now() - out > FB_LATE:
                for m in members:
                    m["fb_pending"] = {**pend, "gave_up": True}
                _notify(f"⚠️ Gave up on Facebook for <b>{_esc(key)}</b> after {pend.get('tries')} tries: "
                        f"{_esc(str(pend.get('error'))[:200])}")
                changed = True
            elif not pend.get("at") or now() - dt.datetime.fromisoformat(pend["at"]) >= FB_GAP:
                if _facebook_or_later(label, members):
                    log(f"Facebook caught up: {key}")
                    _notify(f"✅ <b>{_esc(key)}</b> is on Facebook now too.")
                changed = True
        if first.pop("yt_pending", None):
            _youtube_short(label, first)
            changed = True
    return changed


FEED_GAP = dt.timedelta(minutes=60)   # between two feed posts: on 29 Nov four went out in six minutes


def is_feed(p: dict) -> bool:
    """A post on the profile grid (a photo, carousel or Reel), not a Story."""
    return not (p.get("size") == "story" and not p.get("reel"))


def last_feed_out() -> dt.datetime | None:
    """When the newest feed post went out (the two newest weeks)."""
    best = None
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if p.get("status") == "published" and p.get("published_at") and is_feed(p) and not p.get("duplicate_avoided"):
                at = dt.datetime.fromisoformat(p["published_at"])
                best = at if best is None or at > best else best
    return best


def spaced_time(after: dt.datetime, posts: list[dict] = ()) -> dt.datetime:
    """The first time FEED_GAP after `after` that is FEED_GAP from every other post's time (`posts`), in waking
    hours: past QUIET_FROM it waits for 07:00, like every news post."""
    at = (after + FEED_GAP).astimezone(EAT)
    if at.second or at.microsecond:   # up to the next minute: rounding down put it a few seconds inside the gap
        at = at.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    at = _clear_of(at, list(posts), gap=FEED_GAP)
    if at.hour >= QUIET_FROM or at.hour < 7:
        day = at.date() + dt.timedelta(days=1 if at.hour >= QUIET_FROM else 0)
        at = _clear_of(dt.datetime(day.year, day.month, day.day, 7, 0, tzinfo=EAT), list(posts), gap=FEED_GAP)
    return at


def publish(dry_run: bool = False) -> None:
    connected = meta_ready()
    waiting = 0
    last, taken = last_feed_out(), None   # the newest feed post out, and the latest time already given to a spaced one
    for f in sorted(WEEKS.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        label = data["collection"]
        done = set()
        if not dry_run and retry_pending(data, label, meta=connected):
            save_week(data)
        for p in data["posts"]:
            key = p.get("group") or p["id"]
            if key in done or p["status"] not in {"approved", "publish_failed"}:
                continue
            if dt.datetime.fromisoformat(p["publish_at"]) > now():
                continue
            members = [m for m in data["posts"] if (m.get("group") or m["id"]) == key]
            members.sort(key=lambda m: m.get("n", 0))
            if any(m["status"] not in {"approved", "publish_failed"} for m in members):
                continue  # a carousel only goes out when every slide is approved
            if p.get("attempts", 0) >= MAX_PUBLISH_ATTEMPTS:
                continue
            done.add(key)
            if p.get("searching"):   # a Story of tonight's searches: never late, never with a row today's rules drop
                import searching
                why = searching.still_good(p, now())
                if why:
                    p.update(status="missed", missed_why=why)
                    log(f"not posted: {key} {why}")
                    if not dry_run:
                        save_week(data)
                    continue
            if not p.get("attempts") and p.get("template") not in AUTO_NEVER \
                    and now() - dt.datetime.fromisoformat(p.get("slot_at") or p["publish_at"]) > LATE_LIMIT:
                for m in members:  # a stale post helps nobody: skip it rather than flood the feed
                    m["status"] = "missed"
                log(f"missed {key}: more than {LATE_LIMIT} past its slot")
                _notify(f"⏭ <b>{_esc(key)}</b> missed its slot and won't be posted late. Re-use the idea in a future week.")
                continue
            if not connected:
                waiting += 1  # keep it approved: it goes out once Instagram is connected (if still on time)
                if not dry_run and _without_meta(label, first_of(members)):
                    save_week(data)
                continue
            if is_feed(first_of(members)) and not p.get("breaking") and last and now() - last < FEED_GAP:
                # two feed posts close together bury each other (29 Nov: four within six minutes): this one moves to
                # an hour after the last, and the next one waiting an hour after that. Breaking news is never held.
                others = [m for m in data["posts"] if (m.get("group") or m["id"]) != key and m["status"] in
                          {"approved", "publish_failed", "awaiting"} and dt.datetime.fromisoformat(m["publish_at"]) > now()]
                at = spaced_time(max(last, taken) if taken else last, others)
                taken = at
                if dry_run:
                    log(f"[dry-run] would space out {key} to {at:%a %H:%M} EAT")
                    continue
                for m in members:
                    m.setdefault("slot_at", m["publish_at"])
                    m["publish_at"] = at.isoformat()
                log(f"spaced out: {key} goes out {at:%a %H:%M} EAT (a post went out at {last.astimezone(EAT):%H:%M})")
                save_week(data)
                continue
            if dry_run:
                log(f"[dry-run] would publish {key} ({len(members)} image(s))")
                continue
            twin = already_on_instagram(first_of(members))
            if twin:   # another run already posted it (a stale copy of the state): never post the same thing twice
                for m in members:
                    m.update(status="published", published_at=now().isoformat(), ig_id=twin, duplicate_avoided=True)
                log(f"not posted again: {key} is already on Instagram ({twin})")
                continue
            try:
                ig_id = publish_instagram(label, members)
                for m in members:
                    m.update(status="published", published_at=now().isoformat(), ig_id=ig_id)
                save_week(data)   # out on Instagram: whatever fails next can never make a run post it there twice
                if is_feed(first_of(members)):
                    last = now()
                fb_id = _facebook_or_later(label, members)
                post_receipts(first_of(members), ig_id, fb_id)
                story = share_story(label, members)
                if story:
                    for m in members:
                        m["story_id"] = story
                fb_story = share_facebook_story(label, members)
                if fb_story:
                    for m in members:
                        m["fb_story_id"] = fb_story
                record_evidence(members)
                if not first_of(members).get("yt_tried"):   # not already sent while Meta was down
                    _youtube_short(label, first_of(members))
                if not first_of(members).get("tt_done") and not _tiktok_post(label, first_of(members)):
                    _tiktok_package(label, first_of(members))
                log(f"published {key} (ig {ig_id}, fb {fb_id})")
                # one share link a day instead (fb_digest): the evening digest is the post worth putting on the profile
                _notify(f"✅ Published <b>{_esc(key)}</b>. Forward it to the WhatsApp Channel too.")
            except Exception as e:  # keep going; record and retry next tick
                if first_of(members).get("ig_id"):   # it is out: a later step broke, it's recorded, nothing to retry
                    log(f"after publishing {key}: {e}")
                    continue
                for m in members:
                    m["status"] = "publish_failed"
                    m["attempts"] = m.get("attempts", 0) + 1
                    m["last_error"] = str(e)[:400]
                log(f"FAILED {key}: {e}")
                _notify(f"⚠️ Publishing <b>{_esc(key)}</b> failed (attempt {p.get('attempts', 1)}): {_esc(str(e)[:300])}")
        save_week(data)
    if waiting and not dry_run:
        log(f"Instagram not connected: {waiting} approved post(s) waiting")
        flag = STATE / "meta_missing_notified.txt"
        if not flag.exists() and STORED_TOKEN.get("dead"):
            _notify(f"📌 The Meta token stopped working ({_esc(STORED_TOKEN['dead'])}), so {waiting} approved post(s) "
                    "are waiting for Instagram and Facebook. A token from Graph API Explorer lasts an hour or two; "
                    "the one that lasts is the Page's token made from a long-lived user token. Your PowerShell "
                    "Claude has the steps in TEAM.md. Posts more than 36 h late are skipped, not dumped.")
        elif not flag.exists():  # tell the owner once, not every 2 hours
            _notify(f"📌 {waiting} approved post(s) are due, but Instagram isn't connected yet. "
                    "Add META_ACCESS_TOKEN, META_PAGE_ID and META_IG_USER_ID in GitHub secrets. "
                    "Posts more than 36 h late are skipped, not dumped.")
        if not flag.exists():
            STATE.mkdir(parents=True, exist_ok=True)
            flag.write_text(now().isoformat(), encoding="utf-8")
    elif connected:
        (STATE / "meta_missing_notified.txt").unlink(missing_ok=True)


SAMPLES = EXPORTS / "_samples"
SAMPLE_DROP = ("photo_file", "photo_credit", "photo_kind", "photo_outlet", "video_file", "video_credit", "video_source",
               "broll_file", "broll_credit", "extra_photos", "shot_info", "speaker_shot", "footage_quote",
               "track_credit", "status", "tg_msg", "ig_id", "fb_id", "fb_story_id", "yt_id", "tt_id", "tt_status")


def sample_posts(n: int = 3, ids: list[str] | None = None) -> list[dict]:
    """Copies of the newest published Reels (or of the posts `ids` names, whatever their status), ready to be made
    again with today's design: new ids ("-sample"), the old renders' paths and platform ids removed, the caption and
    lines cleaned by today's rules."""
    import draft as drafter
    found = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if ids:   # a full id, or its end after the week ('1122b1442' for 2026-w47-hot-1122b1442)
                if p.get("beats") and any(p["id"] == x or p["id"].endswith("-hot-" + x) for x in ids):
                    found.append(p)
            elif p["status"] == "published" and p.get("reel") and p.get("beats") and not p.get("group") \
                    and p.get("template") != "tazama":
                found.append(p)
    def place(p: dict) -> int:
        return next(i for i, x in enumerate(ids) if p["id"] == x or p["id"].endswith("-hot-" + x))
    found.sort(key=lambda p: (place(p) if ids else 0, "" if ids else p["publish_at"]), reverse=not ids)
    out = []
    for p in found[:len(ids) if ids else n]:
        q = {k: v for k, v in p.items() if k not in SAMPLE_DROP}
        q["id"] = f"{p['id']}-sample"
        out.append(drafter.tidy_beats(drafter.attribute_single_source(q)))
    return out


def rewrite_samples(posts: list[dict]) -> list[dict]:
    """Each sample's script written again under today's writing rules, the old lines kept for comparison.
    A sample the writer can't improve within the rules keeps its old script."""
    import draft as drafter
    out = []
    for q in posts:
        new = drafter.rewrite_script(q)
        out.append({**new, "old_beats": q.get("beats")} if new else q)
    return drafter.add_voices(out)   # and the speakers' exact words, as a new news post would get them



def edit_check(n: int = 14) -> int:
    """The lead photos of the newest posts that used an outlet's picture, fetched again and judged by
    picture.outlet_edit; a contact sheet (each picture with its verdict) goes to docs/exports/_qa/editcheck.jpg so
    the verdicts can be checked by eye. Returns how many pictures were judged."""
    import picture
    import posted
    from PIL import Image, ImageDraw
    found = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if p.get("photo_kind") in {"posted", "file"} and str(p.get("photo_source") or "").startswith("http"):
                found.append(p)
    found.sort(key=lambda p: p["publish_at"], reverse=True)
    tiles, judged = [], 0
    for p in found[:n]:
        outlet = str(p.get("photo_outlet") or "outlet")
        item = {"link": p["photo_source"], "outlet": outlet, "credit": "", "img": ""}
        got = posted._photo_of(item, check=False)   # the picture as it was used, judged below
        if not got:
            log(f"editcheck {p['id']}: picture not fetched again ({p['photo_source'][:70]})")
            continue
        verdict = picture.outlet_edit(got[0])
        if verdict is None:
            log(f"editcheck {p['id']} ({outlet}): not judged (no model could look)")
            continue
        judged += 1
        log(f"editcheck {p['id']} ({outlet}): {'EDITED: ' + verdict if verdict else 'photo'}")
        import io as _io
        im = Image.open(_io.BytesIO(got[0])).convert("RGB")
        im.thumbnail((360, 360))
        tile = Image.new("RGB", (380, 420), (16, 16, 16))
        tile.paste(im, ((380 - im.width) // 2, 10))
        d = ImageDraw.Draw(tile)
        d.text((10, 378), p["id"][-14:], fill=(200, 200, 200))
        d.text((10, 396), ("EDITED: " + verdict)[:58] if verdict else "photo", fill=(255, 90, 90) if verdict else (120, 220, 120))
        tiles.append(tile)
    if tiles:
        cols = 4
        sheet = Image.new("RGB", (380 * cols, 420 * ((len(tiles) + cols - 1) // cols)), (0, 0, 0))
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % cols) * 380, (i // cols) * 420))
        QA.mkdir(parents=True, exist_ok=True)
        sheet.save(QA / "editcheck.jpg", quality=85)
    log(f"editcheck: {judged} picture(s) judged")
    return judged


QA = EXPORTS / "_qa"


def qa_sheets(posts: list[dict]) -> None:
    """A contact sheet per sample Reel (a frame every second, small) kept in the repo, so the design can be checked
    by eye without downloading the video. Never fatal."""
    import subprocess
    import video
    QA.mkdir(parents=True, exist_ok=True)
    for q in posts:
        mp4 = SAMPLES / f"{q['id']}.mp4"
        if mp4.exists():
            try:
                subprocess.run([video.ffmpeg_bin(), "-y", "-loglevel", "error", "-i", str(mp4), "-vf",
                                "fps=2,scale=216:-2,tile=8x5", "-frames:v", "1", "-q:v", "4", "-strict", "unofficial",
                                str(QA / f"{q['id']}.jpg")], check=True)
                subprocess.run([video.ffmpeg_bin(), "-y", "-loglevel", "error", "-i", str(mp4), "-filter_complex",
                                "showwavespic=s=1600x240:split_channels=0:colors=#C4111A", "-frames:v", "1",
                                str(QA / f"{q['id']}-audio.png")], check=True)   # the sound, to check by eye
            except Exception as e:
                log(f"qa sheet skipped for {q['id']}: {e}")


def street_samples(n: int = 3, dry_run: bool = False) -> int:
    """Mtaa Mode: n scenes written by the writer and today's chart, drawn and animated into exports/_samples, with
    samples.json (the scripts, the editor's scores, the checks, the layout check). Nothing is posted, no week changes,
    and the situations used are not kept."""
    import guard
    import mtaa
    import render as renderer
    import video
    out = EXPORTS / "_samples"
    if out.exists():
        shutil.rmtree(out)   # only the latest samples are kept
    out.mkdir(parents=True)
    t0 = now().replace(minute=0, second=0, microsecond=0)
    slots = [{"id": f"sample-scene-{i + 1}", "template": "scene", "series": "Maisha ya Mtaa", "bg": "usiku", "size": "story",
              "lane": "everyone", "publish_at": (t0 + dt.timedelta(hours=i + 1)).isoformat()} for i in range(n)]
    slots.append({"id": "sample-chart", "template": "chart", "series": "Ngoma za Wiki", "bg": "usiku", "size": "story",
                  "lane": "everyone", "publish_at": (t0 + dt.timedelta(hours=1)).isoformat()})
    posts, held = mtaa.draft(slots, mock=dry_run, remember=False)
    for p in posts:
        r = guard.check(p)
        p["guard"] = {"errors": r.errors, "warnings": r.warnings}
    good = [p for p in posts if p.get("lines") or p.get("songs")]
    qa: dict = {}
    if good:
        renderer.render(good, out, qa=qa)
        video.make_reels(good, out)
    (out / "samples.json").write_text(json.dumps({"made": now().isoformat(), "posts": posts, "qa": qa,
                                                  "held": [{"id": s["id"], "why": why} for s, why in held]},
                                                 ensure_ascii=False, indent=1), encoding="utf-8")
    for p in posts:
        log(f"{p['id']}: {p.get('title') or p.get('as_of')} | place {p.get('place', '-')} | editor {p.get('critic', {}).get('avg', '-')} "
            f"| errors {p['guard']['errors'] or 'none'} | layout {qa.get(p['id']) or 'clean'}")
        for l in p.get("lines") or []:
            log(f"    {l.get('who')} [{l.get('do')}/{l.get('face')}]: {l.get('text')}")
    for s, why in held:
        log(f"{s['id']} held: {why}")
    return len(good)


def reel_samples(n: int = 3, dry_run: bool = False, send: bool = True, ids: list[str] | None = None) -> int:
    """Makes the newest published Reels again with the current design (a new shot on every line, figures counting
    up, the wipe, licensed music) and sends them to Telegram as samples. Nothing is posted; the weeks don't change."""
    posts = sample_posts(n, ids)
    if posts and not dry_run:
        posts = rewrite_samples(posts)
    if dry_run or not posts:
        log(f"samples: {len(posts)} Reel(s){' (dry run)' if dry_run else ''}")
        return len(posts)
    import photos
    import video
    import videos
    SAMPLES.mkdir(parents=True, exist_ok=True)
    photos.attach(posts, SAMPLES)
    try:
        videos.attach(posts, SAMPLES)
    except Exception as e:   # footage is a bonus
        log(f"sample footage skipped: {e}")
    video.make_reels(posts, SAMPLES)
    qa_sheets(posts)
    if not send:   # made and checked (contact sheets in exports/_qa), nothing sent
        return len(posts)
    chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
    sent = 0
    for q in posts:
        mp4 = SAMPLES / f"{q['id']}.mp4"
        if not mp4.exists():
            continue
        import photos as _ph
        import teams as _tm
        acc = _tm.accent_for(q)
        who = _ph.lead_person(q)
        spk, qi = _ph.quoted_speaker(q)
        bits = ([f"opens with {_esc(guard_quote_speaker(q))}'s own words"] if guard_quote_speaker(q) else []) + \
            ([f"{_esc(acc['club'])} colours"] if acc else []) + \
            ([f"lead picture must show {_esc(who)}"] if who else []) + \
            ([f"line {qi + 1} shows {_esc(spk)}, the person quoted" + (" (TV clip of them saying it)" if q.get("footage_quote") else "")]
             if q.get("speaker_shot") or q.get("footage_quote") else
             [f"no picture of {_esc(spk)} passed the check, so their line keeps the story's pictures"] if spk and qi > 0 else [])
        note = (f"🧪 <b>Sample, not posted</b>: {_esc(q['id'][:-7])} made again in the current design"
                + (": " + "; ".join(bits) if bits else "")
                + (f". Music: {_esc(q['track_credit'])}" if q.get("track_credit") else "") + ".")
        tg("sendVideo", {"chat_id": chat, "caption": note[:1000], "parse_mode": "HTML", "supports_streaming": "true"},
           {"video": mp4})
        cap = caption_for(q)
        comment = receipts_comment(q) or ""
        lines = ""
        if q.get("old_beats"):
            lines = ("<b>Script, before</b>\n" + "\n".join("• " + _esc(str(b).replace("*", "")) for b in q["old_beats"])
                     + "\n\n<b>Script, now</b>\n" + "\n".join("• " + _esc(str(b).replace("*", "")) for b in q["beats"]) + "\n\n")
        tg("sendMessage", {"chat_id": chat, "parse_mode": "HTML", "text": (
            lines + "<b>Caption</b> (Instagram and Facebook)\n<code>" + _esc(cap)[:2500] + "</code>"
            + ("\n\n<b>First comment</b>\n<code>" + _esc(comment)[:900] + "</code>" if comment else ""))})
        sent += 1
    log(f"samples sent: {sent}")
    return sent


WHOSAID_SLOT = (5, 17, 30)   # Saturday 17:30 EAT: two hours clear of the 15:30 and 19:30 news
WHOSAID_LEAD = dt.timedelta(hours=3)   # the quiz needs its picture found and checked: its own lead, not the news posts'


def whosaid_slot(at: dt.datetime) -> dt.datetime:
    """This week's quiz time: Saturday 17:30 EAT, or the next Saturday's when today's is under 3 hours away."""
    day, h, m = WHOSAID_SLOT
    local = at.astimezone(EAT)
    d = local.date() + dt.timedelta(days=(day - local.weekday()) % 7)
    when = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=EAT)
    return when if when - local >= WHOSAID_LEAD else when + dt.timedelta(days=7)


def make_whosaid(sample: bool = False, dry_run: bool = False) -> str | None:
    """This week's "Who said it?" quiz (whosaid.py): picked from the week's exact quotes, its pictures found, checked
    by the guard, then rendered, sent for approval and approved like any post. With `sample` it is made in _samples
    and sent to Telegram as a sample, and nothing is saved. Returns the post id, or None (the reason is logged)."""
    import draft as drafter
    import guard
    import whosaid
    at = now()
    posts = []
    for f in sorted(WEEKS.glob("*.json"))[-2:]:
        posts += json.loads(f.read_text(encoding="utf-8"))["posts"]
    if not sample and any(p.get("whosaid") and p["status"] not in {"rejected", "missed"}
                          and at - dt.datetime.fromisoformat(p["drafted_at"]) < dt.timedelta(days=6) for p in posts):
        log("whosaid: this week's quiz is made already")
        return None
    cands = whosaid.candidates(posts, at, lookup=True)
    if not cands:
        log("whosaid: no quote this week can make a quiz (6-14 exact words by a named person, no allegation)")
        return None
    try:
        picked = whosaid.choose(cands, drafter.call_claude)
    except Exception as e:
        log(f"whosaid: the writer couldn't pick ({str(e)[:160]})")
        return None
    if not picked:
        log(f"whosaid: none of {len(cands)} quotes used: {'; '.join(whosaid.WHY) or 'no reason given'}")
        return None
    c, clue = picked
    label = current_week_label(ahead=0)
    out = SAMPLES if sample else EXPORTS / label
    pid = f"{label.lower()}-whosaid-{at.astimezone(EAT):%m%d}" + ("-sample" if sample else "")
    face = whosaid.face_for(c, pid, out / "photos")
    if not face:
        log(f"whosaid: no picture that shows {c['name']}")
        return None
    post = whosaid.post_for(c, clue, pid, whosaid_slot(at).isoformat(), face, out / "photos", at)
    rep = guard.check(post)
    post["guard"] = {"errors": rep.errors, "warnings": rep.warnings}
    log(f"whosaid {pid}: {c['name']}: “{c['words']}” | clue: {clue} | errors {rep.errors or 'none'}")
    if rep.errors or dry_run:
        return None
    if sample:
        import video
        video.make_reels([post], SAMPLES)
        qa_sheets([post])
        chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
        tg("sendVideo", {"chat_id": chat, "parse_mode": "HTML", "supports_streaming": "true", "caption": (
            f"🧪 <b>Sample, not posted</b>: Who said it? (weekly, Saturdays 17:30). The answer: {_esc(c['name'])}, "
            f"from {_esc(c['outlet'])}.")[:1000]}, {"video": SAMPLES / f"{pid}.mp4"})
        return pid
    data = load_week(label)
    data["posts"].append(post)
    save_week(data)
    whosaid.remember(c["words"])
    render_week(label)
    ask(label)
    auto_approve()
    return pid


def make_searching(sample: bool = False, dry_run: bool = False) -> str | None:
    """Tonight's "What Kenya is searching" Story (searching.py), out at 20:30 EAT. With `sample` it is made in
    _samples and sent to Telegram, nothing saved. Returns the post id, or None (the reason is logged)."""
    import guard
    import render as renderer
    import searching
    import trends
    at = now().astimezone(EAT)
    label = current_week_label(ahead=0)
    pid_day = f"{label.lower()}-searching-{at:%m%d}"
    if not sample and any(p["id"] == pid_day for p in load_week(label)["posts"]):
        log("searching: tonight's Story is made already")
        return None
    try:
        rows = searching.pick(trends.fetch("KE"))
    except Exception as e:
        log(f"searching: Google Trends not read ({str(e)[:160]})")
        return None
    if len(rows) < 3:
        log(f"searching: only {len(rows)} trend(s) with news behind them and nothing unsafe: no Story tonight")
        return None
    out_at = max(at + dt.timedelta(minutes=20), at.replace(hour=20, minute=30, second=0, microsecond=0))
    post = searching.post_for(rows, label, at, out_at)
    if sample:
        post["id"] += "-sample"
    rep = guard.check(post)
    post["guard"] = {"errors": rep.errors, "warnings": rep.warnings}
    log(f"searching {post['id']}: {' | '.join(r['query'] + ' ' + r['label'] for r in rows)}; errors {rep.errors or 'none'}")
    if rep.errors or dry_run:
        return None
    if sample:
        SAMPLES.mkdir(parents=True, exist_ok=True)
        renderer.render([post], SAMPLES)
        chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
        tg("sendPhoto", {"chat_id": chat, "caption": "🧪 Sample, not posted: What Kenya is searching (a Story, daily "
                                                      "20:30), from Google Trends Kenya tonight."},
           {"photo": SAMPLES / f"{post['id']}.png"})
        return post["id"]
    data = load_week(label)
    data["posts"].append(post)
    save_week(data)
    render_week(label)
    ask(label)
    auto_approve()
    return post["id"]


def guard_quote_speaker(post: dict) -> str:
    """The speaker when the Reel opens with their words ('' otherwise)."""
    import guard
    said = guard.quote_beat(str((post.get("beats") or [""])[0]))
    return said[0] if said else ""


PREVIEW = EXPORTS / "_preview"


def send_preview(dry_run: bool = False) -> int:
    """Sends the files in exports/_preview to Telegram as plain samples (no approve buttons, nothing is posted).
    exports/_preview/manifest.json: [{"file": "name.mp4", "caption": "..."}]"""
    manifest = PREVIEW / "manifest.json"
    if not manifest.exists():
        log("preview: no manifest")
        return 0
    chat = "dry-run" if dry_run else need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
    sent = 0
    for item in json.loads(manifest.read_text(encoding="utf-8")):
        f = PREVIEW / item["file"]
        if not f.exists():
            continue
        caption = "🧪 <b>SAMPLE, nothing is posted</b>\n" + item.get("caption", "")
        method, field = ("sendVideo", "video") if f.suffix == ".mp4" else ("sendPhoto", "photo")
        if dry_run:
            log(f"[dry-run] would send {f.name}")
        else:
            fields = {"chat_id": chat, "caption": caption[:1000], "parse_mode": "HTML"}
            if method == "sendVideo":
                fields["supports_streaming"] = "true"
            tg(method, fields, {field: f})
        sent += 1
    log(f"preview sent: {sent}")
    return sent


PHOTO_KEYS = ("photo_file", "photo_credit", "photo_kind", "person_file", "person_credit", "video_file", "video_credit")


def showcase(label: str, dry_run: bool = False, count: int = 3) -> int:
    """Real samples of the CURRENT rules: the newest news posts of this week, written as they were, with their photos
    searched again under today's policy and rendered fresh into exports/_preview (nothing is posted). Each sample's
    caption says what photo was found, its credit, or why there is none. Sent by `preview`."""
    import copy
    import render as renderer
    import photos
    from PIL import Image
    src = [p for p in load_week(label)["posts"] if p.get("hot") and p.get("beats")
           and p["status"] in {"published", "approved", "awaiting", "rendered"}][-count:]
    if not src:
        log("showcase: no news post to show")
        return 0
    PREVIEW.mkdir(parents=True, exist_ok=True)
    posts = []
    for i, p in enumerate(src, 1):
        q = copy.deepcopy(p)
        for k in PHOTO_KEYS:
            q.pop(k, None)
        q.update(id=f"showcase-{i}", status="drafted", reel=False)
        posts.append(q)
    photos.attach(posts, PREVIEW)
    renderer.render(posts, PREVIEW, qa={})
    manifest = []
    for q, p in zip(posts, src):
        png = PREVIEW / f"{q['id']}.png"
        Image.open(png).convert("RGB").save(PREVIEW / f"{q['id']}.jpg", "JPEG", quality=90, optimize=True)
        png.unlink(missing_ok=True)
        photo = (f"{_esc(q['photo_credit'])} ({_esc(q.get('photo_kind', 'photo'))})" if q.get("photo_file") and q.get("photo_credit")
                 else "No real photo found under the rules: the card runs without one" if not q.get("photo_file")
                 else "Photo found (no credit recorded)")
        manifest.append({"file": f"{q['id']}.jpg",
                         "caption": f"<b>{_esc(str(p['beats'][0]).replace('*', ''))}</b>\nSource: {_esc(str(p.get('source', '')))}\n{photo}\n"
                                    f"News photos policy: {'ON' if photos.news_photos_ok() else 'OFF'}"})
    cards = len(manifest)
    try:   # one of them as the Reel it would go out as (the sample with a real photo if there is one)
        import video
        reel = next((q for q in posts if q.get("photo_file") and q.get("photo_kind") == "posted"),   # a real news photo first
                    next((q for q in posts if q.get("photo_file")), posts[0]))
        video.make_reels([reel], PREVIEW)
        mp4 = PREVIEW / f"{reel['id']}.mp4"
        if mp4.exists():
            manifest.append({"file": mp4.name, "caption": f"<b>REEL version</b> of the sample above ({_esc(str(reel['beats'][0]).replace('*', ''))}). "
                                                           f"Footage: {_esc(reel.get('video_credit') or 'none, animated card over the photo')}"})
    except Exception as e:   # a Reel sample is a bonus: the card samples still go out
        log(f"showcase reel skipped: {str(e)[:200]}")
    (PREVIEW / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"showcase: {cards} cards + {len(manifest) - cards} reel rendered ({sum(1 for q in posts if q.get('photo_file'))} with a real photo)")
    return cards


def send_cc_candidates(label: str, dry_run: bool = False) -> int:
    """Creative Commons YouTube videos for this week's Reels, as links with the exact command to run on your computer
    (cc_local.py). Only links: nothing is downloaded or used until you run it."""
    import videos
    posts = [p for p in load_week(label)["posts"] if p.get("beats") and p["status"] in {"drafted", "rendered", "awaiting", "approved"}
             and (p.get("video_query") or p.get("photo_query"))]
    blocks, seen = [], set()
    for p in posts[:8]:
        q = str(p.get("video_query") or p.get("photo_query"))
        try:
            found = [c for c in videos.youtube_cc_candidates(q, 2) if c["url"] not in seen]
        except Exception as e:
            log(f"ccfind {p['id']}: {str(e)[:120]}")
            continue
        for c in found:
            seen.add(c["url"])
        if found:
            about = _esc(str(p.get("message") or p.get("hook") or q))[:120]
            blocks.append(f"<b>{_esc(p['id'])}</b> ({_esc(q)})\n" + "\n".join(
                f"• {_esc(c['title'])}, {_esc(c['channel'])}, {c['seconds']}s\n{c['url']}\n"
                f"<code>python automation/cc_local.py {c['url']} \"{about}\"</code>" for c in found))
    log(f"ccfind {label}: {len(blocks)} posts with candidates")
    if blocks and not dry_run:
        _notify("🎞 <b>Creative Commons footage (CC BY, licence checked on YouTube)</b>\nRun the command on your computer to turn one "
                "into a credited Reel. Nothing is used unless you run it.\n\n" + "\n\n".join(blocks))
    return len(blocks)


def _esc(text: str) -> str:
    from html import escape
    return escape(str(text), quote=False)


def _notify(text: str) -> None:
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        try:
            tg("sendMessage", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text, "parse_mode": "HTML"})
        except Exception as e:
            log(f"notify failed: {e}")


# ---------------------------------------------------------------------------
# Housekeeping: keep the public media folder small (GitHub Pages sites max out around 1 GB)
# ---------------------------------------------------------------------------
KEEP_DAYS = 8   # GitHub Pages stops serving new files once the site passes 1 GB: on 8 Nov exports/ held 1.1 GB
                # (six weeks of Reels and re-renders) and the day's Reel answered 404 to Instagram


def prune(keep_days: int = KEEP_DAYS) -> list[str]:
    """Deletes exports for weeks whose last post is more than `keep_days` old. Platforms keep their own copies once
    posted, and a post more than LATE_LIMIT late never goes out, so nothing older is ever fetched again."""
    removed = []
    cutoff = now() - dt.timedelta(days=keep_days)
    for f in sorted(WEEKS.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        times = [dt.datetime.fromisoformat(p["publish_at"]) for p in data["posts"]]
        # Age alone decides: past LATE_LIMIT nothing in the week can publish any more, whatever its status
        # (an unanswered preview, a missed or failed post must not pin the media forever)
        folder = EXPORTS / data["collection"]
        if times and max(times) < cutoff and folder.exists():
            shutil.rmtree(folder)
            removed.append(data["collection"])
    if removed:
        log(f"pruned media for {', '.join(removed)}")
    return removed


# ---------------------------------------------------------------------------
# 7. Learn — pull Instagram results so the next week's drafts improve
# ---------------------------------------------------------------------------
LEARN_METRICS = "reach,saved,shares,comments,likes"
# Asked for separately: a Reel-only metric must never cost us the main numbers if Meta refuses it for a post
REEL_METRICS = "ig_reels_avg_watch_time"
LEARN_MIN_AGE = dt.timedelta(hours=24)
SCORE_PRIOR_REACH = 300


def learn_youtube(weeks_back: int = 4) -> list[dict]:
    """Views per Short, most viewed first. YouTube is where our posts are found today, so the writer learns from it too.
    Optional: no YouTube keys, or a refusal, gives an empty list and never stops the Instagram learning."""
    import youtube
    if not youtube.ready():
        return []
    posts = {}
    for f in sorted(WEEKS.glob("*.json"))[-weeks_back:]:
        for p in json.loads(f.read_text(encoding="utf-8"))["posts"]:
            if p["status"] == "published" and p.get("yt_id") and not (
                    p.get("publish_at") and now() - dt.datetime.fromisoformat(p["publish_at"]) < LEARN_MIN_AGE):
                posts[p["yt_id"]] = p
    if not posts:
        return []
    try:
        got = youtube.stats(list(posts))
    except RuntimeError as e:
        log(f"youtube numbers unavailable: {str(e)[:160]}")
        return []
    rows = [{"id": posts[v]["id"], "series": posts[v]["template"], "opening": str((posts[v].get("beats") or [""])[0])
             .replace("*", "")[:90], **n} for v, n in got.items() if v in posts]
    return sorted(rows, key=lambda r: r["views"], reverse=True)


def learn(weeks_back: int = 4) -> dict:
    """Scores every published post from the last few weeks and stores top/bottom performers."""
    token = need("META_ACCESS_TOKEN")["META_ACCESS_TOKEN"]
    version = os.environ.get("META_GRAPH_VERSION", "v26.0")
    rows, refused = [], 0
    for f in sorted(WEEKS.glob("*.json"))[-weeks_back:] if not STORED_TOKEN.get("dead") else []:
        data = json.loads(f.read_text(encoding="utf-8"))
        seen = set()
        for p in data["posts"]:
            key = p.get("group") or p["id"]
            if p["status"] != "published" or not p.get("ig_id") or key in seen:
                continue
            if p.get("publish_at") and now() - dt.datetime.fromisoformat(p["publish_at"]) < LEARN_MIN_AGE:
                continue   # numbers from a post's first hours say nothing: reach is still arriving
            seen.add(key)
            try:
                res = http("GET", f"https://graph.facebook.com/{version}/{p['ig_id']}/insights?"
                                  + urllib.parse.urlencode({"metric": LEARN_METRICS, "access_token": token}))
            except RuntimeError as e:
                refused += 1
                if refused <= 3:
                    log(f"insights unavailable for {key}: {str(e)[:200]}")
                continue
            m = {d["name"]: (d.get("values") or [{}])[0].get("value", 0) for d in res.get("data", [])}
            if p.get("reel"):   # how long people stayed: the measure of the skip rate we can get from the API
                try:
                    rr = http("GET", f"https://graph.facebook.com/{version}/{p['ig_id']}/insights?"
                                     + urllib.parse.urlencode({"metric": REEL_METRICS, "access_token": token}))
                    ms = {d["name"]: (d.get("values") or [{}])[0].get("value", 0) for d in rr.get("data", [])}
                    if ms.get("ig_reels_avg_watch_time") is not None:
                        m["avg_watch_s"] = round(float(ms["ig_reels_avg_watch_time"]) / 1000, 1)
                except (RuntimeError, ValueError, TypeError) as e:
                    log(f"watch time unavailable for {key}: {str(e)[:120]}")
            if receipts_comment(p) and m.get("comments"):
                m["comments"] -= 1   # the Sources comment under every civic post is ours, not an audience reaction
            reach = max(1, m.get("reach", 0))
            # Smoothed by SCORE_PRIOR_REACH so a post seen by 4 people can't outrank one seen by 400 on one like.
            score = round((m.get("saved", 0) * 3 + m.get("shares", 0) * 4 + m.get("comments", 0) * 2
                           + m.get("likes", 0)) * 1000 / (reach + SCORE_PRIOR_REACH), 1)
            rows.append({"id": key, "series": p["template"], "lane": p.get("lane", "-"), "score": score,
                         "opening": str((p.get("beats") or [""])[0]).replace("*", "")[:90], **m})
    rows.sort(key=lambda r: r["score"], reverse=True)
    out = {"updated": now().isoformat(), "top": rows[:5], "bottom": rows[-3:] if len(rows) > 5 else [], "all": rows,
           "youtube": learn_youtube(weeks_back)}
    if not rows and (refused or STORED_TOKEN.get("dead")):
        # 22 Nov: the Meta token died, every insights call was refused, and the empty result replaced what the
        # writer had learned from 54 posts. No numbers is not "nothing worked": the last ones are kept.
        try:
            prev = json.loads((STATE / "learnings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = {}
        out.update({k: prev[k] for k in ("updated", "top", "bottom", "all") if k in prev})
        out["youtube_updated"] = now().isoformat()
        log(f"learn: no Instagram numbers (Meta token {'dead' if STORED_TOKEN.get('dead') else f'refused {refused} call(s)'});"
            f" the last ones are kept ({len(out.get('all') or [])} posts, {str(out.get('updated', ''))[:10]})")
    STATE.mkdir(exist_ok=True)
    (STATE / "learnings.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"learned from {len(rows)} posts")
    return out


# ---------------------------------------------------------------------------
# Status and CLI
# ---------------------------------------------------------------------------
def status(label: str) -> None:
    data = load_week(label)
    for p in data["posts"]:
        extra = f"  ← {p['last_error'][:80]}" if p.get("last_error") else ""
        print(f"{p['status']:15} {p['publish_at'][:16]}  {p['id']}{extra}")
    if data.get("scripts"):
        print("\nscripts:", ", ".join(k for k, v in data["scripts"].items() if v))


def _learn_now(a: argparse.Namespace) -> bool:
    """Weekly before drafting, and daily with the morning news run: YouTube views move by the day, and the day's
    news posts are written from these numbers."""
    return bool(not a.mock and (a.command == "week" or (a.command == "hot" and a.morning and not a.dry_run))
                and os.environ.get("META_ACCESS_TOKEN"))


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except Exception as e:
        import traceback
        traceback.print_exc()
        # Say so on Telegram: a silent failure looks like "the posts never came"
        try:
            _notify(failure_text(e))
        except Exception:
            pass
        raise


def failure_text(e: Exception) -> str:
    """What a stopped run tells the owner: what stopped and whether anything is needed from him. A writer outage
    fixes itself (the post stays in line and the next run writes it), so it must not read like a call to action."""
    msg = str(e)
    if re.search(r"Gemini|Anthropic API|free-tier call cap|no AI writer|free writer", msg, re.I) \
            and "GEMINI_API_KEY" not in msg:
        return ("⚠️ A run stopped: the AI writer did not answer "
                f"({_esc(msg[:240])}).\nPosts already approved still go out. The post it was writing stays in line "
                "and the next run writes it. Nothing for you to do.")
    return (f"⚠️ Autopilot run stopped: <b>{_esc(type(e).__name__)}</b>: {_esc(msg[:600])}\n"
            "The next scheduled run tries again. If this message repeats, send it to Claude.")



def _main(argv: list[str] | None = None) -> int:
    load_env()
    sys.path.insert(0, str(HERE))
    if not brands.MAIN:   # another brand: its own accounts only, never Kenya on Record's (brands.py)
        missing = brands.apply_env()
        if os.environ.get("META_ACCESS_TOKEN") and not os.environ.get("META_IG_USER_ID"):
            try:   # the Instagram account linked to the brand's Page
                ig = (graph_get(os.environ["META_PAGE_ID"], {"fields": "instagram_business_account"})
                      .get("instagram_business_account") or {}).get("id")
                if ig:
                    os.environ["META_IG_USER_ID"] = str(ig)
                    missing = [k for k in missing if k != "META_IG_USER_ID"]
            except Exception as e:
                log(f"Instagram id for {brands.SLUG} not found: {str(e)[:150]}")
        log(f"brand: {BRAND.get('name')} ({brands.SLUG}); not connected yet: {', '.join(missing) or 'nothing'}")
    ap = argparse.ArgumentParser(description="Kenya on Record autopilot")
    ap.add_argument("command", choices=["week", "hot", "tick", "plan", "draft", "render", "ask", "collect", "publish", "learn", "trends",
                                        "news", "status", "redo", "engage", "samples", "remake", "renew", "photocheck", "rephoto", "radar", "reels", "clips", "clipwork", "metacheck", "aicheck", "swapwork", "tracker", "preview", "ccfind", "showcase", "youtubecheck", "tiktokcheck", "tiktoksend", "musicfetch", "tvclipcheck", "tvclipwork", "fbdigest", "sourcecheck", "weekly", "weeklywork", "pagescheck", "labcheck", "stats", "editcheck", "photoaudit", "seecheck", "dupcheck", "audiocheck", "quotecheck", "whopics", "takedown", "pubsheets", "iglinks", "growth", "whosaid", "searching", "markcheck"])
    ap.add_argument("--week", help="ISO week label, e.g. 2026-W40 (default: next week)")
    ap.add_argument("--mock", action="store_true", help="draft without the AI (testing)")
    ap.add_argument("--evening", action="store_true", help="hot: the evening edition (a different story)")
    ap.add_argument("--morning", action="store_true", help="hot: the morning edition")
    ap.add_argument("--afternoon", action="store_true", help="hot: the afternoon edition")
    ap.add_argument("--breaking", action="store_true", help="hot: only if several newsrooms report a new story now")
    ap.add_argument("--name", help="whopics: the person's name, words joined with _ (Bien_Aime_Baraza)")
    ap.add_argument("--due", action="store_true", help="hot: every edition whose run should have happened today and didn't")
    ap.add_argument("--dry-run", action="store_true", help="don't call Telegram/Meta")
    ap.add_argument("--no-send", action="store_true", help="samples: make them and their contact sheets, send nothing")
    ap.add_argument("--replace", action="store_true", help="musicfetch: pick the library again from scratch")
    ap.add_argument("--post", help="rephoto: only this post id (also an approved one that has not gone out)")
    a = ap.parse_args(argv)
    label = a.week or current_week_label()
    if meta_ready() and not a.mock:
        use_page_token()
    if a.command in {"week", "plan", "tracker", "renew"} and not brands.MAIN and not json.loads(
            (brands.HOME / "calendar.json").read_text(encoding="utf-8")).get("slots"):
        log(f"{BRAND.get('name')} has no weekly calendar: nothing to plan")   # a brand that only posts news
        return 0

    if a.command == "learn":
        learn()
    elif _learn_now(a):
        try:   # learning from last week's numbers must never stop this week's drafts
            learn()
        except Exception as e:
            log(f"learn skipped: {e}")
        if brands.MAIN:
            try:   # followers and subscribers every day, so growth (or none) shows in state/stats.jsonl
                platform_stats()
            except Exception as e:
                log(f"stats skipped: {e}")
            try:   # Monday: the week's growth on Telegram (once a week)
                growth_note()
            except Exception as e:
                log(f"growth note skipped: {e}")
    newsroom = brands.MAIN or bool(BRAND.get("editions"))   # Mtaa Mode reads no news
    if a.command in {"week", "tracker", "hot", "trends", "news", "remake", "renew", "redo", "radar", "photocheck"} and not a.mock \
            and newsroom:
        try:
            import trends
            t = trends.collect()
            log(f"trends: {len(t['safe'])} safe, {len(t['dropped'])} dropped, errors {t['errors'] or 'none'}")
        except Exception as e:
            log(f"trends skipped: {e}")
        try:
            import news
            n = news.collect()
            log(f"news: {len(n['items'])} stories, errors {n['errors'] or 'none'}")
            mix: dict[str, int] = {}
            for x in n["items"]:
                mix[x["topic"]] = mix.get(x["topic"], 0) + 1
            print("::notice title=news mix::" + ", ".join(f"{k} {v}" for k, v in sorted(mix.items(), key=lambda kv: -kv[1]))
                  + (f" | feeds down: {', '.join(n['errors'])}" if n["errors"] else ""))
            for topic in sorted(news.SERIES_TOPICS):   # what the everyday series can be built on this week
                got = [x["title"][:70] for x in n.get("series", []) if x["topic"] == topic]
                print(f"::notice::series material, {topic}: {len(got)}" + (" | " + " | ".join(got[:3]) if got else ""))
        except Exception as e:
            log(f"news skipped: {e}")
        try:
            import radar
            r = radar.collect()
            log(f"radar: {len(r['x'])} X trends, {len(r['videos'])} clips, errors {r['errors'] or 'none'}")
        except Exception as e:
            log(f"radar skipped: {e}")
    sent_file = STATE / "radar_sent.txt"   # the hot run can start twice (listener + schedule): one radar a day
    radar_done = a.command == "hot" and sent_file.exists() and sent_file.read_text().strip() == str(now().date())
    if a.command in {"hot", "radar"} and not a.mock and not a.dry_run and not radar_done and newsroom:
        try:   # the daily radar on Telegram: live hashtags and the clips Kenya is watching, with links
            import radar
            text = radar.telegram_text()
            if text:
                tg("sendMessage", {"chat_id": need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"], "text": text,
                                   "parse_mode": "HTML", "disable_web_page_preview": "true"})
                STATE.mkdir(parents=True, exist_ok=True)
                sent_file.write_text(str(now().date()))
        except Exception as e:
            log(f"radar message skipped: {e}")
    if a.command == "hot":
        if a.due:   # the tick's catch-up: every edition whose run never came, oldest first
            due = due_editions()
            log(f"hot --due: {', '.join(due) or 'no edition is waiting'}")
            label = next((x for x in [hot_slot(a.mock, edition=e) for e in due] if x), None)
        else:
            label = hot_slot(a.mock, edition="breaking" if a.breaking else "morning" if a.morning
                             else "afternoon" if a.afternoon else "evening" if a.evening else "midday")
        if not label and stuck_hot(current_week_label(ahead=0)):
            label = current_week_label(ahead=0)   # a post planned earlier today whose writing failed: write it now
            log(f"writing today's unwritten news posts: {stuck_hot(label)}")
        if not label:
            # nothing new to plan, but a post held earlier today may still need a replacement
            label = current_week_label(ahead=0)
            replaced = []
            if not (a.mock or a.dry_run or a.breaking) and week_file(label).exists():
                try:   # a post the editor could not read when it was written is scored first: the score decides
                    rescore()
                except Exception as e:
                    log(f"scoring again skipped: {e}")
                try:
                    replaced = retry_held_hot(label)
                except Exception as e:
                    log(f"retry of held news posts skipped: {e}")
            if not (a.mock or a.dry_run) and week_file(label).exists():
                try:   # a planned post the checks held, or one untapped past its slot: written again (26 Nov)
                    replaced += fix_planned(label)
                except Exception as e:
                    log(f"rewrite of held posts skipped: {e}")
            if not replaced and not fresh_due(label) and not unrendered_hot(label):
                return 0
    if a.command == "tracker":   # next week as a Development Tracker batch, drafted and sent now
        label = a.week or current_week_label(ahead=1)
        if not tracker(label):
            return 0
    if a.command in {"week", "plan"}:
        plan(label)
    if a.command == "redo":
        if not a.week:  # the newest week that actually has held posts, whatever day it is
            held = [f.stem for f in sorted(WEEKS.glob("*.json"))
                    if any(q["status"] == "needs_human" for q in json.loads(f.read_text(encoding="utf-8"))["posts"])]
            label = held[-1] if held else label
        redo(label)
    if a.command == "remake":
        label = a.week or current_week_label(ahead=0)
        if remake(label) and not a.dry_run:
            _notify(f"♻️ Fresh batch for <b>{label}</b> coming up: new drafts, real photos. "
                    "Buttons on the older cards for these posts no longer do anything.")
    if a.command == "renew":   # next week again under the current rules, approved posts included
        label = a.week or current_week_label(ahead=1)
        if remake(label, replace_approved=True) and not a.dry_run:
            _notify(f"♻️ <b>{label}</b> redrafted under the new rules (real photos, plain sentences, demands, "
                    "Kenya showcase posts). Approve again: buttons on the older cards no longer do anything.")
    if a.command == "rephoto":
        label = a.week or current_week_label(ahead=0)
        if rephoto(label, only=a.post) and not a.dry_run:
            _notify(f"🖼 New photos for <b>{label}</b> coming up (same words). Buttons on the older cards no longer do anything.")
    if a.command in {"week", "tracker", "hot", "redo", "draft", "remake", "renew"}:
        # only the weekly run writes ahead in two halves; a batch you asked for, a redo or today's post is written now
        horizon = DRAFT_AHEAD if a.command == "week" else None
        if a.command == "hot" and not newsroom:   # a day run of a brand with no news: only what is due soon (the chart)
            import mtaa
            horizon = max(mtaa.FRESH_LEAD.values())
        try:
            draft(label, mock=a.mock, horizon=horizon)
        except RuntimeError as e:
            # 25 Nov 19:01: every free writer was busy or out of quota and the whole run failed, so nothing was
            # rendered, sent or published. A news run carries on: the posts stay planned and the next run writes them.
            if a.command != "hot" or "no free writer answered" not in str(e):
                raise
            log(f"::warning::no free writer answered this run; the posts stay planned for the next run ({str(e)[:200]})")
        if a.command == "hot" and not a.mock and not a.dry_run:
            try:   # the editor's score first, for a post it could not read when it was written (29 Nov)
                rescore()
            except Exception as e:
                log(f"scoring again skipped: {e}")
            try:   # a held news post must not cost the slot: write another on a different story
                retry_held_hot(label)
            except Exception as e:
                log(f"retry of held news posts skipped: {e}")
            try:   # and a held planned post is written again for its slot (26 Nov: "no post should expire")
                if fix_planned(label):
                    draft(label, mock=a.mock, horizon=None)
            except Exception as e:
                log(f"rewrite of held posts skipped: {e}")
    if a.command in {"week", "tracker", "hot", "redo", "render", "remake", "renew", "rephoto"}:
        render_week(label)
    if a.command in {"week", "tracker", "hot", "redo", "ask", "remake", "renew", "rephoto"}:
        ask(label, dry_run=a.dry_run)
        auto_approve(dry_run=a.dry_run)
    if a.command in {"tick", "collect"} and not a.dry_run:
        collect()
    if a.command == "tick":
        expire_unanswered()
        if not a.dry_run:
            try:   # posts written days ahead are checked against today's news before they go out
                freshness_check()
            except Exception as e:
                log(f"freshness check failed: {e}")
        if not a.dry_run:
            try:   # keep 6 days of Kenyan news reports, so each post can find its story's photo
                import posted
                log(f"photo archive: {posted.collect()} new reports")
            except Exception as e:
                log(f"photo archive skipped: {e}")
    if (a.command == "tick" and not a.dry_run) or a.command == "photoaudit":
        try:   # an outlet's own graphic in a post not yet out: new photos, same words (rendered by 'photoaudit')
            photo_audit(dry_run=a.dry_run)
        except Exception as e:
            log(f"photo audit skipped: {e}")
    if a.command == "photoaudit" and not a.dry_run:   # the tick's follow-up step runs this with the browser installed
        for wk in rephoto_waiting():
            render_week(wk)
            ask(wk)
    if a.command == "tick" and not a.dry_run:
        try:   # a post the editor could not read when it was written: scored now, so the score decides
            rescore()
        except Exception as e:
            log(f"scoring again skipped: {e}")
    if a.command in {"tick", "photoaudit"} and not a.dry_run:
        try:
            auto_approve()
        except Exception as e:
            log(f"auto-approve skipped: {e}")
    if a.command == "tick" and not a.dry_run:
        try:   # a stuck pipeline must say so
            quiet_check()
        except Exception as e:
            log(f"quiet check skipped: {e}")
    if a.command in {"tick", "publish"}:
        publish(dry_run=a.dry_run)
    if a.command == "tick" and not a.dry_run and brands.MAIN:
        try:   # the weekly show: a reminder on Sunday, a dropped week on Monday
            weekly_nudge()
        except Exception as e:
            log(f"weekly nudge skipped: {e}")
    if (a.command == "tick" and not a.dry_run and meta_ready()) or a.command == "fbdigest":
        try:   # the evening Facebook digest and the owner's share kit; never stops the rest of the tick
            fb_digest(dry_run=a.dry_run, force=a.command == "fbdigest")
        except Exception as e:
            log(f"fb digest skipped: {e}")
    if a.command in {"tick", "engage"} and not a.dry_run and meta_ready():
        try:   # answering comments must never stop publishing
            import engage, draft as drafter
            chat = need("TELEGRAM_CHAT_ID")["TELEGRAM_CHAT_ID"]
            own = {os.environ.get("META_IG_USER_ID", ""), os.environ.get("META_PAGE_ID", "")}
            n = engage.run(STATE, WEEKS, graph_get, drafter.call_claude,
                           lambda text, buttons: tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                                                    "reply_markup": buttons}), now(), own)
            log(f"comments: {n} sent for your decision")
        except Exception as e:
            log(f"comments skipped: {e}")
    if a.command == "samples":   # the newest features, on real posts, before you see them live
        if not newsroom and "scene" in json.loads((brands.HOME / "calendar.json").read_text(encoding="utf-8")).get("reel_templates", []):
            street_samples(dry_run=a.dry_run)   # Mtaa Mode: written and animated scenes, kept in exports/_samples
        else:
            reel_samples(dry_run=a.dry_run, send=not a.no_send, ids=[x for x in (a.post or "").split(":") if x] or None)
    if a.command == "clips" and not a.dry_run:
        collect()   # pick up clips you just sent
    if a.command in {"clips", "clipwork"}:
        process_clips(dry_run=a.dry_run)
    if a.command == "swapwork" and not a.dry_run:
        swapwork()
    if a.command == "quotecheck":   # the quotes in our newest news posts' reports, and the script with one in it
        return 0 if quote_check() else 1
    if a.command == "audiocheck":   # Kenyan trending songs, and what Instagram's licensed library has of them
        import kenyan_sound
        return 0 if kenyan_sound.check(graph_get, log) else 1
    if a.command == "dupcheck":   # what is really on each platform, and anything there twice
        return 0 if dup_check() else 1
    if a.command == "seecheck":   # each model the photo check can use, asked about one plain test picture
        import draft as drafter
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (64, 64), (40, 120, 60)).save(buf, "JPEG")
        question = 'Return ONLY JSON: {"colour": "the main colour of this picture"}'
        ok = 0
        for name, env, strong in (("Gemini cheap", {"ANTHROPIC_API_KEY": ""}, False), ("Gemini strong", {"ANTHROPIC_API_KEY": ""}, True),
                                  ("Claude cheap", {"GEMINI_API_KEY": ""}, False), ("Claude strong", {"GEMINI_API_KEY": ""}, True)):
            saved = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                log(f"seecheck {name}: {drafter.look_at(buf.getvalue(), question, strong=strong).strip()[:80]}")
                ok += 1
            except Exception as e:
                log(f"seecheck {name}: FAILED {str(e)[:500]}")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        return 0 if ok else 1
    if a.command == "takedown":   # James's word only: a published post with wrong details comes down everywhere
        if a.post:
            takedown(a.post, (a.name or "wrong details").replace("_", " "), dry_run=a.dry_run)
            return 0
        # the list James approved, kept in the repo as the record: [{"id", "why"}]; each one comes down once
        path = STATE / "takedown.json"
        todo = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        for x in todo:
            f = next((f for f in sorted(WEEKS.glob("*.json")) if f'"{x["id"]}"' in f.read_text(encoding="utf-8")), None)
            p = next((q for q in load_week(f.stem)["posts"] if q["id"] == x["id"]), None) if f else None
            left = [w for w, v in ((p or {}).get("removed") or {}).items() if not str(v).startswith("removed")]
            if p and (p["status"] == "published" or (p["status"] == "removed" and left)):
                takedown(x["id"], x["why"], dry_run=a.dry_run)
            else:
                log(f"takedown {x['id']}: {p['status'] if p else 'not found'}, nothing to do")
        return 0
    if a.command == "iglinks":   # removed posts still on Instagram (no delete permission): links to remove by hand
        lines = []
        for f in sorted(WEEKS.glob("*.json")):
            data = load_week(f.stem)
            changed = False
            for p in data["posts"]:
                if p["status"] != "removed" or not p.get("ig_id") or \
                        str((p.get("removed") or {}).get("Instagram", "")).startswith("removed"):
                    continue
                if not p.get("ig_permalink"):
                    try:
                        p["ig_permalink"] = graph_get(p["ig_id"], {"fields": "permalink"}).get("permalink", "")
                        changed = True
                    except Exception as e:
                        log(f"iglinks {p['id']}: {str(e)[:120]}")
                if p.get("ig_permalink"):
                    lines.append(f"• {p['removed_why']}: {p['ig_permalink']}")
                    log(f"iglinks {p['id']}: {p['ig_permalink']}")
            if changed and not a.dry_run:
                save_week(data)
        if lines and not a.dry_run:
            _notify("🗑 Taken down from Facebook and YouTube. Instagram does not let the system delete posts with the "
                    "current token, so please delete these in the Instagram app (⋯ → Delete):\n" + "\n".join(_esc(x) for x in lines))
        return 0
    if a.command == "pubsheets":   # review sheets of published Reels whose renders left the repo: from Instagram
        import subprocess
        import tempfile
        from PIL import Image
        import shutil
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:   # this run's install is the light one: a static ffmpeg from pip
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "imageio-ffmpeg"], check=False)
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        out = HERE.parent / "docs" / "exports" / "_qa" / "pubaudit"
        out.mkdir(parents=True, exist_ok=True)
        for f in sorted(WEEKS.glob("*.json")):
            data = load_week(f.stem)
            for p in data["posts"]:
                if p["status"] != "published" or not p.get("ig_id") or (out / f"{p['id']}.jpg").exists() \
                        or not (p.get("photo_kind") in {"posted", "file", "topic"} or p.get("extra_photos")) \
                        or (HERE.parent / "docs" / "exports" / data["collection"] / f"{p['id']}.mp4").exists():
                    continue
                try:
                    got = graph_get(p["ig_id"], {"fields": "media_url,thumbnail_url,media_type"})
                    with tempfile.TemporaryDirectory() as t:
                        src = Path(t) / "v"
                        src.write_bytes(urllib.request.urlopen(got["media_url"], timeout=120).read())
                        frames = []
                        for k, at in enumerate((1.5, 4.5, 7.5, 10.5)):
                            fr = Path(t) / f"{k}.jpg"
                            subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", str(at), "-i", str(src), "-frames:v", "1",
                                            "-vf", "scale=240:-1", str(fr)], check=False)
                            if fr.exists():
                                frames.append(Image.open(fr).convert("RGB"))
                        if not frames:
                            log(f"pubsheets {p['id']}: no frames ({got.get('media_type')})")
                            continue
                        sheet = Image.new("RGB", (240 * len(frames), max(i.height for i in frames)), (0, 0, 0))
                        for k, im in enumerate(frames):
                            sheet.paste(im, (240 * k, 0))
                        sheet.save(out / f"{p['id']}.jpg", quality=82)
                    log(f"pubsheets {p['id']}: sheet made")
                except Exception as e:
                    log(f"pubsheets {p['id']}: {str(e)[:160]}")
        return 0
    if a.command == "whopics":   # where a person's picture would come from: their own posts, then Commons
        import photos
        name = (a.name or "").replace("_", " ")
        probe = {"id": "whopics", "who": name, "message": f"{name} is in the news this week.", "beats": [name]}
        if a.post:   # an Instagram username to read directly: does Business Discovery answer with our token
            import socialpics
            try:
                who = socialpics.account(a.post, graph_get, os.environ.get("META_IG_USER_ID", "").strip())
                log(f"whopics @{a.post}: {who}")
                got = socialpics.recent_posts(a.post, graph_get, os.environ.get("META_IG_USER_ID", "").strip())
                log(f"whopics @{a.post}: {len(got)} picture posts; newest {[m['timestamp'][:10] for m in got[:5]]}")
            except Exception as e:
                log(f"whopics @{a.post}: FAILED {str(e)[:300]}")
        for label, step in (("own posts", photos._their_own), ("portrait", photos.commons_portrait)):
            try:
                got = step(probe)
                log(f"whopics {label}: {got[1] if got else 'nothing'}")
            except Exception as e:
                log(f"whopics {label}: FAILED {str(e)[:300]}")
        return 0
    if a.command == "searching":   # nightly: Kenya's top Google searches as a Story; "--post sample" samples only
        make_searching(sample=a.post == "sample", dry_run=a.dry_run)
        return 0
    if a.command == "whosaid":   # Saturdays: the week's quote quiz; "--post sample" makes a sample only
        make_whosaid(sample=a.post == "sample", dry_run=a.dry_run)
        return 0
    if a.command == "aicheck":   # one tiny call to the writer: which provider answers, and does it work
        import draft as drafter
        try:   # every Flash model this key can use, each asked one tiny question: which can stand in for which
            key = os.environ.get("GEMINI_API_KEY", "").strip()
            req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                         headers={"x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=60) as r:
                listed = [m["name"].split("/", 1)[1] for m in json.loads(r.read()).get("models", [])
                          if "generateContent" in m.get("supportedGenerationMethods", [])]
            flash = [m for m in listed if "flash" in m and not re.search(r"image|tts|audio|live|exp|preview", m)]
            log(f"aicheck: {len(listed)} Gemini models; Flash text models: {', '.join(flash)}")
            for m in flash + [f"{x}#low" for x in flash if "lite" not in x]:   # each once, no retries; "#low": with
                t0 = time.time()                                                # thinkingLevel low (Gemini 3)
                low, m = m.endswith("#low"), m.removesuffix("#low")
                cfg = {"maxOutputTokens": 2000, **({"thinkingConfig": {"thinkingLevel": "low"}} if low else {})}
                body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "Say OK."}]}],
                                   "generationConfig": cfg}).encode()
                req = urllib.request.Request(drafter.GEMINI_URL.format(model=m), data=body, method="POST",
                                             headers={"x-goog-api-key": key, "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=90) as r:
                        got = json.loads(r.read())
                    text = "".join(p.get("text", "") for c in got.get("candidates", [])[:1]
                                   for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
                    log(f"aicheck {m}{' (thinking low)' if low else ''}: '{text.strip()[:20]}' in {time.time() - t0:.1f}s")
                except urllib.error.HTTPError as e:
                    full = e.read().decode(errors="replace")
                    quota = sorted(set(re.findall(r'"quotaId":\s*"([^"]+)"', full)))
                    wait = re.findall(r'"retryDelay":\s*"([^"]+)"', full)
                    log(f"aicheck {m}: HTTP {e.code} after {time.time() - t0:.1f}s: quota {quota or '-'}, "
                        f"retry {wait[:1] or '-'}: {full[:120]!r}")
                except Exception as e:
                    log(f"aicheck {m}: FAILED after {time.time() - t0:.1f}s: {e!r}")
                time.sleep(4)
        except Exception as e:
            log(f"aicheck: model list failed: {e}")
        for b in drafter.FREE_BACKUPS:   # the free backups that have keys: their models, and one tiny call
            if not os.environ.get(b["env"], "").strip():
                log(f"aicheck {b['name']}: no {b['env']} secret yet")
                continue
            try:
                req = urllib.request.Request(b["list"], headers={"Authorization": f"Bearer {os.environ[b['env']].strip()}",
                                                              "User-Agent": drafter.BACKUP_UA})
                with urllib.request.urlopen(req, timeout=60) as r:
                    ids = [x.get("id", "") for x in json.loads(r.read()).get("data", [])]
                if b["name"] == "OpenRouter":
                    ids = [x for x in ids if x.endswith(":free") or x == "openrouter/free"]
                log(f"aicheck {b['name']}: {len(ids)} models: {', '.join(ids[:40])}")
            except Exception as e:
                log(f"aicheck {b['name']}: model list failed: {str(e)[:200]}")
            t0 = time.time()
            try:
                reply = drafter._backup(b, "Answer with one word.", "Say OK.", 400).strip()
                log(f"aicheck {b['name']}: '{reply[:20]}' in {time.time() - t0:.1f}s")
            except Exception as e:
                log(f"aicheck {b['name']}: FAILED after {time.time() - t0:.1f}s: {str(e)[:300]}")
        try:   # can a free backup see? A red square, one word back: what the picture checks fall to after Gemini
            import io
            import base64
            from PIL import Image
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), (200, 16, 46)).save(buf, "JPEG")
            for b in drafter.FREE_BACKUPS:
                models = drafter.see_models(b)
                log(f"aicheck {b['name']} pictures: {', '.join(models) or 'no free model that can see'}")
            t0 = time.time()
            seen = drafter.look_backup(base64.b64encode(buf.getvalue()).decode(), "What colour is this square? One word.")
            log(f"aicheck picture backup: {seen.strip()[:30]!r} in {time.time() - t0:.1f}s" if seen else
                "aicheck picture backup: none could look")
        except Exception as e:
            log(f"aicheck picture backup: FAILED: {str(e)[:200]}")
        try:
            reply = drafter.call_claude("Answer with one word.", "Say OK.", max_tokens=20).strip()
            msg = f"🧠 Writer check: {drafter.provider()} answered '{reply[:30]}'. " + (
                "Free writer active." if drafter.provider() == "gemini" else "Using the paid Claude key.")
            log(msg)
            if not a.dry_run:
                _notify(_esc(msg))
        except Exception as e:
            log(f"writer check failed ({drafter.provider()}): {e}")
            return 1
    if a.command == "tvclipwork":   # TV clips your computer sent (tvclip_local.py), queued by tvclip.yml
        notes = tvclip_queue_work()
        for note in notes or ["no TV clip waiting"]:
            print("::notice title=tvclipwork::" + note)
            if re.search(r" footage [\d.]+-[\d.]+s added$", note):   # only news worth a message: real video is in
                _notify("📺 " + _esc(note))
        return 0
    if a.command == "tvclipcheck":   # can this runner fetch a TV clip? (YouTube refuses many cloud servers)
        import radar
        import tvclip
        vids = (radar._load(72) or {}).get("catalog") or []
        results = [f"{v['channel']}: {tvclip.check(v['url'])}" for v in vids[:3]]
        print("::notice title=tvclipcheck::" + " | ".join(results or ["no TV clips in the radar"]))
        import tvclip_local   # the public bodies your computer prefers, known by channel id: is each id theirs?
        for cid, name in tvclip_local.PUBLIC_BODIES.items():
            try:
                xml = radar._get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}").decode("utf-8", "replace")
                title = (re.search(r"<title>([^<]*)</title>", xml) or [None, "?"])[1]
                entry = xml.split("<entry>", 1)[1] if "<entry>" in xml else ""
                newest = (re.search(r"<published>([^<]{10})", entry) or [None, "none"])[1]
                print(f"::notice title=public body::{name} ({cid}): the feed is '{title}', "
                      f"{xml.count('<entry>')} recent uploads, newest {newest}")
            except Exception as e:
                print(f"::warning title=public body::{name} ({cid}): {str(e)[:120]}")
        return 0
    if a.command == "weekly":   # Saturday: Kenya This Week, written and sent to record (Kenya on Record only)
        if brands.MAIN:
            weekly_script(dry_run=a.dry_run)
        return 0
    if a.command == "weeklywork":   # a recorded show: built and uploaded
        if brands.MAIN:
            weekly_work(dry_run=a.dry_run)
        return 0
    if a.command == "pagescheck":   # what GitHub Pages serves right now (Instagram fetches media from there)
        import sourcecheck
        base = need("PUBLIC_BASE_URL")["PUBLIC_BASE_URL"].rstrip("/")
        for rel in ("", "privacy.html", "docs/privacy.html", "exports/2026-W45/2026-w45-hot-1107m.mp4",
                    "exports/2026-W45/2026-w45-hot-1108.mp4", "exports/2026-W45/2026-w45-hot-1108-r4.mp4",
                    "exports/2026-W45/2026-w45-hot-1108-r4.jpg", "exports/2026-W44/2026-w44-hot-1101.jpg"):
            r = sourcecheck.check(f"{base}/{rel}", "")
            print(f"::notice::pages /{rel} -> {r.get('status')} {r.get('bytes', '')} {r.get('error', '')[:80]} {r.get('final', '')[:90]}")
        return 0
    if a.command == "stats":   # where the brand stands on every platform (reads only)
        platform_stats()
        return 0
    if a.command == "growth":   # the weekly growth note, now (it is sent by itself on Mondays)
        if not growth_note(force=True):
            print("::warning title=growth::not enough stats yet")
        return 0
    if a.command == "editcheck":   # the outlet-graphic check on the lead photos of our newest posts
        return 0 if edit_check() else 1
    if a.command == "labcheck":   # the street brand's sources, read from the runner
        import sourcecheck
        for line in sourcecheck.lab(os.environ.get("YOUTUBE_API_KEY", "").strip()):
            print(line)
        return 0
    if a.command == "sourcecheck":   # can this runner read the official pages the brands are built on?
        import sourcecheck
        for line in sourcecheck.run():
            print(f"::notice::{line}")
        for url in ("https://www.centralbank.go.ke/rates/forex-exchange-rates/", "https://www.centralbank.go.ke/securities/treasury-bills/",
                    "https://www.centralbank.go.ke/rates/central-bank-rate/", "https://www.centralbank.go.ke/inflation-rates/"):
            try:   # the tables as text, to build the money brand's readers against the real pages
                print(f"== {url}\n" + "\n".join(sourcecheck.tables(url)))
            except Exception as e:
                print(f"== {url}: {e}")
        return 0
    if a.command == "musicfetch":   # licensed instrumental tracks into content/music (see musiclib.py)
        import musiclib
        got = musiclib.fetch(replace=a.replace)
        print(f"::notice title=musicfetch::added {len(got['added'])}, kept {got['kept']}: " + "; ".join(got["added"])[:2000]
              + (f" | errors: {'; '.join(got['errors'])[:800]}" if got["errors"] else "") + f" | piece keys: {got['sample_keys']}")
        if not got["added"] and not got["kept"]:
            print("::error title=musicfetch::no track was added")
            return 1
        return 0
    if a.command == "metacheck" and not meta_check(dry_run=a.dry_run):
        return 1   # a failed check shows on the run page too, with the reason
    if a.command == "youtubecheck":
        import youtube
        if not youtube.ready():
            print("::error title=youtubecheck::One or more of YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN is missing")
            return 1
        try:
            name = youtube.check()
        except RuntimeError as e:
            print(f"::error title=youtubecheck::{e}")
            return 1
        print(f"::notice title=youtubecheck::Signed in to YouTube channel: {name}")
        if not a.dry_run:
            _notify(f"▶️ YouTube is connected: {_esc(name)}. Shorts will upload with approved Reels.")
    if a.command == "tiktokcheck":
        import tiktok
        if not tiktok.ready():
            print("::error title=tiktokcheck::One or more of TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, TIKTOK_REFRESH_TOKEN is missing")
            return 1
        try:
            name = tiktok.check()
        except RuntimeError as e:
            print(f"::error title=tiktokcheck::{e}")
            return 1
        print(f"::notice title=tiktokcheck::Signed in to TikTok account: {name}")
        if not a.dry_run:
            _notify(f"🎵 TikTok is connected: {_esc(name)}.")
    if a.command == "tiktoksend":   # posts the most recent published Reel to TikTok once (testing and the review demo)
        latest = None
        for f in sorted(WEEKS.glob("*.json")):
            wk = json.loads(f.read_text(encoding="utf-8"))
            for p in wk["posts"]:
                if p.get("reel") and p.get("status") == "published" and (EXPORTS / wk["collection"] / f"{p['id']}.mp4").exists():
                    if latest is None or str(p.get("published_at")) > str(latest[1].get("published_at")):
                        latest = (wk["collection"], p)
        if latest is None:
            print("::error title=tiktoksend::No published Reel with a video file was found")
            return 1
        public = _tiktok_post(*latest)
        print(f"::notice title=tiktoksend::{latest[1]['id']} sent; public={public}; tt_id={latest[1].get('tt_id')}; status={latest[1].get('tt_status')}")
        if not latest[1].get("tt_id"):
            print(f"::error title=tiktoksend::{latest[1].get('tt_error') or 'no upload id and no error'}")
            return 1
    if a.command == "ccfind":
        send_cc_candidates(a.week or current_week_label(ahead=0), dry_run=a.dry_run)
    if a.command == "showcase":
        if showcase(a.week or current_week_label(ahead=0), dry_run=a.dry_run):
            send_preview(dry_run=a.dry_run)
    if a.command == "preview":
        send_preview(dry_run=a.dry_run)
    if a.command == "reels":
        send_reels(a.week or current_week_label(ahead=0), dry_run=a.dry_run)
    if a.command == "markcheck":   # flags, logos and The World Is Building's feeds, read live; posts nothing
        import marks
        import material
        import tempfile
        out = Path(tempfile.mkdtemp(prefix="markcheck-"))   # looked at in the run, never committed
        samples = (("flags-indonesia", "flags", "Indonesia and Kenya opened talks for a new trade pact in Nairobi."),
                   ("flags-us", "flags", "The US and Kenya signed a new trade deal."),
                   ("flags-drc-turkey", "flags", "DR Congo and Türkiye joined the talks in Nairobi."),
                   ("logo-kra", "logo", "KRA will audit every M-Pesa till."),
                   ("logo-safaricom", "logo", "Safaricom cut data prices."),
                   ("logo-iebc", "logo", "IEBC opened voter registration."),
                   ("logo-microsoft", "logo", "Microsoft will build a data centre in Abu Dhabi."))
        for name, which, line in samples:
            try:
                got = (marks.flags if which == "flags" else marks.logo)({"id": name, "line": line})
            except Exception as e:
                got = None
                log(f"markcheck {name}: failed: {e}")
            if got:
                (out / f"{name}.jpg").write_bytes(got[0])
                log(f"markcheck {name}: {got[1].get('credit')} ({got[1].get('url')})")
            else:
                log(f"markcheck {name}: nothing")
        items = material._future_feeds()
        fit = [x for x in items if material._fits("future", x["title"])]
        log(f"markcheck feeds: {len(items)} reports from newsrooms, {len(fit)} fit The World Is Building")
        for x in fit[:6]:
            k = material.kenya_side(x["title"])
            log(f"  [{x['outlet']}] {x['title'][:110]} | Kenya side: "
                + (f"[{k['outlet']}] {k['title'][:90]} ({k['published']})" if k else "none"))
        return 0
    if a.command == "photocheck":   # searches this week's photo queries again and explains each result (state/photos.log)
        import photos
        wk = a.week or current_week_label(ahead=0)
        posts = [dict(p) for p in load_week(wk)["posts"] if p.get("photo_query")]
        photos.attach(posts, EXPORTS / "_photocheck" / "photos")
        found = sum(1 for p in posts if p.get("photo_file"))
        log(f"photocheck {wk}: {found}/{len(posts)} found a photo (details in state/photos.log)")
        import radar
        import videos
        reels = [p for p in posts if is_reel(p)]
        videos.attach(reels, EXPORTS / "_photocheck")
        for p in posts:
            clip = radar.clip_for(p) if (p["template"] in CLIP_TEMPLATES or p.get("hot")) else None
            photos._note(f"  TV clip for {p['id']}: {clip['channel'] + ': ' + clip['title'] if clip else 'none matched'}")
            if p.get("video_file"):
                photos._note(f"  footage for {p['id']}: {p['video_credit']} ({p.get('video_source', '')})")
        (STATE / "photos.log").write_text("\n".join(photos.NOTES[-400:]) + "\n", encoding="utf-8")
        log(f"photocheck {wk}: footage for {sum(1 for p in reels if p.get('video_file'))}/{len(reels)} Reels")
        if os.environ.get("TELEGRAM_CHAT_ID") and not a.dry_run:   # the clips go to you as samples, never into the public repo
            for p in reels:
                if p.get("video_file") and Path(p["video_file"]).exists():
                    tg("sendVideo", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "parse_mode": "HTML", "supports_streaming": "true",
                                     "caption": ("🧪 <b>SAMPLE footage, nothing is posted</b>\n" f"For: {_esc(p['id'])}\n{_esc(p.get('video_credit', ''))}\n"
                                                 f"{_esc(p.get('video_source', ''))}")[:1000]}, {"video": Path(p["video_file"])})
    if a.command == "tick" and not a.dry_run:
        prune()
    if a.command == "status":
        status(label)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
