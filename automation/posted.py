"""
posted.py — finds the photo already posted of the day's story, so a post shows the real moment.

Reads Kenyan news feeds and the government's own news agency (content/photo_feeds.json), finds the reports
of the post's story from the days around it, and takes the lead photo of the best match (RSS media, or the
article's og:image). Used under fair dealing for news and commentary, which requires a credit: the outlet
(and photographer, when the report names one) goes on the design and in the caption.

Never used: photos credited to agencies and stock libraries (Getty, AFP, Reuters, AP...), which sell their
photos and bill for reuse; small or missing images; reports that don't name the post's person or subject.

    python posted.py "Cherargei term limits"     # what it would pick, from today's feeds
"""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import io
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
FEEDS = brands.shared("content/photo_feeds.json")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
MIN_WIDTH = 640   # news sites publish lead photos at 700-840px; the design shows small ones as a sharp band
DAYS_BEFORE, DAYS_AFTER = 4, 1
PAID = re.compile(r"\b(getty|afp|reuters|associated press|ap photo|shutterstock|alamy|xinhua|anadolu|epa-efe|"
                  r"istock|adobe ?stock|dreamstime|bloomberg)\b", re.I)
STOP = set("""a an the and or of in on at to for from by with as is are was were be been this that these those
it its into over after before about against amid says said new more most than then they them their his her he she
we our you your who what when where why how not no will would could should may might has have had do does did
kenya kenyan kenyans nairobi county national government week today year years work works annually every
many still only also just like make made take back says calls call wants want plan plans
while using total whether despite targets target delivered remains remain public million billion trillion
uncovered shows show nothing being across ahead under over since until because while these there here""".split())
# Distinctive names in a post (acronyms, places, projects): a report that shares one is far more likely to be the
# same story than one that shares common words. Never these generic ones:
GENERIC = {"kenya", "kenyan", "kenyans", "nairobi", "the", "a", "an", "we", "our", "they", "this", "that", "it", "and",
           "but", "in", "on", "at", "for", "of", "to", "by", "with", "as", "is", "are", "was", "no", "not", "who",
           "what", "when", "where", "why", "how", "january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december", "monday", "tuesday", "wednesday", "thursday",
           "friday", "saturday", "sunday", "government", "parliament", "president", "ministry", "state", "national",
           "county", "department", "authority", "committee", "kenyans are asking", "ksh", "sh", "kes", "mps", "mp",
           "general", "over", "counter", "centre", "center", "power", "roads", "sports", "housing", "urban",
           "development", "management", "revenue", "market", "bridge", "stadium", "id", "hr", "opposition", "court",
           "senate", "assembly", "bill", "report", "office", "city", "town", "road", "project", "minister"}
FILE_DAYS = 6   # a file photo of the person or institution: the newest report about them in the archive
# Bodies whose photo stands for them (their offices, officials, sites). A tax or a programme (VAT, SHIF) is not one:
# "VAT" in a headline is any of a dozen stories.
INSTITUTIONS = {"iebc", "kra", "epra", "cbk", "kenha", "kura", "kerra", "kplc", "knbs", "ppra", "eacc", "dci", "odpp",
                "ipoa", "nlc", "tsc", "knut", "kuppet", "helb", "kemsa", "kpa", "krc", "kaa", "kebs", "nema", "kws", "kdf",
                "nps", "nhif", "sha", "nssf", "cma", "ira", "ca", "jsc", "srb", "src", "cok", "lsk", "kuccps", "knec",
                "nys", "kfs", "wra", "kenao", "oag", "osg", "nca"}
_ORIGINAL = [(re.compile(r"/styles/[^/]+/public/"), "/"),            # Drupal (Kenyans.co.ke): the uploaded original
             (re.compile(r"-\d{2,4}x\d{2,4}(?=\.\w{3,4}(?:\?|$))"), "")]   # WordPress (KBC, Capital FM): '-300x200'


def _originals(url: str) -> list[str]:
    """The full-size original first (sites serve resized copies in feeds and og tags), then the URL as given."""
    out = []
    for rx, sub in _ORIGINAL:
        alt = rx.sub(sub, url)
        if alt != url and alt not in out:
            out.append(alt)
    return out + [url]
NS = {"media": "http://search.yahoo.com/mrss/", "content": "http://purl.org/rss/1.0/modules/content/"}
_FEED_CACHE: dict[str, list[dict]] = {}


def _note(msg: str) -> None:
    """Into the photo log (state/photos.log) with every other photo decision."""
    import photos
    photos._note(msg)


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-KE,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(8_000_000)


def _when(text: str | None) -> dt.datetime | None:
    try:
        d = email.utils.parsedate_to_datetime(text or "")
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def _img_from_html(fragment: str) -> str:
    m = re.search(r"""<img[^>]+src=["']([^"']+)""", fragment or "", re.I)
    return html.unescape(m.group(1)) if m else ""


def parse_feed(xml: bytes, name: str, official: bool = False) -> list[dict]:
    """Items with title, link, date, the image the feed itself carries (if any) and its credit text."""
    out = []
    text = xml.decode("utf-8", "replace")
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)(\w+);",
                  lambda m: html.unescape(f"&{m.group(1)};").replace("&", "&amp;").replace("<", "&lt;"), text)
    root = ET.fromstring(text.encode("utf-8"))
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        desc = it.findtext("description") or ""
        body = it.findtext("content:encoded", namespaces=NS) or ""
        img, credit = "", ""
        for tag in ("media:content", "media:thumbnail"):
            el = it.find(tag, NS)
            if el is not None and el.get("url") and (el.get("medium") in (None, "image") or tag == "media:thumbnail"):
                img = img or el.get("url")
                credit = credit or (el.findtext("media:credit", namespaces=NS) or "")
        enc = it.find("enclosure")
        if not img and enc is not None and str(enc.get("type", "")).startswith("image/"):
            img = enc.get("url", "")
        img = img or _img_from_html(body) or _img_from_html(desc)
        text = re.sub(r"<[^>]+>", " ", html.unescape(desc))[:300]
        out.append({"title": title, "link": link, "when": _when(it.findtext("pubDate")), "img": img,
                    "credit": credit.strip(), "text": text, "outlet": name, "official": official})
    return out


