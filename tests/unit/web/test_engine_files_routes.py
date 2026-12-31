"""The Quality & Files routes: one read, one save that stores all or nothing, and the titles
with a quality of their own."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine import quality_files
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.importing import run
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.live import lost
from mediaman.domain.engine.migrate import config as migrate_config
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.web.routes.settings import router
from tests.helpers.factories import insert_media_item

NOW = "2026-01-01T12:00:00+00:00"
URL = "/api/engine/quality-files"


@pytest.fixture(autouse=True)
def _forget_disk_reads():
    quality_files._disk_reads.reset()
    yield
    quality_files._disk_reads.reset()


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=True)


@pytest.fixture(autouse=True)
def plex():
    """Plex with a films library (1), two show libraries (2, 3) and one of music (9)."""
    client = MagicMock()
    client.get_libraries.return_value = [
        {"id": "1", "type": "movie", "title": "Films"},
        {"id": "2", "type": "show", "title": "TV Shows"},
        {"id": "3", "type": "show", "title": "Cartoons"},
        {"id": "9", "type": "artist", "title": "Music"},
    ]
    with patch("mediaman.web.routes.settings.engine_media.build_plex_from_db", return_value=client):
        yield client


def _default(conn, kind):
    return next(p["id"] for p in cs.list_profiles(conn) if p["name"] == DEFAULT_PROFILE_NAMES[kind])


def _rules(conn):
    return {p["id"]: p for p in cs.list_profiles(conn)}


def _rules_named(conn, name):
    return cs.add_profile(
        conn, name=name, kind="movie", min_quality="SDTV", cutoff_quality="SDTV",
        max_quality="SDTV", rank=lambda _: 0,
    )  # fmt: skip


def _stored(conn):
    tables = ("engine_quality_profiles", "engine_library_settings", "engine_root_folders")
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables}


def _setup(library, kind, path, **kw):
    return {"plex_library_id": library, "kind": kind, "new_folder": str(path), **kw}


def test_both_routes_are_absent_while_the_engine_is_off(
    app_factory, authed_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.get(URL).status_code == 404
    assert client.post(URL, json={}).status_code == 404


def test_a_first_save_sets_up_libraries_without_leaving_spare_rules(api, conn, tmp_path):
    for name in ("films", "tv", "cartoons"):
        (tmp_path / name).mkdir()
    (tmp_path / "tv" / "Harbour Lights").mkdir()  # a folder with content gets its marker

    resp = api.post(
        URL,
        json={
            "libraries": [
                _setup("1", "movie", tmp_path / "films"),
                _setup("2", "tv", tmp_path / "tv"),
                _setup("3", "tv", tmp_path / "cartoons"),
            ]
        },
    )

    assert resp.status_code == 200, resp.text
    page = resp.json()
    rules = {p["id"]: p for p in page["profiles"]}
    saved = {lib["plex_library_id"]: lib for lib in page["libraries"]}
    assert saved["1"]["profile_id"] == _default(conn, "movie")
    assert saved["2"]["profile_id"] == _default(conn, "tv")
    cartoons = rules[saved["3"]["profile_id"]]
    assert (cartoons["name"], cartoons["own_of"]) == ("Cartoons", "3")
    assert len(rules) == 3 and len(page["roots"]) == 3
    assert [saved[i]["takes_requests"] for i in "123"] == [True, True, False]
    assert (tmp_path / "tv" / ".mediaman-root").exists()


def test_a_save_refused_at_its_second_change_stores_nothing(api, conn, tmp_path):
    (tmp_path / "films").mkdir()
    before = _stored(conn)

    resp = api.post(
        URL,
        json={
            "profiles": [{"key": str(_default(conn, "tv")), "upgrades_allowed": False}],
            "libraries": [
                _setup("1", "movie", tmp_path / "films"),
                _setup("2", "tv", tmp_path / "missing"),
            ],
        },
    )

    assert resp.status_code == 400
    assert resp.json()["error"] == "not_a_folder"
    assert str(tmp_path / "missing") in resp.json()["message"]
    assert resp.json()["at"] == {"library": "2"}
    assert _stored(conn) == before


@pytest.mark.parametrize(
    ("body", "status", "code", "at"),
    [
        (
            {"profiles": [{"key": "new-1", "kind": "tv", "name": DEFAULT_PROFILE_NAMES["tv"]}]},
            409, "name_taken", {"profile": "new-1"},
        ),
        (
            {"profiles": [{"key": "1", "max_quality": "SDTV"}]},
            400, "invalid_profile", {"profile": "1"},
        ),
        (
            {"profiles": [{"key": "new-1", "kind": "tv", "name": " "}]},
            400, "invalid_profile", {"profile": "new-1"},
        ),
        (
            {"profiles": [{"key": "999", "upgrades_allowed": False}]},
            404, "not_found", {"profile": "999"},
        ),
        (
            {"libraries": [{"plex_library_id": "2", "kind": "tv"}]},
            400, "no_folder", {"library": "2"},
        ),
        (
            # normpath would read this as "/usr", a folder that is there
            {"libraries": [{"plex_library_id": "2", "kind": "tv", "new_folder": "/usr/lib/.."}]},
            400, "invalid_root", {"library": "2"},
        ),
        (
            {"libraries": [{"plex_library_id": "2", "kind": "tv", "root_folder_id": 77}]},
            404, "not_found", {"library": "2"},
        ),
    ],
)  # fmt: skip
def test_a_refusal_says_what_is_wrong_and_where(api, conn, body, status, code, at):
    before = _stored(conn)
    resp = api.post(URL, json=body)
    assert (resp.status_code, resp.json()["error"], resp.json()["at"]) == (status, code, at)
    assert _stored(conn) == before


def test_a_library_refuses_rules_and_folders_of_the_other_kind(api, conn, tmp_path):
    (tmp_path / "films").mkdir()
    for wrong in (
        {"profile": str(_default(conn, "movie"))},
        {"root_folder_id": store.add_root_folder(conn, "movie", str(tmp_path / "films"), NOW)},
    ):
        resp = api.post(URL, json={"libraries": [{"plex_library_id": "2", "kind": "tv", **wrong}]})
        assert resp.json()["error"] == "wrong_kind", resp.text
    assert cs.list_library_settings(conn) == []


@pytest.fixture
def shared(conn, tmp_path):
    """Libraries 2 and 3 use the same rules, and one of 3's shows has rules of its own."""
    root = store.add_root_folder(conn, "tv", str(tmp_path), NOW)
    both = _default(conn, "tv")
    cs.update_profile(conn, both, lambda _: 0, refused_terms=["hardsub"], upgrades_allowed=False)
    own = cs.add_profile(
        conn, name="Small", kind="tv", min_quality="SDTV", cutoff_quality="SDTV",
        max_quality="SDTV", for_titles=True, rank=lambda _: 0,
    )  # fmt: skip
    for library in ("2", "3"):
        cs.set_library_settings(conn, library, kind="tv", profile_id=both, root_folder_id=root)
    for tmdb_id, (title, library, profile) in enumerate(
        [("Harbour Lights", "2", None), ("Tidewater", "3", None), ("Little Comet", "3", own)]
    ):
        show = store.add_series(
            conn, tmdb_id=tmdb_id, title=title, now=NOW, plex_library_id=library,
            profile_id=profile,
        )  # fmt: skip
        store.add_season(conn, show, 1, True)
        store.add_episode(conn, show, 1, 1)
    return {"both": both, "own": own}


