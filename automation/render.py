"""
render.py — turns content/posts.json into finished Kenya on Record designs (PNG).

    python render.py                      # render everything in content/posts.json
    python render.py --only neno-ai       # render one post by id
    python render.py --file my_week.json  # render another content file
    python render.py --sheet              # also write a contact sheet of all renders

Each post names a template (templates/<name>.html.j2) and a background colour.
Shapes are generated from the post's seed, so every post gets its own
irregular composition, and re-rendering gives the identical image.

Requires: pip install jinja2 playwright  (then: playwright install chromium)
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import zlib
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup, escape

import brandkit as bk

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
ROOT = HERE.parent
FONTS = (ROOT / "assets" / "fonts").as_uri()
LOGO = ROOT / "assets" / "logo" if brands.MAIN else brands.HOME / "logo"
OUT = brands.EXPORTS

SIZES = {
    "post": (1080, 1350),       # Instagram / Facebook / LinkedIn portrait
    "story": (1080, 1920),      # Stories, Reels/TikTok covers, WhatsApp Status
    "square": (1080, 1080),
    "youtube": (2560, 1440),
    "x": (1500, 500),
    "facebook": (1640, 720),     # Page cover: upload 2x of 820x360; desktop shows 820x312, mobile 640x360
    "fbgroup": (1640, 856),      # Group cover: desktop shows the middle 1640x664
    "avatar": (1080, 1080),
}
DARK_BGS = {"usiku", "jacaranda", "chai", "shuka", "udongo", "jua"}
FLAG_BGS = {"shuka", "chai", "jua"}   # red and green fields: the logo goes one-colour white


def fit(text: str, max_width: float, base: float, char_em: float = 0.78) -> int:
    """Largest font size (<= base) that keeps every line of `text` (no wrapping) within max_width, Unbounded ExtraBold."""
    import textfit
    return min(textfit.fit_display(line, max_width, 1, base) for line in (_fitted(text).split("\n") or [""]))


SMALL_WORDS = {"vs", "v", "and", "of", "the", "in", "on", "at", "for", "to", "a", "an", "or"}


def headline_case(text: str) -> str:
    """A search as a headline: 'nottm forest vs man city' -> 'Nottm Forest vs Man City'. Words already capitalised
    (KMTC, iPhone) stay as typed; small words stay small unless they come first."""
    words = str(text or "").split()
    return " ".join(w if (any(c.isupper() for c in w) or (i and w.lower() in SMALL_WORDS)) else w[:1].upper() + w[1:]
                    for i, w in enumerate(words))


def fitw(text: str, width: float, lines: int, base: float, char_em: float = 0.68) -> int:
    """Largest size (<= base) at which `text` fits in `lines` lines of `width` px (Unbounded ExtraBold).
    Measured with the real font (textfit), so a long single word shrinks instead of spilling out.
    `char_em` is kept for old callers; it only matters for text the font file can't measure."""
    import textfit
    return textfit.fit_display(_fitted(text), width, lines, base)


def arrow(x1, y1, x2, y2, color, width=7, bend=0.35) -> str:
    """Hand-drawn curved arrow from (x1, y1) to (x2, y2)."""
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    dx, dy = x2 - x1, y2 - y1
    cx, cy = mx - dy * bend, my + dx * bend
    ang = math.atan2(y2 - cy, x2 - cx)
    head = 26
    a1, a2 = ang + math.radians(150), ang - math.radians(150)
    h1 = (x2 + math.cos(a1) * head, y2 + math.sin(a1) * head)
    h2 = (x2 + math.cos(a2) * head, y2 + math.sin(a2) * head)
    return (f'<path d="M{x1},{y1} Q{cx:.1f},{cy:.1f} {x2},{y2} M{h1[0]:.1f},{h1[1]:.1f} L{x2},{y2} '
            f'L{h2[0]:.1f},{h2[1]:.1f}" fill="none" stroke="{color}" stroke-width="{width}" '
            f'stroke-linecap="round" stroke-linejoin="round"/>')


def radius(seed: int) -> str:
    """An irregular CSS border-radius, so text boxes look hand-cut instead of rounded rectangles."""
    rnd = random.Random(seed)
    h = [rnd.randint(18, 110) for _ in range(4)]   # horizontal radii, px
    v = [rnd.randint(18, 70) for _ in range(4)]    # vertical radii, px
    return " ".join(f"{x}px" for x in h) + " / " + " ".join(f"{y}px" for y in v)


COMIC = {"panel_top": [158, 498, 838], "panel_h": 330, "scale": 1.12, "spot": {"left": 185, "right": 895},
         "bubble_w": 360, "slot_a": 322, "slot_b": 322, "a_top": 30, "b_top": 142, "gap": 12, "inset": 12}