ARCHIVE = brands.STATE / "feed_photos.json"
KEEP = dt.timedelta(days=6)


def _load_archive() -> list[dict]:
    try:
        rows = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    for r in rows:
        r["when"] = dt.datetime.fromisoformat(r["when"]) if r.get("when") else None
    return rows


def collect() -> int:
    """Reads every feed and adds new reports to a rolling 6-day archive (state/feed_photos.json), so a story
    from three days ago is still findable after it has scrolled off the live feeds. Run on every tick."""
    now = dt.datetime.now(dt.timezone.utc)
    rows = {r["link"]: r for r in _load_archive() if r["when"] is None or now - r["when"] <= KEEP}
    before = len(rows)
    for item in _live_items():
        rows.setdefault(item["link"], item)
    keep = sorted(rows.values(), key=lambda r: r["when"] or now, reverse=True)[:800]
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    ARCHIVE.write_text(json.dumps([{**r, "when": r["when"].isoformat() if r["when"] else ""} for r in keep],
                                  ensure_ascii=False), encoding="utf-8")
    _FEED_CACHE.pop("all", None)
    return len(rows) - before


def _live_items() -> list[dict]:
    if "live" in _FEED_CACHE:
        return _FEED_CACHE["live"]
    items = []
    for f in json.loads(FEEDS.read_text(encoding="utf-8"))["feeds"]:
        try:
            got = parse_feed(_get(f["url"]), f["name"], bool(f.get("official")))
            # WordPress feeds page backwards (?paged=2): reach the last few days, not just the last few hours
            for n in range(2, int(f.get("pages", 1)) + 1):
                try:
                    sep = "&" if "?" in f["url"] else "?"
                    got += parse_feed(_get(f"{f['url']}{sep}paged={n}"), f["name"], bool(f.get("official")))
                except Exception:
                    break
            items += got
            _note(f"  feed {f['name']}: {len(got)} items, {sum(1 for x in got if x['img'])} with an image")
        except Exception as e:
            _note(f"  feed {f['name']} failed: {str(e)[:100]}")
    _FEED_CACHE["live"] = items
    return items


def feed_items() -> list[dict]:
    """Live feed items plus the 6-day archive, one per link (cached for the run)."""
    if "all" not in _FEED_CACHE:
        rows = {r["link"]: r for r in _load_archive()}
        for item in _live_items():
            rows[item["link"]] = item
        _FEED_CACHE["all"] = list(rows.values())
    return _FEED_CACHE["all"]


def terms_for(post: dict) -> tuple[str, list[str]]:
    """(surname of the post's person, the subject words) to match reports against."""
    import photos
    surname = photos._surname(str(post.get("who", "")))
    shown = " ".join(str(post.get(k) or "") for k in ("message", "headline", "title", "line", "caption")) + " " + \
        " ".join(str(b) for b in post.get("beats") or [])
    titles = "|".join(sorted(photos.TITLES | {"mr", "mrs", "ms", "miss"}))
    titled = surname and re.search(rf"\b(?:{titles})\.?\s+(?:[A-Z][\w'-]+\s+){{0,2}}{re.escape(surname)}\b",
                                   str(post.get("who", "")), re.I)
    if surname and not titled and not re.search(rf"\b{re.escape(surname)}\b", shown, re.I):
        # the post may call them by another of their names: 'Bien' for Bien Aime Baraza (22 Nov), a stage name
        # or a first name. That name is the one the news uses too, so it is the one to search by.
        known = [w for w in re.findall(r"[A-Z][A-Za-z'-]{2,}", str(post.get("who", "")))
                 if w.lower() not in photos.TITLES and not photos.INSTITUTION.match(w.lower())
                 and re.search(rf"\b{re.escape(w)}\b", shown)]
        # otherwise a "person" with no title whom the post never names is not its subject ('Athletics Integrity
        # Unit' gave 'unit' on 19 Nov and a police-shooting picture went on a doping story): the story's words
        surname = known[0].lower() if known else ""
    source = post.get("event_query") or " ".join(str(post.get(k, "")) for k in ("message", "headline", "title"))
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", source)]
    words = [w for w in dict.fromkeys(words) if w not in STOP and w != surname]
    return surname, words[:8]


def names_for(post: dict) -> list[str]:
    """Distinctive names in the post, lower case: acronyms (IEBC, KRA, VAT) and capitalised words inside a
    sentence (Makupa, Kamariny, Iten). These identify a story far better than common words do."""
    import photos
    text = ". ".join(str(post.get(k, "")).strip(" .") for k in ("who", "where", "event_query", "message", "headline",
                                                                "title", "line", "fact", "promise", "reality"))
    out = []
    # a capital at the start of a sentence says nothing; inside a sentence it marks a name
    for m in re.finditer(r"(?<![.!?:]\s)(?<!^)(?<![.!?:])\b([A-Z]{2,6}s?|[A-Z][a-z]{3,})\b", text):
        tok = m.group(1)
        w = (tok[:-1] if re.fullmatch(r"[A-Z]{2,6}s", tok) else tok).lower()   # "IDs" -> "id"
        if w not in GENERIC and w not in photos.TITLES and w not in out and not photos.INSTITUTION.match(w):
            out.append(w)
    for a in re.findall(r"\b[A-Z]{2,6}\b", text):   # acronyms count wherever they stand, even first in a line
        w = a.lower()
        if w not in GENERIC and w not in photos.TITLES and w not in out:
            out.append(w)
    return out[:8]


def _has(hay: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}", hay) is not None


def _has_name(hay: str, name: str) -> bool:
    """A name or acronym as a whole word ('SHA' is not 'Shabaab' or 'shares'; plural and possessive allowed)."""
    return re.search(rf"\b{re.escape(name)}(?:s|'s|’s)?\b", hay) is not None


def story_line(post: dict) -> str:
    """The story in one line, for judging whether a picture fits it."""
    return " ".join(str(post.get(k) or "") for k in ("message", "headline", "title", "line")).strip() or \
        " ".join(str(b) for b in (post.get("beats") or [])[:2])


