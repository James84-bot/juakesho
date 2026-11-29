"""
photos.py — real photos for posts that need them, safely licensed and on-brand.

Sources, in order:
  1. Your own photos: put them in automation/content/photos/ and set  "photo": "own:matatu-stage.jpg"
     (most authentic; you own the rights).
  2. For the writer's  "photo_query":
     - Wikimedia Commons: real Kenyan places and scenes, free, no key. Only CC0 / public domain / CC BY
       (credited on the image); share-alike, non-commercial and no-derivatives licences are skipped.
     - Openverse: Flickr and other open collections (lots of real Kenyan street, market and protest photos),
       free, no key. Same licence rule: CC0 / public domain / CC BY only, credited.
     - Pexels: free for commercial use (we credit anyway). Needs PEXELS_API_KEY (free at pexels.com/api).
     Kenyan queries (Nairobi, matatu, M-Pesa...) try Commons, then Openverse, then Pexels; others the reverse.
  3. Still nothing on a Kenyan civic post: a real symbolic Kenyan photo (Parliament, the flag, Nairobi's CBD),
     so a political post never goes out as plain type.

Rules (enforced in guard.py): scenes, places and objects; no faces on critical posts; a photo never stands in
for a real person or project we're talking about. On civic posts the design is labelled "illustrative photo".
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
NOTES: list[str] = []   # what each search found and why photos were passed over (saved to state/photos.log)


def _accused(post: dict) -> bool:
    """True when the post carries an allegation: no face of a person is ever fetched for it (guard.accusation_problems)."""
    import guard
    return bool(guard.CRIME_WORDS.search(guard._all_text(post)))


def news_photos_ok() -> bool:
    """Other newsrooms' photos are used only when content/policy.json says "news_photos": true. Off by default: the
    outlet owns the picture, and a monetised account is not a safe place to lean on a fair-dealing argument."""
    try:
        return bool(json.loads((Path(__file__).with_name("content") / "policy.json").read_text(encoding="utf-8")).get("news_photos"))
    except (OSError, ValueError):
        return False


PERMISSIONS = brands.CONTENT / "permissions.json"
APPROVED = brands.CONTENT / "approved"


def _grant_problem(g: dict) -> str | None:
    """Why a recorded permission is not usable. Nothing is assumed: a grant counts only with the grantor's name, the
    credit they asked for, a dated written record of the permission, and photos that exist on disk."""
    if not str(g.get("grantor") or "").strip():
        return "no grantor"
    if len(str(g.get("credit") or "").strip()) < 6:
        return "no credit line"
    if len(str(g.get("evidence") or "").strip()) < 12:
        return "no written record of the permission (say where the reply is kept)"
    try:
        dt.date.fromisoformat(str(g.get("granted_on") or ""))
    except ValueError:
        return "granted_on is not a date (YYYY-MM-DD)"
    exp = str(g.get("expires") or "").strip()
    if exp:
        try:
            if dt.date.fromisoformat(exp) < dt.date.today():
                return f"permission expired on {exp}"
        except ValueError:
            return "expires is not a date (YYYY-MM-DD)"
    if not isinstance(g.get("photos"), list) or not g["photos"]:
        return "no photos listed"
    return None


def grants() -> list[dict]:
    """The permissions on record (content/permissions.json); unusable ones are skipped and the reason logged."""
    try:
        raw = json.loads(PERMISSIONS.read_text(encoding="utf-8")).get("grants", [])
    except (OSError, ValueError):
        return []
    good = []
    for g in raw if isinstance(raw, list) else []:
        why = _grant_problem(g) if isinstance(g, dict) else "not an object"
        if why:
            _note(f"  permission from {g.get('grantor', '?') if isinstance(g, dict) else '?'} not used: {why}")
        else:
            good.append(g)
    return good


def approved_photo(post: dict) -> tuple[bytes, dict] | None:
    """A photo of the named person from a source that gave written permission (see grants()). Used only for a post
    about a named person that carries no allegation; the credit is the one the grantor asked for."""
    name = full_name(str(post.get("who", ""))).lower()
    if not name or _accused(post):
        return None
    found = []
    for g in grants():
        for ph in g["photos"]:
            f = APPROVED / Path(str(ph.get("file", ""))).name
            if str(ph.get("person", "")).strip().lower() == name and f.is_file():
                found.append((str(ph.get("taken") or ""), f, g))
    if not found:
        return None
    _, f, g = max(found, key=lambda t: t[0])   # newest photo first
    _note(f"  approved photo for {post.get('id')}: {f.name} ({g['grantor']})")
    return f.read_bytes(), {"credit": str(g["credit"]).strip(), "url": "", "kind": "approved"}


def _note(msg: str) -> None:
    print(msg)
    NOTES.append(msg.strip())
OWN = brands.CONTENT / "photos"
API = "https://api.pexels.com/v1/search"
COMMONS = "https://commons.wikimedia.org/w/api.php"
OPENVERSE = "https://api.openverse.org/v1/images/"
# Symbolic backgrounds: when a post's own search finds nothing, a real photo of the object or place that stands for its
# topic, picked by the words in the post. Never people. The last resort for any civic post is Parliament or the flag.
SYMBOLS = [
    (r"\b(power|electricity|kplc|tokens?|blackouts?)\b", ["power lines Kenya", "electricity pylon Kenya"]),
    # fuel before money: a fuel post shows a pump, never banknotes (8 Nov: "why use money as background")
    (r"\b(fuel|petrol|diesel|kerosene|pump prices?|epra)\b", ["petrol station Kenya", "fuel pump Kenya"]),
    (r"\b(tax|budget|treasury|levy|debt|loan|billion|shilling|revenue|kra|money|funds?|bills?)\b|\bsh ?[\d.,]+ ?(bn|m)?\b|\d(bn|m)\b",
     ["Kenyan shilling banknotes", "Central Bank of Kenya"]),
    (r"\b(court|judge|judiciary|ruling|petition|case)\b", ["Supreme Court of Kenya", "Milimani Law Courts"]),
    (r"\b(iebc|election|vote|voters?|ballot|2027|polling)\b", ["ballot box Kenya", "Kenya election"]),
    (r"\b(hospital|health|shif|sha|doctors?|nurses?|clinic)\b", ["hospital ward Kenya", "Kenyatta National Hospital"]),
    (r"\b(school|students?|university|helb|lecturers?|teachers?|exam)\b", ["classroom Kenya", "University of Nairobi"]),
    (r"\b(road|bridge|project|stalled|construction|housing)\b", ["road construction Kenya", "construction site Nairobi"]),
    (r"\b(police|abduct\w*|killed|teargas|protest\w*)\b", ["Flag of Kenya", "Kenya police vehicle"]),
    (r"\b(land|title)\b", ["title deed Kenya", "farmland Kenya"]),
    (r"\b(farm\w*|maize|tea|coffee|fertili[sz]er)\b", ["maize farm Kenya", "tea plantation Kenya"]),
    (r"\b(mp|mps|parliament|bill|senate|law)\b", ["Kenya National Assembly", "Parliament Buildings Nairobi"]),
]
CIVIC_FALLBACK = ["Parliament Buildings Nairobi", "Kenya National Assembly", "Flag of Kenya", "Nairobi Central Business District"]


def symbols_for(post: dict) -> list[str]:
    """Symbolic searches for this post's topic, most specific first."""
    text = " ".join(str(v) for k, v in post.items() if isinstance(v, str) and k not in {"id", "source", "photo_query"}).lower()
    out = []
    for rx, queries in SYMBOLS:
        if re.search(rx, text):
            out += [q for q in queries if q not in out]
    if "fuel pump Kenya" in out:   # a fuel story is pumps and stations, never banknotes
        out = [q for q in out if q not in {"Kenyan shilling banknotes", "Central Bank of Kenya"}]
    return out[:4]