def _resolved(conn):
    """The rules each title is judged by, as they read."""
    rows = _rules(conn)
    return [
        {
            k: v
            for k, v in rows[r["resolved_profile_id"]].items()
            if k not in ("id", "name", "page_made")
        }
        for r in wanted.wanted_episodes(conn, lambda *_: False)
    ]


def test_use_its_own_copies_the_rules_so_no_title_changes(api, conn, shared):
    before = _resolved(conn)

    resp = api.post(
        URL,
        json={
            # the page sends a copy not yet given a name with an empty one
            "profiles": [{"key": "new-1", "kind": "tv", "for_library": "3", "name": ""}],
            "libraries": [{"plex_library_id": "3", "profile": "new-1"}],
        },
    )

    assert resp.status_code == 200, resp.text
    rules = {p["id"]: p for p in resp.json()["profiles"]}
    saved = {lib["plex_library_id"]: lib["profile_id"] for lib in resp.json()["libraries"]}
    copy = rules[saved["3"]]
    assert saved["2"] == shared["both"] != saved["3"]
    assert (copy["name"], copy["own_of"], copy["refused_terms"]) == ("Cartoons", "3", ["hardsub"])
    assert _resolved(conn) == before


def test_a_copy_takes_the_next_free_name_and_only_the_changes_sent(api, conn, shared):
    cs.add_profile(
        conn, name="Cartoons", kind="tv", min_quality="SDTV", cutoff_quality="SDTV",
        max_quality="SDTV", rank=lambda _: 0,
    )  # fmt: skip

    api.post(
        URL,
        json={
            "profiles": [{"key": "new-1", "for_library": "3", "max_quality": "Bluray-2160p"}],
            "libraries": [{"plex_library_id": "3", "profile": "new-1"}],
        },
    )

    copy = _rules(conn)[cs.get_library_settings(conn, "3")["profile_id"]]
    assert (copy["name"], copy["max_quality"]) == ("Cartoons 2", "Bluray-2160p")
    assert _rules(conn)[shared["both"]]["max_quality"] == "Bluray-1080p"