def acronyms_for(post: dict) -> set[str]:
    """The post's names that are written as acronyms (IEBC, KRA, VAT), lower case."""
    text = json.dumps(post, ensure_ascii=False)
    return {n for n in names_for(post) if re.search(rf"\b{re.escape(n.upper())}s?\b", text)}


def score(item: dict, surname: str, words: list[str], names: list[str] | tuple = (),
          acronyms: set[str] | frozenset = frozenset()) -> int:
    """How surely this report is about the post's story. 0 = not about it.
    With a person: the report names them AND shares two subject words or names (a leader is in many stories,
    only one is this one). Without: a shared distinctive name plus a subject word ("VAT" + "fraud"; names count
    double), or four subject words."""
    hay = f"{item['title']} {item['text']}".lower()
    shared = [w for w in names if w != surname and _has_name(hay, w)]
    n = len(shared)
    hits = sum(1 for w in words if w not in names and (w[:5] if len(w) >= 6 else w) in hay)   # 'senate' ~ 'senator'
    if surname:
        return hits + n + 3 if _has_name(hay, surname) and hits + n >= 2 else 0
    total = 2 * n + hits
    # an acronym (VAT, IEBC) names the subject; a place name (Nzoia, Iten) is shared by many unrelated stories
    need = 3 if any(w in acronyms for w in shared) else 4
    return total if (n >= 1 and total >= need) or hits >= 4 else 0


def _og_image(page: str) -> tuple[str, str]:
    """(image url, credit text near it) from an article page."""
    img = ""
    for prop in ("og:image", "twitter:image", "og:image:url"):
        m = (re.search(rf"""<meta[^>]+(?:property|name)=["']{prop}["'][^>]+content=["']([^"']+)""", page, re.I) or
             re.search(rf"""<meta[^>]+content=["']([^"']+)["'][^>]+(?:property|name)=["']{prop}["']""", page, re.I))
        if m:
            img = html.unescape(m.group(1))
            break
    cap = re.search(r"<figcaption[^>]*>(.*?)</figcaption>", page, re.I | re.S)
    credit = re.sub(r"<[^>]+>", " ", cap.group(1)) if cap else ""
    m = re.search(r"(?:photo|image|picture)\s*[:|/]\s*([^<\n]{2,80})", re.sub(r"<[^>]+>", " ", page[:400_000]), re.I)
    return img, " ".join(f"{credit} {m.group(1) if m else ''}".split())[:200]


def _photographer(credit: str) -> str:
    """'PHOTO | Nation / John Doe' -> 'John Doe'. Empty when the credit names no person."""
    m = re.search(r"(?:photo|image|picture)s?\s*[:|/-]\s*(.+)", credit or "", re.I)
    parts = [p.strip(" .") for p in re.split(r"[|/,]", m.group(1) if m else credit or "") if p.strip(" .")]
    for p in reversed(parts):
        if re.search(r"\b(courtesy|file|screengrab|screenshot|handout|\.co|\.ke|\.com|media|digital|news|tv)\b", p, re.I):
            continue
        if re.fullmatch(r"[A-Z][a-z'.-]+(?: [A-Z][a-z'.-]+){1,3}", p):
            return p
    return ""


def _size(data: bytes) -> str:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return "%dx%d" % im.size
    except Exception:
        return "not an image"


def _check_image(data: bytes) -> bool:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
        return w >= MIN_WIDTH and 0.45 <= h / w <= 1.6     # not a banner, a logo strip or a thumbnail
    except Exception:
        return False


def same_story(title: str, story: str) -> bool:
    """A report about the same story as the post's material: two shared distinctive words."""
    import guard
    return len(guard._stems(title) & guard._stems(story)) >= 2


def _ranked(post: dict) -> list[tuple[int, dict]]:
    """The reports of this post's story, best first (at most 5)."""
    m = post.get("material") if isinstance(post.get("material"), dict) else {}
    story = m.get("title", "") if m and m.get("kind") != "bank" else ""
    surname, words = terms_for(post)
    if not surname and len(words) < 2:
        return []
    try:
        day = dt.datetime.fromisoformat(post["publish_at"]).astimezone(dt.timezone.utc)
    except (KeyError, ValueError):
        day = dt.datetime.now(dt.timezone.utc)
    start = min(day, dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=DAYS_BEFORE)
    end = day + dt.timedelta(days=DAYS_AFTER)
    names, acronyms = names_for(post), acronyms_for(post)
    ranked = sorted(((score(x, surname, words, names, acronyms), x) for x in feed_items()
                     if x["when"] is None or start <= x["when"] <= end), key=lambda t: (-t[0], not t[1]["official"]))
    own = own_story(post)
    return [(s, x) for s, x in ranked if s > 0 and (not story or same_story(x["title"], story)) and not own(x)][:5]


def own_story(post: dict):
    """A test for one report, `check(report) -> why not`, '' when it may be this news post's own story: its headline
    shares two distinctive words with one of the headlines the post was written from. A series post is held to its
    material (_ranked), and a post with no collected report has nothing to compare.
    Before this a news post's "own" report was any report sharing its topic words. Of 76 picks logged 17-29 Nov, 22
    came from another story: a Senate hearing on livestock funding for the vets' warning on the Livestock Bill, a
    Babu Owino story for Gachagua's Operation Fagia, a UK contractors' site for Kenyan PAYE, a different KRA employee's
    court case for a KRA clerk's. Those can still be found as a file photo of the same subject, credited as one."""
    titles = [str(x.get("title") or "") for x in post.get("source_links") or [] if isinstance(x, dict)]
    titles = [t for t in titles if t.strip()]
    if not post.get("hot") or isinstance(post.get("material"), dict) or not titles:
        return lambda report: ""

    def check(report: dict) -> str:
        return "" if any(same_story(str(report.get("title") or ""), t) for t in titles) else "another story"
    return check