def comic_layout(panels: list[dict], width: int, seed: int) -> list[dict]:
    """Positions characters and speech bubbles for a 3-panel comic.

    Each side may have `say` (speech, tail to the head) and/or `sms`
    (dark phone bubble, tail to the phone). Slot A sits top-left of centre,
    slot B lower-right; a character's own speech takes the slot on its side.
    """
    out = []
    for i, p in enumerate(panels):
        top = COMIC["panel_top"][i]
        ground = top + COMIC["panel_h"] - 34
        chars, bubbles = [], []
        for side in ("left", "right"):
            c = p.get(side)
            if not c:
                continue
            x = COMIC["spot"][side]
            pose = c.get("pose", "stand") if c["who"] != "jua" else None
            if c["who"] == "jua":
                head = (x, ground - 100)
                phone = None
            else:
                j = bk.skeleton(x, ground, pose, COMIC["scale"])
                head = j["head"]
                phone = (j["r_hand"][0], j["r_hand"][1] - 14 * COMIC["scale"]) if c.get("sms") else None
            chars.append({**c, "x": x, "ground": ground, "pose": pose or "stand"})
            own, other = ("a", "b") if side == "left" else ("b", "a")
            if c.get("say"):
                bubbles.append({"text": c["say"], "sms": False, "slot": own, "target": head})
            if c.get("sms"):
                bubbles.append({"text": c["sms"], "sms": True, "slot": other, "target": phone})
        slots_used = [b["slot"] for b in bubbles]
        if len(slots_used) != len(set(slots_used)):
            raise ValueError(f"panel {i + 1}: at most one speech and one SMS bubble, from different sides")
        # Bubble heights come from the real font (textfit), so slot B always clears slot A,
        # and a panel whose lines cannot fit is rejected here, which the guard reports at draft time.
        import textfit
        bubbles.sort(key=lambda b: b["slot"])
        a_bottom = None
        limit = top + COMIC["panel_h"] - COMIC["inset"]
        for b in bubbles:
            bw = COMIC["bubble_w"]
            h = textfit.bubble_height(b["text"], b["sms"])
            if b["slot"] == "a":
                left, btop = COMIC["slot_a"], top + COMIC["a_top"]
                a_bottom = btop + h
            else:
                left = width - COMIC["slot_b"] - bw
                btop = max(top + COMIC["b_top"], (a_bottom or 0) + COMIC["gap"])
                if btop + h > limit:  # short first bubble: slot B may rise into the free space above
                    btop = max(top + COMIC["a_top"], (a_bottom or 0) + COMIC["gap"], limit - h)
            if btop + h > limit:
                raise ValueError(f"panel {i + 1}: the bubble text is too long to fit ({round(btop + h - limit)}px over); "
                                 "shorten the lines in this panel")
            tx, ty = b["target"]
            ax = left + 10 if tx < left else left + bw - 10
            b.update(left=left, top=btop, radius=radius(seed + i * 7 + (1 if b["slot"] == "a" else 3)),
                     tail=(ax, btop + 22, tx + (26 if tx < left else -26), ty - 6, ax, btop + 62))
        out.append({"top": top, "bg": p["bg"], "chars": chars, "bubbles": bubbles})
    return out


def mark(text: str) -> Markup:
    """Headline emphasis: the writer wraps the 1-3 words that hit hardest in *asterisks*; they get the red marker.
    Also keeps hyphenated words whole, like nobreak."""
    import re as _re
    safe = str(escape(text))
    # trailing punctuation rides inside the marker, so it never floats after the marker's padding ("Sh7bn .")
    safe = _re.sub(r"\*([^*\n]{1,60})\*([.,!?;:]*)", r"<mark>\1\2</mark>", safe)
    return Markup(_re.sub(r"(?<![<\w/])(\w+-\w+)", r'<span style="white-space:nowrap">\1</span>', safe))


BEAT = {"min": 1.5, "max": 3.4, "base": 0.9, "per_word": 0.3}   # seconds on screen per Reel beat


def beat_seconds(text: str) -> float:
    """How long one Reel line stays up: enough to read it twice at a fast scroll."""
    n = len(plain(text).split())
    import guard
    top = 5.5 if guard.quote_beat(text) else BEAT["max"]   # someone's exact words are longer: time to read them
    return round(min(top, max(BEAT["min"], BEAT["base"] + BEAT["per_word"] * n)), 2)


def beat_marks(text: str) -> list[tuple[str, bool, bool]]:
    """beat_tokens plus, for each word, whether the next word is in the same *marker*: the template closes the gap
    between them, so "McDonald Mariga" reads as one red block and still wraps cleanly onto two lines."""
    toks = beat_tokens(text)
    return [(w, m, bool(m and k + 1 < len(toks) and toks[k + 1][1])) for k, (w, m) in enumerate(toks)]


def beat_tokens(text: str) -> list[tuple[str, bool]]:
    """Words of a beat, each flagged if it sits inside a *marker*."""
    out, marked = [], False
    for part in re.split(r"(\*)", str(text)):
        if part == "*":
            marked = not marked
            continue
        for w in part.split():
            if out and re.fullmatch(r"[.,!?;:…)\]\"'”’]+", w):   # "*Sh7bn*." : punctuation sticks to its word
                out[-1] = (out[-1][0] + w, out[-1][1])
            else:
                out.append((w, marked))
    return out


COUNTABLE = re.compile(r"^(?:K?Sh|\$|US\$)\s?\d|^\d[\d,]*(?:\.\d+)?\s?(?:%|(?:pc|bn|b|m|k|million|billion|trillion)\b)|"
                       r"^\d{1,3}(?:,\d{3})+", re.I)


def counts(word: str) -> bool:
    """A marked figure that is an amount ("Sh32", "56.7%", "Sh4bn", "557,930"): it counts up on screen. A phone
    line (719), a day count, a year or a code is not an amount and never rolls."""
    w = re.sub(r"^[^\w$]+|[^\w%]+$", "", str(word))
    return bool(COUNTABLE.match(w))


def _fitted(text) -> str:
    """For measuring: each *marker* edge counts as a narrow glyph, covering the marker's side padding."""
    return str(text).replace("*", "i")


def plain(text) -> str:
    """Text as measured and counted: without the *emphasis* markers."""
    return str(text).replace("*", "")


def nobreak(text: str) -> Markup:
    """Keep hyphenated words (M-PESA, e-mail) on one line."""
    import re as _re
    return Markup(_re.sub(r"(\S+-\S+)", r'<span style="white-space:nowrap">\1</span>', str(escape(text))))


def _safe(fn):
    """Wrap an SVG-returning helper so Jinja inserts its markup unescaped."""
    return lambda *a, **k: Markup(fn(*a, **k))


def _grain_tile(size: int = 256, seed: int = 7) -> str:
    """A tileable noise PNG as a data URI (replaces a per-frame SVG turbulence filter)."""
    import base64
    import io

    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    noise = rng.normal(128, 38, (size, size)).clip(0, 255).astype("uint8")
    buf = io.BytesIO()
    Image.fromarray(noise, "L").save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


GRAIN_URI = _grain_tile()


