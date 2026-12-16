"""The media kit: one page with our real numbers, for a business thinking about a sponsorship.

python automation/mediakit.py   writes docs/mediakit/index.html from state/stats.jsonl and state/learnings.json.
It reads only our own saved files (no network, no keys) and is not run by the autopilot; run it by hand before
sending the link to a sponsor, so the numbers are that day's. Every figure is one we measured. Where a figure is
missing (Facebook Reel views need a permission we do not have) the page says so instead of guessing.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLOSE = dt.timedelta(days=1)   # how near a week's edge a reading must be to count for that week


def read_stats(path: Path) -> list[dict]:
    rows = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("at"):
                rows.append(row)
    except OSError:
        return []
    return sorted(rows, key=lambda r: r["at"])


def _at(row: dict) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(row["at"]))
    except (KeyError, ValueError):
        return None


def _get(row: dict, platform: str, key: str):
    v = (row.get(platform) or {}).get(key)
    return v if isinstance(v, (int, float)) else None


def youtube_views_in(rows: list[dict], days: int) -> int | None:
    """YouTube views gained over the last `days` days: newest total minus the last reading at least that old.
    None when the readings don't go back that far (we never stretch a shorter window to look like a longer one)."""
    dated = [(t, r) for r in rows if (t := _at(r)) and _get(r, "youtube", "views") is not None]
    if len(dated) < 2:
        return None
    end_t, end = dated[-1]
    edge = end_t - dt.timedelta(days=days)
    older = [(t, r) for t, r in dated if edge - CLOSE <= t <= edge]   # read near the edge, or no figure
    if not older:
        return None
    return int(_get(end, "youtube", "views") - _get(older[-1][1], "youtube", "views"))


def summary(rows: list[dict], learned: dict) -> dict:
    last = rows[-1] if rows else {}
    ig = [p for p in learned.get("all") or [] if isinstance(p.get("reach"), (int, float))]
    yt = [p for p in learned.get("youtube") or [] if isinstance(p.get("views"), (int, float))]
    return {
        "as_of": str(last.get("at", ""))[:10],
        "instagram_followers": _get(last, "instagram", "followers"),
        "facebook_followers": _get(last, "facebook", "followers"),
        "youtube_subscribers": _get(last, "youtube", "subscribers"),
        "youtube_views_total": _get(last, "youtube", "views"),
        "youtube_views_30d": youtube_views_in(rows, 30),
        "youtube_views_7d": youtube_views_in(rows, 7),
        "youtube_median_views": int(statistics.median(p["views"] for p in yt)) if yt else None,
        "youtube_posts_measured": len(yt),
        "instagram_median_reach": int(statistics.median(p["reach"] for p in ig)) if ig else None,
        "instagram_posts_measured": len(ig),
        "top_youtube": sorted(yt, key=lambda p: -p["views"])[:5],
    }


def youtube_weekly(rows: list[dict], weeks: int = 6) -> list[tuple[str, int]]:
    """YouTube views gained in each of the last `weeks` full weeks, oldest first, as (week-ending day, views).
    A week is left out unless there is a reading within CLOSE before both its start and its end (no guessing:
    a gap in the readings would otherwise show as a week with no views)."""
    dated = [(t, _get(r, "youtube", "views")) for r in rows if (t := _at(r)) and _get(r, "youtube", "views") is not None]
    if len(dated) < 2:
        return []
    end_t = dated[-1][0]
    out = []
    for k in range(weeks, 0, -1):
        hi, lo = end_t - dt.timedelta(days=7 * (k - 1)), end_t - dt.timedelta(days=7 * k)
        at_hi = [(t, v) for t, v in dated if hi - CLOSE <= t <= hi]
        at_lo = [(t, v) for t, v in dated if lo - CLOSE <= t <= lo]
        if at_hi and at_lo:   # both ends read within CLOSE of the boundary, or the week is left out
            out.append((hi.date().isoformat(), int(at_hi[-1][1] - at_lo[-1][1])))
    return out


def _n(v) -> str:
    return "not measured" if v is None else f"{v:,}"


def _logo() -> str:
    """Our wordmark for a dark background, inline so the page needs no other file. Empty if it can't be read."""
    try:
        svg = (HERE.parent / "assets" / "logo" / "wordmark-on-dark.svg").read_text(encoding="utf-8")
    except OSError:
        return ""
    return svg if svg.lstrip().startswith("<svg") else ""