# Every country by the names headlines use for it: the country, its people, its capital or main city, a few leaders.
# Left out on purpose, because in Kenyan news they are often something else: Mali (Swahili for wealth), Jordan and
# Chad (first names), Turkey (the bird), Paris (the climate deal), Rome and The Hague (the ICC), Jerusalem (a Nairobi
# church), Washington and Sydney (Kenyan first names). Swahili names count (Marekani, Uchina). Case is kept, so "us"
# is never the US.
COUNTRY_NAMES = {
    # Africa
    "Algeria": "Algeria|Algerian", "Angola": "Angola|Angolan|Luanda", "Benin": "Benin|Beninese",
    "Botswana": "Botswana|Motswana|Batswana|Gaborone", "Burkina Faso": "Burkina Faso|Burkinabe",
    "Burundi": "Burundi|Burundian|Bujumbura|Ndayishimiye", "Cameroon": "Cameroon|Cameroonian|Yaoundé",
    "Cape Verde": "Cape Verde|Cabo Verde", "Central African Republic": "Central African Republic",
    "Chad": "Chadian|N'Djamena", "Comoros": "Comoros|Comorian",
    "DRC": "DRC|DR Congo|Kongo|Democratic Republic of Congo|Democratic Republic of the Congo|Congo|Congolese|Kinshasa|"
           "Goma|Tshisekedi",
    "Djibouti": "Djibouti|Djiboutian|Guelleh", "Egypt": "Egypt|Misri|Egyptian|Cairo",
    "Equatorial Guinea": "Equatorial Guinea", "Eritrea": "Eritrea|Eritrean|Asmara|Afwerki",
    "Eswatini": "Eswatini|Swaziland|Swazi", "Ethiopia": "Ethiopia|Ethiopian|Addis Ababa|Abiy",
    "Gabon": "Gabon|Gabonese", "Gambia": "Gambia|Gambian", "Ghana": "Ghana|Ghanaian|Accra|Mahama",
    "Guinea-Bissau": "Guinea-Bissau", "Ivory Coast": "Ivory Coast|Ivorian|Côte d'Ivoire|Côte d’Ivoire|Cote d'Ivoire",
    "Lesotho": "Lesotho|Basotho", "Liberia": "Liberia|Liberian|Monrovia", "Libya": "Libya|Libyan|Tripoli",
    "Madagascar": "Madagascar|Malagasy", "Malawi": "Malawi|Malawian|Lilongwe", "Mali": "Malian|Bamako",
    "Mauritania": "Mauritania|Mauritanian", "Mauritius": "Mauritius|Mauritian",
    "Morocco": "Morocco|Moroccan|Rabat", "Mozambique": "Mozambique|Msumbiji|Mozambican|Maputo",
    "Namibia": "Namibia|Namibian|Windhoek", "Niger": "Niger|Nigerien|Niamey",
    "Nigeria": "Nigeria|Nigerian|Nigerians|Abuja|Lagos|Tinubu", "Rwanda": "Rwanda|Rwandan|Kigali|Kagame",
    "Senegal": "Senegal|Senegalese|Dakar", "Seychelles": "Seychelles|Seychellois",
    "Sierra Leone": "Sierra Leone|Sierra Leonean", "Somalia": "Somalia|Somali|Somaliland|Puntland|Jubaland|Mogadishu",
    "South Africa": "South Africa|Afrika Kusini|South African|South Africans|Pretoria|Johannesburg|Cape Town|Ramaphosa",
    "South Sudan": "South Sudan|Sudan Kusini|South Sudanese|Juba|Kiir", "Sudan": "Sudan|Sudanese|Khartoum",
    "Tanzania": "Tanzania|Tanzanian|Tanzanians|Dodoma|Dar es Salaam|Zanzibar|Suluhu",
    "Togo": "Togo|Togolese|Lomé", "Tunisia": "Tunisia|Tunisian|Tunis",
    "Uganda": "Uganda|Ugandan|Ugandans|Kampala|Museveni|Bobi Wine", "Zambia": "Zambia|Zambian|Lusaka|Hichilema",
    "Zimbabwe": "Zimbabwe|Zimbabwean|Zimbabweans|Harare|Mnangagwa",
    # Middle East
    "Bahrain": "Bahrain|Bahraini", "Iran": "Iran|Iranian|Tehran", "Iraq": "Iraq|Iraqi|Baghdad",
    "Israel": "Israel|Israeli|Tel Aviv|Netanyahu", "Jordan": "Jordanian|Amman", "Kuwait": "Kuwait|Kuwaiti",
    "Lebanon": "Lebanon|Lebanese|Beirut", "Oman": "Oman|Omani|Muscat",
    "Palestine": "Palestine|Palestina|Palestinian|Palestinians|Gaza|West Bank|Hamas", "Qatar": "Qatar|Qatari|Doha",
    "Saudi Arabia": "Saudi Arabia|Saudia|Saudi|Riyadh|Jeddah", "Syria": "Syria|Syrian|Damascus",
    "UAE": "UAE|United Arab Emirates|Emirati|Dubai|Abu Dhabi", "Yemen": "Yemen|Yemeni",
    "Türkiye": "Türkiye|Turkiye|Uturuki|Turkish|Ankara|Istanbul|Erdogan|Erdoğan",
    # Europe
    "Albania": "Albania|Albanian", "Andorra": "Andorra", "Austria": "Austria|Austrian|Vienna",
    "Belarus": "Belarus|Belarusian", "Belgium": "Belgium|Belgian|Brussels", "Bosnia": "Bosnia|Bosnian",
    "Bulgaria": "Bulgaria|Bulgarian", "Croatia": "Croatia|Croatian", "Cyprus": "Cyprus|Cypriot",
    "Czech Republic": "Czech Republic|Czechia|Czech|Prague", "Denmark": "Denmark|Danish|Copenhagen",
    "Estonia": "Estonia|Estonian", "Finland": "Finland|Finnish|Helsinki", "France": "France|Ufaransa|French|Macron",
    "Germany": "Germany|Ujerumani|German|Germans|Berlin|Merz|Scholz", "Greece": "Greece|Ugiriki|Greek|Athens",
    "Hungary": "Hungary|Hungarian|Budapest", "Iceland": "Iceland|Icelandic", "Ireland": "Ireland|Irish|Dublin",
    "Italy": "Italy|Italia|Italian|Meloni", "Kosovo": "Kosovo", "Latvia": "Latvia|Latvian",
    "Liechtenstein": "Liechtenstein", "Lithuania": "Lithuania|Lithuanian", "Luxembourg": "Luxembourg",
    "Malta": "Malta|Maltese", "Moldova": "Moldova|Moldovan", "Monaco": "Monaco", "Montenegro": "Montenegro",
    "Netherlands": "Netherlands|Uholanzi|Dutch|Holland|Amsterdam", "North Macedonia": "North Macedonia",
    "Norway": "Norway|Norwegian|Oslo", "Poland": "Poland|Warsaw", "Portugal": "Portugal|Portuguese|Lisbon",
    "Romania": "Romania|Romanian", "Russia": "Russia|Urusi|Russian|Russians|Moscow|Kremlin|Putin",
    "Serbia": "Serbia|Serbian|Belgrade", "Slovakia": "Slovakia|Slovak", "Slovenia": "Slovenia|Slovenian|Ljubljana",
    "Spain": "Spain|Uhispania|Spanish|Madrid", "Sweden": "Sweden|Swedish|Stockholm",
    "Switzerland": "Switzerland|Uswisi|Swiss|Geneva|Zurich", "Ukraine": "Ukraine|Ukrainian|Kyiv|Kiev|Zelensky|Zelenskyy",
    "UK": "UK|U.K.|United Kingdom|Uingereza|Britain|British|England|Scotland|Wales|London|Starmer",
    "Vatican": "Vatican|Holy See",
    # Asia and the Pacific
    "Afghanistan": "Afghanistan|Afghan|Kabul|Taliban", "Australia": "Australia|Australian|Canberra",
    "Bangladesh": "Bangladesh|Bangladeshi|Dhaka", "Bhutan": "Bhutan", "Brunei": "Brunei",
    "Cambodia": "Cambodia|Cambodian", "China": "China|Uchina|Chinese|Beijing|Shanghai|Xi Jinping",
    "Fiji": "Fiji|Fijian", "Hong Kong": "Hong Kong", "India": "India|Uhindi|Indian|Indians|New Delhi|Mumbai|Modi",
    "Indonesia": "Indonesia|Indonesian|Jakarta|Prabowo", "Japan": "Japan|Japani|Japanese|Tokyo",
    "Kazakhstan": "Kazakhstan", "Kyrgyzstan": "Kyrgyzstan", "Laos": "Laos", "Malaysia": "Malaysia|Malaysian|Kuala Lumpur",
    "Maldives": "Maldives|Maldivian", "Mongolia": "Mongolia|Mongolian", "Myanmar": "Myanmar|Burma|Burmese",
    "Nepal": "Nepal|Nepalese|Nepali", "New Zealand": "New Zealand", "North Korea": "North Korea|Korea Kaskazini|North Korean|Pyongyang",
    "Pakistan": "Pakistan|Pakistani|Islamabad", "Papua New Guinea": "Papua New Guinea",
    "Philippines": "Philippines|Philippine|Filipino|Manila", "Singapore": "Singapore|Singaporean",
    "South Korea": "South Korea|Korea Kusini|South Korean|Korea|Korean|Seoul", "Sri Lanka": "Sri Lanka|Sri Lankan",
    "Taiwan": "Taiwan|Taiwanese", "Tajikistan": "Tajikistan", "Thailand": "Thailand|Thai|Bangkok",
    "Turkmenistan": "Turkmenistan", "Uzbekistan": "Uzbekistan", "Vietnam": "Vietnam|Vietnamese|Hanoi",
    # the Americas
    "Argentina": "Argentina|Argentine|Argentinian|Buenos Aires", "Bahamas": "Bahamas|Bahamian",
    "Barbados": "Barbados", "Belize": "Belize", "Bolivia": "Bolivia|Bolivian", "Brazil": "Brazil|Brazilian",
    "Canada": "Canada|Kanada|Canadian|Ottawa|Toronto", "Chile": "Chile|Chilean", "Colombia": "Colombia|Colombian|Bogotá",
    "Costa Rica": "Costa Rica", "Cuba": "Cuba|Cuban|Havana", "Dominican Republic": "Dominican Republic",
    "Ecuador": "Ecuador|Ecuadorian", "El Salvador": "El Salvador", "Guatemala": "Guatemala", "Guyana": "Guyana",
    "Haiti": "Haiti|Haitian|Port-au-Prince", "Honduras": "Honduras", "Jamaica": "Jamaica|Jamaican",
    "Mexico": "Mexico|Mexican", "Nicaragua": "Nicaragua", "Panama": "Panama", "Paraguay": "Paraguay",
    "Peru": "Peru|Peruvian", "Suriname": "Suriname", "Trinidad and Tobago": "Trinidad and Tobago|Trinidad",
    "US": "US|U.S.|USA|U.S.A.|United States|Marekani|America|American|Americans|Trump|White House|Pentagon",
    "Uruguay": "Uruguay", "Venezuela": "Venezuela|Venezuelan|Caracas|Maduro",
}
# phrases that name a country's word but are not about that country
NOT_A_COUNTRY = re.compile(r"Indian Ocean|Irish potato(?:es)?|French fries|French beans?|China Square|London Distillers|Niger Delta|"
                           r"British American Tobacco|German Shepherds?|"
                           r"(?:US|U\.S\.|American) dollars?")
