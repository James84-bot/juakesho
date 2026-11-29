"""
marks.py — what a story is about, when no photo of the story fits: the flags of the countries it names, or the logo
of the body it is about. 29 Nov, James: "if photos aren't matching switch to related things eg flags, logos".

Both come from Wikimedia Commons, and only under a licence we may use (public domain, CC0, CC BY, CC BY-SA), with the
credit on the post. A logo is found through Wikidata's "logo image" (P154), which only ever names a Commons file, so a
non-free logo is never fetched. Each mark is drawn on a plain ground at the 4:3 of the news card, with room at the edges,
so nothing is cropped. A mark never needs the picture check: it states nothing the story doesn't (the countries are the
ones its headline names, the logo is the body it names).
"""
from __future__ import annotations

import html
import io
import json
import re
import urllib.parse

WIKIDATA = "https://www.wikidata.org/w/api.php"
# The still is 4:5 and lays the headline over the lower half; the Reel shows a 4:3 band from 30% down. A mark drawn in
# the upper part of a 4:5 card sits in both whole (29 Nov review: on a 4:3 card the still cropped the flags at the edges
# and the headline covered them). MARK_TOP and MARK_BOTTOM are that part, as shares of the height.
SIZE = (1080, 1350)
MARK_TOP, MARK_BOTTOM = 0.13, 0.39
FLAG_GROUND, LOGO_GROUND = (16, 20, 24), (246, 246, 243)
MAX_FLAGS = 3

# Commons names a few flags differently from the way headlines name the country ("Flag of Turkey.svg").
FLAG_NAME = {"US": "United States", "UK": "United Kingdom", "UAE": "United Arab Emirates",
             "DRC": "Democratic Republic of the Congo", "China": "People's Republic of China", "Türkiye": "Turkey",
             "Ivory Coast": "Côte d'Ivoire", "Taiwan": "Republic of China", "Vatican": "Vatican City",
             "Bosnia": "Bosnia and Herzegovina", "Gambia": "The Gambia"}
# a Kenyan story names Kenya, or a Kenyan city or leader ("Indonesia opened trade talks in Nairobi")
KENYA = re.compile(r"\b(?:Kenya(?:n|ns|'s|’s)?|Nairobi|Mombasa|Kisumu|Nakuru|Eldoret|Ruto|Mudavadi|State House)\b")

