"""
receipt.py — the document itself on screen: a page of a real PDF (a Gazette notice, a court ruling, a budget line)
with the exact words a post rests on found, zoomed into and highlighted, as moving footage for a Reel.

The clip takes the photo's place in the Reel (like a TV clip): the first line keeps the news photo (the cover), then
the page appears, the camera moves in to the passage and a highlighter runs along it, and it holds there.

Nothing is drawn that the document doesn't hold: the words must be found in the PDF's own text layer, word for word
(case, punctuation and line-end hyphens aside). A scanned PDF with no text, or words that aren't there, gives no clip.

Uses poppler's pdftotext (word boxes) and pdftoppm (the page as an image), and ffmpeg. No network.

    python receipt.py doc.pdf "the exact words" out.mp4     # a clip, to check by eye
"""
from __future__ import annotations

import html
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FPS = 30
W, H = 1080, 760          # the open layout's picture slot is 1080 wide and at most 760 tall (render.OPEN_MAX);
SAFE = 540                # it is cropped from the centre to as little as 540 (render.OPEN_MIN): keep what matters there
MIN_WORDS, MAX_WORDS = 4, 60   # a passage, not a phrase that could be anywhere, nor a whole page
INK = (14, 12, 11)        # brand night (#0E0C0B): around the paper
MARK = (255, 214, 0)      # highlighter yellow, multiplied onto the paper so the print stays black
MARK_ALPHA = 0.62
MAX_DPI, MIN_DPI = 300, 110
ESTABLISH, MOVE, SWEEP = 0.6, 1.4, 1.0   # seconds: the whole page, the move in, the highlighter

_WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>')
_LINE = re.compile(r"<line\b|</line>")
_PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')


def tools() -> str:
    """What's missing to make a clip here ('' when nothing is)."""
    need = [t for t in ("pdftotext", "pdftoppm", "pdfseparate", "ffmpeg") if not shutil.which(t)]
    return ", ".join(need)


def norm(token: str) -> str:
    """A word as compared: lower case, letters and digits only ("Sh2,500" -> "sh2500", "“Act”" -> "act")."""
    return "".join(c for c in token.lower() if c.isalnum())


def words_of(text: str) -> list[str]:
    """The words someone typed, as compared (punctuation-only pieces such as a dash drop out)."""
    return [w for w in (norm(t) for t in text.replace("-\n", "").split()) if w]


def pages(pdf: Path) -> list[dict]:
    """Every page's size (points) and its words in reading order: [{"w","h","words":[(text, (x0,y0,x1,y1), line)]}]."""
    out = subprocess.run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(pdf), "-"],
                         capture_output=True, timeout=120)
    if out.returncode != 0:
        raise ValueError(f"not a readable PDF ({out.stderr.decode(errors='replace').strip()[:120]})")
    doc = out.stdout.decode("utf-8", errors="replace")
    result = []
    for chunk in re.split(r"(?=<page )", doc)[1:]:
        m = _PAGE.search(chunk)
        page = {"w": float(m.group(1)), "h": float(m.group(2)), "words": []}
        line = -1
        for piece in re.finditer(r"<line\b|<word [^>]*>.*?</word>", chunk):
            if piece.group(0).startswith("<line"):
                line += 1
                continue
            w = _WORD.match(piece.group(0))
            box = tuple(float(w.group(k)) for k in range(1, 5))
            page["words"].append((html.unescape(w.group(5)), box, line))
        result.append(page)
    return result


def _tokens(words: list[tuple]) -> list[tuple[str, list[int]]]:
    """The page's words as compared, a word broken by a hyphen at a line's end joined to its other half
    ("every-" + "one" -> "everyone"), each with the indexes of the words it came from."""
    toks: list[tuple[str, list[int]]] = []
    i = 0
    while i < len(words):
        text, _, line = words[i]
        if text.endswith("-") and i + 1 < len(words) and words[i + 1][2] != line and norm(text):
            toks.append((norm(text) + norm(words[i + 1][0]), [i, i + 1]))
            i += 2
            continue
        if norm(text):
            toks.append((norm(text), [i]))
        i += 1
    return toks


def find(pdf: Path, quote: str) -> dict | None:
    """Where the quoted words are: {"page" (1-based), "size" (w,h points), "boxes" (one rect per printed line, in
    points from the top left), "also" (other pages that have them)} or None. Raises ValueError for a bad quote."""
    want = words_of(quote)
    if len(want) < MIN_WORDS:
        raise ValueError(f"give at least {MIN_WORDS} words from the document, so the right line is found")
    if len(want) > MAX_WORDS:
        raise ValueError(f"give at most {MAX_WORDS} words: the passage, not the page")
    hits = []
    for n, page in enumerate(pages(pdf), 1):
        toks = _tokens(page["words"])
        seq = [t for t, _ in toks]
        for s in range(len(seq) - len(want) + 1):
            if seq[s:s + len(want)] == want:
                idx = [i for _, ix in toks[s:s + len(want)] for i in ix]
                hits.append((n, page, idx))
                break
    if not hits:
        return None
    n, page, idx = hits[0]
    lines: dict[int, list[float]] = {}
    for i in idx:
        _, (x0, y0, x1, y1), line = page["words"][i]
        b = lines.setdefault(line, [x0, y0, x1, y1])
        lines[line] = [min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1)]
    boxes = [tuple(round(v, 2) for v in lines[k]) for k in sorted(lines)]
    return {"page": n, "size": (page["w"], page["h"]), "boxes": boxes, "also": [h[0] for h in hits[1:]]}