CIVIC_TEMPLATES = {"sauti", "promise", "kumbuka", "scorecard", "straight", "money", "decode", "usiibiwe", "spotlight"}
# Licences that allow a credited photo inside our design, commercial use included. CC BY-SA is allowed: the post
# that uses it is shared under the same licence, which suits us (we want it shared). NC and ND never.
OK_LICENCES = re.compile(r"^(cc0|public domain|pd\b|cc[ -]by(-sa)?[ -]\d(\.\d)?)", re.I)
UA = "JuaKesho/1.0 (https://github.com/James84-bot/juakesho)"   # Wikimedia asks every bot to identify itself
_LAST: dict[str, float] = {}
_SEEN: dict[str, bytes] = {}


def _get(url: str, headers: dict | None = None, timeout: int = 30) -> bytes:
    """Polite fetch: identifies us, paces calls to each host, retries when rate-limited, and remembers search
    results for the run (the same query is often asked for two posts)."""
    host = urllib.parse.urlsplit(url).netloc
    api = "api.php" in url or "api.openverse" in host
    if api and url in _SEEN:
        return _SEEN[url]
    for attempt in range(4):
        wait = 1.0 - (time.monotonic() - _LAST.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _LAST[host] = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if api:
                _SEEN[url] = data
            return data
        except urllib.error.HTTPError as e:
            if e.code not in {429, 503} or attempt == 3:
                raise
            retry = e.headers.get("Retry-After", "") if e.headers else ""
            time.sleep(min(float(retry), 30) if retry.replace(".", "", 1).isdigit() else 4 * 2 ** attempt)
    raise RuntimeError("unreachable")


LOCAL = re.compile(r"\b(kenya|kenyan|nairobi|mombasa|kisumu|nakuru|eldoret|matatu|m-?pesa|shilling|boda|kibera|"
                   r"mathare|africa|african|swahili|maasai|safaricom|parliament|state house)\b", re.I)


def _cached(out_dir: Path, pid: str) -> dict | None:
    target, meta = out_dir / f"{pid}-photo.jpg", out_dir / f"{pid}-photo.json"
    if target.exists() and meta.exists():   # already fetched this week: stay stable across re-renders
        return {**json.loads(meta.read_text(encoding="utf-8")), "file": str(target)}
    return None


MORE_PHOTOS = 2   # besides the lead photo: a Reel of 4-5 lines shows up to three different pictures


def _speaker_line(p: dict, lead: dict, lead_who: str, out_dir: Path) -> None:
    """A Reel line that gives someone's words shows that person: the lead picture when it is of them, else a
    picture of them added for that line (`speaker_shot` = [line, picture], read by render.py)."""
    p.pop("speaker_shot", None)
    if not (p.get("template") == "reel" or p.get("reel")) or p.get("person_file"):   # a news post is a sauti Reel
        return
    name, qi = quoted_speaker(p)
    if not name or qi < 0:
        return
    if name == lead_who and lead.get("kind") in SHOWS_PERSON:
        p["speaker_shot"] = [qi, 0]
        return
    face = speaker_photo(p, name, out_dir)
    if not face:
        return
    p["extra_photos"] = list(p.get("extra_photos") or []) + [face["file"]]
    k = len(p["extra_photos"])   # its place among the pictures: the lead is 0, then the extra ones in order
    info = list(p.get("shot_info") or [{"credit": lead.get("credit", ""), "title": lead.get("title", "")}])
    info += [{}] * (k - len(info))
    p["shot_info"] = info[:k] + [{"credit": face.get("credit", ""), "title": "", "speaker": name}]
    p["photo_credit"] = " · ".join(dict.fromkeys([x for x in (p.get("photo_credit"), face.get("credit")) if x]))
    p["speaker_shot"] = [qi, k]


def extra_photos(post: dict, lead: dict, out_dir: Path) -> list[dict]:
    """Other newsrooms' photos of the same story, for a news Reel whose lead photo is one. Cached like the lead
    photo, so a re-render shows the same pictures. Never raises; [] when there are none."""
    if lead.get("kind") not in {"posted", "topic"} or not post.get("beats") or not news_photos_ok():
        return []
    cached = [f for f in (out_dir / f"{post['id']}-photo-{k}.json" for k in range(2, 2 + MORE_PHOTOS)) if f.exists()]
    if cached:
        return [{**json.loads(f.read_text(encoding="utf-8")), "file": str(f.with_suffix(".jpg"))}
                for f in cached if f.with_suffix(".jpg").exists()]
    try:
        import posted
        lead_file = Path(str(lead.get("file") or ""))
        lead_bytes = lead_file.read_bytes() if lead_file.is_file() else None
        got = posted.find_more(post, [lead.get("url", "")], MORE_PHOTOS, lead=lead_bytes) \
            if lead.get("kind") == "posted" else []
        world = isinstance(post.get("material"), dict) and post["material"].get("kind") == "future"
        if len(got) < MORE_PHOTOS and not world:   # not enough of the story itself: the same subject from other reports
            # (never on The World Is Building: a Kenyan report's picture is not the world story's subject)
            got += posted.find_topic(post, MORE_PHOTOS - len(got), [lead.get("url", "")] + [g[1].get("url", "") for g in got],
                                     [b for b in [lead_bytes] + [g[0] for g in got] if b])
    except Exception as e:
        _note(f"  more photos failed for {post.get('id')}: {e}")
        return []
    return [_save(out_dir, f"{post['id']}", data, info, suffix=f"-photo-{k}") for k, (data, info) in enumerate(got, 2)]


def _save(out_dir: Path, pid: str, data: bytes, info: dict, suffix: str = "-photo") -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    target, meta = out_dir / f"{pid}{suffix}.jpg", out_dir / f"{pid}{suffix}.json"
    target.write_bytes(data)
    meta.write_text(json.dumps(info), encoding="utf-8")
    return {**info, "file": str(target)}


def pexels(query: str, pid: str) -> tuple[bytes, dict] | None:
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not key:
        return None
    q = urllib.parse.urlencode({"query": query, "orientation": "portrait", "per_page": 12, "size": "large"})
    found = json.loads(_get(f"{API}?{q}", {"Authorization": key})).get("photos", [])
    if not found:
        return None
    good = [(f["src"].get("large2x") or f["src"]["original"],
             {"credit": f"Photo: {f.get('photographer', 'Pexels')} / Pexels", "url": f.get("url", "")}) for f in found]
    return _pick(good, pid)


def openverse(query: str, pid: str) -> tuple[bytes, dict] | None:
    """A real photo from Openverse (Flickr and other open collections): CC0, public domain mark or CC BY only."""
    place = _place(query)
    for q in _query_ladder(query):
        got = _openverse_once(q, pid, place, query)
        if got:
            return got
    return None


def _openverse_once(query: str, pid: str, place: str | None = None, full: str | None = None) -> tuple[bytes, dict] | None:
    place = _place(query) if place is None else place
    q = urllib.parse.urlencode({"q": query, "license": "cc0,pdm,by", "size": "large", "mature": "false",
                                "page_size": 20})
    results = json.loads(_get(f"{OPENVERSE}?{q}", {"User-Agent": UA})).get("results", [])
    good, why = [], {"size": 0, "licence": 0, "place": 0, "subject": 0}
    for r in results:
        if r.get("license") not in {"cc0", "pdm", "by"}:
            why["licence"] += 1
            continue
        if (r.get("width") or 0) and ((r.get("width") or 0) < 1000 or (r.get("height") or 0) < 700):
            why["size"] += 1
            continue
        about = " ".join([r.get("title") or "", " ".join(t.get("name", "") for t in r.get("tags") or [])]).lower()
        if place and place.lower() not in about and "kenya" not in about:   # same place rule as Commons
            why["place"] += 1
            continue
        if UNFIT.search(about):
            continue
        if not _relevant(about, full or query):
            why["subject"] += 1
            continue
        lic = {"cc0": "CC0", "pdm": "public domain", "by": f"CC BY {r.get('license_version') or ''}".strip()}[r["license"]]
        who = (r.get("creator") or "unknown").strip()[:50]
        good.append((r["url"], {"credit": f"Photo: {who} / {(r.get('source') or 'Openverse').title()}, {lic}",
                                "url": r.get("foreign_landing_url") or ""}))
    _note(f"  openverse '{query}' for {pid}: {len(results)} found, {len(good)} usable, dropped {why}")
    return _pick(good, pid)


def commons_newest(query: str, pid: str) -> tuple[bytes, dict] | None:
    return commons(query, pid, newest=True)


def _licence_ok(lic: str) -> bool:
    low = f" {lic.lower()} "
    return bool(OK_LICENCES.match(lic)) and not re.search(r"[\s-](nc|nd)[\s-]", low)


STOP = {"and", "with", "on", "in", "the", "a", "an", "of", "at", "for", "to", "from", "by", "their", "his", "her",
        "our", "your", "showing", "using", "holding", "office", "desk", "photo", "image", "close", "up", "view"}


def _query_ladder(query: str) -> list[str]:
    """Commons search matches every word, so long writer queries often find nothing: try shorter versions too."""
    words = [w for w in re.findall(r"[A-Za-z][\w-]+", query) if w.lower() not in STOP]
    place = next((w for w in words if LOCAL.search(w)), "")
    core = [w for w in words if w != place]
    # never shorter than two content words: a lone "Kenya" or "hands" finds a photo that says nothing
    ladder = [query, " ".join(core[:3] + ([place] if place else [])), " ".join(core[:2]) if len(core) >= 2 else ""]
    out = []
    for q in ladder:
        q = q.strip()
        if q and q.lower() not in {x.lower() for x in out}:
            out.append(q)
    return out


def _core(query: str) -> list[str]:
    """The words that say what the photo is OF (not where): at least one must appear in the photo's own metadata."""
    return [w.lower() for w in re.findall(r"[A-Za-z][\w-]+", query)
            if w.lower() not in STOP and len(w) > 3 and not LOCAL.fullmatch(w)]


def _relevant(about: str, query: str) -> bool:
    core = _core(query)
    return not core or any(w[:5] in about for w in core)   # 5-letter stems: "student" ~ "students"


FACE_MODEL = HERE / "content" / "models" / "face_detection_yunet_2023mar.onnx"
FACE_MAX = 0.09   # a face wider than 9% of the photo is "prominent"


def faces_ok(data: bytes, max_share: float | None = None) -> bool:
    """False when a person's face is prominent. A stranger's face never stands in for a story we tell
    (that's how a random person ends up 'the corrupt official'). Crowds and small figures are fine.
    Uses OpenCV's YuNet detector; a false alarm only costs us the next photo in line."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        _note("  face check skipped: opencv not installed")
        return True
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return False
    h, w = img.shape[:2]
    img = cv2.resize(img, (900, max(1, int(h * 900 / max(w, 1)))))
    det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (img.shape[1], img.shape[0]), 0.75)
    _, faces = det.detect(img)
    limit = FACE_MAX if max_share is None else max_share
    return faces is None or not any(f[2] >= limit * img.shape[1] for f in faces)


def _pick(good: list[tuple[str, dict]], pid: str, tries: int = 4) -> tuple[bytes, dict] | None:
    if not good:
        return None
    start = zlib.crc32(pid.encode()) % min(4, len(good))
    for url, meta in (good[start:] + good[:start])[:tries]:
        data = _get(url)
        if faces_ok(data):
            return data, meta
        _note(f"  photo skipped for {pid}: a face fills the frame ({meta.get('url') or url})")
    return None


# A stand-in photo must not show people with power, diplomacy or armed forces: "Secretary Rubio meets Kenyan
# President" once illustrated county pensions, and a US Air Force drone photo a breastfeeding bill.
UNFIT = re.compile(r"\b(air force|army|navy|marines?|soldiers?|military|troops?|embassy|ambassador|secretary of state|"
                   r"state department|department of state|meets?|meeting|summit|delegation|visits?|president|"
                   r"prime minister|minister|cabinet|official portrait|signing|ceremony|handshake|unmanned|aircraft|drone)\b",
                   re.I)


def _place(query: str) -> str:
    m = LOCAL.search(query)
    return m.group(0) if m and m.group(0).lower() not in {"africa", "african"} else ""


def commons(query: str, pid: str, newest: bool = False) -> tuple[bytes, dict] | None:
    """A real photo from Wikimedia Commons that we may use in a design with a credit (CC0 / PD / CC BY).
    The place and the subject come from the FULL query: a shorter retry ("university campus") must still be a
    Kenyan photo of that subject."""
    place = _place(query)
    for q in _query_ladder(query):
        got = _commons_once(q, pid, place, query, newest)
        if got:
            return got
    return None


def _commons_once(query: str, pid: str, place: str | None = None, full: str | None = None,
                   newest: bool = False) -> tuple[bytes, dict] | None:
    place = _place(query) if place is None else place
    params = {"action": "query", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
              "gsrnamespace": 6, "gsrlimit": 25, "prop": "imageinfo",
              "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1600, "format": "json"}
    if newest:   # a breaking story: the most recent uploads first (Kenyan photographers upload protests within days)
        params["gsrsort"] = "create_timestamp_desc"
    q = urllib.parse.urlencode(params)
    pages = json.loads(_get(f"{COMMONS}?{q}")).get("query", {}).get("pages", {})
    good, why = [], {"size": 0, "licence": 0, "place": 0, "subject": 0}
    for page in sorted(pages.values(), key=lambda p: p.get("index", 0)):
        info = (page.get("imageinfo") or [{}])[0]
        md = info.get("extmetadata", {})
        lic = re.sub(r"<[^>]+>", "", md.get("LicenseShortName", {}).get("value", "")).strip()
        if info.get("mime") not in {"image/jpeg", "image/png"} or info.get("width", 0) < 1000 or info.get("height", 0) < 700:
            why["size"] += 1
            continue
        if not _licence_ok(lic):
            why["licence"] += 1
            continue
        # A Kenyan story never gets a photo from somewhere else: when the search names a place, the photo's own
        # title, description or categories must name it too (or Kenya)
        about = " ".join([page.get("title", ""), md.get("ImageDescription", {}).get("value", ""),
                          md.get("Categories", {}).get("value", "")]).lower()
        if place and place.lower() not in about and "kenya" not in about:
            why["place"] += 1
            continue
        if UNFIT.search(about):   # a stock photo never shows officials, diplomats or soldiers: it would speak for a story
            why["unfit"] = why.get("unfit", 0) + 1
            continue
        if not _relevant(about, full or query):   # "Kenya" alone isn't enough: it must be a photo OF the subject
            why["subject"] += 1
            continue
        artist = html.unescape(re.sub(r"<[^>]+>", "", md.get("Artist", {}).get("value", "unknown"))).strip()[:50]
        good.append((info.get("thumburl") or info["url"], {"credit": f"Photo: {artist} / Wikimedia Commons, {lic}",
                                                         "url": info.get("descriptionurl", "")}))
    _note(f"  commons '{query}' for {pid}: {len(pages)} found, {len(good)} usable, dropped {why}")
    return _pick(good, pid)


EVENT_DAYS_BEFORE, EVENT_DAYS_AFTER = 4, 1   # a photo taken/uploaded in this window around the post counts as "of the day"


TITLES = {"president", "deputy", "senator", "governor", "speaker", "minister", "cabinet", "secretary", "chief",
          "justice", "hon", "honourable", "dr", "prof", "mp", "mca", "cs", "ps", "cj", "dp", "former", "the", "leader",
          "commissioner", "chairperson", "chair", "chairman", "nominated", "woman", "rep", "member", "principal"}
INSTITUTION = re.compile(r"^(kenya\w*|nairobi|national|county|assembly|senate|parliament|committee|commission|bureau|"
                         r"bank|ministry|authority|kwanza|azimio|iebc|government|office|department|house|state|court|"
                         r"police|service|board|council|agency|fund|treasury|registration|public|debt|privatisation|"
                         r"central|youth|charter|manifesto|energy|interior|health|education|finance|opposition|"
                         r"united|democratic|party|movement|alliance|coalition|republic|east|africa|african|"
                         r"constitution|act|bill|report|annual|statistical|bulletin|development|management|urban|"
                         r"housing|roads?|transport|infrastructure|sports|power|lighting|company|limited|corporation|"
                         r"directorate|division|revenue|market|bridge|stadium|leaders?|political|politicians?|"
                         r"officials?|residents?|traders?|students?|farmers?|members?|kenyans?|workers?|teachers?|"
                         r"doctors?|nurses?|lawmakers?|mps|mcas|governors?|senators?|citizens?|voters?|youths?|"
                         r"bench|technical|teams?|squads?|clubs?|federation|league|coach(es)?|players?|fans?|"
                         r"delegates?|executive|stars|starlets|association|academy|union|units?|integrity|"
                         r"athletics|tribunal|appeals|water|city|world|anti|doping|olympics?|institute|university|"
                         r"college|schools?|hospital|foundation|network|group|holdings|plc|ltd|airways|airlines|"
                         r"railways?|pipeline|ports?|sacco|cooperative|society|trust|programme|program|project|"
                         r"initiative|centre|center|marathon|championships?|cup|games|tournament)$", re.I)


def _surname(who: str) -> str:
    """The surname of the PERSON in `who` ('Energy CS Opiyo Wandayi' -> 'wandayi'); '' when `who` is an
    institution ('National Assembly Public Debt Committee') or names nobody."""
    # 'McCarthy', "O'Neill" are names too (23 Nov: Benni McCarthy had no surname, so no picture of him was looked for)
    words = re.findall(r"[A-Z](?:[a-z]|['’][A-Z])[A-Za-z'’-]+", who or "")
    names = [w for w in words if w.lower() not in TITLES and not INSTITUTION.match(w)]
    # a person is at least a first name and a surname next to each other in the text
    pairs = [last for first, last in zip(names, names[1:]) if re.search(rf"\b{first}\s+{last}\b", who)]
    return pairs[-1].lower() if pairs else ""


def _event_window(post: dict) -> tuple[dt.datetime, dt.datetime]:
    try:
        day = dt.datetime.fromisoformat(post["publish_at"]).astimezone(dt.timezone.utc)
    except (KeyError, ValueError):
        day = dt.datetime.now(dt.timezone.utc)
    start = min(day, dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=EVENT_DAYS_BEFORE)   # story precedes the slot
    return start, day + dt.timedelta(days=EVENT_DAYS_AFTER)


def _when_taken(info: dict) -> dt.datetime | None:
    md = info.get("extmetadata", {})
    raw = re.sub(r"<[^>]+>", "", md.get("DateTimeOriginal", {}).get("value", "")).strip()
    m = re.match(r"(\d{4})[-:](\d{2})[-:](\d{2})", raw)
    if m:
        return dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 12, tzinfo=dt.timezone.utc)
    ts = info.get("timestamp")   # upload time: a fresh upload of an older photo still fails the window below
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def event_photo(post: dict) -> tuple[bytes, dict] | None:
    """A licensed photo OF the story, taken in the days around it (Wikimedia Commons, newest first).
    A named public figure may be in it (their name must be in the photo's own description); anyone else's
    face still may not fill the frame."""
    query = (post.get("event_query") or "").strip()
    if not query:
        return None
    start, end = _event_window(post)
    surname = _surname(str(post.get("who", "")))
    for q in _query_ladder(query):
        params = {"action": "query", "generator": "search", "gsrsearch": f"{q} filetype:bitmap", "gsrnamespace": 6,
                  "gsrlimit": 30, "gsrsort": "create_timestamp_desc", "prop": "imageinfo",
                  "iiprop": "url|extmetadata|size|mime|timestamp", "iiurlwidth": 1600, "format": "json"}
        pages = json.loads(_get(f"{COMMONS}?{urllib.parse.urlencode(params)}")).get("query", {}).get("pages", {})
        good, why = [], {"size": 0, "licence": 0, "date": 0, "subject": 0}
        for page in sorted(pages.values(), key=lambda p: p.get("index", 0)):
            info = (page.get("imageinfo") or [{}])[0]
            md = info.get("extmetadata", {})
            lic = re.sub(r"<[^>]+>", "", md.get("LicenseShortName", {}).get("value", "")).strip()
            if info.get("mime") not in {"image/jpeg", "image/png"} or info.get("width", 0) < 1000 or info.get("height", 0) < 700:
                why["size"] += 1
                continue
            if not _licence_ok(lic):
                why["licence"] += 1
                continue
            taken = _when_taken(info)
            if not taken or not (start <= taken <= end):
                why["date"] += 1
                continue
            about = " ".join([page.get("title", ""), md.get("ImageDescription", {}).get("value", ""),
                              md.get("Categories", {}).get("value", "")]).lower()
            if not _relevant(about, query) or ("kenya" not in about and not (surname and surname in about)):
                why["subject"] += 1
                continue
            artist = html.unescape(re.sub(r"<[^>]+>", "", md.get("Artist", {}).get("value", "unknown"))).strip()[:50]
            good.append((info.get("thumburl") or info["url"],
                         {"credit": f"Photo: {artist} / Wikimedia Commons, {lic}", "url": info.get("descriptionurl", ""),
                          "kind": "event", "named": bool(surname and surname in about)}))
        _note(f"  event '{q}' for {post['id']} ({start:%d %b}-{end:%d %b}): {len(pages)} found, {len(good)} usable, dropped {why}")
        for url, meta in good[:4]:
            data = _get(url)
            if meta.pop("named") or faces_ok(data):   # the named office holder may be the face; a stranger may not
                return data, meta
            _note(f"  event photo skipped for {post['id']}: an unnamed face fills the frame ({meta.get('url')})")
    return None


def in_colour(data: bytes) -> bool:
    """False for a black-and-white or sepia photo (mean saturation under 8%)."""
    try:
        import io
        from PIL import Image, ImageStat
        with Image.open(io.BytesIO(data)) as im:
            sat = ImageStat.Stat(im.convert("RGB").resize((160, 160)).convert("HSV")).mean[1]
        return sat >= 0.08 * 255
    except Exception:
        return True


def full_name(who: str) -> str:
    """'Energy CS Opiyo Wandayi' -> 'Opiyo Wandayi'; '' when `who` names no person."""
    surname = _surname(who)
    if not surname:
        return ""
    m = re.search(rf"\b([A-Z][a-z'-]{{2,}})\s+({re.escape(surname)})\b", who or "", re.I)
    if not m or m.group(1).lower() in TITLES:
        return ""
    sur = m.group(2) if not m.group(2).islower() else m.group(2).title()   # 'McCarthy' stays as written
    return f"{m.group(1)} {sur}"


# words that open a headline in capitals without being a person's name
NOT_NAMES = {"breaking", "update", "watch", "why", "how", "what", "who", "when", "where", "new", "big", "top", "live",
             "premier", "league", "champions", "cup", "world", "afcon", "fifa", "caf", "fkf", "olympic", "olympics",
             "harambee", "stars", "starlets", "safari", "rally", "marathon", "derby", "mashemeji", "old", "trafford",
             "stadium", "kasarani", "nyayo", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


def story_person(post: dict) -> str:
    """The person the story is about, by name: who `who` names, else a name the headline opens with. On 22 Nov the
    Bruno Fernandes Reel ("Bruno Fernandes puts new contract talks on hold") had who="Manchester United", so no
    picture of him was looked for and a goal net led it. '' when it is about no one, or about an accusation (no face
    beside an allegation)."""
    if _accused(post):
        return ""
    import teams
    name = full_name(str(post.get("who", "")))
    if name and not any(w.lower() in teams.NAME_WORDS for w in name.split()):   # 'Gor Mahia' is a club
        return name
    line = re.sub(r"[*_“”\"]", "", str(post.get("message") or (post.get("beats") or [""])[0]))
    m = re.match(r"\s*((?:[A-Z][a-zA-Z'’-]+\s+){1,2}[A-Z][a-zA-Z'’-]+)\s+[a-z]", line)
    if not m:
        return ""
    words = m.group(1).split()
    if any(w.lower().strip("'’") in TITLES or INSTITUTION.match(w.lower()) or w.lower() in NOT_NAMES
           or w.lower() in teams.NAME_WORDS for w in words):
        return ""
    return " ".join(words)


def quoted_speaker(post: dict, lookup: bool = True) -> tuple[str, int]:
    """The person whose words a line of the post gives, by full name, and that line's index: 'Treasury CS Mbadi:
    “...”' -> ('John Mbadi', 1) when the post or its reports name him so (or Wikidata knows one Kenyan figure by that
    name, with `lookup`). ('', -1) when no line quotes a person (a body, a club), or the post carries an allegation
    (no face beside an allegation). James, 23 Nov: "if we quote someone use their picture or video"."""
    import guard
    import teams
    import whosaid
    beats = [str(b) for b in post.get("beats") or []]
    i, said = next(((i, guard.quote_beat(b)) for i, b in enumerate(beats) if guard.quote_beat(b)), (-1, None))
    if not said or _accused(post):
        return "", -1
    texts = [f"{q.get('speaker', '')} {q.get('context', '')}" for q in post.get("quotes") or [] if isinstance(q, dict)]
    texts += [str(post.get(k) or "") for k in ("message", "caption", "who")] + beats
    texts += [str(x.get("title") or "") for x in post.get("source_links") or [] if isinstance(x, dict)]
    name = whosaid.full_name(said[0], texts, lookup=lookup)
    if not name or any(w.lower() in teams.NAME_WORDS for w in name.split()):
        return "", -1
    return name, i


def lead_person(post: dict) -> str:
    """The person a story's LEAD picture must show ('' = any fitting picture): the speaker when the post opens with
    their words, else its person; '' when it carries an allegation."""
    name, i = quoted_speaker(post)
    return name if i == 0 else story_person(post)


SHOWS_PERSON = {"posted", "file", "approved", "yours"}   # picture kinds checked to show the post's person


def speaker_photo(post: dict, name: str, out_dir: Path) -> dict | None:
    """A picture in which the quoted speaker can be clearly seen, for the line that gives their words: the story's
    own reports first, then the wider news of it, reports naming them, their own Instagram, Wikimedia Commons. Each
    picture is looked at against the story with them as its person (picture.fits). A file photo says so in its
    credit. Cached like the lead photo. None when no picture shows them (never a stand-in)."""
    if _accused(post):
        return None
    pid = f"{post['id']}-speaker"
    hit = _cached(out_dir, pid)
    if hit:
        return hit
    beats = [str(b) for b in post.get("beats") or []]
    qi = next((i for i, b in enumerate(beats) if __import__("guard").quote_beat(b)), -1)
    probe = {k: v for k, v in post.items() if k not in {"photo_file", "extra_photos", "shot_info", "material", "photo"}}
    # the quote line first: lead_person(probe) is then the speaker, so every picture must show them
    probe.update(id=pid, who=name, beats=([beats[qi]] + beats[:qi] + beats[qi + 1:]) if qi >= 0 else beats)
    import posted
    steps = (("the story's reports", lambda: posted.find(probe) if news_photos_ok() else None),
             ("the story in the wider news", lambda: _searched(probe)),
             ("reports naming them", lambda: posted.find_named(probe) if news_photos_ok() else None),
             ("their own posts", lambda: _their_own(probe) if news_photos_ok() else None),
             ("portrait", lambda: commons_portrait(probe)))
    for label, step in steps:
        try:
            got = step()
        except Exception as e:
            _note(f"  speaker photo ({label}) failed for {post.get('id')}: {e}")
            got = None
        if got and got[1].get("kind", "file") in SHOWS_PERSON | {"event"}:
            _note(f"  speaker photo for {post['id']}: {name} ({label})")
            return _save(out_dir, pid, got[0], {**got[1], "kind": got[1].get("kind", "file")})
    _note(f"  no picture of {name} for {post['id']}: their line keeps the story's pictures")
    return None


def commons_portrait(post: dict) -> tuple[bytes, dict] | None:
    """A licensed photo of the public figure the post is about (Wikimedia Commons, CC0 / PD / CC BY / BY-SA),
    found by their name, which must be in the file's title. Labelled "File photo": it shows the real person,
    not the day itself. Asked by the full name first, then by every name they go by ("Bien Aime Baraza": files
    are titled "Bien-Aimé Baraza ..."), each picture looked at against the story before it is used."""
    import unicodedata
    who = str(post.get("who", ""))
    name = full_name(who)
    if not name:
        return None
    surname = name.split()[-1].lower()
    words = [w for w in re.findall(r"[A-Z][A-Za-z'-]{2,}", who) if w.lower() not in TITLES and not INSTITUTION.match(w.lower())]
    asks = list(dict.fromkeys([f'"{name}"', " ".join(words)] if len(words) > 2 else [f'"{name}"']))

    def plain(t: str) -> str:
        return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    good, found = [], 0
    for ask in asks:
        params = {"action": "query", "generator": "search", "gsrsearch": f"{ask} filetype:bitmap", "gsrnamespace": 6,
                  "gsrlimit": 20, "prop": "imageinfo", "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1600,
                  "format": "json"}
        pages = json.loads(_get(f"{COMMONS}?{urllib.parse.urlencode(params)}")).get("query", {}).get("pages", {})
        found += len(pages)
        why = {"title": 0, "size": 0, "licence": 0}
        for page in sorted(pages.values(), key=lambda p: p.get("index", 0)):
            info = (page.get("imageinfo") or [{}])[0]
            md = info.get("extmetadata", {})
            lic = re.sub(r"<[^>]+>", "", md.get("LicenseShortName", {}).get("value", "")).strip()
            if not re.search(rf"\b{re.escape(surname)}\b", plain(page.get("title", ""))):   # a photo OF them
                why["title"] += 1
                if why["title"] <= 4:
                    _note(f"    not titled with '{surname}': {page.get('title', '')[:90]}")
                continue
            if info.get("mime") not in {"image/jpeg", "image/png"} or info.get("width", 0) < 800:
                why["size"] += 1
                continue
            if not _licence_ok(lic):
                why["licence"] += 1
                continue
            artist = html.unescape(re.sub(r"<[^>]+>", "", md.get("Artist", {}).get("value", "unknown"))).strip()[:50]
            good.append((info.get("thumburl") or info["url"],
                         {"credit": f"File photo: {artist} / Wikimedia Commons, {lic}",
                          "url": info.get("descriptionurl", ""), "kind": "file"}))
        _note(f"  portrait {ask} for {post.get('id')}: {len(pages)} found, {len(good)} usable so far, dropped {why}")
        if good:
            break
    import picture
    import posted
    for url, meta in good[:3]:
        data = _get(url)
        fit = picture.fits(data, posted.story_line(post), person=lead_person(post))
        if fit == "" or fit is None:   # Commons titles are reliable: an unseen portrait of the person is used
            return data, meta
        _note(f"    portrait not used: {fit}")
    return None


def _their_own(post: dict) -> tuple[bytes, dict] | None:
    """A photo the post's person posted on their own public Instagram (socialpics.py), when the news has none."""
    who = str(post.get("who", ""))
    if not full_name(who):
        return None
    import posted
    import socialpics
    words = [w for w in re.findall(r"[A-Z][A-Za-z'-]{2,}", who) if w.lower() not in TITLES and not INSTITUTION.match(w.lower())]
    pages = []
    # the reports of this story, ours and the wider news, for the username they link to or embed
    links = [item["link"] for _, item in posted._ranked(post)[:3]] + [x["link"] for x in posted.event_reports(post)[:4]]
    for link in dict.fromkeys(links):
        try:
            pages.append(posted._get(link).decode("utf-8", "replace"))
        except Exception as e:
            _note(f"  own posts for {post.get('id')}: a report not read ({str(e)[:80]})")
    return socialpics.their_photo(post, [" ".join(words), full_name(who)], posted.story_line(post), _get, pages=pages,
                                  known=posted.terms_for(post)[0])


def _searched(post: dict) -> tuple[bytes, dict] | None:
    """The story's photo from any newsroom, found by searching the news (posted.search_event)."""
    if not news_photos_ok():
        return None
    try:
        import posted
        return posted.search_event(post)
    except Exception as e:
        _note(f"  news search failed for {post.get('id')}: {e}")
        return None


def _mark(post: dict, which: str) -> tuple[bytes, dict] | None:
    """The flags of the countries the story is about, or the logo of the body it is about (marks.py): when no photo
    of the story fits, a picture that is surely about it rather than one that may be about something else."""
    try:
        import marks
        return marks.flags(post) if which == "flags" else marks.logo(post)
    except Exception as e:
        _note(f"  {which} failed for {post.get('id')}: {str(e)[:160]}")
        return None


def _topic_lead(post: dict) -> tuple[bytes, dict] | None:
    """A photo of the post's subject from another recent report, before any symbolic stand-in."""
    if not news_photos_ok():
        return None
    try:
        import posted
        got = posted.find_topic(post, 1)
    except Exception as e:
        _note(f"  topic photo search failed for {post.get('id')}: {e}")
        return None
    return got[0] if got else None


def fetch(post: dict, out_dir: Path) -> dict | None:
    """Resolves the post's photo to a local file. Returns {"file", "credit", "url"} or None (never raises)."""
    try:
        own = str(post.get("photo", ""))
        if own.startswith("own:"):
            f = OWN / Path(own[4:]).name
            return {"file": str(f), "credit": "", "url": ""} if f.exists() else None
        if own.startswith("sent:"):   # a photo you replied to the card with (rights given in its caption)
            f = HERE.parent / own[5:]
            return ({"file": str(f), "credit": post.get("photo_rights_credit", ""), "url": "", "kind": "yours"}
                    if f.exists() else None)
        query = (post.get("photo_query") or "").strip()
        hit = _cached(out_dir, post["id"])
        if hit:
            return hit
        on_report = isinstance(post.get("material"), dict) and post["material"].get("kind") != "bank"
        if on_report:   # built on one report: its own story's photo, or a neutral one; never a file photo of a person
            import posted
            try:
                got = posted.find(post) if news_photos_ok() else None
            except Exception as e:
                _note(f"  posted-photo search failed for {post.get('id')}: {e}")
                got = None
            if got:
                return _save(out_dir, post["id"], *got)
            got = _searched(post)
            if got:
                return _save(out_dir, post["id"], *got)
            for which in ("flags", "logo"):   # 29 Nov: "if photos aren't matching switch to flags, logos"
                got = _mark(post, which)
                if got:
                    return _save(out_dir, post["id"], *got)
            got = _topic_lead(post)
            if got:
                return _save(out_dir, post["id"], *got)
        elif post.get("template") in CIVIC_TEMPLATES | {"glasspoll"} and not post.get("group"):
            import posted
            try:   # a photo we have written permission for comes before any search
                got = approved_photo(post)
            except Exception as e:
                _note(f"  approved photo failed for {post.get('id')}: {e}")
                got = None
            if got:
                return _save(out_dir, post["id"], *got)
            try:
                got = event_photo(post) if not _accused(post) else None
            except Exception as e:
                _note(f"  event photo search failed for {post.get('id')}: {e}")
                got = None
            if got:
                return _save(out_dir, post["id"], *got)
            try:   # the photo already posted of the day's story (credited, news and commentary use)
                import posted
                got = posted.find(post) if news_photos_ok() else None
            except Exception as e:
                _note(f"  posted-photo search failed for {post.get('id')}: {e}")
                got = None
            if got:
                return _save(out_dir, post["id"], *got)
            # nothing of the day itself: a real file photo of the person or body the post is about, before any symbol
            # (a brand can turn this off: on a sport page "who" is often a team, and a team is not a portrait)
            file_photos = brands.brand().get("file_photos", True)
            # 29 Nov, James: "if photos aren't matching switch to related things eg flags, logos". A story about
            # other countries gets their flags before any file photo (the Indonesia trade story showed a file photo
            # with Zimbabwe's president); a story about a body gets its logo after the photos of the person
            for name, step in (("the story in the wider news", lambda: _searched(post)),
                               ("flags", lambda: _mark(post, "flags")),
                               ("file photo from the news", lambda: posted.find_named(post) if file_photos and news_photos_ok() and not _accused(post) else None),
                               ("their own posts", lambda: _their_own(post) if file_photos and news_photos_ok() and not _accused(post) else None),
                               ("portrait", lambda: commons_portrait(post) if file_photos and not _accused(post) else None),
                               ("logo", lambda: _mark(post, "logo"))):
                try:
                    got = step()
                except Exception as e:
                    _note(f"  {name} search failed for {post.get('id')}: {e}")
                    got = None
                if got:
                    return _save(out_dir, post["id"], *got)
            got = _topic_lead(post)
            if got:
                return _save(out_dir, post["id"], *got)
        if not query:
            return None
        order = (commons, openverse, pexels) if LOCAL.search(query) else (pexels, openverse, commons)
        if post.get("template") == "kenya":   # the real place itself: documentary sources only, never stock or a symbol
            # newest first: a finished project must be shown as it is today, not at a 1929 opening
            tries = [(commons_newest, query), (commons, query), (openverse, query)]
            for source, q in tries:
                try:
                    got = source(q, post["id"])
                except Exception as e:
                    _note(f"  photo source {source.__name__} failed for {post.get('id')}: {e}")
                    got = None
                if got and not in_colour(got[0]):
                    _note(f"  photo for {post['id']} skipped: black and white (an archive photo, not the place today)")
                    got = None
                if got:
                    got[1]["kind"] = "place"
                    return _save(out_dir, post["id"], *got)
            _note(f"  no photo of '{query}' for {post['id']}: a showcase post needs one (reply to its card with a photo)")
            return None
        tries = [(source, query) for source in order]
        if post.get("hot"):   # today's story: try this week's real photos of it first
            tries.insert(0, (commons_newest, query))
        tries += [(commons, q) for q in symbols_for(post)]
        if post.get("template") in CIVIC_TEMPLATES:
            tries += [(commons, q) for q in CIVIC_FALLBACK if q not in symbols_for(post)]
        for source, q in tries:
            try:
                got = source(q, post["id"])
            except Exception as e:   # one source down: try the next
                _note(f"  photo source {source.__name__} failed for {post.get('id')}: {e}")
                got = None
            if got:
                if q != query:
                    _note(f"  photo for {post['id']}: nothing for '{query}', used '{q}'")
                got[1].setdefault("kind", "symbolic")
                return _save(out_dir, post["id"], *got)
        _note(f"  no photo found for {post['id']} ('{query}')")
        return None
    except Exception as e:   # a missing photo must never block the week
        _note(f"  photo skipped for {post.get('id')}: {e}")
        return None


PEOPLE = brands.CONTENT / "people"


def person(post: dict, out_dir: Path) -> dict | None:
    """The REAL photo of someone we celebrate. Two legal routes:
      "people/amina.jpg" + photo_rights ("permission from Amina's team, 12 Oct", "press kit: <url>")
      "commons:File:Name.jpg" (Wikimedia Commons; accepted only if CC0 / public domain / CC BY, credited)."""
    ref = str(post.get("person_photo") or "")
    try:
        if ref.startswith("people/"):
            f = PEOPLE / Path(ref).name
            rights = str(post.get("photo_rights") or "").strip()
            return {"file": str(f), "credit": f"Photo: {rights}"} if f.exists() and len(rights) >= 8 else None
        if ref.startswith("commons:"):
            title = ref[len("commons:"):]
            if not title.startswith("File:"):
                title = "File:" + title
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / f"{post['id']}-person.jpg"
            meta = out_dir / f"{post['id']}-person.json"
            if target.exists() and meta.exists():
                return {**json.loads(meta.read_text(encoding="utf-8")), "file": str(target)}
            q = urllib.parse.urlencode({"action": "query", "titles": title, "prop": "imageinfo", "format": "json",
                                        "iiprop": "url|extmetadata", "iiurlwidth": 1200})
            pages = json.loads(_get(f"{COMMONS}?{q}"))["query"]["pages"]
            info = next(iter(pages.values()))["imageinfo"][0]
            md = info.get("extmetadata", {})
            lic = re.sub(r"<[^>]+>", "", md.get("LicenseShortName", {}).get("value", "")).strip()
            if not _licence_ok(lic):
                _note(f"  person photo skipped for {post['id']}: licence '{lic}' needs more than a credit")
                return None
            artist = re.sub(r"<[^>]+>", "", md.get("Artist", {}).get("value", "unknown")).strip()[:60]
            target.write_bytes(_get(info.get("thumburl") or info["url"]))
            data = {"credit": f"Photo: {artist} / Wikimedia Commons, {lic}"}
            meta.write_text(json.dumps(data), encoding="utf-8")
            return {**data, "file": str(target)}
    except Exception as e:
        _note(f"  person photo skipped for {post.get('id')}: {e}")
    return None


def attach(posts: list[dict], out_dir: Path) -> None:
    """Sets photo_file / photo_credit (scenes) and person_file / person_credit (people we celebrate).
    Leaves state/photos.log: what every search found, so a missing photo can be explained."""
    NOTES.clear()
    try:
        _attach(posts, out_dir)
    finally:
        # only real renders (under exports/) write the log; tests and scratch renders keep it clean
        if brands.EXPORTS_ROOT in Path(out_dir).resolve().parents:
            try:
                brands.STATE.mkdir(parents=True, exist_ok=True)
                (brands.STATE / "photos.log").write_text("\n".join(NOTES[-400:]) + "\n", encoding="utf-8")
            except OSError:
                pass


def _attach(posts: list[dict], out_dir: Path) -> None:
    for p in posts:
        if p.get("person_photo"):
            got = person(p, out_dir / "photos")
            if got:
                p["person_file"], p["person_credit"] = got["file"], got["credit"]
            else:
                p.pop("person_file", None)
                p.pop("person_credit", None)
        if p.get("photo") or p.get("photo_query") or p.get("event_query"):
            person = lead_person(p)
            # the searches find people by `who`: a story about a player whose `who` is his club looks for him, and
            # a Reel that opens with someone's words looks for the speaker
            got = fetch(p if not person or full_name(str(p.get("who", ""))) == person else {**p, "who": person},
                        out_dir / "photos")
            if got:
                p["photo_file"], p["photo_credit"] = got["file"], got["credit"]
                p["photo_kind"] = got.get("kind", "symbolic")
                p["photo_outlet"] = got.get("outlet", "")
                # the report this picture came from (a new photo replaces the old link); a photo you sent keeps its rights source
                p["photo_source"] = got.get("url") or p.get("photo_source", "")
                more = extra_photos(p, got, out_dir / "photos")
                if more:   # a different picture of the same story on each line of the Reel
                    p["extra_photos"] = [m["file"] for m in more]
                    p["photo_credit"] = " · ".join(dict.fromkeys([got["credit"]] + [m["credit"] for m in more if m.get("credit")]))
                else:
                    p.pop("extra_photos", None)
                # per picture: its own credit (shown under it) and its report's headline (to put it on the right line)
                p["shot_info"] = [{"credit": x.get("credit", ""), "title": x.get("title", "")} for x in [got] + more]
                _speaker_line(p, got, person, out_dir / "photos")
            else:
                for k in ("photo_file", "photo_credit", "photo_kind", "photo_outlet", "extra_photos", "shot_info", "speaker_shot"):
                    p.pop(k, None)