_ALIAS = {a: c for c, names in COUNTRY_NAMES.items() for a in names.split("|")}
_COUNTRY = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(a) for a in sorted(_ALIAS, key=len, reverse=True)) + r")(?![\w$])")
COUNTRIES = tuple(COUNTRY_NAMES)


def countries_in(text: str) -> set[str]:
    """The countries a text names ('Slovenian envoy' -> {'Slovenia'}; 'South Sudan' is not also Sudan). Kenya is not
    one of them: every post is about Kenya."""
    return {_ALIAS[m.group(0)] for m in _COUNTRY.finditer(NOT_A_COUNTRY.sub(" ", str(text or "")))}


def guard_text(post: dict) -> str:
    import guard
    return guard._all_text(post)


def country_check(post: dict, same_story: bool = True):
    """A test for one report, `check(report) -> why not`, '' when its picture may belong to this post's story. A
    report is another country's story when its headline names a country this post never names, or (`same_story`:
    the report is meant to be this story's own) when the story is about a country (Indonesia) and the report never
    names it. A file picture of a person or a topic only needs the first. 29 Nov: an Indonesia trade post took its photo from
    KBC's 'Kenya, Slovenia move to deepen bilateral ties...', a picture of Zimbabwe's president with Mudavadi: the
    two shared only 'trade' and 'investment', and the fit check saw 'two officials in ornate chairs'."""
    told, about = countries_in(guard_text(post)), countries_in(story_line(post))

    def check(report: dict) -> str:
        named = countries_in(report.get("title", ""))
        extra = sorted(named - told)
        if extra:
            return f"about {extra[0]}"
        if same_story and about and not about & (named | countries_in(report.get("text", ""))):
            return f"not about {sorted(about)[0]}"
        return ""
    return check


