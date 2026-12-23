"""Regression test: every static JS file must be valid, parseable JavaScript.

Nothing in the Python toolchain (ruff, mypy) ever looks inside
``static/js/`` — a stray token or a Unicode curly-quote used as a string
delimiter (indistinguishable from an ASCII quote at a glance) ships straight
to the browser and breaks every page that loads the file. ``node --check``
parses without executing, so this is a cheap, deterministic guard.

CI's ubuntu runners ship node on PATH, so the parse check asserts
unconditionally rather than skipping when the interpreter is missing — a
missing interpreter must never mask a broken file (tests carry
no conditional logic). A missing `node` fails every file check with a
FileNotFoundError.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
JS_DIR = REPO / "src/mediaman/web/static/js"


def _js_files() -> list[Path]:
    return sorted(JS_DIR.rglob("*.js"))


def test_static_js_files_found() -> None:
    assert _js_files() != [], f"expected at least one .js file under {JS_DIR}"


@pytest.mark.parametrize("js_file", _js_files(), ids=lambda p: str(p.relative_to(JS_DIR)))
def test_static_js_file_parses(js_file: Path) -> None:
    result = subprocess.run(
        ["node", "--check", str(js_file)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("js_file", _js_files(), ids=lambda p: str(p.relative_to(JS_DIR)))
def test_static_js_file_declares_no_var_twice_in_one_block(js_file: Path) -> None:
    # node takes a second `var` in silence, and the two then share one value; as `let` it refuses.
    code = re.sub(r"\bvar(?=\s)", "let", js_file.read_text())
    result = subprocess.run(
        ["node", "--check", "-"], input=code, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
