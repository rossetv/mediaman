"""The storage meter, its panel and what they read are for admins: nothing of them reaches a viewer."""

from __future__ import annotations

import re
from inspect import getsource
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.eviction import copies, line
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from tests.helpers.assets import loaded_files
from tests.helpers.factories import insert_media_item, insert_scheduled_action, insert_settings

_CSS = Path(__file__).resolve().parents[4] / "src/mediaman/web/static/css/_watch_space.css"
_OF_IT = ("space-meter", "data-space-open", 'id="space"')
_ITS_FILES = {"js/watch/space.js", "css/_watch_space.css"}


@pytest.fixture
def app(conn, secret_key):
    insert_settings(conn, plex_libraries='["1"]')
    insert_media_item(
        conn,
        id="100",
        title="Leaving Film",
        plex_rating_key="100",
        plex_library_id="1",
        file_path="/media/movies/secret-folder/film.mkv",
        file_size_bytes=5_000_000_000,
    )
    insert_scheduled_action(conn, media_item_id="100")
    conn.commit()
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    return app


def _page(client: TestClient, path: str) -> str:
    resp = client.get(path)
    assert resp.status_code == 200
    return resp.text


@pytest.mark.parametrize("path", ["/watch", "/watch?view=list", "/watch?q=film"])
def test_an_admin_s_page_has_the_one_meter_and_one_panel(app, authed_client, conn, path):
    html = _page(authed_client(app, conn), path)

    assert all(part in html for part in _OF_IT)
    assert set(loaded_files(html)) >= _ITS_FILES
    meters = re.findall(r'<button[^>]*class="space-meter[^"]*"', html)
    assert len(meters) == 1
    assert html.count('id="space"') == 1
    # out of the part of the page that is inert while it is open
    assert html.index('id="space"') > html.index("</main>")


def test_the_panel_s_tabs_and_panes_name_each_other_and_its_figures_come_later(
    app, authed_client, conn
):
    # the pane over Watch comes after the panel and is a modal of its own
    panel = _page(authed_client(app, conn), "/watch").split('id="space"')[1].split('id="you"')[0]

    for name in ("storage", "reclaimable", "evicted"):
        assert f'id="space-tab-{name}"' in panel
        assert f'aria-controls="space-{name}"' in panel
        assert f'aria-labelledby="space-tab-{name}"' in panel
    assert "aria-modal" not in panel
    assert not re.search(r"\d+(\.\d+)? (KB|MB|GB|TB)", panel)


@pytest.mark.parametrize("path", ["/watch", "/watch?view=list", "/watch?q=film", "/downloads"])
def test_a_viewer_s_page_has_no_meter_panel_script_or_size(app, viewer_client, conn, path):
    html = _page(viewer_client(app, conn), path)

    for part in (*_OF_IT, "/api/dashboard", "secret-folder", "4.7 GB"):
        assert part not in html
    assert _ITS_FILES.isdisjoint(loaded_files(html))


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/dashboard/stats"),
        ("GET", "/api/dashboard/reclaimable?limit=6"),
        ("GET", "/api/dashboard/heaviest?kind=movie&limit=8"),
        ("GET", "/api/dashboard/evicted"),
        ("POST", "/api/eviction/allow"),
        ("POST", "/api/eviction/check-again"),
        ("POST", "/api/eviction/upgrade-notice/seen"),
        ("POST", "/api/media/100/keep"),
        ("POST", "/api/media/100/unprotect"),
    ],
)
def test_what_the_panel_reads_and_does_is_refused_to_a_viewer(
    app, viewer_client, conn, method, path
):
    resp = viewer_client(app, conn).request(
        method, path, headers={"Origin": "http://testserver"}, follow_redirects=False
    )

    assert resp.status_code == 403
    assert "Leaving Film" not in resp.text


def test_a_viewer_s_re_download_of_what_was_not_evicted_is_refused_in_words(
    app, viewer_client, conn
):
    resp = viewer_client(app, conn).post(
        "/api/media/redownload",
        json={"title": "Leaving Film", "tmdb_id": 5},
        headers={"Origin": "http://testserver"},
    )

    assert resp.status_code == 403
    assert "admin" in resp.json()["message"]


def _rules(selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)
    return " ".join(re.findall(rf"(?:^|[}}{{])\s*{re.escape(selector)} \{{([^}}]*)\}}", css))


def test_the_phone_s_meter_gives_way_to_the_profile_button_beside_it():
    meter = _rules(".space-meter")
    words = _rules(".space-meter .space-meter__free")

    assert "flex: 0 1 auto" in meter
    assert "min-width: 44px" in meter
    assert "min-width: 0" in words
    assert "text-overflow: ellipsis" in words


def _hidden() -> set[str]:
    """Every selector of the meter that hides something, at whatever width."""
    css = re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)
    hiding = re.findall(r"([^{}]+)\{[^{}]*display: none", css)
    return {" ".join(rule.split()) for rule in hiding if "space-meter" in rule}


def test_the_meter_gives_up_its_bar_before_its_figure_and_never_the_word_beside_the_figure():
    assert _hidden() == {
        # watch/search.js: the bar first, as they have no room, and only then the figure.
        ".wbar.is-snug .space-meter .space-meter__bar",
        ".wbar.is-tight .space-meter > .space-meter__free, .wbar.is-tight .space-meter__say",
        # With no figures to show, a snug bar drops a word of what it says instead.
        ".wbar.is-snug .space-meter__say > .space-meter__word",
    }


def test_a_figure_too_long_for_a_phone_wraps():
    assert "flex-wrap: wrap" in _rules(".space-fig__n")


def test_a_listed_title_s_tap_area_is_its_whole_text_on_a_phone():
    assert "inset: -6px 0" in _rules("a.space-item__title::after")
    assert "position: relative" in _rules(".space-item__text:has(> a)")


def test_on_the_narrowest_phone_the_bar_narrows_before_the_words_do_and_never_to_nothing():
    (rest,) = re.findall(
        r"@media \(max-width: 339\.98px\) \{((?:[^{}]*\{[^{}]*\})*)\s*\}",
        re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S),
    )
    bar = _rules(".space-meter .space-meter__bar")
    least = int(re.search(r"min-width: (\d+)px", bar)[1])

    assert "flex-shrink: 99" in bar
    assert least >= 18
    (narrow,) = re.findall(r"__bar \{ width: (\d+)px", rest)
    assert int(narrow) >= least
    # A mark, or the drive, is never squeezed.
    assert "flex: none" in _rules(".space-meter .ico")


def test_every_reason_the_server_gives_for_not_reclaimable_has_words_in_the_panel():
    js = (_CSS.parents[1] / "js/watch/space.js").read_text(encoding="utf-8")
    words = re.search(r"var WHY = \{(.*?)\};", js, flags=re.S).group(1)

    assert "hardlinked: 'Hardlinked: removing it frees no space'" in words
    # What a line says of a title: its status, and the reason where it has one.
    given = re.findall(r'(?:return|state, reason =) "(\w+)", (?:"(\w+)"|None)', getsource(line))
    codes = {reason or status for status, reason in given} | set(get_args(copies.Reason))
    # The row's tag says these; "playing" has its words beside the table.
    codes -= {"kept", "reclaimable", "arrived_today", "playing"}
    assert codes - set(re.findall(r"(\w+): '", words)) == set()