def render(s: dict, weekly: list[tuple[str, int]] | None = None) -> str:
    e = html.escape
    weekly = weekly or []
    big = [("YouTube views, last 30 days", _n(s["youtube_views_30d"])),
           ("YouTube subscribers", _n(s["youtube_subscribers"])),
           ("Instagram followers", _n(s["instagram_followers"]))]
    tiles = "".join(f"<div class=tile><b>{e(v)}</b><span>{e(k)}</span></div>" for k, v in big)
    rows = [
        ("YouTube views, last 7 days", _n(s["youtube_views_7d"])),
        (f"YouTube Short, median views ({s['youtube_posts_measured']} measured)", _n(s["youtube_median_views"])),
        (f"Instagram post, median accounts reached ({s['instagram_posts_measured']} measured)",
         _n(s["instagram_median_reach"])),
        ("Facebook Page followers", _n(s["facebook_followers"])),
        ("Facebook Reel views", "not measured"),
    ]
    table = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in rows)
    top_v = max((v for _, v in weekly), default=0) or 1
    bars = "".join(
        f"<div class=bar><span class=d>Week to {e(day[8:10])}/{e(day[5:7])}</span>"
        f"<span class=t><i style='width:{max(2, round(100 * v / top_v))}%'></i></span><span class=v>{v:,}</span></div>"
        for day, v in weekly)
    chart = f"<section><h2>YouTube views each week</h2>{bars}</section>" if weekly else ""
    top = "".join(f"<li><span>{e(str(p.get('opening', ''))[:110])}</span><b>{p['views']:,}</b></li>"
                  for p in s["top_youtube"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kenya on Record: media kit</title><meta name="robots" content="noindex">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@600;800&family=Inter:wght@400;600&display=swap" rel="stylesheet">
<style>
:root{{--night:#0E0C0B;--paper:#F8F7F6;--ink:#1B1917;--grey:#686664;--rule:#E3E1DF;--red:#C4111A;--green:#046E30}}
*{{box-sizing:border-box;min-width:0}}
body{{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}}
h1,h2,b{{font-family:"Inter Tight",Inter,system-ui,sans-serif}}
.wrap{{max-width:960px;margin:0 auto;padding:0 20px}}
header{{background:var(--night);color:var(--paper);padding:28px 0 40px;border-bottom:6px solid var(--red)}}
header svg{{display:block;width:min(340px,80%);height:auto;margin-bottom:28px}}
h1{{font-size:clamp(30px,5vw,48px);line-height:1.05;font-weight:800;margin:0 0 10px;max-width:16em}}
header p{{margin:0;color:#C9C6C3;max-width:38em}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:-24px 0 8px}}
.tile{{background:#fff;border:1px solid var(--rule);border-radius:10px;padding:16px 18px}}
.tile b{{display:block;font-size:clamp(28px,4vw,38px);line-height:1.1;font-weight:800}}
.tile span{{color:var(--grey);font-size:14px}}
section{{padding:28px 0 4px}} h2{{font-size:22px;line-height:1.2;margin:0 0 14px;font-weight:600}}
.bar{{display:grid;grid-template-columns:7.5em minmax(0,1fr) 5em;gap:10px;align-items:center;margin:6px 0;font-size:14px}}
.bar .t{{background:var(--rule);border-radius:4px;height:14px;overflow:hidden}}.bar i{{display:block;height:100%;background:var(--red)}}
.bar .v{{text-align:right;font-variant-numeric:tabular-nums}}.bar .d{{color:var(--grey)}}
table{{border-collapse:collapse;width:100%}}th,td{{padding:10px 4px;border-bottom:1px solid var(--rule);text-align:left;font-weight:400}}
td{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;font-weight:600}}
ol{{margin:0;padding:0;list-style:none;counter-reset:n}}
ol li{{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;padding:10px 0;border-bottom:1px solid var(--rule)}}
ol b{{font-variant-numeric:tabular-nums}}
.offer{{background:var(--green);color:#fff;border-radius:12px;padding:22px 22px 18px;margin:28px 0}}
.offer h2{{color:#fff}} .offer p{{margin:0 0 10px}}
.note{{color:var(--grey);font-size:14px;padding:8px 0 40px}}
</style></head><body>
<header><div class=wrap>{_logo()}
<h1>Kenyan news in short videos, with the source on screen</h1>
<p>A media kit with our own numbers, read from the platforms on {e(s['as_of'])}.</p></div></header>
<main class=wrap>
<div class=tiles>{tiles}</div>
{chart}
<section><h2>More of our numbers</h2><table>{table}</table></section>
<section><h2>Most watched on YouTube</h2><ol>{top}</ol></section>
<div class=offer><h2>What a partner gets</h2>
<p>Your name on our positive Kenya series, Kenya at its best and Built in Kenya, marked as a paid partnership in the
caption.</p>
<p>We never put a sponsor on news, fact checks or appeals for missing people, and a sponsor never decides what we
report.</p></div>
<p class=note>Every number comes from the platforms' own counts, read by our system. Facebook Reel views are not shown
because we do not yet have access to them.</p>
</main></body></html>
"""


def build(stats_path: Path, learnings_path: Path, out_path: Path) -> dict:
    try:
        learned = json.loads(Path(learnings_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        learned = {}
    rows = read_stats(stats_path)
    s = summary(rows, learned if isinstance(learned, dict) else {})
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render(s, youtube_weekly(rows)), encoding="utf-8")
    return s


if __name__ == "__main__":
    import brands
    got = build(brands.STATE / "stats.jsonl", brands.STATE / "learnings.json",
                brands.ROOT / "docs" / "mediakit" / "index.html")
    print(json.dumps({k: v for k, v in got.items() if k != "top_youtube"}, indent=1))
