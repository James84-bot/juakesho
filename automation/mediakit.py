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
    older = [(t, r) for t, r in dated if t <= end_t - dt.timedelta(days=days)]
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


def _n(v) -> str:
    return "not measured" if v is None else f"{v:,}"


def render(s: dict) -> str:
    e = html.escape
    rows = [
        ("YouTube subscribers", _n(s["youtube_subscribers"])),
        ("YouTube views, last 30 days", _n(s["youtube_views_30d"])),
        ("YouTube views, last 7 days", _n(s["youtube_views_7d"])),
        (f"YouTube Short, median views ({s['youtube_posts_measured']} measured)", _n(s["youtube_median_views"])),
        ("Instagram followers", _n(s["instagram_followers"])),
        (f"Instagram post, median accounts reached ({s['instagram_posts_measured']} measured)",
         _n(s["instagram_median_reach"])),
        ("Facebook Page followers", _n(s["facebook_followers"])),
    ]
    table = "\n".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in rows)
    top = "\n".join(f"<li>{e(str(p.get('opening', ''))[:110])} <b>{p['views']:,} views</b></li>"
                    for p in s["top_youtube"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kenya on Record: media kit</title><meta name="robots" content="noindex">
<style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;color:#111}}
h1{{font-size:1.6rem;margin:0}} .sub{{color:#555;margin:.2rem 0 1.5rem}}
table{{border-collapse:collapse;width:100%}} th,td{{padding:.55rem .4rem;border-bottom:1px solid #ddd;text-align:left}}
td{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}} h2{{font-size:1.1rem;margin-top:2rem}}
.note{{color:#555;font-size:.9rem}}
</style></head><body>
<h1>Kenya on Record</h1>
<p class="sub">Short videos on what happened in Kenya today, with the source on screen. Numbers as of {e(s['as_of'])}.</p>
<table>{table}</table>
<h2>Most watched recently</h2><ol>{top}</ol>
<h2>What we offer a partner</h2>
<p>Your name on our positive Kenya series (Kenya at its best, Built in Kenya), marked as a paid partnership in the
caption. We never put a sponsor on news, fact checks or appeals for missing people, and a sponsor never decides what we
report.</p>
<p class="note">Every number here comes from the platforms' own counts, read by our system. Facebook Reel views are not
shown because we do not yet have access to them.</p>
</body></html>
"""


def build(stats_path: Path, learnings_path: Path, out_path: Path) -> dict:
    try:
        learned = json.loads(Path(learnings_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        learned = {}
    s = summary(read_stats(stats_path), learned if isinstance(learned, dict) else {})
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render(s), encoding="utf-8")
    return s


if __name__ == "__main__":
    import brands
    got = build(brands.STATE / "stats.jsonl", brands.STATE / "learnings.json",
                brands.ROOT / "docs" / "mediakit" / "index.html")
    print(json.dumps({k: v for k, v in got.items() if k != "top_youtube"}, indent=1))