def find_more(post: dict, have: list[str], n: int = 2, lead: bytes | None = None) -> list[tuple[bytes, dict]]:
    """More photos of the same story from the other reports (a different picture each, never the same report
    twice), so a Reel can show a new picture on each line. `have`: report links already used; `lead`: the lead
    photo, so the same picture from another outlet is not shown twice. A soft picture (a blurry TV still, a small
    photo blown up) is left out: one sharp photo on every line looks better than a smudge on one of them."""
    import hashlib
    import picture
    out, seen_links = [], set(have)
    seen = [picture.dhash(lead)] if lead else []
    seen_bytes = {hashlib.sha1(lead).hexdigest()} if lead else set()
    elsewhere = country_check(post)
    for s, item in _ranked(post):
        if len(out) >= n or item["link"] in seen_links:
            continue
        why = elsewhere(item)
        if why:   # "Nigeria records first Ebola case" is another country's picture, not this story's
            _note(f"    not {item['outlet']}: {why} ({item['title'][:60]})")
            continue
        got = _photo_of(item)
        if not got:
            continue
        h, digest = picture.dhash(got[0]), hashlib.sha1(got[0]).hexdigest()
        if digest in seen_bytes or any(picture.near_same(h, x) for x in seen):
            _note(f"    not {item['outlet']}: the same picture as one already used ({item['title'][:60]})")
            continue
        sharp = picture.detail(got[0])
        if sharp < picture.SOFT_BELOW:
            _note(f"    not {item['outlet']}: soft picture (detail {sharp}, {_size(got[0])}) ({item['title'][:60]})")
            continue
        why = picture.fits(got[0], story_line(post))
        if why != "":   # does not fit, or nobody could look: an extra picture is never used unseen
            _note(f"    not {item['outlet']}: {why or 'not looked at'} ({item['title'][:60]})")
            continue
        seen.append(h)
        seen_bytes.add(digest)
        seen_links.add(item["link"])
        _note(f"    also {item['outlet']} ({s}, detail {sharp}, {_size(got[0])}): {item['title'][:70]}")
        out.append((got[0], {**got[1], "kind": "posted"}))
    return out


def find(post: dict) -> tuple[bytes, dict] | None:
    """The lead photo of the best report of this post's story, with its credit. None if nothing fits.
    A post built on one report (material.py) only takes a photo from coverage of that same story: a photo of
    another politician on a post about a doctored image of a senator is a false picture."""
    import photos
    surname, words = terms_for(post)
    ranked = _ranked(post)
    _note(f"  posted for {post.get('id')}: {len(ranked)} matching reports (person '{surname}', names {names_for(post)[:4]}, "
          f"words {words[:5]})")
    import picture
    elsewhere = country_check(post)
    for s, item in ranked:
        why = elsewhere(item)
        if why:   # another country's story is another story, whatever words it shares with this one
            _note(f"    not {item['outlet']}: {why} ({item['title'][:60]})")
            continue
        got = _photo_of(item)
        if got:
            if picture.fits(got[0], story_line(post), person=photos.lead_person(post)):   # a clear "no"; unlooked, trusted
                _note(f"    not {item['outlet']}: does not fit the story ({item['title'][:60]})")
                continue
            # detail is logged for the lead (the thumbnail stays the best report's picture)
            _note(f"    picked {item['outlet']} ({s}, detail {picture.detail(got[0])}, {_size(got[0])}): {item['title'][:70]}")
            return got[0], {**got[1], "kind": "posted"}
    return None


def _photo_of(item: dict, check: bool = True) -> tuple[bytes, dict] | None:
    """The report's lead photo at full size, with its credit. The article page's og:image comes first: feeds often
    carry only a thumbnail (The Standard's are 300px), which fails the size check. `check`: skip the outlet's own
    graphics (picture.outlet_edit); off only to fetch a picture already used, so it can be judged on its own."""
    credit, candidates = item.get("credit", ""), []
    try:
        page_img, page_credit = _og_image(_get(item["link"]).decode("utf-8", "replace"))
        credit = credit or page_credit
        candidates.append(page_img)
    except Exception as e:
        _note(f"    {item['outlet']} page not read: {str(e)[:80]}")
    candidates.append(item.get("img", ""))
    seen = set()
    full = [u for c in candidates if c for u in _originals(urllib.parse.urljoin(item["link"], c))]
    for img in full:
        # a page's og:image can carry spaces or line breaks ("URL can't contain control characters", 29 Nov)
        img = urllib.parse.quote(img.strip(), safe=":/?#[]@!$&'()*+,;=%~")
        if img in seen:
            continue
        seen.add(img)
        if PAID.search(f"{credit} {img}"):
            _note(f"    skipped {item['outlet']}: agency photo ({credit[:60] or img[:60]})")
            return None
        try:
            data = _get(img)
        except Exception as e:
            _note(f"    skipped {item['outlet']} image: {str(e)[:80]}")
            continue
        if _check_image(data):   # (sizes below are logged so a too-strict limit shows up in photos.log)
            import picture
            edit = picture.outlet_edit(data) if check else ""
            if edit:   # the outlet's own graphic (a label, a headline, an inset): their edit, never under our design
                _note(f"    skipped {item['outlet']}: an edited graphic, not a photo ({edit}) ({img[:60]})")
                return None   # its other copies are the same graphic: the next report is checked instead
            who = _photographer(credit)
            line = f"Photo: {item['outlet']}" + (f" / {who}" if who and who.lower() not in item["outlet"].lower() else "")
            return data, {"credit": line, "url": item["link"], "outlet": item["outlet"], "title": item.get("title", "")}
        _note(f"    skipped {item['outlet']}: image too small or not a photo ({_size(data)}, {img[:70]})")
    return None