def test_new_rules_stay_a_named_set_when_one_library_takes_them(api, conn, shared):
    resp = api.post(
        URL,
        json={
            "profiles": [{"key": "new-2", "kind": "tv", "name": "Old shows"}],
            "libraries": [{"plex_library_id": "3", "profile": "new-2"}],
        },
    )
    made = next(p for p in resp.json()["profiles"] if p["name"] == "Old shows")
    assert (made["for_titles"], made["own_of"], made["libraries"]) == (True, None, ["3"])


def _give(api, conn, library, rules, *profiles):
    """One save: *library* takes *rules*, an id or the key of one of *profiles*."""
    resp = api.post(
        URL,
        json={
            "profiles": list(profiles),
            "libraries": [{"plex_library_id": library, "profile": str(rules)}],
        },
    )
    assert resp.status_code == 200, resp.text
    return cs.get_library_settings(conn, library)["profile_id"]


def _own_rules(api, conn, **fields):
    """Rules of library 3's own, as its page makes them."""
    return _give(api, conn, "3", "new-1", {"key": "new-1", "for_library": "3", **fields})


def _first_of_its_own(api, conn, shared):
    conn.execute("UPDATE engine_library_settings SET profile_id = NULL WHERE plex_library_id = '3'")
    conn.commit()
    resp = api.post(URL, json={"libraries": [{"plex_library_id": "3"}]})
    assert resp.status_code == 200, resp.text
    return cs.get_library_settings(conn, "3")["profile_id"]


@pytest.mark.parametrize(
    "make",
    [
        # the page sends a copy's fields as they stood
        lambda api, conn, shared: _own_rules(
            api, conn, upgrades_allowed=False, refused_terms=["hardsub"]
        ),
        _first_of_its_own,
    ],
    ids=["a copy nobody touched", "a library that had none"],
)
def test_rules_the_page_made_for_a_library_are_deleted_when_it_leaves_them(api, conn, shared, make):
    left = make(api, conn, shared)

    _give(api, conn, "3", shared["own"])

    assert left not in _rules(conn)


