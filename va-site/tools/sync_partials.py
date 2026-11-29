#!/usr/bin/env python3
"""Copy the shared partials into every page.

Each page holds complete, static HTML (good for SEO, works without JS). The
shared parts live once in /partials and are copied between marker comments:

    <!-- @head -->   ... <!-- /@head -->     partials/head.html
    <!-- @header --> ... <!-- /@header -->   assets/img/icons.svg + partials/header.html
    <!-- @footer --> ... <!-- /@footer -->   partials/footer.html

Run after editing a partial or the icon sprite:

    python3 tools/sync_partials.py          # update pages
    python3 tools/sync_partials.py --check  # exit 1 if any page is out of date (CI)

Standard library only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").strip()


def blocks() -> dict[str, str]:
    sprite = _read("assets/img/icons.svg").replace(
        '<svg xmlns="http://www.w3.org/2000/svg" style="display:none">',
        '<svg xmlns="http://www.w3.org/2000/svg" style="display:none" aria-hidden="true">',
    )
    return {
        "head": _read("partials/head.html"),
        "header": sprite + "\n" + _read("partials/header.html"),
        "footer": _read("partials/footer.html"),
    }


def render(html: str, parts: dict[str, str]) -> str:
    for name, body in parts.items():
        pattern = re.compile(rf"(<!-- @{name} -->)(.*?)(<!-- /@{name} -->)", re.S)
        if not pattern.search(html):
            continue
        html = pattern.sub(lambda m: f"{m.group(1)}\n{body}\n{m.group(3)}", html, count=1)
    return html


def main() -> int:
    check = "--check" in sys.argv
    parts = blocks()
    stale = []
    for page in sorted(ROOT.glob("*.html")):
        old = page.read_text(encoding="utf-8")
        new = render(old, parts)
        if new != old:
            stale.append(page.name)
            if not check:
                page.write_text(new, encoding="utf-8")
    if check:
        if stale:
            print("Out of date:", ", ".join(stale))
            return 1
        print("All pages up to date.")
        return 0
    print("Updated:", ", ".join(stale) if stale else "nothing (already in sync)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