TOPIC_STOP = {"station", "stations", "photo", "image", "people", "office", "building", "street", "road", "city",
              "town", "market", "price", "prices", "cost", "costs", "news", "report", "kenyan", "kenya", "nairobi"}


def subject_pairs(query: str) -> list[tuple[str, str]]:
    """Two subject words side by side in a photo query, a thing named in two words ("modern data centre" gives
    ('data', 'centre'); "fuel station pump" gives none, since 'station' is not a subject word)."""
    import photos
    import videos
    tokens = [w.lower() for w in re.findall(r"[A-Za-z][\w-]+", query)]
    keep = set(photos._core(query)) - TOPIC_STOP - videos.GENERIC_WORDS
    return [(a, b) for a, b in zip(tokens, tokens[1:]) if a in keep and b in keep]


def topic_words(post: dict) -> list[str]:
    """What the post's pictures should show, as headline words: the photo query's subject words and the post's
    institutions (EPRA, KRA). Never a person's name: a topic photo must not stand in for someone in the story."""
    import photos
    import videos
    words = [w for w in photos._core(str(post.get("photo_query") or post.get("broll_query") or ""))
             if w not in TOPIC_STOP and w not in videos.GENERIC_WORDS]
    words += [n for n in names_for(post) if n in INSTITUTIONS]
    return list(dict.fromkeys(words))[:5]


def find_topic(post: dict, n: int = 2, have: list[str] | None = None, seen: list[bytes] | None = None) -> list[tuple[bytes, dict]]:
    """Photos from other recent reports on the same subject (a fuel post: reports whose headline says fuel, petrol
    or EPRA), when the story's own picture can't be used or to mix more pictures into a Reel. Each one passes the
    outlet-graphic check, has no stranger's face filling it, is sharp, and is not a picture already used. Labelled
    "File photo" with its outlet. Never on an allegation: a file picture beside an accusation tells a story."""
    import hashlib
    import guard
    import photos
    import picture
    if guard.CRIME_WORDS.search(guard._all_text(post)):
        return []
    words = topic_words(post)
    if not words:
        return []
    pairs = subject_pairs(str(post.get("photo_query") or post.get("broll_query") or ""))
    now = dt.datetime.now(dt.timezone.utc)
    used = set(have or [])
    hashes = [picture.dhash(b) for b in seen or []]
    digests = {hashlib.sha1(b).hexdigest() for b in seen or []}
    elsewhere = country_check(post, same_story=False)
    hits = []
    for x in feed_items():
        if x["link"] in used or (x["when"] is not None and now - x["when"] > dt.timedelta(days=FILE_DAYS)):
            continue
        title = x["title"].lower()
        # a word of a two-word subject counts only with its partner: "data centre" is not "Diamond Biz Centre" (an
        # Optica shop) or "critical data breached" (a hooded hacker), the pictures a data-centre Reel got on 29 Nov,
        # both passed by the AI look. A subject word on its own ("fuel") still counts.
        alone = {w for a, b in pairs for w in (a, b) if not (_has(title, a) and _has(title, b))}
        k = sum(_has(title, w) for w in words if w not in alone)
        if k and not elsewhere(x):
            hits.append((k, x["when"] or now, x))
    hits.sort(key=lambda t: (-t[0], -t[1].timestamp()))
    _note(f"  topic photos for {post.get('id')}: {len(hits)} recent reports on {words}")
    out = []
    for _, _, item in hits[:10]:
        if len(out) >= n:
            break
        got = _photo_of(item)
        if not got:
            continue
        data = got[0]
        h, digest = picture.dhash(data), hashlib.sha1(data).hexdigest()
        if digest in digests or any(picture.near_same(h, x) for x in hashes):
            continue
        if picture.detail(data) < picture.SOFT_BELOW or not photos.faces_ok(data):
            _note(f"    not {item['outlet']}: soft or a face fills it ({item['title'][:60]})")
            continue
        why = picture.fits(data, story_line(post))
        if why != "":   # 'stage' matched "Lawyers Stage Protests" for a concert story (22 Nov): look before using
            _note(f"    not {item['outlet']}: {why or 'not looked at'} ({item['title'][:60]})")
            continue
        hashes.append(h)
        digests.add(digest)
        used.add(item["link"])
        _note(f"    topic photo from {item['outlet']}: {item['title'][:70]}")
        out.append((data, {**got[1], "kind": "topic", "credit": got[1]["credit"].replace("Photo:", "File photo:", 1)}))
    return out


GNEWS_SEARCH = "https://news.google.com/rss/search?"
_EVENT_CACHE: dict[str, list[dict]] = {}


def event_query(post: dict) -> str:
    """What to search the news for: the person by the name the post uses, plus the story's own distinctive names
    ('bien alusa continua'); without a person, the distinctive names and the first subject words."""
    import photos
    m = post.get("material") if isinstance(post.get("material"), dict) else {}
    if m.get("kind") == "future" and post.get("event_query"):   # The World Is Building: the world report's own words
        return str(post["event_query"])   # (its script also names the Kenyan side, which is another story)
    surname, words = terms_for(post)
    own = {w.lower() for w in re.findall(r"[A-Za-z'-]{3,}", str(post.get("who", "")))}
    seen = {**post, "line": f"{post.get('line') or ''}. " + ". ".join(str(b) for b in post.get("beats") or [])}
    names = [n for n in names_for(seen) if n != surname and n not in own and n not in photos.TITLES]
    parts = ([surname] if surname else []) + names[:2]
    if len(parts) < 2:
        parts += words[:3 - len(parts)]
    return " ".join(parts) if len(parts) >= 2 else ""