def make_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(["html", "j2"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    svg_helpers = {
        "blob": bk.blob, "blob_outline": bk.blob_outline, "squiggle": bk.squiggle, "kanga": bk.kanga_band, "dots": bk.dots,
        "leaf": bk.leaf, "confetti": bk.confetti, "mascot": bk.mascot, "arrow": arrow,
        "stick": bk.stick, "aurora": bk.aurora, "orbit": bk.orbit, "circuit": bk.circuit, "circuit_kanga": bk.circuit_kanga, "pixel_sun": bk.pixel_sun,
    }
    env.globals.update({k: _safe(v) for k, v in svg_helpers.items()})
    env.filters["nb"] = nobreak
    env.filters["mark"] = mark
    env.filters["plain"] = plain
    env.filters["headline"] = headline_case
    import guard as _guard
    env.globals.update(beat_seconds=beat_seconds, beat_tokens=beat_tokens, beat_marks=beat_marks, counts=counts,
                       quote_beat=_guard.quote_beat)
    env.globals.update(GLOW=Markup(bk.GLOW_DEFS), comic_layout=comic_layout, C=bk.C, ON=bk.ON, fit=fit, fitw=fitw, radius=radius, brand=bk.BRAND)
    return env


def _plain_date(text: str) -> str:
    """"2026-11-08" as people write it, "08 Nov 2026" (the writer sometimes gives a date in ISO form)."""
    import datetime as _dt
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not m:
        return text
    try:
        return f"{_dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))):%d %b %Y}"
    except ValueError:
        return text


def _dateline(post: dict) -> str:
    """The day the post goes out ("12 Oct 2026"): a dated post reads as news, not as a poster."""
    import datetime as _dt
    try:
        d = _dt.datetime.fromisoformat(str(post.get("publish_at")))
    except ValueError:
        d = _dt.datetime.now()
    return f"{d.day} {d:%b %Y}"


def stake_line(chart: list[dict], litres) -> str:
    """What the rise means in the viewer's pocket, computed from the same figures as the chart: the extra cost of a
    fill-up of the first fuel in the chart. Empty when the post does not ask for it (`stake_litres`)."""
    try:
        n = int(litres)
    except (TypeError, ValueError):
        return ""
    if not chart or n <= 0:
        return ""
    c = chart[0]
    extra = round((c["new"] - c["old"]) * n, 2)
    word = "more" if extra >= 0 else "less"
    return f"A {n}-litre fill-up of {str(c['label']).lower()} now costs Sh{abs(extra):,.2f} {word}."


def build_html(env: Environment, post: dict, motion: bool = False, reel: bool = False, measure: bool = False) -> str:
    kind = post.get("size", "post")
    W, H = SIZES[kind]
    bg_name = post.get("bg", "usiku")
    dark = bg_name in DARK_BGS
    ctx = {
        **post,
        "W": W, "H": H,
        "bg": bk.C[bg_name], "bg_name": bg_name,
        "ink": bk.ON[bg_name], "dark": dark,
        "seed": int(post.get("seed", zlib.crc32(post["id"].encode()) % 10**6)),
        "colors": bk.C, "palette": bk.P,
        "font_faces": Markup(bk.font_faces(FONTS)),
        "logo_on_light": (LOGO / "wordmark-on-light.svg").as_uri(),
        # on red and green the red sun would vanish: one-colour white logo there
        "logo_on_dark": (LOGO / ("wordmark-mono-light.svg" if bg_name in FLAG_BGS else "wordmark-on-dark.svg")).as_uri(),
        "logo_stacked": (LOGO / ("stacked-mono-light.svg" if bg_name in FLAG_BGS else "stacked-on-dark.svg" if dark
                                 else "stacked-on-light.svg")).as_uri(),
        "icon_uri": (LOGO / {"jua": "icon-red.svg", "shuka": "icon-red.svg", "maziwa": "icon-paper.svg"}.get(bg_name, "icon-night.svg")).as_uri(),
        "motion": motion, "reel": reel,
        "dateline": _dateline(post),
        "context_line": " · ".join(_plain_date(str(post[k]).strip()) for k in ("where", "when") if str(post.get(k) or "").strip()),
        "symbol": "",   # the illustrated symbols are retired from the designs (kept in data for the writer)
    }
    ink = post.get("ink") or {}
    ctx["ink_css"] = Markup("\n".join(
        ".layer" + "".join(f" > :nth-child({int(i)})" for i in path.split("/")) + f" {{ color: {col} !important; }}"
        for path, col in ink.items() if path and all(i.isdigit() for i in path.split("/")) and re.fullmatch(r"#[0-9A-F]{6}", col)))
    person = post.get("person_file")
    photo = post.get("photo_file")
    if person and Path(person).exists() and post["template"] in PERSON_TEMPLATES:
        # A real, named person (someone we celebrate, or a public office holder on the record): their real photo
        ctx.update(photo_uri=Path(person).as_uri(), photo_credit=post.get("person_credit") or "", person_shown=True)
    elif photo and Path(photo).exists() and post["template"] in PHOTO_TEMPLATES and not post.get("chart"):   # a chart Reel carries its own visual, no third-party photo
        civic = post["template"] in {"money", "straight", "promise", "sauti", "kumbuka", "scorecard"} or post.get("series") in {"See Through It"}
        # real photos are not illustrative, and a flag or a logo says what it is in its own credit
        civic = civic and post.get("photo_kind") not in {"event", "yours", "posted", "file", "mark"}
        ctx.update(photo_uri=Path(photo).as_uri(),
                   photo_credit=("Illustrative photo · " if civic else "") + (post.get("photo_credit") or ""))
    ctx["chart"] = []
    if post.get("chart"):   # rise = new - old, computed here so the figures on screen can't drift from the data
        ctx["chart"] = [{**c, "rise": round(c["new"] - c["old"], 2)} for c in post["chart"]]
        ctx["stake"] = stake_line(post["chart"], post.get("stake_litres"))
    ctx["photo_band"] = 0
    ctx["photo_fy"], ctx["photo_fx"] = 30, 50
    # a beat Reel with real footage: frames are drawn transparent and video.py lays them over the moving clip
    vf = post.get("video_file")
    full_footage = bool(post["template"] == "reel" and vf and Path(vf).is_file())
    bf = post.get("broll_file")
    ctx["broll"] = bool(post["template"] == "reel" and not full_footage and bf and Path(bf).is_file() and ctx.get("photo_uri"))
    ctx["video_bg"] = full_footage or ctx["broll"]   # frames drawn transparent where the footage shows through
    ctx["footage_label"] = str(post.get("broll_label") or "Illustrative footage")
    ctx["video_credit"] = (post.get("video_credit") or "") if full_footage else ""
    ctx["shots"], ctx["seq"] = [], []
    ctx["card"] = False   # True: the pictures sit whole in a card under the header (see reel.html.j2)
    ctx["footage_slot"] = False
    ctx["open_top"] = OPEN_TOP
    import teams
    ctx["accent"] = teams.accent_for(post)   # a club's colour for a club's story; None keeps the brand red
    # the Reel's look (brand.json "reel_look"; a post's own "look" wins, "plain" asks for the dark card): "glass" =
    # the photo blurred full screen behind a frosted frame and a frosted panel for the lines
    ctx["look"] = str(post.get("look") or bk.BRAND.get("reel_look") or "")
    ctx["card_w"], ctx["card_h"] = card_size(W)
    if ctx.get("photo_uri") and not full_footage:
        from urllib.parse import unquote, urlparse
        shown = Path(unquote(urlparse(ctx["photo_uri"]).path))
        ctx["photo_band"] = photo_band(shown, W)
        ctx["photo_fx"], ctx["photo_fy"] = focus(shown)
        if post.get("photo_kind") == "mark":   # flags or a logo drawn in a 4:5 card's upper part (marks.py): the
            ctx["photo_fx"], ctx["photo_fy"] = 50, 0   # Reel's 4:3 card shows that part, from the top
        if post["template"] == "reel" and not post.get("person_file"):
            # a beat Reel shows every picture of the story it has, a different one on each line
            info = post.get("shot_info") if isinstance(post.get("shot_info"), list) else []
            extra = [(Path(f).resolve(), k + 1) for k, f in enumerate(post.get("extra_photos") or []) if f and Path(f).is_file()]
            paths = [shown] + [f for f, _ in extra]
            meta = [info[0] if info else {}] + [info[k] if k < len(info) else {} for _, k in extra]
            spots = [(ctx["photo_fx"], ctx["photo_fy"]) if not i else focus(f) for i, f in enumerate(paths)]
            ctx["shots"] = [{"uri": f.as_uri(), "fx": spots[i][0], "fy": spots[i][1],
                             "credit": str((meta[i] or {}).get("credit") or (ctx.get("photo_credit") if not i else "") or "")}
                            for i, f in enumerate(paths)]
            ctx["photo_band"] = 0
            ctx["card"] = ctx["look"] == "glass" or any(not fills_frame(f, W, H) for f in paths)   # one layout for all the pictures
            ctx["card_w"], ctx["card_h"] = card_size(W)
            if ctx["look"] == "glass":   # the pictures run edge to edge, as tall as they allow (see open_height)
                ctx["card_w"], ctx["card_h"] = W, open_height(paths, W)
            # a TV clip (its own graphics cut off) or a document (receipt.py) plays in the pictures' place (video.footage_graph)
            ctx["footage_slot"] = bool(ctx["broll"] and ctx["look"] == "glass" and post.get("footage_from") in {"tv", "document"})
            for sh, f in zip(ctx["shots"], paths):
                sh["fit"] = (card_fit(f, ctx["card_w"], ctx["card_h"], OPEN_SOFT) if ctx["look"] == "glass"
                             else card_fit(f, *card_size(W))) if ctx["card"] else None
            beats_n = len(post.get("beats") or [])
            ctx["seq"] = (match_shots(post.get("beats") or [], [str((m or {}).get("title") or "") for m in meta])
                          if not ctx["broll"] and len(paths) > 1 else shot_sequence(beats_n, len(paths), ctx["broll"]))
            fixed = post.get("shot_seq")   # a post that sets which picture goes on each line (the quiz's reveal)
            if isinstance(fixed, list) and len(fixed) == beats_n and all(isinstance(k, int) and 0 <= k < len(paths) for k in fixed):
                ctx["seq"] = fixed
            else:   # the line that gives someone's words shows them: the TV clip of them saying it, else their picture
                sp = post.get("speaker_shot")   # [line, k]: k counts the lead as 0 and every extra picture, shown or not
                if isinstance(sp, list) and len(sp) == 2 and isinstance(sp[1], int) and sp[1] > 0:
                    k = next((n for n, (_, j) in enumerate(extra, 1) if j == sp[1]), None)   # where it is among those shown
                    sp = [sp[0], k] if k is not None else None
                ctx["seq"] = place_speaker(ctx["seq"], sp, len(paths))
                said = post.get("footage_quote")
                if ctx["broll"] and isinstance(said, int) and not isinstance(said, bool):
                    ctx["seq"] = place_speaker(ctx["seq"], [said, -1], len(paths))
    import mtaa
    if post["template"] in mtaa.TEMPLATES:   # Mtaa Mode: the timings and the cast its templates animate with
        ctx["m"] = mtaa.context(post)
        ctx["logo_on_dark"] = (LOGO / "wordmark-on-dark.svg").as_uri()
    return env.get_template(f"{post['template']}.html.j2").render(**ctx)


def place_speaker(seq: list[int], spot, photos: int) -> list[int]:
    """`spot` = [line, picture]: that line shows that picture (-1: the footage), and the speaker's picture shows on
    no other line (it belongs beside their words). The line it leaves keeps a picture not beside it. The first line
    keeps the lead picture (it is the cover) unless the speaker's words open the Reel."""
    if not (isinstance(spot, list) and len(spot) == 2 and all(isinstance(x, int) for x in spot)):
        return seq
    line, shot = spot
    if not (0 <= line < len(seq) and -1 <= shot < photos) or (line == 0 and shot != 0):
        return seq
    out = list(seq)
    out[line] = shot
    if shot > 0:
        others = [k for k in range(photos) if k != shot]
        for i in range(len(out)):
            if i != line and out[i] == shot:
                prev, nxt = out[i - 1] if i else None, out[i + 1] if i + 1 < len(out) else None
                out[i] = next((k for k in others if k not in (prev, nxt)), others[0])
    return out


def shot_sequence(beats: int, photos: int, broll: bool) -> list[int]:
    """What is behind each line: a photo's index, or -1 for the moving footage. The first line is always the lead
    news photo (it is the thumbnail). With footage, footage and the other photos take turns after it."""
    if beats <= 0 or photos <= 0:
        return []
    if not broll:
        return [i % photos for i in range(beats)]
    seq, nxt = [0], 1
    for i in range(1, beats):
        if i % 2:
            seq.append(-1)
        else:
            seq.append(nxt % photos)
            nxt += 1
    return seq


def match_shots(beats: list[str], titles: list[str]) -> list[int]:
    """Which picture goes behind each line, when the pictures come from different reports: the first line keeps
    the lead photo (it is the thumbnail); a picture goes on the line that shares two or more words with its
    report's headline ("Police teargas disrupts the meeting" goes on the teargas line); the other lines show the
    pictures not seen yet, then all of them in turn, never the same picture on two lines in a row."""
    import guard
    n, k = len(beats), len(titles)
    if n <= 0 or k <= 0:
        return []
    if k == 1:
        return [0] * n
    seq: list[int | None] = [0] + [None] * (n - 1)
    stems = [guard._stems(render_plain(b)) for b in beats]
    pairs = sorted(((len(stems[i] & guard._stems(titles[j])), i, j) for i in range(1, n) for j in range(1, k)),
                   key=lambda t: (-t[0], t[1], t[2]))
    used: set[int] = set()
    for score, i, j in pairs:
        if score >= 2 and seq[i] is None and j not in used:
            seq[i] = j
            used.add(j)
    queue = [j for j in range(1, k) if j not in used]
    turn = 0
    for i in range(1, n):
        if seq[i] is not None:
            continue
        if queue:
            seq[i] = queue.pop(0)
            continue
        for _ in range(k):
            cand, turn = turn % k, turn + 1
            if cand != seq[i - 1] and (i + 1 >= n or cand != seq[i + 1]):
                break
        seq[i] = cand
    return [int(x) for x in seq]


def render_plain(text: str) -> str:
    return re.sub(r"\*", "", str(text))


FULL_MAX = 1.2   # a picture enlarged more than this to fill the whole 9:16 frame looks soft: it goes in the card
CARD_FILL_MAX = 1.3   # a picture enlarged more than this to fill the card is shown whole inside it instead
CARD_MARGIN = 72      # the card's edges sit on the text margin


def card_size(width: int) -> tuple[int, int]:
    """The 4:3 card a news photo sits in, edge to edge between the text margins."""
    w = width - 2 * CARD_MARGIN
    return w, round(w * 3 / 4)


OPEN_TOP, OPEN_MIN, OPEN_MAX = 250, 540, 760   # the open layout's picture: under Instagram's top bar, 2:1 to ~10:7
OPEN_SOFT = 1.6   # the open layout enlarges a picture at most this much (a 700px photo to the full 1080 width)


def open_height(paths: list, width: int) -> int:
    """How tall the pictures run in the open layout: edge to edge across the frame and as tall as every one of the
    story's pictures can be cropped to without being enlarged more than OPEN_SOFT (a 1600x900 or 1200x675 photo
    fills 1080x760; a 700x350 one 1080x560), so pictures, not empty background, fill the top of the frame. One
    height for every picture: the lines under it never jump."""
    from PIL import Image
    tall = []
    for f in paths:
        try:
            with Image.open(f) as im:
                w, h = im.size
            tall.append(h * OPEN_SOFT)
        except Exception:
            continue
    return int(max(OPEN_MIN, min(OPEN_MAX, min(tall) if tall else OPEN_MIN)))


def card_fit(path: Path, cw: int, ch: int, most: float = None) -> dict | None:
    """None: the picture fills the card (cropped to 4:3) without being enlarged much. Otherwise the size and place
    of the whole picture in the card, so a small one (700x350) is enlarged 1.3x instead of 2x: centred across,
    sitting on the card's bottom edge, so its credit stays right under it and the lines don't move."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        return None
    if max(cw / w, ch / h) <= (most or CARD_FILL_MAX):
        return None
    s = min(cw / w, ch / h, most) if most else min(cw / w, ch / h)   # `most`: never enlarged past it
    fw, fh = round(w * s), round(h * s)
    return {"w": fw, "h": fh, "x": (cw - fw) // 2, "y": ch - fh}


def fills_frame(path: Path, width: int, height: int, zoom: float = 1.1) -> bool:
    """True when the picture is big enough to fill the whole frame sharply, camera moves included. A landscape news
    photo almost never is (1200x675 would be blown up 2.8x), so it sits whole in the card instead."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        return False
    return max(width / w, height / h) * zoom <= FULL_MAX


BAND_BELOW = 1000   # a photo narrower than this would be blown up to fill a full post or Reel


def photo_band(path: Path, width: int) -> int:
    """For a small photo (news sites publish at 700-840px): the height it takes at full canvas width, so the design
    shows it sharp at its own shape over a blurred copy of itself, instead of stretching it 2-4x to fill the frame.
    0 for a photo big enough to fill the frame."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        return 0
    return round(width * h / w) if w < BAND_BELOW else 0


def focus(path: Path, default: tuple[int, int] = (50, 30)) -> tuple[int, int]:
    """Where a cropped photo is anchored, in percent (left to right, top to bottom): on the largest face when there
    are people, so the face sits in the picture whatever the crop (a governor's head must never be cut off at the
    top; a wide news photo cropped to the card must not cut off the person at its edge), else `default`. Same YuNet
    detector as photos.faces_ok."""
    try:
        import cv2
        import photos
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            return default
        h, w = img.shape[:2]
        img = cv2.resize(img, (900, max(1, int(h * 900 / max(w, 1)))))
        det = cv2.FaceDetectorYN.create(str(photos.FACE_MODEL), "", (img.shape[1], img.shape[0]), 0.75)
        _, faces = det.detect(img)
    except Exception:
        return default
    if faces is None or not len(faces):
        return default
    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])[:4]
    fx = max(0, min(100, round(100 * (x + fw / 2) / img.shape[1])))
    fy = max(0, min(100, round(100 * (y + fh * 0.2) / img.shape[0])))   # a little above the eyes: hair stays in
    return fx, fy


def focus_y(path: Path, default: int = 30) -> int:
    return focus(path, (50, default))[1]


def hero_beat(box: list, w: int, h: int) -> dict:
    """Motion graphics, beat 1: the symbol starts big at centre stage (below the headline), then flies to its slot.
    Returns the offset from its final spot to centre stage, and the opening scale."""
    x, y, size = box
    return {"hx": round(w / 2 - (x + size / 2)), "hy": round(h * 0.6 - (y + size / 2)), "hk": round(min(2.1, 560 / size), 3)}


# Obstacles for symbol placement: text by its real line boxes (short lines leave room beside them),
# cards/pills/stickers by their full box, plus the footer.
OBSTACLES_JS = """
() => {
  const c = document.getElementById('canvas').getBoundingClientRect();
  const out = [];
  const add = (r) => { if (r.width > 1 && r.height > 1) out.push([r.left - c.left, r.top - c.top, r.right - c.left, r.bottom - c.top]); };
  const solid = (el) => {
    const s = getComputedStyle(el);
    const bg = s.backgroundColor, a = bg.startsWith('rgba') ? parseFloat(bg.split(',')[3]) : (bg === 'transparent' ? 0 : 1);
    return a > 0.02 || s.backdropFilter !== 'none' || parseFloat(s.borderTopWidth) > 0 || el instanceof SVGElement || el.tagName === 'IMG';
  };
  for (const el of document.querySelectorAll('.layer > *, .foot, .top > *')) {
    if (el.matches('.symbol, svg.mascot')) continue;
    if (el.matches('.foot') || solid(el)) { add(el.getBoundingClientRect()); continue; }
    const range = document.createRange(); range.selectNodeContents(el);
    for (const r of range.getClientRects()) add(r);
    el.querySelectorAll('*').forEach(k => { if (solid(k)) add(k.getBoundingClientRect()); });
  }
  return {w: c.width, h: c.height, rects: out};
}
"""
SYMBOL = {"min": 150, "max": 420, "pad": 22, "margin": 40, "cell": 4}

# Legibility: every line of text vs the real pixels behind it (text fill hidden, shadows kept, since halos count)
TEXT_JS = """
() => {
  const c = document.getElementById('canvas').getBoundingClientRect();
  const out = [];
  const walker = document.createTreeWalker(document.querySelector('.layer'), NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    if (!n.textContent.trim()) continue;
    const el = n.parentElement, cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
    const m = cs.color.match(/[\\d.]+/g).map(Number);
    if (m.length > 3 && m[3] === 0) continue;
    if (el.closest('svg')) continue;   // SVG text is artwork (fills), checked by eye in the symbol sheet
    // Text on its own solid chip (sticker, stamp, pill): judge it against that colour, not the pixels around a tilted box
    let solid = null;
    for (let a = el; a && !a.classList.contains('layer'); a = a.parentElement) {
      const bg = getComputedStyle(a).backgroundColor.match(/[\\d.]+/g);
      if (bg && (bg.length < 4 || parseFloat(bg[3]) >= 0.9)) { solid = bg.slice(0, 3).map(Number); break; }
    }
    const rg = document.createRange(); rg.selectNodeContents(n);
    for (const r of rg.getClientRects()) {
      if (r.width < 6 || r.height < 6) continue;
      const path = []; for (let a = el; a && !a.classList.contains('layer'); a = a.parentElement) path.unshift([...a.parentElement.children].indexOf(a) + 1);
      out.push({text: n.textContent.trim().slice(0, 30), rgb: m.slice(0, 3), px: parseFloat(cs.fontSize), solid, path: path.join('/'),
                box: [r.left - c.left, r.top - c.top, r.right - c.left, r.bottom - c.top]});
    }
  }
  return out;
}
"""
HIDE_TEXT_CSS = ".layer, .layer * { color: transparent !important; -webkit-text-fill-color: transparent !important; text-decoration-color: transparent !important; }"


def _lum(rgb) -> float:
    def ch(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


INK = ["maziwa", "white", "usiku"]   # adaptive ink candidates: paper, white, night


def _ratio(a: float, b: float) -> float:
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def _hex(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def adaptive_ink(page, texts: list[dict]) -> dict[str, str]:
    """For text that can't be read against what's behind it, the brand colour that reads best there.
    Keeps the designer's colour whenever it passes; returns {element path: css colour}."""
    fixes: dict[str, str] = {}
    for t, bgs in _backgrounds(page, texts):
        if t.get("solid") or not t.get("path"):
            continue   # text on its own chip: the chip's design decides
        need = 3.0 if t["px"] >= 24 else 4.5
        fg = _lum(t["rgb"])
        if min(_ratio(fg, b) for b in bgs) >= need:
            continue
        options = []
        for name in INK:
            rgb = (255, 255, 255) if name == "white" else _hex(bk.C[name])
            options.append((min(_ratio(_lum(rgb), b) for b in bgs), name, rgb))
        passing = [o for o in options if o[0] >= need]
        best = passing[0] if passing else max(options)
        # a path may carry several lines: keep the colour that works for all of them
        prev = fixes.get(t["path"])
        if prev is None or best[0] < need:
            fixes[t["path"]] = "#{:02X}{:02X}{:02X}".format(*best[2])
    return fixes


def _backgrounds(page, texts: list[dict]):
    import io
    import numpy as np
    from PIL import Image
    handle = page.add_style_tag(content=HIDE_TEXT_CSS)
    img = np.asarray(Image.open(io.BytesIO(page.locator("#canvas").screenshot())).convert("RGB")).astype(float)
    handle.evaluate("el => el.remove()")
    for t in texts:
        if t.get("solid"):
            yield t, [_lum(t["solid"])]
            continue
        l, tp, r, b = (int(max(0, v)) for v in t["box"])
        patch = img[tp:b, l:r]
        if patch.size == 0:
            continue
        lums = np.apply_along_axis(_lum, 1, patch.reshape(-1, 3)[:: max(1, patch.shape[0] * patch.shape[1] // 400)])
        yield t, list(np.percentile(lums, [10, 90]))


def contrast_issues(page, texts: list[dict]) -> list[dict]:
    """Screens the canvas with text fill hidden and checks each text line against the pixels behind it."""
    import io
    import numpy as np
    from PIL import Image
    handle = page.add_style_tag(content=HIDE_TEXT_CSS)
    img = np.asarray(Image.open(io.BytesIO(page.locator("#canvas").screenshot())).convert("RGB")).astype(float)
    handle.evaluate("el => el.remove()")
    issues, seen = [], set()
    for t in texts:
        fg = _lum(t["rgb"])
        if t.get("solid"):
            bgs = [_lum(t["solid"])]
        else:
            l, tp, r, b = (int(max(0, v)) for v in t["box"])
            patch = img[tp:b, l:r]
            if patch.size == 0:
                continue
            # the darkest-case and lightest-case backgrounds: text must read against 80% of what's behind it
            lums = np.apply_along_axis(_lum, 1, patch.reshape(-1, 3)[:: max(1, patch.shape[0] * patch.shape[1] // 400)])
            bgs = np.percentile(lums, [10, 90])
        worst = min((max(fg, bg) + 0.05) / (min(fg, bg) + 0.05) for bg in bgs)
        need = 3.0 if t["px"] >= 24 else 4.5
        key = t["text"]
        if worst < need and key not in seen:
            seen.add(key)
            issues.append({"level": "error" if worst < need * 0.72 else "warn",
                           "what": f"low contrast {worst:.1f}:1 (needs {need:.0f}:1) on '{key}'"})
    return issues


def free_square(w: int, h: int, rects: list, anchor: tuple[float, float] | None = None) -> list[int] | None:
    """Largest square (min..max px) that touches no obstacle; ties go to the spot nearest the anchor."""
    import numpy as np
    k, pad, m = SYMBOL["cell"], SYMBOL["pad"], SYMBOL["margin"]
    gw, gh = w // k, h // k
    occ = np.zeros((gh, gw), dtype=np.int32)
    for l, t, r, b in rects:
        x0, y0 = max(0, int((l - pad) // k)), max(0, int((t - pad) // k))
        x1, y1 = min(gw, int((r + pad) // k) + 1), min(gh, int((b + pad) // k) + 1)
        occ[y0:y1, x0:x1] = 1
    mk = m // k
    occ[:mk, :] = occ[-mk:, :] = 1
    occ[:, :mk] = occ[:, -mk:] = 1
    sat = np.pad(occ.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    ax, ay = anchor or (w * 0.74, h * 0.6)
    for size in range(SYMBOL["max"], SYMBOL["min"] - 1, -10):
        n = size // k
        if n > gw or n > gh:
            continue
        blocked = sat[n:, n:] - sat[:-n, n:] - sat[n:, :-n] + sat[:-n, :-n]
        ys, xs = np.nonzero(blocked == 0)
        if len(xs):
            cx, cy = (xs + n / 2) * k, (ys + n / 2) * k
            i = int(np.argmin((cx - ax) ** 2 + (cy - ay) ** 2))
            return [int(xs[i] * k), int(ys[i] * k), size]
    return None


def place_symbol(page, env: Environment, post: dict, tmp_dir: Path) -> None:
    """Retired with the illustrated symbols: the editorial designs carry no floating art. Kept as a no-op
    so older callers keep working."""
    post.pop("symbol_box", None)


def _place_symbol_legacy(page, env: Environment, post: dict, tmp_dir: Path) -> None:
    import symbols
    has_person = bool(post.get("person_file")) and post["template"] in PERSON_TEMPLATES and Path(post["person_file"]).exists()
    if not has_person and (not post.get("symbol") or post["template"] in NO_SYMBOL or post.get("symbol") not in symbols.SYMBOLS):
        return
    tmp = tmp_dir / f".{post['id']}-measure.html"
    tmp.write_text(build_html(env, post, measure=True), encoding="utf-8")
    page.goto(tmp.as_uri())
    page.evaluate("document.fonts.ready.then(() => window.__fit ? window.__fit() : 1)")
    m = page.evaluate(OBSTACLES_JS)
    tmp.unlink()
    box = free_square(int(m["w"]), int(m["h"]), m["rects"])
    if box:
        post["symbol_box"] = box
    else:
        post.pop("symbol_box", None)


# Layouts that show a real, named person with their real photo (rights/licence required: guard.py):
# spotlight celebrates; straight, money and cap can show the public office holder on the record
PERSON_TEMPLATES = {"spotlight", "straight", "money", "cap", "promise", "sauti", "scorecard", "reel"}
# Layouts that take a real photo across the top of the canvas
PHOTO_TEMPLATES = {"cover", "kesho", "spotlight", "money", "still", "straight", "hack", "decode", "build", "glasspoll",
                   "africa", "cap", "usiibiwe", "promise", "sauti", "kumbuka", "scorecard", "reel", "kenya", "whosaid"}
# Templates where Jua is a character in the scene (keep it), or that are brand assets
NO_SYMBOL = {"vichekesho", "pov", "avatar", "banner", "intro"}
# Templates whose mascot is decoration: a symbol replaces it in the same, collision-checked spot
SYMBOL_IN_MASCOT_SLOT = {"hack", "decode", "cap", "usiibiwe", "still", "glasspoll", "cover", "kesho", "tool",
                         "ukweli", "neno", "makanga", "shosh", "hapa", "poll", "africa"}


QA_JS = """
() => {
  const canvas = document.getElementById('canvas').getBoundingClientRect();
  const skip = '.sticker, .stamp, svg.mascot, .pnum, .save';
  const blocks = [...document.querySelectorAll('.layer > *, .foot, .top > *, .credit')]
    .filter(el => !el.matches(skip))
    .map(el => ({ el, r: el.getBoundingClientRect() }))
    .filter(b => b.r.width > 2 && b.r.height > 2);
  const name = (el) => (el.className && el.className.baseVal === undefined ? el.className : el.tagName).toString().split(' ').slice(0, 2).join('.') || el.tagName;
  const issues = [];
  const tol = 6;
  for (const b of blocks) {
    const r = b.r;
    if (r.left < canvas.left - tol || r.top < canvas.top - tol || r.right > canvas.right + tol || r.bottom > canvas.bottom + tol)
      issues.push({ level: 'error', what: `'${name(b.el)}' runs off the canvas` });
    [b.el, ...b.el.querySelectorAll('*')].forEach(c => {
      if (c instanceof SVGElement || c.clientWidth === 0) return;
      if (c.scrollWidth > c.clientWidth + 4)
        issues.push({ level: 'error', what: `text wider than its box in '${name(b.el)}'` });
      if (getComputedStyle(c).overflow === 'hidden' && c.scrollHeight > c.clientHeight + 4)
        issues.push({ level: 'error', what: `text cut off at the bottom of '${name(b.el)}'` });
    });
  }
  // The hero symbol is checked against real text lines / solid boxes (the same way it was placed)
  const sym = document.querySelector('.layer > svg.symbol');
  if (sym) {
    const s = sym.getBoundingClientRect(), inset = s.width * 0.05;   // art keeps a 5% margin inside its box
    const S = {left: s.left + inset, top: s.top + inset, right: s.right - inset, bottom: s.bottom - inset};
    const solid = (el) => { const cs = getComputedStyle(el), bg = cs.backgroundColor;
      const a = bg.startsWith('rgba') ? parseFloat(bg.split(',')[3]) : (bg === 'transparent' ? 0 : 1);
      return a > 0.02 || cs.backdropFilter !== 'none' || parseFloat(cs.borderTopWidth) > 0 || el instanceof SVGElement || el.tagName === 'IMG'; };
    for (const b of blocks) {
      if (b.el === sym) continue;
      let rects = [];
      if (b.el.matches('.foot') || solid(b.el)) rects = [b.r];
      else { const rg = document.createRange(); rg.selectNodeContents(b.el); rects = [...rg.getClientRects()];
             b.el.querySelectorAll('*').forEach(k => { if (solid(k)) rects.push(k.getBoundingClientRect()); }); }
      for (const r of rects) {
        const w = Math.min(r.right, S.right) - Math.max(r.left, S.left), h = Math.min(r.bottom, S.bottom) - Math.max(r.top, S.top);
        if (w > 6 && h > 6) { issues.push({ level: 'error', what: `symbol covers '${name(b.el)}' (${Math.round(w)}x${Math.round(h)}px)` }); break; }
      }
    }
  }
  for (let i = 0; i < blocks.length; i++) {
    if (blocks[i].el === sym) continue;
    for (let j = i + 1; j < blocks.length; j++) {
      if (blocks[j].el === sym) continue;
      const a = blocks[i].r, b = blocks[j].r;
      const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (w > 8 && h > 8) {
        const area = w * h, small = Math.min(a.width * a.height, b.width * b.height);
        if (area > 0.04 * small)
          issues.push({ level: 'error', what: `'${name(blocks[i].el)}' collides with '${name(blocks[j].el)}' (${Math.round(w)}x${Math.round(h)}px)` });
      }
    }
  }
  return issues;
}
"""


def render(posts: list[dict], out_dir: Path, sheet: bool = False, qa: dict | None = None) -> list[Path]:
    from playwright.sync_api import sync_playwright

    env = make_env()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2600, "height": 2000})
        for post in posts:
            place_symbol(page, env, post, out_dir)
            tmp = out_dir / f".{post['id']}.html"
            post.pop("ink", None)
            for attempt in range(2):   # lay out, fix unreadable ink, lay out again with the fixes
                tmp.write_text(build_html(env, post), encoding="utf-8")
                page.goto(tmp.as_uri())
                page.evaluate("document.fonts.ready.then(() => window.__fit ? window.__fit() : 1)")
                page.evaluate("Promise.all([...document.images].map(i => i.decode().catch(() => {})))")
                if attempt:
                    break
                fixes = adaptive_ink(page, page.evaluate(TEXT_JS))
                if not fixes:
                    break
                post["ink"] = fixes
            target = out_dir / f"{post['id']}.png"
            page.locator("#canvas").screenshot(path=str(target))
            issues = page.evaluate(QA_JS) + [i for i in contrast_issues(page, page.evaluate(TEXT_JS)) if i["level"] == "error"]
            if qa is not None:
                qa[post["id"]] = issues
            for i in issues:
                print(f"    ⚠ QA {post['id']}: {i['what']}")
            tmp.unlink()
            written.append(target)
            print(f"  ✓ {target.name}")
        browser.close()
    if sheet and written:
        contact_sheet(written, out_dir / "_contact-sheet.png")
    return written


def contact_sheet(files: list[Path], target: Path, col_w: int = 360, cols: int = 4) -> None:
    from PIL import Image

    thumbs = []
    for f in files:
        im = Image.open(f).convert("RGB")
        thumbs.append(im.resize((col_w, int(im.height * col_w / im.width))))
    rows = [thumbs[i:i + cols] for i in range(0, len(thumbs), cols)]
    height = sum(max(t.height for t in r) + 16 for r in rows) + 16
    sheet = Image.new("RGB", (cols * (col_w + 16) + 16, height), "#2a2140")
    y = 16
    for r in rows:
        x = 16
        for t in r:
            sheet.paste(t, (x, y))
            x += col_w + 16
        y += max(t.height for t in r) + 16
    sheet.save(target)
    print(f"  ✓ {target.name}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Render Kenya on Record designs")
    ap.add_argument("--file", default=str(HERE / "content" / "posts.json"))
    ap.add_argument("--only", help="render a single post id")
    ap.add_argument("--out", default=None, help="output folder (default: exports/<collection>)")
    ap.add_argument("--sheet", action="store_true", help="write a contact sheet")
    args = ap.parse_args()

    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    posts = data["posts"]
    if args.only:
        posts = [p for p in posts if p["id"] == args.only]
        if not posts:
            print(f"No post with id '{args.only}'", file=sys.stderr)
            return 1
    out_dir = Path(args.out) if args.out else OUT / data.get("collection", "posts")
    print(f"Rendering {len(posts)} design(s) → {out_dir}")
    render(posts, out_dir, sheet=args.sheet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
