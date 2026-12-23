"""What the Quality & Files page reads: the files its rules reach and the folders on disk."""

from __future__ import annotations

import json
import os
import threading
from datetime import timedelta

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.engine import config_store, quality_files
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.search import turned_down
from mediaman.platform.storage import disk_reads, mounts
from mediaman.shared.time import now_utc

NOW = "2026-01-01T12:00:00+00:00"


def _file(**fields):
    return {"quality_name": "HDTV-720p", "quality_known": 1, **fields}


@pytest.fixture(autouse=True)
def _forget_disk_reads():
    quality_files._disk_reads.reset()
    yield
    quality_files._disk_reads.reset()


def test_the_files_are_summed_by_library_own_rules_and_quality(conn):
    show = store.add_series(
        conn, tmdb_id=1, title="Harbour Lights", now=NOW, plex_library_id="2", runtime_minutes=30
    )
    for number in range(1, 7):
        store.add_season(conn, show, 1, True)
        store.add_episode(conn, show, 1, number)
    ids = [e["id"] for e in store.list_episodes(conn, show)]
    # one file of two episodes, one of them with a length of its own
    conn.execute("UPDATE engine_episodes SET runtime_minutes = 50 WHERE id = ?", (ids[0],))
    store.add_episode_file(conn, ids[:2], "a.mkv", NOW, size_bytes=1000, **_file())
    # not looked at by a sweep: counted, not weighed
    store.add_episode_file(conn, ids[2], "b.mkv", NOW, size_bytes=700, **_file())
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (ids[2],))
    store.add_episode_file(conn, ids[3], "c.mkv", NOW, size_bytes=300, **_file(quality_known=0))
    film = store.add_movie(conn, tmdb_id=2, title="Salt Road", now=NOW, plex_library_id="1")
    store.add_movie_file(conn, film, "f.mkv", NOW, size_bytes=5000, **_file())
    gone = store.add_movie(conn, tmdb_id=3, title="Paper Moons", now=NOW, plex_library_id="1")
    store.add_movie_file(conn, gone, "g.mkv", NOW, size_bytes=9000, **_file())
    conn.execute("UPDATE engine_movies SET evicted_at = ? WHERE id = ?", (NOW, gone))

    rows = {(r["kind"], r["quality"]): r for r in quality_files.read(conn)["stock"]}

    assert rows["tv", "HDTV-720p"] == {
        "kind": "tv", "library": "2", "own": None, "quality": "HDTV-720p",
        "files": 3, "wanted": 2, "bytes": 1000, "minutes": 80,
    }  # fmt: skip
    assert (rows["tv", None]["bytes"], rows["tv", None]["minutes"]) == (300, 30)
    film_row = rows["movie", "HDTV-720p"]
    assert (film_row["files"], film_row["wanted"], film_row["bytes"], film_row["minutes"]) == (
        2,
        1,
        5000,
        110,
    )


def test_folders_tell_their_space_and_the_media_folders_not_yet_used_are_found(
    conn, tmp_path, monkeypatch
):
    media = tmp_path / "media"
    for name in ("tv", "films", "cartoons", ".trash", "tv/Show"):
        (media / name).mkdir(parents=True)
    store.add_root_folder(conn, "tv", str(media / "tv"), NOW)
    store.add_root_folder(conn, "movie", str(tmp_path / "away"), NOW)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", "")
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('disk_thresholds', ?, 0, ?)",
        (json.dumps({"1": {"path": str(media / "films")}}), NOW),
    )

    page = quality_files.read(conn)

    tv, away = page["roots"]
    assert tv["exists"] and tv["total_bytes"] >= tv["free_bytes"] > 0
    assert tv["deletable"] == "no"
    assert (away["exists"], away["free_bytes"], away["deletable"]) == (False, None, None)
    assert page["found"] == [str(media / "cartoons"), str(media / "films")]