def _named_on_the_old_page(api, conn, shared):
    rules = cs.add_profile(
        conn, name="Weekend", kind="tv", min_quality="SDTV", cutoff_quality="SDTV",
        max_quality="SDTV", rank=lambda _: 0,
    )  # fmt: skip
    return _give(api, conn, "3", rules)


def _brought_in(api, conn, shared):
    fields = dict.fromkeys(("min_quality", "cutoff_quality", "max_quality"), "HDTV-720p")
    rules, _added = migrate_config._profile_id(conn, "HD-720p", {"kind": "tv", **fields})
    return _give(api, conn, "3", rules)


def _renamed_default(api, conn, shared):
    _give(api, conn, "2", shared["own"])
    return _give(api, conn, "3", shared["both"], {"key": str(shared["both"]), "name": "Evenings"})


def _made_then(**change):
    def make(api, conn, shared):
        rules = _own_rules(api, conn)
        return _give(api, conn, "3", rules, {"key": str(rules), **change})

    return make


@pytest.mark.parametrize(
    "make",
    [
        _named_on_the_old_page,
        _brought_in,
        _renamed_default,
        _made_then(name="Evenings"),
        _made_then(max_quality="Bluray-2160p"),
        lambda api, conn, shared: _own_rules(api, conn, max_quality="Bluray-2160p"),
    ],
    ids=[
        "named on the old page",
        "brought in",
        "a renamed default",
        "made by the page, then named",
        "made by the page, then changed",
        "changed as the page made it",
    ],
)
def test_rules_someone_named_or_tuned_stay_when_a_library_leaves_them(api, conn, shared, make):
    left = make(api, conn, shared)

    _give(api, conn, "3", shared["own"])

    assert left in _rules(conn)


def test_rules_a_title_picks_stay_when_their_library_leaves_them(api, conn, shared):
    left = _own_rules(api, conn)
    store.add_series(conn, tmdb_id=9, title="Larkfield", now=NOW, profile_id=left)

    _give(api, conn, "3", shared["own"])

    assert left in _rules(conn)


def test_the_default_rules_stay_when_the_last_library_leaves_them(api, conn, shared):
    resp = api.post(
        URL,
        json={
            "libraries": [{"plex_library_id": i, "profile": str(shared["own"])} for i in ("2", "3")]
        },
    )

    assert resp.status_code == 200, resp.text
    # setup finds them by name
    assert shared["both"] in _rules(conn)


def test_one_save_counts_as_one_change_and_the_limit_says_how_long_to_wait(api, conn):
    SETTINGS_WRITE_LIMITER.reset()
    body = {"profiles": [{"key": str(_default(conn, k)), "upgrades_allowed": False}
                         for k in ("tv", "movie")]}  # fmt: skip
    answers = []
    while (resp := api.post(URL, json=body)).status_code == 200:
        answers.append(resp)
    assert len(answers) == 20
    assert resp.status_code == 429
    assert resp.json()["retry_after"] == int(resp.headers["Retry-After"]) > 0


def _empty_library(api, tmp_path):
    films = tmp_path / "films"
    films.mkdir()
    saved = api.post(URL, json={"libraries": [_setup("1", "movie", films)]})
    assert saved.status_code == 200, saved.text
    return films, saved.json()


def _emptied(conn, films):
    """The library held a film Plex still lists, and is empty now without its marker."""
    insert_media_item(conn, id="t", file_path=f"{films}/Film/film.mkv")
    (films / "Film").mkdir()
    presence.note_seen(conn, run.mark_root)
    (films / "Film").rmdir()
    (films / presence.MARKER).unlink()


def test_an_empty_folder_saved_is_used_at_once_with_a_sentence_and_no_question(api, conn, tmp_path):
    films, saved = _empty_library(api, tmp_path)

    [root] = saved["roots"]
    assert (films / presence.MARKER).is_file() and presence.away(conn) == []
    assert not (root["unmarked"] or root["away"])
    assert saved["said"] == ["Your library folder is empty now. New titles go there."]