# The bodies Kenyan news names most, by the words a headline uses, and the name Wikidata knows them by. No party,
# club or federation: no party colours and no club crests (22 Nov rule, teams.py). `home`: the
# entry must say it is Kenyan (several countries have a "National Police Service" or a "Capital Markets Authority").
ORGS = [
    (r"\bKRA\b|Kenya Revenue Authority", "Kenya Revenue Authority", True),
    (r"\bIEBC\b|Independent Electoral and Boundaries Commission", "Independent Electoral and Boundaries Commission", True),
    (r"\bEACC\b|Ethics and Anti-Corruption Commission", "Ethics and Anti-Corruption Commission", True),
    (r"\bCBK\b|Central Bank of Kenya", "Central Bank of Kenya", True),
    (r"\bKPLC\b|Kenya Power\b", "Kenya Power and Lighting Company", True),
    (r"\bKenGen\b", "Kenya Electricity Generating Company", True),
    (r"\bEPRA\b|Energy and Petroleum Regulatory Authority", "Energy and Petroleum Regulatory Authority", True),
    (r"\bNTSA\b|National Transport and Safety Authority", "National Transport and Safety Authority", True),
    (r"\bKeNHA\b|Kenya National Highways Authority", "Kenya National Highways Authority", True),
    (r"\bKPA\b|Kenya Ports Authority", "Kenya Ports Authority", True),
    (r"\bKenya Railways\b", "Kenya Railways Corporation", True),
    (r"\bKAA\b|Kenya Airports Authority", "Kenya Airports Authority", True),
    (r"\bKEBS\b|Kenya Bureau of Standards", "Kenya Bureau of Standards", True),
    (r"\bKWS\b|Kenya Wildlife Service", "Kenya Wildlife Service", True),
    (r"\bKDF\b|Kenya Defence Forces", "Kenya Defence Forces", True),
    (r"\bTSC\b|Teachers Service Commission", "Teachers Service Commission", True),
    (r"\bKNUT\b", "Kenya National Union of Teachers", True),
    (r"\bHELB\b", "Higher Education Loans Board", True),
    (r"\bKNEC\b", "Kenya National Examinations Council", True),
    (r"\bSHA\b|Social Health Authority", "Social Health Authority", True),
    (r"\bNSE\b|Nairobi Securities Exchange", "Nairobi Securities Exchange", True),
    (r"\bLSK\b|Law Society of Kenya", "Law Society of Kenya", True),
    (r"\bKEMRI\b", "Kenya Medical Research Institute", True),
    (r"\bKenyatta National Hospital\b|\bKNH\b", "Kenyatta National Hospital", True),
    (r"\bUniversity of Nairobi\b", "University of Nairobi", True),
    (r"\bSafaricom\b", "Safaricom", True),
    (r"\bM-?Pesa\b", "M-Pesa", False),
    (r"\bKenya Airways\b", "Kenya Airways", True),
    (r"\bEquity Bank\b", "Equity Bank", True),
    (r"\bKCB\b", "KCB Group", True),
    # the world's technology companies, for the tech posts (not Apple, Amazon or Intel: in a Kenyan story those are
    # as often apples, the rainforest or intelligence)
    (r"\bMicrosoft\b", "Microsoft", False), (r"\bGoogle\b", "Google", False), (r"\bNvidia\b|\bNVIDIA\b", "Nvidia", False),
    (r"\bOpenAI\b", "OpenAI", False), (r"\bAWS\b|Amazon Web Services", "Amazon Web Services", False),
    (r"\bHuawei\b", "Huawei", False), (r"\bSamsung\b", "Samsung", False), (r"\bIBM\b", "IBM", False),
    (r"\bTSMC\b", "TSMC", False), (r"\bStarlink\b", "Starlink", False), (r"\bSpaceX\b", "SpaceX", False),
    (r"\bTesla\b", "Tesla, Inc.", False), (r"\bAlibaba\b", "Alibaba Group", False),
]


def _note(msg: str) -> None:
    import photos
    photos._note(msg)


def _json(url: str) -> dict:
    import photos
    return json.loads(photos._get(url))


