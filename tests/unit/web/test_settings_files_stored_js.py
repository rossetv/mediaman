"""What opening, leaving and saving on Quality & Files does to what is stored: the page's own
scripts under node, over the real routes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine import current, quality_files
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.routes.settings import router
from mediaman.web.routes.watch.manage_api import router as manage_router

HARNESS = Path(__file__).parent / "js" / "settings_files_lists_harness.js"
NOW = "2026-01-01T12:00:00+00:00"
TABLES = (
    "engine_quality_profiles",
    "engine_library_settings",
    "engine_series",
    "engine_movies",
    "engine_root_folders",
    "engine_remote_path_mappings",
)


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    runner = SimpleNamespace(problems=list, waited_for=frozenset, press=lambda *_: None)
    parts = RuntimeParts(
        mode="on", connect=get_db, runner=runner,  # type: ignore[arg-type]
        grabber=None, watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]),
        slots={},
    )  # fmt: skip
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    plex = MagicMock()
    plex.get_libraries.return_value = [
        {"id": "1", "type": "movie", "title": "Films"},
        {"id": "2", "type": "show", "title": "Shows"},
    ]
    quality_files._disk_reads.reset()
    titles.reset()
    with patch("mediaman.web.routes.settings.engine_media.build_plex_from_db", return_value=plex):
        app = app_factory(router, manage_router, conn=conn)
        yield authed_client(app, conn, with_reauth=True)
    titles.reset()
    quality_files._disk_reads.reset()


def _rules(conn, name, kind, low, stop, high, **more):
    return cs.add_profile(
        conn, name=name, kind=kind, min_quality=low, cutoff_quality=stop, max_quality=high,
        rank=lambda _: 0, preferred_language="en", prefer_original_language=True, **more,
    )  # fmt: skip


@pytest.fixture
def library(conn, tmp_path):
    """Rules as a long-lived install holds them: low floors, a stop below the highest, a
    language named and the original preferred, a refused word, sets nothing uses."""
    films, shows = tmp_path / "films", tmp_path / "shows"
    films.mkdir()
    shows.mkdir()
    ids = {
        "tv": _rules(conn, "Set A", "tv", "SDTV", "Bluray-2160p", "Bluray-2160p",
                     refused_terms=["remux"]),
        "film": _rules(conn, "Set B", "movie", "DVD", "WEBDL-2160p", "Remux-2160p"),
        "one": _rules(conn, "Set C", "movie", "HDTV-2160p", "Remux-2160p", "Remux-2160p"),
        "both": _rules(conn, "Set D", "movie", "SDTV", "DVD", "Bluray-720p"),
        "spare": _rules(conn, "Set E", "tv", "DVD", "DVD", "DVD"),
    }  # fmt: skip
    for library_id, kind, rules, path in (("1", "movie", "film", films), ("2", "tv", "tv", shows)):
        root = store.add_root_folder(conn, kind, str(path), NOW)
        cs.set_library_settings(
            conn, library_id, kind=kind, profile_id=ids[rules], root_folder_id=root
        )
    for tmdb_id, name, rules in (
        (1, "Comet", "one"),
        (2, "Harbour", "both"),
        (3, "Lantern", "both"),
        (4, "Follows the library", None),
    ):
        store.add_movie(
            conn,
            tmdb_id=tmdb_id,
            title=name,
            now=NOW,
            profile_id=ids.get(rules),
            plex_library_id="1",
        )
    client = cs.add_client(
        conn,
        "s" * 32,
        kind="nzbget",
        name="NZBGet",
        url="http://nzbget.invalid:6789",
        enabled=False,
    )
    cs.add_path_mapping(conn, client, "/nzb/done", str(tmp_path))
    return ids


def _stored(conn):
    return {
        table: {
            dict(row).get("id", row[0]): dict(row) for row in conn.execute(f"SELECT * FROM {table}")
        }
        for table in TABLES
    }


def _open_every_view(api, change="", scenario="stored", fail_once=None):
    process = subprocess.Popen(
        ["node", str(HARNESS), scenario, change],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdin and process.stdout and process.stderr
    written = []
    out = None
    for line in process.stdout:
        if line.startswith("="):
            out = json.loads(line[1:])
            break
        ask = json.loads(line[1:])
        if ask["method"] != "GET":
            written.append((ask["method"], ask["url"]))
        if ask["method"] == "POST" and fail_once == ask["url"]:
            fail_once = None
            reply = {"status": 503, "body": {"error": "engine_unavailable"}}
        else:
            got = api.request(ask["method"], ask["url"], json=ask.get("body"))
            reply = {"status": got.status_code, "body": got.json()}
        try:
            process.stdin.write(json.dumps(reply) + "\n")
            process.stdin.flush()
        except BrokenPipeError:
            break  # the script has ended: what it said of why is told below
    _, said = process.communicate(timeout=30)
    assert process.returncode == 0 and out is not None, said
    return out, written


def test_opening_and_leaving_every_view_stores_nothing(api, conn, library) -> None:
    before = _stored(conn)

    out, written = _open_every_view(api)

    # Two libraries, three titles with their own, the downloads and the search.
    assert out["views"] == 7 and out["chosen"] > 0
    assert (out["unsaved"], out["errors"], written) == (False, [], [])
    assert _stored(conn) == before


def test_a_change_to_a_library_stores_that_value_alone(api, conn, library) -> None:
    before = _stored(conn)

    out, _ = _open_every_view(api, "library-1")

    before["engine_quality_profiles"][library["film"]]["dolby_vision_allowed"] = 0
    assert (out["left"], out["errors"]) == (False, [])
    assert _stored(conn) == before


def test_a_title_s_own_rules_are_changed_where_they_are(api, conn, library) -> None:
    before = _stored(conn)

    out, _ = _open_every_view(api, "title-movie-1")

    before["engine_quality_profiles"][library["one"]]["dolby_vision_allowed"] = 0
    assert (out["left"], out["errors"]) == (False, [])
    assert _stored(conn) == before


def test_a_title_sharing_rules_gets_a_copy_and_the_other_keeps_them(api, conn, library) -> None:
    before = _stored(conn)

    out, written = _open_every_view(api, "title-movie-2")

    after = _stored(conn)
    (new,) = set(after["engine_quality_profiles"]) - set(before["engine_quality_profiles"])
    copy = after["engine_quality_profiles"].pop(new)
    shared = before["engine_quality_profiles"][library["both"]]
    assert {k for k in shared if copy[k] != shared[k]} == {
        "id",
        "name",
        "for_titles",
        "dolby_vision_allowed",
    }
    movies = before["engine_movies"]
    (title,) = [i for i, m in movies.items() if m["title"] == "Harbour"]
    movies[title]["profile_id"] = new
    assert (out["left"], out["errors"]) == (False, [])
    assert [method for method, _ in written] == ["POST", "POST"]
    assert after == before


def _swapped(conn) -> tuple[int, str]:
    """Movie 4 as a swap away from a Dolby Vision copy leaves it: its library's rules, with
    that alone laid over them."""
    (movie,) = conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 4").fetchone()
    laid = '{"dolby_vision_allowed": false}'
    store.set_title_profile(conn, "movie", movie, None, laid)
    conn.commit()
    return movie, laid


def test_a_title_that_differs_by_its_overrides_shows_what_it_gets_and_stores_nothing(
    api, conn, library
) -> None:
    _swapped(conn)
    before = _stored(conn)

    out, written = _open_every_view(api, scenario="swapped")

    assert out == {"rows": 4, "on": "false", "errors": []}
    assert written == []
    assert _stored(conn) == before


def test_turning_back_on_what_a_title_s_overrides_turned_off_is_saved(api, conn, library) -> None:
    movie, _ = _swapped(conn)
    before = _stored(conn)

    _open_every_view(api, "on", scenario="swapped")

    after = _stored(conn)
    title = after["engine_movies"][movie]
    assert title["profile_overrides"] is None
    assert after["engine_quality_profiles"][title["profile_id"]]["dolby_vision_allowed"] == 1
    for rules, row in before["engine_quality_profiles"].items():
        assert after["engine_quality_profiles"][rules] == row


def test_same_as_the_library_clears_a_title_s_overrides(api, conn, library) -> None:
    movie, _ = _swapped(conn)

    _open_every_view(api, "same", scenario="swapped")

    title = _stored(conn)["engine_movies"][movie]
    assert (title["profile_id"], title["profile_overrides"]) == (None, None)


def test_undo_of_same_as_puts_the_overrides_back(api, conn, library) -> None:
    _swapped(conn)
    before = _stored(conn)

    _, written = _open_every_view(api, "undo", scenario="swapped")

    assert len(written) == 2
    assert _stored(conn) == before


def test_a_save_tried_again_gives_the_title_the_set_already_made(api, conn, library) -> None:
    before = _stored(conn)

    out, _ = _open_every_view(
        api, scenario="retried", fail_once="/api/watch/manage/tmdb-movie-2/profile"
    )

    after = _stored(conn)
    (new,) = set(after["engine_quality_profiles"]) - set(before["engine_quality_profiles"])
    assert (out["unsaved"], out["left"]) == (True, False)
    assert new in {m["profile_id"] for m in after["engine_movies"].values()}


def test_a_title_opens_by_its_address_though_it_follows_its_library(api, conn, library) -> None:
    before = _stored(conn)

    out, written = _open_every_view(api, "title-movie-4", scenario="byAddress")

    assert (out["heading"], out["says"], out["dirty"]) == ("Follows the library", [], False)
    assert written == []
    assert _stored(conn) == before


def test_an_address_of_a_title_that_is_not_here_says_so(api, conn, library) -> None:
    out, _ = _open_every_view(api, "title-movie-99", scenario="byAddress")

    assert out["says"] == ["This title isn’t in your library or asked for."]


def test_a_title_of_a_library_with_no_rules_takes_the_quality_it_opens_at(
    api, conn, library
) -> None:
    conn.execute("UPDATE engine_library_settings SET profile_id = NULL WHERE plex_library_id = '1'")
    conn.commit()

    out, _ = _open_every_view(api, "title-movie-4 pick", scenario="byAddress")

    assert out["on"] == "Full HD"
    assert out["says"] == ["Not set yet, so nothing is downloaded. Choose a quality to set it."]
    assert (out["dirty"], out["pressed"], out["left"]) == (False, True, False)
    assert (out["after"], out["errors"]) == ([], [])
    rules = conn.execute(
        "SELECT p.max_quality FROM engine_movies m JOIN engine_quality_profiles p"
        " ON p.id = m.profile_id WHERE m.tmdb_id = 4"
    ).fetchone()
    assert rules[0] == "Bluray-1080p"
