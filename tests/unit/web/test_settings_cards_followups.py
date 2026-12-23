"""Settings' integration cards: what a screen reader hears, and what holds still."""

from __future__ import annotations

import json
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import jinja2
import pytest

from mediaman.shared.settings_reader import get_setting
from mediaman.web.routes.settings import router
from tests.helpers.templates import with_app_globals
from tests.unit.web._css import style

WEB = Path(__file__).resolve().parents[3] / "src/mediaman/web"
PANELS = "_settings_pg_panels.css"


def _integrations() -> str:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)
    )
    return env.get_template("settings/_sec_integrations.html").render(settings={})


class _Elements(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.els: list[dict[str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        self.els.append({"tag": tag, **dict(attrs)})


def _elements() -> list[dict[str, str | None]]:
    parser = _Elements()
    parser.feed(_integrations())
    return parser.els


def _classes(el) -> list[str]:
    return (el.get("class") or "").split()


# The fold button's focus ring


def test_the_focused_headers_ring_takes_the_system_focus_colour_in_forced_colours() -> None:
    ring = style(
        ".setg-pg .intg-card-hd:has(.intg-fold:focus-visible)", PANELS, "(forced-colors: active)"
    )
    assert ring["outline-color"] == "Highlight"


# Sync now holds its width


def test_sync_now_keeps_one_width_through_its_labels() -> None:
    # "Syncing…" is the widest label, about 111px at 12px type.
    width = style(".setg-pg #btn-sync-library", PANELS)["min-width"]
    assert width.endswith("em") and float(width[:-2]) * 12 >= 111


# The cards' names


def test_a_reveal_button_never_says_a_service_twice() -> None:
    names = [el["aria-label"] for el in _elements() if "inp-reveal" in _classes(el)]
    assert "Show Mailgun API key" in names
    assert "Show Plex token" in names
    assert "Show TMDB API Read Token" in names
    for name in names:
        words = name.lower().split()
        assert len(words) == len(set(words)), name


def test_a_field_is_named_by_the_same_words_as_its_reveal_button() -> None:
    els = _elements()
    fields = {el["id"]: el["aria-label"] for el in els if el.get("id") and el.get("aria-label")}
    for el in els:
        if "inp-reveal" in _classes(el):
            assert el["aria-label"] == "Show " + fields[el["data-reveal-target"]]


def test_each_fold_button_is_described_by_its_cards_subtitle() -> None:
    els = _elements()
    ids = [el["id"] for el in els if el.get("id")]
    assert len(ids) == len(set(ids))
    subs = {el["id"]: el for el in els if el.get("id") and "sub" in _classes(el)}
    cards = [el["id"].removeprefix("intg-") for el in els if "intg-card" in _classes(el)]
    folds = [el for el in els if "intg-fold" in _classes(el)]
    assert cards
    assert [fold["aria-controls"] for fold in folds] == [f"intg-body-{card}" for card in cards]
    for fold in folds:
        assert fold["aria-describedby"] in subs


# What a save keeps


def test_a_save_without_the_tmdb_api_key_keeps_the_one_stored(
    app_factory, authed_client, conn, secret_key
) -> None:
    client = authed_client(app_factory(router, conn=conn), conn, with_reauth=True)
    assert client.put("/api/settings", json={"tmdb_api_key": "stored-v3-key"}).status_code == 200
    # What the page sends now: no such field.
    assert client.put("/api/settings", json={"tmdb_read_token": "read-token"}).status_code == 200
    assert get_setting(conn, "tmdb_api_key", secret_key=secret_key) == "stored-v3-key"
    assert get_setting(conn, "tmdb_read_token", secret_key=secret_key) == "read-token"


# Sync now's toasts


def _sync_toasts(reply: dict | str, *how: str) -> list[dict]:
    harness = Path(__file__).parent / "js/settings_sync_toast_harness.js"
    out = subprocess.run(
        ["node", str(harness), json.dumps(reply), *how],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


def test_the_toast_that_asks_for_libraries_stays_long_enough_to_act_on() -> None:
    (toast,) = _sync_toasts({"ok": True, "synced": 0, "errors": 0, "removed": 0})
    assert "Libraries & Paths" in toast["message"]
    assert toast["duration"] >= 8000


def test_the_toasts_of_a_failed_sync_stay_until_closed() -> None:
    (some,) = _sync_toasts({"ok": True, "synced": 3, "errors": 2, "removed": 0})
    assert some["kind"] == "error" and some["stays"]
    assert "2 items failed" in some["message"] and "log" not in some["message"]
    (none,) = _sync_toasts({"ok": True, "synced": 0, "errors": 2, "removed": 0})
    assert none["kind"] == "error" and none["stays"]
    (lost,) = _sync_toasts("reject")
    assert lost["kind"] == "error" and lost["stays"]


def test_a_sync_refused_for_too_many_goes_by_itself() -> None:
    (refused,) = _sync_toasts("reject429")
    assert refused["kind"] == "error" and not refused["stays"]


def test_a_failed_syncs_message_does_not_lie_over_its_button() -> None:
    assert _sync_toasts("reject", "covered")["scrolled"] == 1
    assert _sync_toasts("reject", "shown")["scrolled"] == 0


def test_a_failed_syncs_message_does_not_stay_over_watch() -> None:
    assert _sync_toasts("reject", "left")["dismissed"] == 1
    assert not _sync_toasts("reject", "closed")["stays"]


def test_a_sync_that_failed_while_profile_was_open_stays_once_back_in_settings() -> None:
    back = _sync_toasts("reject", "profile")
    assert (back["said"], back["stays"]) == (2, True)
    # With the pane shut in between it is old news.
    assert _sync_toasts("reject", "shut")["said"] == 1


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (
            {"errors": 1, "gone": 1},
            "Plex no longer lists 1 of the libraries you ticked. If you made it again in Plex, "
            "tick the new one under Libraries & Paths.",
        ),
        (
            {"errors": 1, "unread": ["Films"]},
            "Couldn’t sync Films, so it stays as it was. Press Sync now again.",
        ),
        (
            {"errors": 4, "unread": ["Films", "Shows"], "gone": 1},
            "Couldn’t sync Films and Shows, so they stay as they were. "
            "1 item failed and stays as it was. Press Sync now again. "
            "Plex no longer lists 1 of the libraries you ticked. If you made it again in Plex, "
            "tick the new one under Libraries & Paths.",
        ),
    ],
)
def test_a_library_that_failed_is_said_as_it_is(reply: dict, said: str) -> None:
    (toast,) = _sync_toasts({"ok": True, "synced": 0, "removed": 0, **reply})
    assert toast["message"] == f"Nothing synced. {said}"
