"""The web pages' stylesheets take their colours from _tokens.css and style only what is drawn.
The TV's sheets (tv*.css) write their colours out on purpose, for old TV browsers."""

from __future__ import annotations

import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css"
SHEETS = [p for p in sorted(CSS.glob("_*.css")) if p.name != "_tokens.css"]
COLOUR = re.compile(r"#[0-9a-fA-F]{3}\b|#[0-9a-fA-F]{6}\b|rgba?\([^()]*\)")
# Black and white, at any strength, stand for themselves: a mask's ink, words on a coloured tile,
# a shadow, a sheen.
THEMSELVES = {(0, 0, 0), (255, 255, 255)}


def _rgba(text: str) -> tuple[tuple[int, int, int], float]:
    if text.startswith("#"):
        h = text[1:]
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)), 1.0
    parts = re.split(r"[\s,/]+", text[text.index("(") + 1 : -1].strip())
    alpha = float(parts[3]) if len(parts) > 3 else 1.0
    return (int(parts[0]), int(parts[1]), int(parts[2])), alpha


def _tokens() -> set[tuple[int, int, int]]:
    text = (CSS / "_tokens.css").read_text(encoding="utf-8")
    values = [v.strip() for v in re.findall(r"--[\w-]+:\s*([^;]+);", text)]
    return {_rgba(v)[0] for v in values if COLOUR.fullmatch(v)} - THEMSELVES


def test_no_page_sheet_writes_out_a_colour_a_token_holds() -> None:
    held = _tokens()
    written = []
    for sheet in SHEETS:
        for n, line in enumerate(sheet.read_text(encoding="utf-8").splitlines(), 1):
            if "data:" in line:  # a picture's own markup cannot read a custom property
                continue
            for literal in COLOUR.findall(line):
                if _rgba(literal)[0] in held:
                    written.append(f"{sheet.name}:{n} {literal}")
    assert written == []


# Rules for classes no template, script or server code puts on anything.
GONE = [
    "flex-col",
    "form-row",
    "form-group",
    "form-label",
    "form-hint",
    "form-help",
    "threshold-unit",
    "login-title",
    "error-msg",
    "newsletter-send-block",
    "newsletter-send-row",
    "disk-badge",
    "card--flat",
    "card-pad",
    "player-gap",
    "watch-results__msg",
    "watch-hero__summary",
    "watch-episodes__list",
    "watch-episodes__head",
    "watch-detail__seasons",
    "watch-row__hint",
]


def test_rules_for_classes_nothing_draws_stay_gone() -> None:
    back = [
        f"{sheet.name} .{name}"
        for sheet in SHEETS
        for name in GONE
        if re.search(
            rf"\.{re.escape(name)}(?![\w-])",
            re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S),
        )
    ]
    assert back == []
