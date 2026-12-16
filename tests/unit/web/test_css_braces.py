"""Every stylesheet's braces pair up: a stray one makes the browser drop the rule after it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css"
# Comments and quoted strings, whose braces are not the sheet's own.
NOT_CODE = re.compile(r"/\*.*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", re.S)


def _unpaired(text: str) -> str | None:
    """Where the first brace without its pair is, as "line N", or None when all pair up."""
    code = NOT_CODE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    opened: list[int] = []
    for n, line in enumerate(code.splitlines(), 1):
        for c in line:
            if c == "{":
                opened.append(n)
            elif c == "}":
                if not opened:
                    return f"line {n}: a }} with no {{"
                opened.pop()
    return f"line {opened[-1]}: a {{ never closed" if opened else None


@pytest.mark.parametrize("sheet", sorted(CSS.rglob("*.css")), ids=lambda p: p.name)
def test_its_braces_pair_up(sheet: Path) -> None:
    assert _unpaired(sheet.read_text(encoding="utf-8")) is None


def test_a_stray_closing_brace_is_found() -> None:
    assert _unpaired("a { b: c; }\n}\n@media x { d { e: f; } }") == "line 2: a } with no {"
