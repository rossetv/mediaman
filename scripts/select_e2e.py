"""Which browser tests (tests/e2e) a change reaches, for CI.

Reads the changed paths, one a line, on stdin and prints two GitHub outputs:
``tests`` (``all``, ``none`` or the test files, space-separated) and ``shards`` (the slices to
cut them in, as a JSON list).

A changed browser test runs itself. A file in a bundle every page loads (web/bundles.py) runs
everything. Any other path takes the first row of AREAS it matches. A path in the front end (the
web app or the browser tests) that no row matches runs everything, so a new page or helper is
never skipped; any other path runs none: the backend's services and data are the unit tests' to
cover. A change to the workflow that runs the browser tests runs only the smoke test; the
selection script itself is the unit tests' to cover.
"""

from __future__ import annotations

import ast
import json
import math
import sys
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALL = "all"
MAX_SHARDS = 20

W = "src/mediaman/web/"
AUTH = "src/mediaman/domain/auth/"
E2E = "tests/e2e/"
TV_TESTS = (f"{E2E}test_tv*.py",)
SETUP_TESTS = (f"{E2E}test_setup.py",)
SETTINGS_TESTS = (
    f"{E2E}watch/test_settings*.py",
    f"{E2E}watch/test_downloading_*.py",
    f"{E2E}watch/test_storage_panel.py",
    f"{E2E}watch/test_title_quality.py",
    *SETUP_TESTS,
)
SIGN_IN_TESTS = (f"{E2E}watch/test_sign_in.py", f"{E2E}watch/test_smoke.py", *SETUP_TESTS)
TITLE_TESTS = (f"{E2E}watch/test_title_*.py",)
PICTURE_TESTS = f"{E2E}watch/test_broken_pictures.py"
WATCH_TESTS = (f"{E2E}watch/test_*.py",)

# The bundles only one page loads; a file in any other bundle is in every page.
PAGE_BUNDLES = {
    "watch.css",
    "watch-admin.css",
    "watch.js",
    "watch-admin.js",
    "watch-start.js",
    "email-prompt.js",
    "tv.css",
    "tv.js",
}

