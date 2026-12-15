"""Which browser tests (tests/e2e) a change reaches, for CI.

Reads the changed paths, one a line, on stdin and prints two GitHub outputs:
``tests`` (``all``, ``none`` or the test files, space-separated) and ``shards`` (the slices to
cut them in, as a JSON list).

Each path takes the first row of AREAS it matches. A path in the front end (the web app or the
browser tests) that no row matches runs everything, so a new page or helper is never skipped;
any other path (the backend, the unit tests, the docs) runs none.
"""

from __future__ import annotations

import json
import math
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALL = "all"
MAX_SHARDS = 6

W = "src/mediaman/web/"
E2E = "tests/e2e/"
WATCH_TESTS = (f"{E2E}watch/test_*.py",)

# (paths, the browser tests they reach); first match wins. ``*`` also crosses "/".
AREAS: tuple[tuple[tuple[str, ...], str | tuple[str, ...]], ...] = (
    # Shared by every page, or how the browser tests run.
    (
        (
            f"{W}templates/base.html",
            f"{W}static/js/settings/savebar.js",
            f"{E2E}watch/conftest.py",
            f"{E2E}conftest.py",
            "src/mediaman/app_factory.py",
            "tests/conftest.py",
            "pyproject.toml",
            "requirements.lock",
            "Dockerfile",
            ".github/workflows/ci.yml",
            ".github/workflows/browser-tests.yml",
            "scripts/select_e2e.py",
        ),
        ALL,
    ),
    (
        (
            f"{W}templates/tv.html",
            f"{W}static/js/tv.js",
            f"{W}static/js/tv/*",
            f"{W}static/css/tv*.css",
            f"{E2E}test_tv*.py",
        ),
        (f"{E2E}test_tv*.py",),
    ),
    # /tv's pages and its pairing, which the remote card on Watch drives too.
    ((f"{W}routes/tv*.py",), (f"{E2E}test_tv*.py", f"{E2E}watch/test_remote_card.py")),
    (
        (
            f"{W}templates/_tv_remote.html",
            f"{W}static/js/tv-remote.js",
            f"{W}static/css/_tv_remote.css",
        ),
        (f"{E2E}watch/test_remote_card.py",),
    ),
    (
        (
            f"{W}templates/setup.html",
            f"{W}templates/setup/*",
            f"{W}static/js/setup.js",
            f"{W}static/css/_setup.css",
            f"{W}routes/setup*.py",
            f"{E2E}test_setup.py",
        ),
        (f"{E2E}test_setup.py",),
    ),
    (
        (
            f"{W}templates/settings/*",
            f"{W}templates/panes/_settings.html",
            f"{W}templates/_service_fields.html",
            f"{W}static/js/settings.js",
            f"{W}static/js/settings/*",
            f"{W}static/css/_settings*.css",
            f"{W}static/css/_setup_checklist.css",
            f"{W}routes/settings/*",
            f"{E2E}watch/test_settings*.py",
            f"{E2E}watch/test_storage_panel.py",
        ),
        (
            f"{E2E}watch/test_settings*.py",
            f"{E2E}watch/test_storage_panel.py",
            f"{E2E}test_setup.py",
        ),
    ),
    (
        (
            f"{W}templates/login.html",
            f"{W}static/js/login.js",
            f"{W}static/css/_login.css",
            f"{W}routes/auth.py",
            f"{W}auth/*",
        ),
        (f"{E2E}watch/test_sign_in.py", f"{E2E}watch/test_smoke.py", f"{E2E}test_setup.py"),
    ),
    (
        (
            f"{W}templates/_email_prompt.html",
            f"{W}static/js/email-prompt.js",
            f"{W}static/css/_email_prompt.css",
        ),
        (f"{E2E}watch/test_email_prompt.py",),
    ),
    (
        (
            f"{W}templates/watch*.html",
            f"{W}templates/_watch_*.html",
            f"{W}templates/_you.html",
            f"{W}templates/panes/*",
            f"{W}static/js/watch.js",
            f"{W}static/js/watch-rows.js",
            f"{W}static/js/watch/*",
            f"{W}static/css/_watch*.css",
            f"{W}static/css/_you.css",
            # Every other route: Watch is the page that calls the rest of the JSON API.
            f"{W}routes/*",
            *WATCH_TESTS,
        ),
        WATCH_TESTS,
    ),
    # The data behind the pages, which the unit tests cover; no page's markup or script.
    ((f"{W}models/*", f"{W}repository/*", f"{E2E}watch/README.md"), ()),
)

FRONT_END = (W, E2E)


def select(changed: list[str]) -> str | list[str]:
    """ALL, or the browser test files the changed paths reach."""
    picked: set[str] = set()
    for path in changed:
        tests = next((t for paths, t in AREAS if any(fnmatchcase(path, p) for p in paths)), None)
        if tests is None:
            tests = ALL if path.startswith(FRONT_END) else ()
        if tests == ALL:
            return ALL
        picked.update(tests)
    return sorted({str(f.relative_to(ROOT)) for p in picked for f in ROOT.glob(p)})


def shard_count(selection: str | list[str]) -> int:
    """About two test files a slice, as many slices as a full run at most."""
    if selection == ALL:
        return MAX_SHARDS
    return min(MAX_SHARDS, math.ceil(len(selection) / 2))


def outputs(changed: list[str]) -> str:
    selection = select(changed)
    tests = selection if selection == ALL else " ".join(selection) or "none"
    shards = json.dumps(list(range(1, shard_count(selection) + 1)))
    return f"tests={tests}\nshards={shards}\n"


if __name__ == "__main__":
    sys.stdout.write(outputs([line.strip() for line in sys.stdin if line.strip()]))