def event_reports(post: dict, get=None) -> list[dict]:
    """Recent reports from any newsroom about this post's story, found by searching Google News (our own feeds
    carry a few outlets only: on 22 Nov they had one report on Bien's album, with cover art as its picture).
    Each: {link (the newsroom's own article), outlet, title, when}. Cached for the run."""
    import gnews
    import xml.etree.ElementTree as ET
    q = event_query(post)
    if not q:
        return []
    if q in _EVENT_CACHE:
        return _same_story_only(post, _EVENT_CACHE[q])
    get = get or (lambda url: _get(url, timeout=20))
    url = GNEWS_SEARCH + urllib.parse.urlencode({"q": f"{q} when:30d", "hl": "en-KE", "gl": "KE", "ceid": "KE:en"})
    out = []
    try:
        root = ET.fromstring(get(url))
        for it in list(root.iter("item"))[:5]:
            title = (it.findtext("title") or "").rsplit(" - ", 1)[0]
            outlet = it.findtext("source") or ""
            try:
                link = gnews.real_link(it.findtext("link") or "")
            except Exception:
                continue
            if link and "news.google.com" not in link:
                out.append({"link": link, "outlet": outlet, "title": title, "credit": "", "text": ""})
    except Exception as e:
        _note(f"  news search '{q}' failed: {str(e)[:100]}")
    _note(f"  news search '{q}' for {post.get('id')}: {len(out)} reports")
    _EVENT_CACHE[q] = out
    return _same_story_only(post, out)


def _same_story_only(post: dict, reports: list[dict]) -> list[dict]:
    """The search results that are this news post's story (own_story). Google News answers our search words with its
    first five results whatever they are about: a post on State House's budget carried quotes from a PBS report on
    US redistricting, and a Kenyan PAYE post a UK contractors' site's picture and its quote. Pictures, quotes and
    handles are all read from this list, so it is cut here, once."""
    own = own_story(post)
    kept = [x for x in reports if not own(x)]
    if len(kept) < len(reports):
        _note(f"    news search: left out {len(reports) - len(kept)} about another story ("
              + "; ".join(f"{x.get('outlet', '')}: {str(x.get('title') or '')[:50]}" for x in reports if own(x)) + ")")
    return kept


def search_event(post: dict, have: list[str] | None = None) -> tuple[bytes, dict] | None:
    """A photo of this story from any newsroom's report of it (event_reports), when our feeds have none that can
    be used. The picture passes the outlet-graphic check (cover art and flyers are left out) and is seen to fit
    the story. Credited to its newsroom."""
    import photos
    import picture
    if _accused_text(post):
        return None
    elsewhere = country_check(post)
    for item in event_reports(post):   # (already cut to this story's reports: _same_story_only)
        if item["link"] in (have or []):
            continue
        why = elsewhere(item)
        if why:
            _note(f"    not {item['outlet']}: {why} ({item['title'][:60]})")
            continue
        got = _photo_of(item)
        if not got:
            continue
        why = picture.fits(got[0], story_line(post), person=photos.lead_person(post))
        if why != "":
            _note(f"    not {item['outlet']}: {why or 'not looked at'} ({item['title'][:60]})")
            continue
        _note(f"    picked {item['outlet']} from the news search: {item['title'][:70]}")
        return got[0], {**got[1], "kind": "posted"}
    return None


def _accused_text(post: dict) -> bool:
    import guard
    return bool(guard.CRIME_WORDS.search(guard._all_text(post)))


def find_named(post: dict) -> tuple[bytes, dict] | None:
    """A file photo when no report of this exact story has one: the newest report whose HEADLINE names the post's
    person (by surname) or, failing that, its institution by acronym (IEBC, KRA, EPRA). Never by place: a report
    that merely mentions Iten or Mombasa is usually about something else. Labelled "File photo"."""
    import photos
    surname = terms_for(post)[0]
    first = (photos.full_name(str(post.get("who", ""))).split() or [""])[0].lower()
    bodies = [n for n in names_for(post) if n in INSTITUTIONS and n in acronyms_for(post)]
    keys = ([surname] if surname else []) + [b for b in bodies if b != surname][:2]
    now = dt.datetime.now(dt.timezone.utc)

    real = photos._surname(str(post.get("who", "")))

    def names_it(x: dict, key: str) -> bool:
        if not re.search(rf"\b{re.escape(key)}(?:'s|’s)?\b", x["title"].lower()):   # 'omar' is not 'omare'
            return False
        if key != surname or key != real or not first:   # a stage name ('Bien') has no first name before it
            return True
        # a person: no OTHER first name right before the surname ("Ilhan Omar" is not Hassan Omar; "CS Ruku",
        # "President Ruto" and "Opiyo Wandayi" are fine)
        for m in re.finditer(rf"\b([A-Z][a-z]+)\s+{re.escape(surname)}\b", f"{x['title']} {x['text']}", re.I):
            w = m.group(1).lower()
            if m.group(1)[0].isupper() and w != first and w not in photos.TITLES and not photos.INSTITUTION.match(w):
                return False
        return True
    elsewhere = country_check(post, same_story=False)   # Mudavadi with Zimbabwe's president is not a file photo of him
    for key in keys:
        hits = [x for x in feed_items()
                if names_it(x, key) and (x["when"] is None or now - x["when"] <= dt.timedelta(days=FILE_DAYS))
                and not elsewhere(x)]
        hits.sort(key=lambda x: (x["when"] or now), reverse=True)
        _note(f"  file photo for {post.get('id')}: {len(hits)} recent reports name '{key}'")
        for item in hits[:4]:
            got = _photo_of(item)
            if got:
                import picture
                why = picture.fits(got[0], story_line(post), person=photos.lead_person(post))
                if why != "":   # a picture from another story is only used once it has been seen to fit this one
                    _note(f"    not {item['outlet']}: {why or 'not looked at'} ({item['title'][:60]})")
                    continue
                _note(f"    file photo from {item['outlet']}: {item['title'][:70]}")
                return got[0], {**got[1], "kind": "file", "credit": got[1]["credit"].replace("Photo:", "File photo:", 1)}
    return None


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "Ruto State House"
    got = find({"id": "cli", "event_query": q, "who": q, "publish_at": dt.datetime.now(dt.timezone.utc).isoformat()})
    print(got[1] if got else "nothing found")