def has_text(pdf: Path) -> bool:
    """False for a scan (pictures of pages, no words to find)."""
    return any(p["words"] for p in pages(pdf))


def one_page(pdf: Path, page: int, out: Path) -> Path:
    """Just that page, as its own PDF (what is kept; the rest of the document isn't needed)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["pdfseparate", "-f", str(page), "-l", str(page), str(pdf), str(out)], check=True,
                   capture_output=True, timeout=60)
    return out


def ease(t: float) -> float:
    """Smooth start and stop (cubic in-out) for t in 0..1."""
    t = min(1.0, max(0.0, t))
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def views(size: tuple[float, float], boxes: list) -> tuple[tuple, tuple]:
    """The camera at the start (the page's top, its width filling the frame) and at the end (the passage filling
    the safe middle of the frame), each as (scale in px per point, x, y of the page point at the frame's centre)."""
    pw, ph = size
    s0 = (W - 80) / pw
    start = (s0, pw / 2, min(ph / 2, (SAFE / 2 + 20) / s0))   # the masthead or title in view, just under the crop line
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes); y1 = max(b[3] for b in boxes)
    pad = 14
    s1 = min((W - 120) / (x1 - x0 + 2 * pad), (SAFE - 120) / (y1 - y0 + 2 * pad), s0 * 4.0)
    s1 = max(s1, s0)   # never further out than the whole page
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half_w, half_h = W / 2 / s1, H / 2 / s1   # don't show past the paper's edges when it is avoidable
    cx = min(max(cx, half_w), pw - half_w) if pw > 2 * half_w else pw / 2
    return start, (s1, cx, cy)


def dpi_for(size: tuple[float, float], boxes: list) -> int:
    """Sharp at the closest view (no enlarging the page image), within limits."""
    s1 = views(size, boxes)[1][0]
    return int(min(MAX_DPI, max(MIN_DPI, math.ceil(s1 * 72 * 1.05))))


def camera(t: float, at: float, start: tuple, end: tuple) -> tuple[float, float, float]:
    """Where the camera is t seconds into the clip; the page appears at `at` (the line it shows on)."""
    k = ease((t - at - ESTABLISH) / MOVE)
    s = math.exp(math.log(start[0]) + (math.log(end[0]) - math.log(start[0])) * k)   # zoom feels even in log scale
    x = start[1] + (end[1] - start[1]) * k
    y = start[2] + (end[2] - start[2]) * k
    hold = max(0.0, t - at - ESTABLISH - MOVE - SWEEP)
    return s * (1 + min(0.04, hold * 0.006)), x, y   # a slow push while it holds, so it never looks frozen


def sweep(t: float, at: float, boxes: list) -> list[float]:
    """How much of each line is highlighted at t (0..1 each), line after line, by length."""
    done = (t - at - ESTABLISH - MOVE) / SWEEP
    lens = [b[2] - b[0] for b in boxes]
    total = sum(lens) or 1.0
    out, run = [], 0.0
    for ln in lens:
        a, b = run / total, (run + ln) / total
        out.append(min(1.0, max(0.0, (done - a) / (b - a) if b > a else float(done >= b))))
        run += ln
    return out


def frame(paper, scale_pt: float, cam: tuple, boxes: list, marks: list[float]):
    """One frame: the page (rendered at scale_pt px per point) under the camera, highlights multiplied on."""
    import numpy as np
    from PIL import Image
    s, cx, cy = cam
    k = scale_pt / s   # page-image pixels per frame pixel
    ox, oy = cx * scale_pt - W / 2 * k, cy * scale_pt - H / 2 * k
    img = paper.transform((W, H), Image.AFFINE, (k, 0, ox, 0, k, oy), resample=Image.BICUBIC, fillcolor=INK)
    if not any(marks):
        return img
    a = np.asarray(img, dtype=np.float32)
    mask = np.zeros((H, W), dtype=bool)   # one mask, so where two lines' marks touch the yellow isn't doubled
    for (x0, y0, x1, y1), m in zip(boxes, marks):
        if m <= 0:
            continue
        pad = 2.5
        fx0 = int(round((x0 - pad - cx) * s + W / 2)); fx1 = int(round((x0 - pad + (x1 - x0 + 2 * pad) * m - cx) * s + W / 2))
        fy0 = int(round((y0 - pad - cy) * s + H / 2)); fy1 = int(round((y1 + pad - cy) * s + H / 2))
        fx0, fx1, fy0, fy1 = max(fx0, 0), min(fx1, W), max(fy0, 0), min(fy1, H)
        if fx1 <= fx0 or fy1 <= fy0:
            continue
        mask[fy0:fy1, fx0:fx1] = True
    a[mask] *= (1 - MARK_ALPHA) + MARK_ALPHA * np.array(MARK, dtype=np.float32) / 255
    return Image.fromarray(np.clip(a, 0, 255).astype("uint8"))