def test_a_disk_that_hangs_leaves_its_folder_unread_and_the_page_read(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    release = threading.Event()
    hung = str(tmp_path / "hung")
    real = os.path.isdir

    def isdir(path):
        if path == hung:
            release.wait(5)
        return real(path)

    monkeypatch.setattr(os.path, "isdir", isdir)
    (tmp_path / "here").mkdir()
    store.add_root_folder(conn, "tv", hung, NOW)
    store.add_root_folder(conn, "movie", str(tmp_path / "here"), NOW)
    try:
        roots = quality_files.read(conn)["roots"]
    finally:
        release.set()
    assert [r["exists"] for r in roots] == [None, True]


def test_each_library_is_offered_a_kind_and_the_first_folder_that_is_here(conn, tmp_path):
    for name in ("films", "tv", "anime", "set"):
        (tmp_path / name).mkdir()
    store.add_root_folder(conn, "movie", str(tmp_path / "set"), NOW)
    config_store.set_library_settings(conn, "4", kind="movie", root_folder_id=1)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('disk_thresholds', ?, 0, ?)",
        (json.dumps({"2": {"path": str(tmp_path / "tv")}}), NOW),
    )

    got = quality_files.guesses(
        conn,
        [
            ("1", "movie", "Films", ["/elsewhere/x", str(tmp_path / "films")]),
            ("2", "show", "TV Shows", [str(tmp_path / "anime")]),
            ("3", "show", "Anime", ["/elsewhere/anime"]),
            ("4", "movie", "Set up", [str(tmp_path / "films")]),
            ("5", "show", "Kids", ["/elsewhere/kids"]),
        ],
    )

    assert got["1"] == ("movie", str(tmp_path / "films"))
    assert got["2"] == ("tv", str(tmp_path / "tv"))
    # Plex sees it elsewhere: a folder of the same name, found here, is offered
    assert got["3"] == ("anime", str(tmp_path / "anime"))
    assert got["4"] == ("movie", None)
    assert got["5"] == ("tv", None)


def test_every_quality_of_a_ladder_has_a_rate():
    for kind in ("tv", "movie"):
        named = [x.name for tier in q.ladder(kind) for x in tier if x != q.UNKNOWN]
        assert [x["name"] for x in quality_files.qualities(kind)] == named


def test_rules_carried_over_are_read_as_they_are_shared(conn):
    """Nothing is changed by reading; who uses what decides what is a library's own."""
    ids = [
        config_store.add_profile(
            conn, name=name, kind="tv", min_quality="SDTV", cutoff_quality="SDTV",
            max_quality="SDTV", rank=lambda _: 0,
        )
        for name in ("alone", "shared", "titled", "unused")
    ]  # fmt: skip
    alone, shared, titled, unused = ids
    for library, profile in (("1", alone), ("2", shared), ("3", shared), ("4", titled)):
        config_store.set_library_settings(conn, library, kind="tv", profile_id=profile)
    store.add_series(conn, tmdb_id=1, title="Little Comet", now=NOW, profile_id=titled)
    before = conn.execute("SELECT * FROM engine_quality_profiles").fetchall()

    read = {p["id"]: p for p in quality_files.read(conn)["profiles"]}

    assert [read[i]["own_of"] for i in ids] == ["1", None, None, None]
    assert read[shared]["libraries"] == ["2", "3"]
    assert [t["name"] for t in read[titled]["titles"]] == ["Little Comet"]
    assert read[unused]["libraries"] == []
    after = conn.execute("SELECT * FROM engine_quality_profiles").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    assert wanted.wanted_episodes(conn, lambda *_: False) == []


def test_the_turned_down_count_is_what_the_list_shows(conn):
    default = next(p["id"] for p in config_store.list_profiles(conn) if p["kind"] == "tv")
    config_store.set_library_settings(conn, "2", kind="tv", profile_id=default)
    show = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW, plex_library_id="2")
    now = now_utc()
    for episode, at in ((1, now), (2, now - timedelta(days=30))):
        conn.execute(
            "INSERT INTO turned_down (kind, title_id, season, episode, quality, release_title,"
            " size_bytes, minutes, dolby_vision, languages, at)"
            " VALUES ('tv', ?, 1, ?, 'SDTV', 'Harbour.Lights.HDTV', 100, 45, 0, '[]', ?)",
            (show, episode, at.isoformat()),
        )

    def counted_and_listed():
        return quality_files.read(conn)["turned_down"], len(turned_down.recent(conn, now_utc()))

    assert counted_and_listed() == (1, 1)  # the old one is in neither
    config_store.update_profile(conn, default, lambda _: 0, min_quality="SDTV")
    assert counted_and_listed() == (0, 0)


def test_a_dead_disk_stops_no_other_disk_being_seen(conn, tmp_path, monkeypatch):
    dead = [str(tmp_path / "dead" / str(n)) for n in range(4)]
    alive = tmp_path / "alive"
    alive.mkdir()
    mounted = [mounts._Mount(point, "0:1", "disk", "/") for point in ("/", str(tmp_path / "dead"))]
    monkeypatch.setattr(mounts, "_mounts", lambda: mounted)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    release = threading.Event()
    real = os.path.isdir

    def isdir(path):
        if str(path) in dead:
            release.wait(5)
        return real(path)

    monkeypatch.setattr(os.path, "isdir", isdir)
    for path in dead:
        assert quality_files.is_folder(conn, path) is None  # no answer, not "no such folder"

    seen = quality_files.is_folder(conn, str(alive))

    release.set()
    assert seen is True