# (paths, the browser tests they reach); first match wins. ``*`` also crosses "/".
AREAS: tuple[tuple[tuple[str, ...], str | tuple[str, ...]], ...] = (
    # Shared by every page, or how the browser tests run.
    (
        (
            f"{W}templates/base.html",
            f"{W}static/js/settings/savebar.js",
            f"{W}middleware/*",
            f"{E2E}watch/conftest.py",
            f"{E2E}conftest.py",
            "src/mediaman/app.py",
            "tests/conftest.py",
            "pyproject.toml",
            "requirements.lock",
            "Dockerfile",
        ),
        ALL,
    ),
    # The workflow that runs the browser tests: the smoke test shows it still does.
    ((".github/workflows/browser-tests.yml",), (f"{E2E}watch/test_smoke.py",)),
    # The TV's own credential; the rest of auth gates every signed-in page.
    ((f"{AUTH}tv_viewer.py",), (*TV_TESTS, *SIGN_IN_TESTS)),
    ((f"{AUTH}*",), ALL),
    # Cast serves the TV app only, so it runs no browser test; it must come before the tv row
    # because ``*`` also crosses "/".
    (("src/mediaman/domain/tv/cast/*",), ()),
    (
        (
            f"{W}templates/tv.html",
            f"{W}static/js/tv.js",
            f"{W}static/js/tv/*",
            f"{W}static/css/tv*.css",
            "src/mediaman/domain/tv/*",
        ),
        TV_TESTS,
    ),
    # /tv's pages and its pairing, which the remote card on Watch drives too.
    ((f"{W}routes/tv*.py",), (*TV_TESTS, f"{E2E}watch/test_remote_card.py")),
    ((f"{W}templates/_tv_remote.html",), (f"{E2E}watch/test_remote_card.py",)),
    (
        (
            f"{W}templates/setup_list.html",
            f"{W}static/js/setup/*",
            f"{W}static/css/_setup*.css",
            f"{W}routes/setup*.py",
            "src/mediaman/domain/setup/*",
        ),
        SETUP_TESTS,
    ),
    (
        (
            f"{W}templates/settings/*",
            f"{W}templates/panes/_settings.html",
            f"{W}templates/_service_fields.html",
            f"{W}static/js/settings.js",
            f"{W}static/js/settings/*",
            f"{W}routes/settings/*",
            # Saving the settings checks them with these.
            f"{W}models/*",
        ),
        SETTINGS_TESTS,
    ),
    (
        (f"{W}templates/login.html", f"{W}static/js/login.js", f"{W}routes/auth.py"),
        SIGN_IN_TESTS,
    ),
    (
        (f"{W}templates/_email_prompt.html", f"{W}static/js/email-prompt.js"),
        (f"{E2E}watch/test_email_prompt.py",),
    ),
    # The pages a mail's link opens.
    (
        (
            f"{W}templates/_link.html",
            f"{W}templates/email_confirm.html",
            f"{W}templates/subscribers/*",
            f"{W}static/css/_link.css",
            f"{W}static/js/link-page.js",
            f"{W}routes/newsletter.py",
        ),
        (f"{E2E}watch/test_link_pages.py", f"{E2E}watch/test_email_prompt.py"),
    ),
    # Watch's parts that one feature, with its own tests, holds.
    (
        (
            f"{W}static/js/watch/search.js",
            f"{W}static/css/_watch_search.css",
            f"{W}routes/search/*",
        ),
        (f"{E2E}watch/test_search.py", PICTURE_TESTS),
    ),
    (
        (
            f"{W}static/js/watch/ask*.js",
            f"{W}static/css/_watch_ask*.css",
            f"{W}routes/watch/asked_api.py",
        ),
        (f"{E2E}watch/test_asked_*.py",),
    ),
    (
        (
            f"{W}static/js/watch/carry.js",
            f"{W}static/js/watch/preview.js",
            f"{W}static/css/_watch_preview.css",
            f"{W}routes/watch/preview_api.py",
        ),
        (f"{E2E}watch/test_carry_foot.py", f"{E2E}watch/test_up_next_hover.py"),
    ),
    # The stream a card's hover plays, which no test of the pages' own would otherwise take in.
    (
        ("src/mediaman/domain/library/metadata/plex_hover.py",),
        (f"{E2E}watch/test_up_next_hover.py",),
    ),
    (
        (
            f"{W}templates/_watch_detail.html",
            f"{W}static/js/watch/detail.js",
            f"{W}static/js/watch/languages.js",
            f"{W}static/css/_watch_detail.css",
            f"{W}routes/watch/title_seasons.py",
            f"{W}routes/watch/languages_api.py",
        ),
        (*TITLE_TESTS, PICTURE_TESTS),
    ),
    (
        (
            f"{W}templates/_watch_space.html",
            f"{W}static/js/watch/space.js",
            f"{W}static/css/_watch_space.css",
            f"{W}routes/dashboard/*",
        ),
        (f"{E2E}watch/test_storage_*.py", f"{E2E}watch/test_smoke.py"),
    ),
    (
        (
            f"{W}templates/_watch_all.html",
            f"{W}routes/watch/all_titles.py",
            f"{W}routes/library_api/*",
        ),
        (f"{E2E}watch/test_delete_prompts.py",),
    ),
    (
        (
            f"{W}templates/_you.html",
            f"{W}templates/panes/_profile.html",
            f"{W}templates/panes/_history.html",
            f"{W}static/js/watch/you.js",
            f"{W}static/js/profile-*.js",
            f"{W}static/js/account.js",
            f"{W}static/js/history.js",
            f"{W}static/css/_you.css",
        ),
        (
            f"{E2E}watch/test_you_*.py",
            f"{E2E}watch/test_top_bar_panels.py",
            f"{E2E}watch/test_title_quality.py",
            PICTURE_TESTS,
        ),
    ),
    (
        (f"{W}templates/_watch_bar.html",),
        (f"{E2E}watch/test_top_bar_panels.py",),
    ),
    ((f"{W}static/js/player.js",), (*WATCH_TESTS, f"{E2E}test_player.py")),
    # The rest of Watch, shared by its features.
    (
        (
            f"{W}templates/watch*.html",
            f"{W}templates/_watch_*.html",
            f"{W}templates/panes/*",
            f"{W}static/js/watch.js",
            f"{W}static/js/watch-rows.js",
            f"{W}static/js/watch/*",
            f"{W}static/js/ratings.js",
            f"{W}static/css/_watch*.css",
            f"{W}static/css/_ratings.css",
            # Every other route: Watch is the page that calls the rest of the JSON API.
            f"{W}routes/*",
        ),
        WATCH_TESTS,
    ),
    # The data the routes read, which the unit tests cover.
    ((f"{W}repository/*", f"{E2E}watch/README.md"), ()),
)