def page_image(pdf: Path, page: int, dpi: int, work: Path):
    """The page as an image at dpi (around it, the frame shows the dark ground)."""
    from PIL import Image
    subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page), "-r", str(dpi), "-png", "-singlefile",
                    str(pdf), str(work / "page")], check=True, capture_output=True, timeout=120)
    return Image.open(work / "page.png").convert("RGB")


def clip(pdf: Path, page: int, size: tuple[float, float], boxes: list, out: Path, dur: float, at: float = 0.0,
         ff: str = "ffmpeg") -> Path:
    """The footage: dur seconds of 1080x760, the page appearing at `at`, moving in and highlighting the passage."""
    boxes = [tuple(b) for b in boxes]
    start, end = views(size, boxes)
    dpi = dpi_for(size, boxes)
    scale_pt = dpi / 72
    frames = max(1, int(round(dur * FPS)))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        paper = page_image(pdf, page, dpi, Path(tmp))
        enc = subprocess.Popen([ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium",
                                "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                               stdin=subprocess.PIPE)
        try:
            for f in range(frames):
                t = f / FPS
                img = frame(paper, scale_pt, camera(t, at, start, end), boxes, sweep(t, at, boxes))
                enc.stdin.write(img.tobytes())
        finally:
            enc.stdin.close()
            code = enc.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg stopped ({code})")
    return out


def label_for(post: dict) -> str:
    """The on-screen tag: what the document is, as it was given, else plainly a document."""
    r = post.get("receipt") or {}
    name = " ".join(str(r.get("label") or "").split())[:60]
    return f"Document: {name}" if name else "Source document"


def attach(posts: list[dict], out_dir: Path, log=print, root: Path | None = None) -> list[str]:
    """Each post holding a receipt (the PDF you sent and the words to show) gets the clip as its footage, in the
    photo's place after the first line. The first time, only the page with the words is kept (out_dir/receipts,
    saved with the renders: it is seen by everyone who watches) and the whole PDF is deleted. Paths are kept
    relative to `root` (the repository) when inside it. Returns what happened, one line per post, to tell you."""
    import render
    told = []
    for p in posts:
        r = p.get("receipt")
        if not isinstance(r, dict) or not r.get("pdf"):
            continue
        pid = p["id"]
        pdf = Path(r["pdf"])
        if not pdf.is_absolute() and root:
            pdf = Path(root) / pdf
        missing = tools()
        try:
            if missing:
                raise RuntimeError(f"this run can't read PDFs (missing {missing})")
            if not pdf.is_file():
                raise RuntimeError("the document file is gone from this run")
            if not p.get("photo_file") or len(p.get("beats") or []) < 2:
                raise RuntimeError("the post needs its photo and at least two lines: the document shows from the second line")
            if not r.get("boxes"):
                if not has_text(pdf):
                    raise RuntimeError("that PDF is a scan (pictures of pages with no text in them), so the words can't be found")
                hit = find(pdf, str(r.get("words") or ""))
                if not hit:
                    raise RuntimeError("those exact words aren't in the document's text")
                single = one_page(pdf, hit["page"], out_dir / "receipts" / f"{pid}-p{hit['page']}.pdf")
                if single.resolve() != pdf.resolve():
                    pdf.unlink(missing_ok=True)
                kept = single.resolve()
                if root and Path(root).resolve() in kept.parents:
                    kept = kept.relative_to(Path(root).resolve())
                r.update(pdf=kept.as_posix(), page=hit["page"], size=list(hit["size"]),
                         boxes=[list(b) for b in hit["boxes"]], also=hit["also"])
                pdf = single
            beats = [str(b) for b in p["beats"]]
            at = render.beat_seconds(beats[0])
            dur = round(sum(render.beat_seconds(b) for b in beats) + 1.5, 2)
            footage = out_dir / "videos" / f"{pid}-doc.mp4"
            clip(pdf, 1, tuple(r["size"]), r["boxes"], footage, dur, at)   # the kept file holds just that page
        except Exception as e:
            p.pop("receipt", None)
            told.append(f"{pid}: document not used ({e})")
            log(told[-1])
            continue
        for k in ("video_file", "video_credit", "video_source"):   # the document, not stock footage, moves here
            p.pop(k, None)
        p.update(broll_file=str(footage), broll_credit="", broll_label=label_for(p), footage_from="document")
        p.pop("footage_quote", None)
        where = f"page {r['page']}" + (f" (the same words are also on page {', '.join(map(str, r['also']))})" if r.get("also") else "")
        told.append(f"{pid}: document shown, your words highlighted on {where}")
        log(told[-1])
    return told


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    pdf, quote, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    hit = find(pdf, quote)
    if not hit:
        print("those words aren't in the document's text")
        return 1
    clip(pdf, hit["page"], hit["size"], hit["boxes"], out, dur=9.0, at=0.0)
    print(f"page {hit['page']}, {len(hit['boxes'])} line(s) -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