def test_a_save_says_a_silent_disk_does_not_answer(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(quality_files, "is_folder", lambda *_: None)
    entry = {"plex_library_id": "1", "kind": "movie", "new_folder": str(tmp_path)}

    with pytest.raises(quality_files.Refused) as refused:
        quality_files.save(conn, [], [entry], names={}, now=NOW)

    assert refused.value.code == "disk_silent"


def test_links_to_a_dead_disk_take_none_of_the_slots_of_the_disk_they_are_on(
    conn, tmp_path, monkeypatch
):
    real_root = tmp_path.resolve()
    dead, alive = real_root / "dead", real_root / "alive"
    alive.mkdir()
    links = [real_root / f"link{n}" for n in range(4)]
    for n, link in enumerate(links):
        link.symlink_to(dead / str(n))
    mounted = [mounts._Mount(point, "0:1", "disk", "/") for point in ("/", str(dead))]
    monkeypatch.setattr(mounts, "_mounts", lambda: mounted)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    release = threading.Event()
    real = os.path.isdir

    def isdir(path):
        if str(path) in {str(link) for link in links}:
            release.wait(5)
        return real(path)

    monkeypatch.setattr(os.path, "isdir", isdir)
    for link in links:
        quality_files.is_folder(conn, str(link))

    seen = quality_files.is_folder(conn, str(alive))

    release.set()
    assert seen is True


def test_the_episodes_counted_to_check_are_those_the_review_lists(conn):
    show = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    ids = [store.add_episode(conn, show, 1, number) for number in (1, 2, 3)]
    conn.execute("UPDATE engine_episodes SET numbering_review = 1 WHERE id != ?", (ids[1],))
    # one that a new episode claims the number of is listed without a flag
    conn.execute(
        "UPDATE engine_episodes SET review_reason = ? WHERE id = ?", (store.CLAIMED, ids[1])
    )
    # not wanted and no file: its number changes nothing, so it is not asked about
    conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE id = ?", (ids[2],))

    assert quality_files.episodes_to_check(conn) == len(store.episodes_for_review(conn)) == 2
    assert quality_files.read(conn)["doubts"] == {
        "episodes": 2,
        "shows": ["Harbour Lights"],
        "show_count": 1,
        "other_files": 0,
        "files_to_check": 0,
    }


def test_the_titles_with_files_of_another_are_counted_and_those_a_person_decides_on(conn):
    show = store.add_series(conn, tmdb_id=1, title="Harbour Lights (2005)", now=NOW)
    episodes = [store.add_episode(conn, show, 1, number) for number in range(1, 5)]
    # one file of two episodes being replaced, one in doubt, one a person has kept
    for held, how in ((episodes[:2], "replace"), (episodes[2], "unsure"), (episodes[3], "kept")):
        file = store.add_episode_file(conn, held, f"{how}.mkv", NOW)
        conn.execute(
            "UPDATE engine_episode_files SET other_show = 'Harbour Lights (2024)',"
            " other_show_state = ? WHERE id = ?",
            (how, file),
        )

    doubts = quality_files.read(conn)["doubts"]

    # Two questions of one show are one title to look at.
    assert (doubts["other_files"], doubts["files_to_check"]) == (1, 1)


@pytest.mark.parametrize(
    ("saved", "sent", "follows"),
    [
        # An install that finished setup before Plex was ever read keeps what it did.
        ({"setup_finished": "true"}, None, "all"),
        ({"setup_finished": "true", "setup_read_libraries": "[]"}, None, "future"),
        ({"setup_finished": "true", "setup_source": "plex_pending"}, None, "future"),
        ({}, None, "future"),
        ({"setup_finished": "true", "setup_read_libraries": "[]"}, "all", "all"),
    ],
)
def test_a_new_library_nobody_chose_for_follows_only_new_episodes_once_setup_reads_plex(
    conn, tmp_path, saved, sent, follows
):
    create_user(conn, "amy", "x", enforce_policy=False)
    for key, value in saved.items():
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (key, value, NOW),
        )
    entry = {"plex_library_id": "1", "kind": "tv", "new_folder": str(tmp_path)}
    if sent:
        entry["monitor_new"] = sent

    quality_files.save(conn, [], [entry], names={}, now=NOW)

    assert config_store.get_library_settings(conn, "1")["monitor_new"] == follows
    assert quality_files.read(conn)["follow_new"] is (follows == "future" or sent == "all")
