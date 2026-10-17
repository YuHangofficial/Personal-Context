"""Cross-check the static UI: every element id the script reaches for must exist.

A missing id is invisible until the user clicks the one button that uses it, so
this runs in CI alongside the tests instead of waiting to be found by hand.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'pac' / 'static'


def main() -> int:
    html = (STATIC / 'index.html').read_text(encoding='utf-8')
    js = (STATIC / 'app.js').read_text(encoding='utf-8')
    css = (STATIC / 'style.css').read_text(encoding='utf-8')

    ids = set(re.findall(r'\bid="([^"]+)"', html))
    referenced = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", js))
    missing = sorted(referenced - ids)
    unused = sorted(ids - referenced)

    # data-page targets must have a matching [data-panel]
    pages = set(re.findall(r'data-page="([^"]+)"', html))
    panels = set(re.findall(r'id="([^"]+)" data-panel', html)) | set(
        re.findall(r'<section id="([^"]+)" data-panel', html))
    pages_without_panel = sorted(pages - panels)

    problems = []
    if missing:
        problems.append(f'JS references ids that HTML does not define: {missing}')
    if pages_without_panel:
        problems.append(f'nav buttons point at pages with no panel: {pages_without_panel}')

    # Balanced braces in the stylesheet
    if css.count('{') != css.count('}'):
        problems.append(f'style.css braces unbalanced: {css.count("{")} vs {css.count("}")}')
    # Unbalanced parentheses in the script
    if js.count('(') != js.count(')'):
        problems.append(f'app.js parentheses unbalanced: {js.count("(")} vs {js.count(")")}')

    print(f'html ids: {len(ids)}   js $() refs: {len(referenced)}   panels: {len(panels)}')
    print(f'ids defined but never used by app.js: {unused or "none"}')
    for problem in problems:
        print('FAIL:', problem)
    if not problems:
        print('OK: static assets are internally consistent')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