def test_a_folder_emptied_by_hand_is_used_again_once_it_is_saved_again(api, conn, tmp_path):
    films, saved = _empty_library(api, tmp_path)
    root = saved["roots"][0]["id"]
    _emptied(conn, films)
    assert api.get(URL).json()["roots"][0]["away"]

    # A save that names no folder says nothing of its disk.
    api.post(URL, json={"libraries": [{"plex_library_id": "1", "monitor_new": "all"}]})
    assert presence.away(conn) == [str(films)]

    again = {"plex_library_id": "1", "root_folder_id": root}
    saved = api.post(URL, json={"libraries": [again]}).json()
    assert not saved["roots"][0]["away"] and presence.away(conn) == []


def test_a_folder_saved_is_used_though_the_engine_looks_at_it_before_it_is_marked(
    api, conn, tmp_path, monkeypatch
):
    save = quality_files.save

    def looked_at(*args, **kwargs):
        added = save(*args, **kwargs)
        presence.note_seen(args[0], run.mark_root)
        return added

    monkeypatch.setattr(quality_files, "save", looked_at)
    films, saved = _empty_library(api, tmp_path)

    assert not saved["roots"][0]["away"]
    assert (films / presence.MARKER).is_file()


def test_a_library_put_in_a_folder_whose_disk_is_away_leaves_it_away(api, conn, tmp_path):
    films, saved = _empty_library(api, tmp_path)
    _emptied(conn, films)

    other = {"plex_library_id": "4", "kind": "movie", "root_folder_id": saved["roots"][0]["id"]}
    saved = api.post(URL, json={"libraries": [other]}).json()

    assert saved["said"] == [presence.AWAY.format(folder=films)]
    assert not (films / presence.MARKER).exists() and presence.away(conn) == [str(films)]


def test_a_folder_that_takes_no_writing_is_told_so_and_tried_again(
    api, conn, tmp_path, monkeypatch
):
    mark = run.mark_root
    monkeypatch.setattr(run, "mark_root", lambda _: False)
    films, saved = _empty_library(api, tmp_path)
    [root] = saved["roots"]
    assert saved["said"] == [presence.UNMARKED.format(folder=films)]
    assert root["unmarked"] and not root["away"]

    url = f"/api/engine/roots/{root['id']}/connected"
    refused = api.post(url)
    assert refused.status_code == 409 and "can’t write" in refused.json()["message"]
    monkeypatch.setattr(run, "mark_root", mark)
    assert api.post(url).status_code == 200
    assert presence.away(conn) == []


def _unplugged_with_a_film(conn, films, root):
    """The library's disk, with a film the engine has on record, goes and leaves *films* bare."""
    movie = store.add_movie(conn, tmdb_id=7, title="Film", now=NOW, root_folder_id=root, path="F")
    store.add_movie_file(conn, movie, "film.mkv", NOW, size_bytes=1)
    conn.commit()
    (films / "F").mkdir()
    (films / "F" / "film.mkv").write_bytes(b"x")
    presence.note_seen(conn, run.mark_root)
    films.rename(films.with_name("unplugged"))
    films.mkdir()
    return movie


def _film_is_kept(conn, movie):
    assert lost.let_go(conn, TitleKey("movie", 7)) is lost.Kept.AWAY
    assert store.get_movie(conn, movie)["file_id"] is not None
    assert not wanted.wanted_movies(conn, lambda *_: False)


def test_the_first_save_of_a_library_leaves_an_away_folder_away_until_it_is_chosen_again(
    api, conn, tmp_path
):
    films = tmp_path / "films"
    films.mkdir()
    root = store.add_root_folder(conn, "movie", str(films), NOW)
    movie = _unplugged_with_a_film(conn, films, root)
    first = {"plex_library_id": "1", "kind": "movie", "root_folder_id": root}

    saved = api.post(URL, json={"libraries": [first]}).json()

    _film_is_kept(conn, movie)
    assert saved["said"] == [presence.AWAY.format(folder=films)]
    assert list(films.iterdir()) == []
    again = api.post(URL, json={"libraries": [{"plex_library_id": "1", "root_folder_id": root}]})
    assert not again.json()["roots"][0]["away"]


