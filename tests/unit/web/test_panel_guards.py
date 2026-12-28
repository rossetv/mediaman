"""What holds for the scripts of the panel as a whole: nothing waits for a save bar, every setting
has a page that saves it, and only the shell moves through the browser's history.

A case marked as expected to fail belongs to a page that is not there yet; run it for real with
``--runxfail -k <file>``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mediaman.web.routes.settings.secrets import ALL_KEYS

JS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js"

#: The old Settings page, which keeps its save bar until it goes.
FROZEN = {
    "settings.js",
    "settings/ai.js",
    "settings/ai_options.js",
    "settings/disk_thresholds.js",
    "settings/disks.js",
    "settings/downloading/connect.js",
    "settings/downloading/core.js",
    "settings/downloading/fix.js",
    "settings/downloading/home.js",
    "settings/downloading/indexer.js",
    "settings/downloading/library.js",
    "settings/downloading/nzbget.js",
    "settings/downloading/order.js",
    "settings/downloading/summary.js",
    "settings/downloading/words.js",
    "settings/files/core.js",
    "settings/files/effect.js",
    "settings/files/folders.js",
    "settings/files/home.js",
    "settings/files/meter.js",
    "settings/files/not_taken.js",
    "settings/files/paths.js",
    "settings/files/rules.js",
    "settings/files/titles.js",
    "settings/general.js",
    "settings/integrations.js",
    "settings/newsletter.js",
    "settings/overview.js",
    "settings/providers.js",
    "settings/rows.js",
    "settings/savebar.js",
    "settings/sections.js",
    "settings/toggles.js",
    "settings/tvs.js",
    "settings/users.js",
    "settings/views.js",
    "setup/overview.js",
    "watch/space.js",
}

#: The script expected to name each setting it saves.
SAVED_BY = {
    "panel/disk.js": [
        "eviction_mode",
        "keep_free_gb",
        "daily_limit_gb",
        "daily_limit_on",
        "evict_only_recoverable",
    ],
    "panel/places.js": ["plex_libraries", "disk_thresholds"],
    "panel/libraries/home.js": ["library_sync_interval"],
    "panel/people.js": ["keep_signed_in"],
    "panel/tvs.js": ["google_cast_enabled"],
    "panel/connections.js": [
        "plex_url",
        "plex_token",
        "tmdb_read_token",
        "omdb_api_key",
        "base_url",
    ],
    "panel/setup.js": ["overview_hidden"],
    "panel/email.js": [
        "mail_provider",
        "mailgun_domain",
        "mailgun_from_address",
        "mailgun_api_key",
        "ses_region",
        "ses_access_key_id",
        "ses_secret_access_key",
        "ses_from_address",
        "smtp_host",
        "smtp_port",
        "smtp_security",
        "smtp_username",
        "smtp_password",
        "smtp_from_address",
        "scan_day",
        "scan_time",
        "scan_timezone",
    ],
    "panel/ai.js": [
        "ai_provider",
        "suggestions_enabled",
        "openai_api_key",
        "openai_model",
        "openai_search_model",
        "anthropic_api_key",
        "anthropic_model",
        "anthropic_search_model",
        "ai_picks_effort",
        "ai_search_effort",
        "anthropic_picks_effort",
        "anthropic_search_effort",
        "ai_questions_per_day",
        "ai_everyone_per_day",
        "ai_monthly_budget",
    ],
    "panel/ai_options.js": [
        "ai_picks_per_person",
        "ai_people_per_scan",
        "ai_refresh_every_days",
        "ai_refreshes_per_day",
        "ai_picks_every_days",
        "ai_history_titles",
        "ai_answer_titles",
        "ai_phrases",
    ],
}

#: Settings no page of the panel saves, each with why.
NOT_IN_THE_PANEL: dict[str, str] = {}

#: Scripts that still move through the history themselves.
OWN_HISTORY = {"downloads/panel.js", "downloads/chip.js", "history.js"}

HISTORY = re.compile(
    r"(?:(?<![\w.])|window\.)history\s*\.\s*(?:pushState|replaceState|back|go)\b|popstate"
)


def _code(path: Path) -> str:
    """The script without its comments."""
    return re.sub(r"/\*.*?\*/|(?<![:'\"\\])//[^\n]*", "", path.read_text("utf-8"), flags=re.S)


SCRIPTS = sorted(
    name for p in JS.rglob("*.js") if (name := p.relative_to(JS).as_posix()) not in FROZEN
)
MOVES_BY_THE_SHELL = [
    name
    for name in SCRIPTS
    if name.startswith(("panel/", "downloads/", "profile-")) or name in ("history.js", "account.js")
]


def _named() -> set[str]:
    """Every setting a script passes to ``MM.save.keys``, as a list written there or in a ``var``."""
    named: set[str] = set()
    for name in SCRIPTS:
        code = _code(JS / name)
        for given in re.findall(r"MM\.save\.keys\(\s*[^,]+,\s*(\[[^\]]*\]|\w+)", code):
            if not given.startswith("["):
                found = re.search(rf"\b{given}\s*=\s*(\[[^\]]*\])", code)
                given = found.group(1) if found else ""
            named.update(re.findall(r"['\"](\w+)['\"]", given))
    return named


@pytest.mark.parametrize("script", SCRIPTS)
def test_no_script_rests_on_a_save_bar(script: str) -> None:
    assert re.findall(r"savebar|markDirty", _code(JS / script)) == []


def test_every_setting_is_given_to_a_page_or_left_out_for_a_reason() -> None:
    given = [key for keys in SAVED_BY.values() for key in keys]

    assert sorted(given + list(NOT_IN_THE_PANEL)) == sorted(ALL_KEYS)


@pytest.mark.parametrize(
    "key",
    [
        pytest.param(key, id=f"{script}-{key}", marks=pytest.mark.xfail(reason="no page yet"))
        for script, keys in SAVED_BY.items()
        for key in keys
    ],
)
def test_a_setting_is_named_by_the_page_that_saves_it(key: str) -> None:
    assert key in _named()


@pytest.mark.parametrize(
    "script",
    [
        pytest.param(name, marks=pytest.mark.xfail(reason="moves by itself still"))
        if name in OWN_HISTORY
        else name
        for name in MOVES_BY_THE_SHELL
    ],
)
def test_only_the_shell_moves_through_the_history(script: str) -> None:
    assert HISTORY.findall(_code(JS / script)) == []