FRONT_END = (W, E2E)


def shared_bundle_files(source: str) -> set[str]:
    """The static files of every bundle not in PAGE_BUNDLES, read from bundles.py's *source*."""
    named: dict[str, ast.expr] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            named[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            named[node.target.id] = node.value
    bundles = named.get("BUNDLES")
    if not isinstance(bundles, ast.Dict):
        raise SystemExit("bundles.py holds no BUNDLES dict to read the shared files from")

    def strings(node: ast.expr, seen: frozenset[str]) -> set[str]:
        found = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                found.add(n.value)
            elif isinstance(n, ast.Name) and n.id in named and n.id not in seen:
                found |= strings(named[n.id], seen | {n.id})
        return found

    files: set[str] = set()
    for key, value in zip(bundles.keys, bundles.values, strict=True):
        if isinstance(key, ast.Constant) and key.value not in PAGE_BUNDLES:
            files |= strings(value, frozenset())
    return {f"{W}static/{f}" for f in files if "/" in f}


@cache
def _shared() -> set[str]:
    return shared_bundle_files((ROOT / W / "bundles.py").read_text())


def select(changed: list[str]) -> str | list[str]:
    """ALL, or the browser test files the changed paths reach."""
    picked: set[str] = set()
    for path in changed:
        if fnmatchcase(path, f"{E2E}*test_*.py"):
            tests: str | tuple[str, ...] = (path,)
        elif path in _shared():
            tests = ALL
        else:
            row = (t for paths, t in AREAS if any(fnmatchcase(path, p) for p in paths))
            tests = next(row, ALL if path.startswith(FRONT_END) else ())
        if tests == ALL:
            return ALL
        picked.update(tests)
    return sorted({str(f.relative_to(ROOT)) for p in picked for f in ROOT.glob(p)})


def shard_count(selection: str | list[str]) -> int:
    """As many slices as make each about as long as a full run's, by what the files took."""
    if selection == ALL:
        return MAX_SHARDS
    took = {
        f"tests/{file}": sum(seconds.values())
        for file, seconds in json.loads((ROOT / "tests/seconds.json").read_text()).items()
        if file.startswith("e2e/")
    }
    every = sum(took.values())
    # A file too new to be known counts as the mean one.
    picked = sum(took.get(file, every / len(took)) for file in selection)
    return min(MAX_SHARDS, math.ceil(MAX_SHARDS * picked / every))


def outputs(changed: list[str]) -> str:
    selection = select(changed)
    tests = selection if selection == ALL else " ".join(selection) or "none"
    shards = json.dumps(list(range(1, shard_count(selection) + 1)))
    return f"tests={tests}\nshards={shards}\n"


if __name__ == "__main__":
    sys.stdout.write(outputs([line.strip() for line in sys.stdin if line.strip()]))