def test_a_press_left_over_on_an_old_page_takes_no_bare_mount_point_for_the_library(
    api, conn, tmp_path
):
    films, saved = _empty_library(api, tmp_path)
    root = saved["roots"][0]["id"]
    movie = _unplugged_with_a_film(conn, films, root)

    pressed = api.post(f"/api/engine/roots/{root}/connected")

    assert pressed.status_code == 409
    assert pressed.json()["message"] == presence.AWAY.format(folder=films)
    assert list(films.iterdir()) == []
    _film_is_kept(conn, movie)


def test_a_press_finds_a_library_folder_that_was_renamed_where_plex_has_it_now(
    api, conn, tmp_path, plex
):
    films, saved = _empty_library(api, tmp_path)
    root = saved["roots"][0]["id"]
    films.rename(tmp_path / "movies")
    url = f"/api/engine/roots/{root}/connected"
    library = {"id": "1", "type": "movie", "title": "Films", "folders": [str(films)]}
    plex.get_libraries.return_value = [library]
    refused = api.post(url)
    assert refused.status_code == 409
    assert "in Plex, then look again" in refused.json()["message"]
    assert "say so in Settings" not in refused.json()["message"]

    library["folders"] = [str(tmp_path / "movies")]
    assert api.post(url).status_code == 200

    [now] = api.get(URL).json()["roots"]
    assert (now["id"], now["path"], now["away"]) == (root, str(tmp_path / "movies"), False)


def test_a_folder_that_is_not_the_librarys_is_refused_with_the_reason_and_nothing_is_stored(
    api, conn, tmp_path, plex
):
    for name in ("films", "tv"):
        (tmp_path / name).mkdir()
    plex.get_libraries.return_value = [
        {"id": "1", "type": "movie", "title": "Films", "folders": ["/srv/films"]},
        {"id": "2", "type": "show", "title": "TV Shows", "folders": ["/srv/tv"]},
    ]
    before = _stored(conn)

    for folder in (tmp_path, tmp_path / "films"):
        refused = api.post(URL, json={"libraries": [_setup("2", "tv", folder)]})
        assert refused.status_code == 400
        assert str(folder) in refused.json()["message"]
    assert _stored(conn) == before

    saved = api.post(URL, json={"libraries": [_setup("2", "tv", tmp_path / "tv")]})
    assert saved.status_code == 200, saved.text


@pytest.mark.parametrize("mode", [0o555, 0], ids=["read only", "closed"])
def test_a_library_that_takes_no_writing_is_told_as_that_by_the_page_and_a_press(
    api, conn, tmp_path, mode
):
    films, saved = _empty_library(api, tmp_path)
    assert not saved["roots"][0]["unmarked"]
    (films / "Film").mkdir()
    films.chmod(mode)
    if run.os.access(films, run.os.W_OK):
        pytest.skip("root may write anywhere")
    try:
        [root] = api.get(URL).json()["roots"]
        pressed = api.post(f"/api/engine/roots/{root['id']}/connected")
    finally:
        films.chmod(0o755)
    assert (root["unmarked"], root["away"]) == (True, False)
    assert pressed.status_code == 409 and "connected" not in pressed.json()["message"]
    assert api.post(f"/api/engine/roots/{root['id']}/connected").status_code == 200