def _plain(v: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", v or "")).strip()


def commons_file(title: str, width: int = 900) -> tuple[bytes, dict] | None:
    """A Commons file by its name, rendered as a PNG `width` wide (an SVG flag or logo too), with its licence and
    author. None when it does not exist or its licence asks more than a credit."""
    import photos
    title = title if title.startswith("File:") else f"File:{title}"
    q = urllib.parse.urlencode({"action": "query", "titles": title, "redirects": 1, "prop": "imageinfo",
                                "iiprop": "url|extmetadata|mime", "iiurlwidth": width, "format": "json"})
    pages = _json(f"{photos.COMMONS}?{q}").get("query", {}).get("pages", {})
    page = next((p for p in pages.values() if p.get("imageinfo")), None)
    if not page:
        return None
    info = page["imageinfo"][0]
    md = info.get("extmetadata", {})
    lic = _plain(md.get("LicenseShortName", {}).get("value", ""))
    if not photos._licence_ok(lic):
        _note(f"  mark {title}: licence '{lic}' needs more than a credit")
        return None
    data = photos._get(info.get("thumburl") or info["url"])
    return data, {"licence": lic, "artist": _plain(md.get("Artist", {}).get("value", ""))[:50],
                  "url": info.get("descriptionurl", "")}


# Only a country's own name calls for its flag. Its people, a city or a leader tell posted.country_check that a report
# is about that country, but in a Kenyan headline they are often something at home: Somali traders in Eastleigh, the
# Gaza and Taliban gangs of Kayole, Congo in Kawangware, EU talks in Brussels, an AU summit in Addis Ababa. A foreign
# flag on one of those says something the story does not (29 Nov review).
ALSO_NAMED = {"DR Congo", "Democratic Republic of Congo", "Democratic Republic of the Congo", "United States", "USA",
              "U.S.", "U.S.A.", "United Kingdom", "U.K.", "Britain", "United Arab Emirates", "Côte d'Ivoire",
              "Côte d’Ivoire", "Cote d'Ivoire", "Turkiye", "Czechia", "Holland", "Swaziland", "Cabo Verde", "Burma",
              "Holy See"}


def countries(post: dict) -> list[str]:
    """The flags a story calls for, Kenya first when its headline names Kenya: the countries its headline names by
    their own names, in the order it names them. The World Is Building is about the other country alone: a Kenya and
    Japan pair read as a deal between the two (29 Nov review), so it takes the world report's countries only."""
    import posted
    m = post.get("material") if isinstance(post.get("material"), dict) else {}
    world = m.get("kind") == "future"
    line = posted.NOT_A_COUNTRY.sub(" ", str(m.get("title") or "") if world else posted.story_line(post))
    first: dict[str, int] = {}
    for m in posted._COUNTRY.finditer(line):
        country = posted._ALIAS[m.group(0)]
        if m.group(0) == country or m.group(0) in ALSO_NAMED:
            first.setdefault(country, m.start())
    found = sorted(first, key=first.get)
    if not found:
        return []
    if world:
        return found[:MAX_FLAGS]
    return (["Kenya"] if KENYA.search(line) else []) + found[:MAX_FLAGS - 1]


def flag(country: str) -> tuple[bytes, dict] | None:
    name = FLAG_NAME.get(country, country)
    for title in (f"Flag of {name}.svg", f"Flag of the {name}.svg"):
        got = commons_file(title)
        if got:
            return got
    return None


def flags(post: dict) -> tuple[bytes, dict] | None:
    """The flags of the countries the story is about, side by side (a Kenya-Indonesia trade story: both)."""
    want = countries(post)
    if not want:
        return None
    got = []
    for c in want:
        f = flag(c)
        if not f:
            _note(f"  flags for {post.get('id')}: no usable flag of {c}")
            return None   # half a pair would say something else
        got.append((c, *f))
    pd = all(re.match(r"(public domain|pd\b|cc0)", x[2]["licence"], re.I) for x in got)
    credit = "Flags: Wikimedia Commons" + (" (public domain)" if pd else " (" + "; ".join(
        f"{c}: {x['artist'] or 'unknown'}, {x['licence']}" for c, _, x in got) + ")")
    _note(f"  flags for {post.get('id')}: {', '.join(want)}")
    return board([d for _, d, _ in got], "flags"), {
        "credit": credit, "url": got[0][2]["url"], "kind": "mark", "mark": "flags", "countries": want}


def org_of(post: dict) -> tuple[str, bool] | None:
    """The body the story is about: the first one its headline (or its `who`) names."""
    import posted
    text = posted.story_line(post) + " " + str(post.get("who") or "")
    hits = [(m.start(), name, home) for rx, name, home in ORGS for m in [re.search(rx, text)] if m]
    return (min(hits)[1], min(hits)[2]) if hits else None


def _current(claims: list[dict]) -> str | None:
    """Today's logo among a body's logos: the one Wikidata ranks preferred, else one with no end date, newest start
    first. 29 Nov: Microsoft came back with its 1980 logo, the first of several listed."""
    live = [c for c in claims if c.get("rank") != "deprecated"]
    pool = [c for c in live if c.get("rank") == "preferred"] or \
        [c for c in live if "P582" not in (c.get("qualifiers") or {})] or live

    def start(c: dict) -> str:
        q = (c.get("qualifiers") or {}).get("P580") or [{}]
        return str((((q[0].get("datavalue") or {}).get("value")) or {}).get("time") or "")
    for c in sorted(pool, key=start, reverse=True):
        value = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(value, str) and value:
            return value
    return None


def logo_file(name: str, home: bool) -> str | None:
    """The Commons file Wikidata gives as `name`'s logo (P154), when Wikidata's entry is that body."""
    q = urllib.parse.urlencode({"action": "wbsearchentities", "search": name, "language": "en", "limit": 5,
                                "format": "json"})
    for hit in _json(f"{WIKIDATA}?{q}").get("search", []):
        said = str((hit.get("match") or {}).get("text") or hit.get("label") or "")
        if said.lower() != name.lower():
            continue
        if home and not re.search(r"\bKenya", str(hit.get("description") or "")):
            continue
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": hit["id"], "props": "claims", "format": "json"})
        claims = _json(f"{WIKIDATA}?{q}").get("entities", {}).get(hit["id"], {}).get("claims", {})
        found = _current(claims.get("P154", []))
        if not found:
            _note(f"  logo: Wikidata's {hit['id']} ({said}) lists no free logo")
        return found
    _note(f"  logo: no Wikidata entry is {name}" + (" (in Kenya)" if home else ""))
    return None


def logo(post: dict) -> tuple[bytes, dict] | None:
    """The logo of the body the story is about, on a light ground."""
    org = org_of(post)
    if not org:
        return None
    name, home = org
    title = logo_file(name, home)
    if not title:
        _note(f"  logo for {post.get('id')}: Wikidata has no free logo of {name}")
        return None
    got = commons_file(title, width=1200)
    if not got:
        return None
    data, info = got
    _note(f"  logo for {post.get('id')}: {name} ({title})")
    return board([data], "logo"), {
        "credit": f"Logo: {name} / Wikimedia Commons, {info['licence']}", "url": info["url"], "kind": "mark",
        "mark": "logo", "org": name}


def board(images: list[bytes], kind: str) -> bytes:
    """Flags in a row, or a logo on a light plate, on a dark 4:5 ground, in the band between MARK_TOP and MARK_BOTTOM
    (see SIZE). A flag gets a thin light edge, so a white one (Japan) does not melt into the ground."""
    from PIL import Image, ImageDraw
    W, H = SIZE
    canvas = Image.new("RGB", SIZE, FLAG_GROUND)
    draw = ImageDraw.Draw(canvas)
    pics = [Image.open(io.BytesIO(b)).convert("RGBA") for b in images]
    top, bottom = H * MARK_TOP, H * MARK_BOTTOM
    pad = 56 if kind == "logo" else 0                      # the logo's plate around it
    gap = 80 if len(pics) > 1 else 0
    box_w = (W * (0.7 if kind == "logo" else 0.84) - 2 * pad - gap * (len(pics) - 1)) / len(pics)
    box_h = bottom - top - 2 * pad
    sized = []
    for im in pics:
        k = min(box_w / im.width, box_h / im.height)
        sized.append(im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS))
    row_w = sum(x.width for x in sized) + gap * (len(sized) - 1)
    row_h = max(x.height for x in sized)
    x0, y0 = (W - row_w) // 2, round((top + bottom - row_h) / 2)
    if kind == "logo":
        draw.rounded_rectangle([x0 - pad, y0 - pad, x0 + row_w + pad, y0 + row_h + pad], radius=28, fill=LOGO_GROUND)
    x = x0
    for im in sized:
        y = y0 + (row_h - im.height) // 2
        canvas.paste(im, (x, y), im)
        if kind == "flags":
            draw.rectangle([x - 1, y - 1, x + im.width, y + im.height], outline=(255, 255, 255), width=2)
        x += im.width + gap
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=92)
    return out.getvalue()