def test_the_page_says_what_each_folder_lacks_from_what_the_server_sends(
    api, conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    shut, gone, well = (tmp_path / name for name in ("shut", "gone", "well"))
    for folder in (shut, gone, well):
        folder.mkdir()
    libraries = [_setup("1", "movie", shut), _setup("2", "tv", gone), _setup("3", "tv", well)]
    assert api.post(URL, json={"libraries": libraries}).status_code == 200
    (shut / "Film").mkdir()
    _emptied(conn, gone)
    shut.chmod(0o555)
    if run.os.access(shut, run.os.W_OK):
        pytest.skip("root may write anywhere")
    try:
        sent = api.get(URL).text
    finally:
        shut.chmod(0o755)

    harness = Path(__file__).parent / "js" / "panel_libraries_page_harness.js"
    drawn = subprocess.run(
        ["node", str(harness), "served", sent], capture_output=True, text=True, timeout=30
    )

    assert drawn.returncode == 0, drawn.stderr
    notes = json.loads(drawn.stdout)
    assert "can’t write to" in notes["1"]
    assert notes["2"] == "Its TV folder is empty"
    assert notes["3"] == "", json.loads(sent)["roots"]


def test_a_mended_folder_with_files_gone_is_told_as_away_and_one_choice_takes_it(
    api, conn, tmp_path
):
    films, saved = _empty_library(api, tmp_path)
    root = saved["roots"][0]["id"]
    movie = store.add_movie(conn, tmdb_id=7, title="Film", now=NOW, root_folder_id=root, path="F")
    store.add_movie_file(conn, movie, "film.mkv", NOW, size_bytes=1)
    conn.commit()
    (films / presence.MARKER).unlink()
    again = {"libraries": [{"plex_library_id": "1", "root_folder_id": root}]}
    films.chmod(0o555)
    try:
        if run.os.access(films, run.os.W_OK):
            pytest.skip("root may write anywhere")
        assert api.post(URL, json=again).json()["roots"][0]["unmarked"]
    finally:
        films.chmod(0o755)

    [read] = api.get(URL).json()["roots"]
    pressed = api.post(f"/api/engine/roots/{root}/connected")

    assert (read["unmarked"], read["away"]) == (False, True)
    assert pressed.json()["message"] == presence.AWAY.format(folder=films)
    assert not (films / presence.MARKER).exists()
    [chosen] = api.post(URL, json=again).json()["roots"]
    assert (chosen["unmarked"], chosen["away"]) == (False, False)


def test_only_a_title_whose_rules_are_not_its_library_s_is_told_as_having_its_own(api, conn):
    films, small = _default(conn, "movie"), _rules_named(conn, "Small")
    cs.set_library_settings(conn, "1", kind="movie", profile_id=films)
    for tmdb_id, title, profile in (
        (1, "Salt Road", small),
        (2, "Pinned", films),
        (3, "Plain", None),
    ):
        store.add_movie(
            conn, tmdb_id=tmdb_id, title=title, now=NOW, profile_id=profile, plex_library_id="1"
        )
    before = _stored(conn)

    own = api.get(URL).json()["own"]

    assert [(t["ref"], t["name"], t["profile_id"], t["library"]) for t in own] == [
        ("tmdb-movie-1", "Salt Road", small, "1")
    ]
    assert own[0]["poster"] == ""
    assert _stored(conn) == before


def test_a_search_finds_any_tracked_title_and_says_which_has_its_own_rules(api, conn):
    small = _rules_named(conn, "Small")
    store.add_movie(conn, tmdb_id=1, title="The Salt Road", now=NOW)
    store.add_series(conn, tmdb_id=2, title="Salt Flats", now=NOW, profile_id=small)
    store.add_series(conn, tmdb_id=3, title="Harbour", now=NOW)

    found = api.get(f"{URL}/titles", params={"q": "SALT"}).json()["titles"]

    assert [(t["ref"], t["profile_id"]) for t in found] == [
        ("tmdb-tv-2", small),
        ("tmdb-movie-1", None),
    ]
    # Its address alone finds it too, with rules of its own or without.
    for title in found:
        assert api.get(f"{URL}/titles/{title['ref']}").json()["title"] == title
    assert api.get(f"{URL}/titles/tmdb-movie-3").status_code == 404


def test_an_empty_search_lists_every_title_by_name_a_page_at_a_time(api, conn):
    for tmdb_id in range(1, 23):
        store.add_movie(conn, tmdb_id=tmdb_id, title=f"Film {tmdb_id:02d}", now=NOW)

    first = api.get(f"{URL}/titles").json()
    rest = api.get(f"{URL}/titles", params={"offset": 20}).json()

    assert (len(first["titles"]), first["titles"][0]["name"], first["more"]) == (
        20,
        "Film 01",
        True,
    )
    assert ([t["name"] for t in rest["titles"]], rest["more"]) == (["Film 21", "Film 22"], False)


def test_only_an_admin_reads_a_title_s_quality(app_factory, viewer_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    store.add_movie(conn, tmdb_id=1, title="The Salt Road", now=NOW)
    viewer = viewer_client(app_factory(router, conn=conn), conn)

    assert viewer.get(f"{URL}/titles/tmdb-movie-1").status_code == 403
    assert viewer.get(URL).status_code == 403


def test_only_rules_made_for_titles_that_nothing_uses_can_be_deleted(api, conn):
    default = _default(conn, "movie")
    sent = [{"key": "new-1", "kind": "movie", "name": "Comet"}]
    assert api.post(URL, json={"profiles": sent}).status_code == 200
    made = next(i for i, p in _rules(conn).items() if p["name"] == "Comet")
    other = _rules_named(conn, "Not a title's")

    for kept in (default, other, 9999):
        assert api.delete(f"{URL}/rules/{kept}").status_code == 409
    cs.set_library_settings(conn, "1", kind="movie", profile_id=made, root_folder_id=None)
    assert api.delete(f"{URL}/rules/{made}").status_code == 409
    assert {default, other, made} <= set(_rules(conn))

    cs.set_library_settings(conn, "1", kind="movie", profile_id=default, root_folder_id=None)
    assert api.delete(f"{URL}/rules/{made}").status_code == 200
    assert made not in _rules(conn) and default in _rules(conn)


def _adding(monkeypatch):
    """Stand in for the module that gives a ticked library its folders; the list holds the ids."""
    added: list[str] = []
    stand_in = SimpleNamespace(library_added=lambda _conn, library_id: added.append(library_id))
    monkeypatch.setitem(sys.modules, "mediaman.domain.disks.adding", stand_in)
    return added


@pytest.mark.parametrize("sent", ["new_folder", "root_folder_id", "nothing"])
def test_a_set_up_library_s_folder_is_not_changed_by_a_save(api, conn, tmp_path, sent):
    _empty_library(api, tmp_path)
    (tmp_path / "other").mkdir()
    other = {
        "new_folder": str(tmp_path / "other"),
        "root_folder_id": store.add_root_folder(conn, "movie", str(tmp_path / "set"), NOW),
        "nothing": None,
    }[sent]
    conn.commit()
    before = _stored(conn)
    field = "root_folder_id" if sent == "nothing" else sent

    resp = api.post(
        URL,
        json={
            "libraries": [{"plex_library_id": "1", "monitor_new": "all", field: other}],
        },
    )

    assert (resp.status_code, resp.json()["error"]) == (422, "folder_fixed")
    assert resp.json()["at"] == {"library": "1"}
    assert _stored(conn) == before


@pytest.mark.parametrize(
    "body",
    [
        {"libraries": [{"plex_library_id": "1", "folder": "/x"}]},
        {"profiles": [{"key": "1", "folder": "/x"}]},
        {"folder": "/x"},
    ],
)
def test_a_save_holding_a_field_it_does_not_know_is_refused(api, body):
    assert api.post(URL, json=body).status_code == 422


def test_a_library_set_up_by_a_save_is_given_its_folders(api, tmp_path, monkeypatch):
    added = _adding(monkeypatch)
    _empty_library(api, tmp_path)

    api.post(URL, json={"libraries": [{"plex_library_id": "1", "monitor_new": "all"}]})

    assert added == ["1"]
