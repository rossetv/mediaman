"""Tests for the migration service behind the setup page."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections import namedtuple

import pytest
import requests

from mediaman.domain.engine import state
from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.engine.metadata.tmdb import FindResult
from mediaman.domain.engine.migrate import service
from mediaman.domain.engine.migrate.reroot import RootMapRefused
from mediaman.domain.engine.migrate.service import ArrTarget
from mediaman.domain.setup import adopt_run
from mediaman.platform.db import get_db, init_db, open_thread_connection
from mediaman.platform.http.client import _core as http_core
from mediaman.shared.arr_move import (
    _moved_in,
    library_still_in_arr,
)
from tests.helpers.factories import insert_settings

SECRET_KEY = "6a1f9c3e8b2d7f405e9c1a6b3d8f2e7c0b5a9d4e1f6c3b8a2d7e0f5c9b4a1e63"
SONARR_KEY = "sonarr-key-for-service-tests-3333"
RADARR_KEY = "radarr-key-for-service-tests-4444"
SONARR = ArrTarget("http://192.168.1.20:8989", SONARR_KEY)
RADARR = ArrTarget("http://192.168.1.20:7878", RADARR_KEY)

EPISODES = 3
FILES = 2  # the first two episodes of each series have a file; the third is wanted
_PROFILE = {
    "id": 1,
    "name": "Example HD",
    "cutoff": 1,
    "upgradeAllowed": True,
    "items": [{"quality": {"id": 1, "name": "Bluray-1080p"}, "allowed": True}],
}
_QUALITY = {"quality": {"name": "Bluray-1080p"}}


def _on_disk(root, folder: str, name: str) -> str:
    """*name*, also put in the title's folder where the root folder is there."""
    return _put(root, folder, name)


def _put(root, folder: str, name: str) -> str:
    if os.path.isdir(root):
        path = os.path.join(root, folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x")  # the size the apps list
    return name


class FakeSonarr:
    """A Sonarr of invented series under *root*; each answer is built when asked."""

    def __init__(self, root, count: int, extra: list[dict] | None = None) -> None:
        self.root, self.count, self.extra = root, count, extra or []
        self.notes: list[str] = []

    def blocklist(self):
        # One refused release per series, and one that names its series by TVDB id alone.
        return [
            {"seriesId": i, "sourceTitle": f"Example.Show.{i}.S01E01-GRP"}
            for i in range(1, self.count + 1)
        ] + [{"series": {"tvdbId": 5001}, "sourceTitle": "Example.Show.1.S01E02-GRP"}]

    def quality_profiles(self):
        return [_PROFILE]

    def root_folders(self):
        return [{"path": str(self.root)}]

    def series(self):
        return [
            {
                "id": i, "title": f"Example Show {i}", "tmdbId": 1000 + i, "tvdbId": 5000 + i,
                "path": f"{self.root}/Example Show {i}", "qualityProfileId": 1, "monitored": True,
                "seasons": [{"seasonNumber": 1, "monitored": True}],
            }
            for i in range(1, self.count + 1)
        ] + self.extra  # fmt: skip

    def episodes(self, series_id):
        return [
            {
                "id": series_id * 100 + n, "seasonNumber": 1, "episodeNumber": n,
                "monitored": True, "airDateUtc": f"2020-01-0{n}T00:00:00Z",
                "episodeFileId": series_id * 100 + n if n <= FILES else 0,
            }
            for n in range(1, EPISODES + 1)
        ]  # fmt: skip

    def episode_files(self, series_id):
        return [
            {
                "id": series_id * 100 + n, "size": 1, "quality": _QUALITY,
                "relativePath": _on_disk(
                    self.root, f"Example Show {series_id}", f"Season 01/E{n:02d}.mkv"
                ),
            }
            for n in range(1, FILES + 1)
        ]  # fmt: skip


class FakeRadarr:
    """A Radarr of invented movies under *root*; the first *with_files* have a file."""

    def __init__(self, root, count: int, with_files: int, tmdb: bool = True) -> None:
        self.root, self.count, self.with_files, self.tmdb = root, count, with_files, tmdb
        self.notes: list[str] = []

    def blocklist(self):
        return [
            {"movieId": i, "sourceTitle": f"Example.Film.{i}.1080p-GRP"}
            for i in range(1, self.count + 1)
        ]

    def quality_profiles(self):
        return [_PROFILE]

    def root_folders(self):
        return [{"path": str(self.root)}]

    def movies(self):
        return [
            {
                "id": i, "title": f"Example Film {i}", "monitored": True,
                "path": f"{self.root}/Example Film {i}", "qualityProfileId": 1,
                **({"tmdbId": 2000 + i} if self.tmdb else {}),
                **({"movieFileId": 500 + i, "hasFile": True} if i <= self.with_files else {}),
            }
            for i in range(1, self.count + 1)
        ]  # fmt: skip

    def movie_files(self, file_ids):
        return [
            {"id": f, "movieId": f - 500, "size": 1, "quality": _QUALITY,
             "relativePath": _on_disk(self.root, f"Example Film {f - 500}", f"Film {f}.mkv")}
            for f in file_ids
        ]  # fmt: skip


def _apps(monkeypatch, sonarr=None, radarr=None) -> list[str]:
    """Stand the fakes in for the readers; returns the keys each was given."""
    keys: list[str] = []

    def reader(label, url, key, **_):
        keys.append(key)
        return {"The series app": sonarr, "The films app": radarr}[label]

    monkeypatch.setattr(service, "ArrReader", reader)
    return keys


def _database(tmp_path) -> str:
    path = str(tmp_path / "mediaman.db")
    init_db(path).close()
    return path


def _no_progress(phase, done, total):
    return None


def _roots(tmp_path, *names: str):
    for name in names:
        (tmp_path / name).mkdir()
    return tmp_path / "tv", tmp_path / "movies"


def _whole_titles_only(reader: sqlite3.Connection, filmed: set[int]) -> int:
    """Asserts every title *reader* sees has all its episodes, files and refused releases;
    returns how many it sees."""
    series = reader.execute(
        "SELECT (SELECT COUNT(*) FROM engine_episodes e WHERE e.series_id = s.id),"
        " (SELECT COUNT(*) FROM engine_episodes e WHERE e.series_id = s.id"
        "  AND e.file_id IS NOT NULL),"
        " (SELECT COUNT(*) > 0 FROM engine_blocklist b WHERE b.kind = 'tv' AND b.title_id = s.id)"
        " FROM engine_series s"
    ).fetchall()
    assert all(tuple(row) == (EPISODES, FILES, 1) for row in series), series
    movies = reader.execute(
        "SELECT tmdb_id, file_id, (SELECT COUNT(*) FROM engine_blocklist b"
        "  WHERE b.kind = 'movie' AND b.title_id = m.id) FROM engine_movies m"
    ).fetchall()
    assert all(file_id is not None for tmdb_id, file_id, _ in movies if tmdb_id in filmed), movies
    assert all(blocked == 1 for _, _, blocked in movies), movies
    return len(series) + len(movies)


def test_apply_with_the_engine_on_lets_a_reader_see_only_whole_titles_with_their_blocklist(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 4), FakeRadarr(movies, 3, with_files=2))
    db = _database(tmp_path)
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    reader = sqlite3.connect(db)
    seen: list[int] = []

    def look() -> None:
        seen.append(_whole_titles_only(reader, filmed={2001, 2002}))

    def looking_after(real):
        def add(*args, **kwargs):
            written = real(*args, **kwargs)
            look()
            return written

        return add

    # Mid-title, after a part of it is written, and between batches, where the lock is free.
    for name in ("add_episode", "add_movie"):
        monkeypatch.setattr(store, name, looking_after(getattr(store, name)))
    monkeypatch.setattr(time, "sleep", lambda seconds: look())
    titles: list[tuple[int, int]] = []

    def progress(phase, done, total):
        look()  # also after the commit that ends the titles, before the last step
        if phase == service.ADDING_TITLES:
            titles.append((done, total))

    conn = open_thread_connection(db)
    try:
        summary = service.apply(conn, SECRET_KEY, SONARR, RADARR, progress)
    finally:
        conn.close()
        reader.close()

    assert (summary["series"], summary["movies"]) == (4, 3)
    # The entry naming its series by TVDB id alone still went in, in the last step.
    check = sqlite3.connect(db)
    assert check.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 4 + 3 + 1
    check.close()
    # The reader watched the library grow a title at a time, never seeing half of one.
    assert set(range(7)) <= set(seen)
    assert list(dict.fromkeys(titles)) == [(n, 7) for n in range(8)]


def test_a_dry_run_sums_up_what_it_would_bring_in_and_changes_nothing(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv")  # the movies folder is not on disk
    colon = {
        "id": 90, "title": "Example Show: The Sequel", "path": f"{tv}/Example Show The Sequel",
        "qualityProfileId": 1, "seasons": [],
    }  # fmt: skip
    _apps(monkeypatch, FakeSonarr(tv, 2, extra=[colon]), FakeRadarr(movies, 3, with_files=2))
    db = _database(tmp_path)

    summary = service.dry_run(db, SECRET_KEY, SONARR, RADARR, _no_progress)

    assert {k: summary[k] for k in ("series", "movies", "episodes_with_files", "wanted")} == {
        "series": 2,
        "movies": 3,
        "episodes_with_files": 2 * FILES,
        "wanted": 2 * (EPISODES - FILES) + 1,
    }
    assert len(summary["profiles"]) == 2
    assert summary["roots"] == [
        {"path": str(movies), "was": None, "titles": 3, "present": False},
        {"path": str(tv), "was": None, "titles": 3, "present": True},
    ]
    assert summary["skipped"] == [
        {"title": "Example Show: The Sequel", "reason": "no TMDB id and no TVDB id to find one by"}
    ]
    assert summary["skipped_total"] == 1
    assert not any(str(movies) in note for note in summary["notes"])  # listed in roots
    real = sqlite3.connect(db)
    assert real.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0
    real.close()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".migrate-dry-run-")] == []


def test_the_missing_tmdb_token_is_noted_only_when_a_series_was_skipped_for_it(
    tmp_path, monkeypatch
):
    tv, _ = _roots(tmp_path, "tv")
    tvdb_only = [
        {"id": 90 + n, "title": f"Example Show {n}", "tvdbId": 9000 + n, "seasons": [],
         "path": f"{tv}/Example Show {n}", "qualityProfileId": 1}
        for n in (1, 2)
    ]  # fmt: skip
    _apps(monkeypatch, FakeSonarr(tv, 1, extra=tvdb_only), None)
    summary = service.dry_run(_database(tmp_path), SECRET_KEY, SONARR, None, _no_progress)

    assert [n for n in summary["notes"] if "TMDB Read Token" in n] == [
        "2 series in the series app have no TMDB id, and no TMDB Read Token is set to look them up,"
        " so they were skipped."
    ]


def test_no_tmdb_note_when_every_series_has_its_tmdb_id(tmp_path, monkeypatch):
    tv, _ = _roots(tmp_path, "tv")
    _apps(monkeypatch, FakeSonarr(tv, 2), None)
    summary = service.dry_run(_database(tmp_path), SECRET_KEY, SONARR, None, _no_progress)

    assert not any("Read Token" in n for n in summary["notes"])


def test_a_dry_run_in_the_app_leaves_its_connections_on_the_real_database(tmp_path, monkeypatch):
    tv, _ = _roots(tmp_path, "tv")
    _apps(monkeypatch, FakeSonarr(tv, 1))
    db = _database(tmp_path)
    init_db(db).close()  # as the app does at start, which points get_db at the file

    service.dry_run(db, SECRET_KEY, SONARR, None, _no_progress)

    opened: list[str] = []
    worker = threading.Thread(
        target=lambda: opened.append(get_db().execute("PRAGMA database_list").fetchone()[2])
    )
    worker.start()
    worker.join()
    assert [os.path.realpath(p) for p in opened] == [os.path.realpath(db)]


def test_the_titles_not_adopted_are_listed_up_to_a_cap_and_all_counted(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, service.SUMMARY_LIMIT + 10, 0, tmdb=False))

    summary = service.dry_run(_database(tmp_path), SECRET_KEY, None, RADARR, _no_progress)

    assert len(summary["skipped"]) == service.SUMMARY_LIMIT
    assert summary["skipped_total"] == service.SUMMARY_LIMIT + 10


def test_apply_refuses_before_any_write_naming_the_roots_not_on_disk(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    conn = open_thread_connection(db)

    with pytest.raises(service.MissingRootsError) as refused:
        service.apply(conn, SECRET_KEY, SONARR, RADARR, _no_progress)

    assert refused.value.paths == [str(movies)]
    assert str(movies) in str(refused.value) and str(tv) not in str(refused.value)
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0
    conn.close()


def test_a_progress_that_raises_stops_apply_and_keeps_the_titles_before_it_whole(
    tmp_path, monkeypatch
):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 6, with_files=6))
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    db = _database(tmp_path)

    class Cancelled(Exception):
        pass

    def cancel_at_the_fourth(phase, done, total):
        if phase == service.ADDING_TITLES and done == 3:
            raise Cancelled

    conn = open_thread_connection(db)
    with pytest.raises(Cancelled):
        service.apply(conn, SECRET_KEY, None, RADARR, cancel_at_the_fourth)
    conn.close()

    check = sqlite3.connect(db)
    rows = check.execute("SELECT file_id FROM engine_movies").fetchall()
    check.close()
    assert len(rows) == 3 and all(file_id is not None for (file_id,) in rows)


def test_keys_reach_the_apps_and_nothing_else(tmp_path, monkeypatch, caplog):
    tv, movies = _roots(tmp_path, "tv", "movies")
    given = _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    conn = open_thread_connection(db)
    caplog.set_level(logging.DEBUG)

    summary = service.apply(conn, SECRET_KEY, SONARR, RADARR, _no_progress, actor="admin")

    stored = json.dumps(
        [
            [tuple(r) for r in conn.execute(f"SELECT * FROM {table}")]
            for table in ("audit_log", "settings")
        ]
    )
    actors = [r[0] for r in conn.execute("SELECT actor FROM audit_log")]
    conn.close()
    assert sorted(given) == sorted([SONARR_KEY, RADARR_KEY])
    assert "admin" in actors
    for key in (SONARR_KEY, RADARR_KEY):
        assert key not in repr(SONARR) + repr(RADARR)
        assert key not in json.dumps(summary) + stored + caplog.text


def test_an_app_that_refuses_the_key_is_unreachable_and_nothing_is_changed(
    tmp_path, monkeypatch, caplog
):
    def refuse(caller, method, url, **_):
        reply = requests.Response()
        reply.status_code, reply.raw = 401, io.BytesIO(b"")
        return reply

    monkeypatch.setattr(http_core, "_dispatch", refuse)
    db = _database(tmp_path)

    with pytest.raises(service.ArrUnreachable) as refused:
        service.dry_run(db, SECRET_KEY, SONARR, None, _no_progress)

    message = str(refused.value)
    assert "refused the API key" in message and "Nothing was changed" in message
    assert SONARR_KEY not in message + caplog.text


@pytest.mark.parametrize("url", ["http://192.168.1.20:8989", "http://127.0.0.1:7878/sonarr"])
def test_a_lan_or_loopback_address_may_be_used(url, monkeypatch):
    monkeypatch.delenv("MEDIAMAN_STRICT_EGRESS", raising=False)

    assert service.validate_arr_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "ftp://192.168.1.20:8989",
        "http://someone:secret@192.168.1.20:8989",
        "http://169.254.169.254/latest",
        "192.168.1.20:8989",
    ],
)
def test_another_scheme_credentials_or_a_metadata_address_are_refused_in_words(url, monkeypatch):
    monkeypatch.delenv("MEDIAMAN_STRICT_EGRESS", raising=False)

    reason = service.validate_arr_url(url)

    assert reason and "secret" not in reason


def test_an_address_the_settings_would_refuse_stops_the_move_before_any_app_is_read(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("MEDIAMAN_STRICT_EGRESS", raising=False)
    given = _apps(monkeypatch)
    db = _database(tmp_path)
    target = ArrTarget("http://someone:secret@192.168.1.20:8989", SONARR_KEY)

    with pytest.raises(service.MigrationError) as refused:
        service.dry_run(db, SECRET_KEY, target, None, _no_progress)

    assert given == []
    assert "series app" in str(refused.value) and "Nothing was changed" in str(refused.value)
    assert "secret" not in str(refused.value) and SONARR_KEY not in str(refused.value)


def test_a_move_that_fails_part_way_leaves_an_audit_row_with_what_it_did_and_no_key(
    tmp_path, monkeypatch
):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 4, with_files=4))
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    db = _database(tmp_path)

    class Cancelled(Exception):
        pass

    def cancel_at_the_third(phase, done, total):
        if phase == service.ADDING_TITLES and done == 2:
            raise Cancelled

    conn = open_thread_connection(db)
    with pytest.raises(Cancelled):
        service.apply(conn, SECRET_KEY, None, RADARR, cancel_at_the_third, actor="admin")
    ((actor, detail),) = [
        tuple(r)
        for r in conn.execute(
            "SELECT actor, detail FROM audit_log WHERE action = 'sec:migrate.arr_applied'"
        )
    ]
    conn.close()

    body = json.loads(detail.split(" ", 2)[2])
    assert actor == "admin"
    assert body["failed"] is True
    assert body["movie"]["adopted"] == 2
    assert RADARR_KEY not in detail


def test_nothing_is_deleted_only_while_an_import_is_being_applied(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 3, with_files=3))
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    db = _database(tmp_path)
    conn = open_thread_connection(db)
    held = []

    class Restarted(BaseException):
        pass

    def watch(phase, done, total):
        held.append(library_still_in_arr(conn))

    def restart_at_the_third(phase, done, total):
        watch(phase, done, total)
        if phase == service.ADDING_TITLES and done == 2:
            raise Restarted

    service.dry_run(db, SECRET_KEY, SONARR, None, watch)
    during_a_dry_run = set(held)
    held.clear()
    with pytest.raises(Restarted):
        service.apply(conn, SECRET_KEY, None, RADARR, restart_at_the_third)
    during_a_cut_off_import, after_it = set(held), library_still_in_arr(conn)
    held.clear()
    service.apply(conn, SECRET_KEY, SONARR, None, watch)

    assert (during_a_dry_run, during_a_cut_off_import, set(held)) == ({False}, {True}, {True})
    assert (after_it, library_still_in_arr(conn)) == (False, False)
    conn.close()


def test_the_summary_counts_all_notes_beside_the_ones_it_lists(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv")
    tvdb_only = {"id": 90, "title": "Example Show", "tvdbId": 9001, "seasons": [], "path": str(tv)}
    radarr = FakeRadarr(movies, 1, with_files=0)
    radarr.notes.append("The films app has no blocklist to read")
    _apps(monkeypatch, FakeSonarr(tv, 1, extra=[tvdb_only]), radarr)
    monkeypatch.setattr(service, "SUMMARY_LIMIT", 1)
    db = _database(tmp_path)

    summary = service.dry_run(db, SECRET_KEY, SONARR, RADARR, _no_progress)

    assert len(summary["notes"]) == 1
    assert summary["notes_total"] > 1


def _apply(db: str, sonarr=None, radarr=None, root_map=None) -> dict:
    conn = open_thread_connection(db)
    try:
        return service.apply(conn, SECRET_KEY, sonarr, radarr, _no_progress, root_map=root_map)
    finally:
        conn.close()


def _query(db: str, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


_TITLES = (
    "SELECT title, plex_library_id, profile_id, path FROM engine_series UNION ALL"
    " SELECT title, plex_library_id, profile_id, path FROM engine_movies ORDER BY title"
)
_LIBRARIES = (
    "SELECT l.plex_library_id, l.kind, p.name, r.path FROM engine_library_settings l"
    " JOIN engine_quality_profiles p ON p.id = l.profile_id"
    " JOIN engine_root_folders r ON r.id = l.root_folder_id ORDER BY 1"
)


@pytest.mark.parametrize("folders_first", [True, False])
def test_the_move_gives_the_libraries_its_profiles_whether_their_folders_were_saved_before_or_not(
    tmp_path, monkeypatch, folders_first
):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 3), FakeRadarr(movies, 4, with_files=2))
    db = _database(tmp_path)
    conn = open_thread_connection(db)
    insert_settings(conn, plex_libraries='["1", "2"]')
    for library, media_type, tmdb_id, tvdb_id in (
        ("1", "movie", 2001, None),
        ("2", "season", None, 5001),
    ):
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
            " added_at, file_path, file_size_bytes, tmdb_id, tvdb_id)"
            " VALUES (?, 'x', ?, ?, ?, '2026', '/x', 1, ?, ?)",
            (f"m{library}", media_type, library, f"rk{library}", tmdb_id, tvdb_id),
        )
    conn.commit()
    if folders_first:
        adopt_run.prepare(
            conn,
            [
                {"plex_library": "1", "kind": "movie", "folder": str(movies)},
                {"plex_library": "2", "kind": "tv", "folder": str(tv)},
            ],
        )
    conn.close()

    _apply(db, SONARR, RADARR)

    assert _query(db, _LIBRARIES) == [
        ("1", "movie", "Example HD (movies)", str(movies)),
        ("2", "tv", "Example HD", str(tv)),
    ]
    titles = _query(db, _TITLES)
    assert len(titles) == 7
    # In their library, and with no profile of their own.
    assert {(library, own) for _, library, own, _ in titles} == {("1", None), ("2", None)}


def test_a_second_app_the_next_day_uses_the_folder_map_kept_and_may_add_to_it(
    tmp_path, monkeypatch
):
    ours_tv, ours_movies = _roots(tmp_path, "tv", "movies")

    class Renamed(FakeSonarr):
        def root_folders(self):
            return [{"path": "/srv/tv"}]

        def series(self):
            return [{**s, "path": f"/srv/tv/{s['title']}"} for s in super().series()]

    class RenamedFilms(FakeRadarr):
        def root_folders(self):
            return [{"path": "/srv/films"}]

        def movies(self):
            return [{**m, "path": f"/srv/films/{m['title']}"} for m in super().movies()]

    sonarr = Renamed(ours_tv, 2)
    _apps(monkeypatch, sonarr, RenamedFilms(ours_movies, 2, with_files=2))
    db = _database(tmp_path)
    _apply(db, SONARR, root_map=[("/srv/tv", str(ours_tv))])

    sonarr.count = 3
    again = _apply(db, SONARR)  # no map given
    films = _apply(db, None, RADARR, root_map=[("/srv/films", str(ours_movies))])

    assert again["series"] == 3 and films["movies"] == 2
    assert [(r["path"], r["was"], r["titles"], r["present"]) for r in films["roots"]] == [
        (str(ours_movies), "/srv/films", 2, True),
        (str(ours_tv), "/srv/tv", 0, True),
    ]
    with pytest.raises(RootMapRefused):
        _apply(db, SONARR, root_map=[("/srv/tv", str(ours_movies))])


def test_a_folder_that_holds_none_of_the_titles_files_is_not_taken_for_theirs(
    tmp_path, monkeypatch
):
    tv, _ = _roots(tmp_path, "tv", "wrong")
    _apps(monkeypatch, FakeSonarr(tv, 2))
    wrong = str(tmp_path / "wrong")

    summary = service.dry_run(
        _database(tmp_path), SECRET_KEY, SONARR, None, _no_progress, root_map=[(str(tv), wrong)]
    )

    assert service.unseen_roots(summary) == [wrong]


def _locked(db: str) -> bool:
    """Whether another writer is kept out."""
    with contextlib.closing(sqlite3.connect(db, timeout=0.05)) as other:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return True
        other.rollback()
        return False


def test_no_disk_is_looked_at_while_the_database_is_held(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 2), FakeRadarr(movies, 2, with_files=2))
    db = _database(tmp_path)
    held: list[bool] = []

    class Looked(on_disk._Look):
        def _run(self):
            held.append(_locked(db))
            super()._run()

    monkeypatch.setattr(on_disk, "_Look", Looked)
    conn = open_thread_connection(db)
    # One the engine has without its file, which takes it.
    root = store.add_root_folder(conn, "movie", str(movies), "2026")
    store.add_movie(conn, tmdb_id=2001, title="Asked", now="2026", root_folder_id=root, path="A")
    conn.commit()
    conn.close()

    _apply(db, SONARR, RADARR)

    assert len(held) > 2 and not any(held)
    assert _query(db, "SELECT COUNT(*) FROM engine_movies WHERE file_id IS NOT NULL") == [(2,)]


def test_a_disk_that_stops_answering_ends_the_move_and_keeps_what_came(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 2), FakeRadarr(movies, 2, with_files=2))
    db = _database(tmp_path)
    real, back = on_disk._size, threading.Event()
    monkeypatch.setattr(
        on_disk, "_size", lambda path: real(path) if str(tv) in path else back.wait(10) and None
    )
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)

    with pytest.raises(service.MigrationError, match="does not answer"):
        _apply(db, SONARR, RADARR)
    back.set()

    assert not _locked(db)
    assert _query(db, "SELECT COUNT(*) FROM engine_series") == [(2,)]


def test_a_film_asked_for_while_the_move_runs_takes_its_file_and_its_download_is_stopped(
    tmp_path, monkeypatch
):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 5, with_files=5))
    db = _database(tmp_path)
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    grabs: list[int] = []

    def asked_meanwhile(_seconds):
        if grabs:
            return
        with contextlib.closing(open_thread_connection(db)) as other:
            film = store.add_movie(other, tmdb_id=2005, title="Asked", now="2026")
            other.commit()
            grabs.append(
                state.begin_grab(
                    other, tracking_id="t", kind="movie", title_id=film, release_title="R",
                    origin="press", now="2026", movie_id=film,
                )
            )  # fmt: skip

    monkeypatch.setattr(time, "sleep", asked_meanwhile)

    _apply(db, None, RADARR)

    assert _query(db, "SELECT COUNT(*) FROM engine_movies WHERE file_id IS NULL") == [(0,)]
    assert _query(db, "SELECT state FROM engine_grabs") == [("cancelled",)]


def _only_there(monkeypatch, *folders: str) -> None:
    """Only the files of these titles are on disk; with none given, no more are put there."""

    def put(root, folder, name):
        return _put(root, folder, name) if folder in folders else name

    monkeypatch.setitem(globals(), "_on_disk", put)


def _database_with_both_apps(tmp_path) -> str:
    db = _database(tmp_path)
    with contextlib.closing(open_thread_connection(db)) as conn:
        insert_settings(conn, radarr_url="http://radarr", radarr_api_key="k")
        insert_settings(conn, sonarr_url="http://sonarr", sonarr_api_key="k")
        conn.commit()
    return db


def _moved(db: str) -> list[str]:
    """The apps whose library an import brought in."""
    with contextlib.closing(open_thread_connection(db)) as conn:
        return [app for app in ("sonarr", "radarr") if _moved_in(conn, app)]


def test_a_move_most_of_whose_files_are_missing_is_not_finished_until_they_are_back(
    tmp_path, monkeypatch
):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 10, with_files=10))
    db = _database_with_both_apps(tmp_path)
    _apply(db, SONARR)
    _only_there(monkeypatch, "Example Film 1")

    tried = service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)
    with pytest.raises(service.MigrationError, match="9 of the 10 files the films app lists"):
        _apply(db, None, RADARR)
    before = _moved(db)

    assert service.unseen_roots(tried) == []  # one of them is there: it is the right folder
    assert tried["skipped_total"] == 9 and any("9 of the 10" in note for note in tried["notes"])
    assert _query(db, "SELECT COUNT(*), COUNT(file_id) FROM engine_movies") == [(1, 1)]
    monkeypatch.setitem(globals(), "_on_disk", _put)
    assert _apply(db, None, RADARR)["movies"] == 10
    assert (before, _moved(db)) == (["sonarr"], ["sonarr", "radarr"])


def test_a_disk_unmounted_after_the_check_leaves_the_move_undone(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 1, with_files=1))
    db = _database_with_both_apps(tmp_path)
    _apply(db, SONARR)
    checked = service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)
    shutil.rmtree(movies)
    movies.mkdir()
    _only_there(monkeypatch)

    with pytest.raises(service.MigrationError, match="not finished"):
        _apply(db, None, RADARR)

    assert service.unseen_roots(checked) == []
    assert _moved(db) == ["sonarr"]


def test_one_file_gone_for_good_does_not_keep_a_move_from_finishing(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 3, with_files=3))
    db = _database_with_both_apps(tmp_path)
    _only_there(monkeypatch, "Example Show 1", "Example Film 1", "Example Film 2")

    came = _apply(db, SONARR, RADARR)
    again = service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)

    assert (came["movies"], came["skipped_total"], _moved(db)) == (2, 1, ["sonarr", "radarr"])
    assert service.unseen_roots(again) == []


def test_episodes_left_out_for_a_disk_that_was_out_come_once_it_is_back(tmp_path, monkeypatch):
    tv, _ = _roots(tmp_path, "tv")
    sonarr = FakeSonarr(tv, 2)
    aired = sonarr.episodes
    # Nothing else is wanted of either show.
    sonarr.episodes = lambda i: [e for e in aired(i) if e["episodeFileId"]]
    _apps(monkeypatch, sonarr)
    db = _database(tmp_path)
    real = on_disk._size
    monkeypatch.setattr(on_disk, "_size", lambda p: None if p.endswith("E02.mkv") else real(p))
    with pytest.raises(service.MigrationError, match="not finished"):
        _apply(db, SONARR)
    monkeypatch.setattr(on_disk, "_size", real)

    _apply(db, SONARR)

    assert _query(db, "SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL") == [(0,)]


def test_an_app_none_of_whose_titles_came_does_not_count_as_moved_in(tmp_path, monkeypatch):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 1), FakeRadarr(movies, 3, 0, tmdb=False))
    db = _database_with_both_apps(tmp_path)

    came = _apply(db, SONARR, RADARR)

    assert (came["movies"], came["skipped_total"]) == (0, 3)
    assert _moved(db) == ["sonarr"]


def test_a_root_folder_on_a_disk_that_says_nothing_is_not_called_missing(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.05)
    back = threading.Event()
    monkeypatch.setattr(on_disk, "_folder", lambda path: back.wait(10) and (True, True))

    with pytest.raises(service.MigrationError, match="does not answer") as ended:
        _apply(db, None, RADARR)
    back.set()

    assert not isinstance(ended.value, service.MissingRootsError)
    assert "Mount" not in str(ended.value)


def test_a_move_with_typed_keys_that_did_not_finish_is_no_move_and_can_go_on(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 4, with_files=4))
    db = _database(tmp_path)
    _only_there(monkeypatch, "Example Film 1")

    with pytest.raises(service.MigrationError):
        _apply(db, None, RADARR)

    stopped = _moved(db)
    monkeypatch.setitem(globals(), "_on_disk", _put)
    _apply(db, None, RADARR)

    assert (stopped, _moved(db)) == ([], ["radarr"])


def _episodes_of(db: str) -> list[tuple]:
    return _query(
        db,
        "SELECT episode_number, file_id IS NOT NULL, monitored FROM engine_episodes"
        " WHERE series_id = 1 ORDER BY 1",
    )


def _out(monkeypatch, *ends: str) -> None:
    monkeypatch.setattr(
        on_disk,
        "_size",
        lambda path: None if path.endswith(ends) else os.path.getsize(path),
    )


def test_a_finished_move_that_left_files_out_brings_them_when_run_again(tmp_path, monkeypatch):
    tv, _ = _roots(tmp_path, "tv")
    sonarr = FakeSonarr(tv, 10)
    aired = sonarr.episodes
    # Sonarr wants nothing: only the file left out makes the show worth another look.
    sonarr.episodes = lambda i: [{**e, "monitored": False} for e in aired(i)]
    _apps(monkeypatch, sonarr)
    db = _database(tmp_path)
    _out(monkeypatch, "Example Show 1/Season 01/E02.mkv")

    _apply(db, SONARR)
    after = _episodes_of(db)
    _out(monkeypatch, "none")
    _apply(db, SONARR)

    assert after == [(1, 1, 0), (2, 0, 0), (3, 0, 0)]
    assert _episodes_of(db) == [(1, 1, 0), (2, 1, 0), (3, 0, 0)]


def test_what_the_move_stopped_wanting_for_a_disk_is_wanted_again_and_nothing_else(
    tmp_path, monkeypatch
):
    tv, _ = _roots(tmp_path, "tv")
    _apps(monkeypatch, FakeSonarr(tv, 2))
    db = _database(tmp_path)
    _out(monkeypatch, "E02.mkv")
    with pytest.raises(service.MigrationError):
        _apply(db, SONARR)
    unfinished = _episodes_of(db)
    with contextlib.closing(open_thread_connection(db)) as conn:
        # The person wants the first no more.
        conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE episode_number = 1")
        conn.commit()
    _out(monkeypatch, "none")

    _apply(db, SONARR)

    assert unfinished == [(1, 1, 1), (2, 0, 0), (3, 0, 1)]
    assert _episodes_of(db) == [(1, 1, 0), (2, 1, 1), (3, 0, 1)]


def test_a_whole_import_wants_again_the_episode_it_did_not_find(tmp_path, monkeypatch):
    tv, _ = _roots(tmp_path, "tv")
    _apps(monkeypatch, FakeSonarr(tv, 10))
    db = _database(tmp_path)
    _out(monkeypatch, "Example Show 1/Season 01/E02.mkv")

    came = _apply(db, SONARR)

    assert _episodes_of(db)[1] == (2, 0, 1)
    assert came["wanted"] == 11  # the third episode of each show, and that one
    with contextlib.closing(open_thread_connection(db)) as conn:
        conn.execute("UPDATE engine_episodes SET monitored = 0 WHERE episode_number = 2")
        conn.commit()
    _apply(db, SONARR)
    assert _episodes_of(db)[1] == (2, 0, 0)  # the person wants it no more


def test_an_import_of_films_does_not_want_what_a_stopped_import_of_series_left_out(
    tmp_path, monkeypatch
):
    tv, movies = _roots(tmp_path, "tv", "movies")
    _apps(monkeypatch, FakeSonarr(tv, 2), FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    _out(monkeypatch, "E02.mkv")
    with pytest.raises(service.MigrationError, match="not finished"):
        _apply(db, SONARR)

    _apply(db, None, RADARR)

    assert _episodes_of(db)[1] == (2, 0, 0)


def test_a_file_radarr_gives_no_size_of_waits_for_the_download_and_can_be_brought_later(
    tmp_path, monkeypatch
):
    _, movies = _roots(tmp_path, "movies")
    radarr = FakeRadarr(movies, 1, with_files=1)
    listed = radarr.movie_files
    radarr.movie_files = lambda ids: [{**f, "size": 0} for f in listed(ids)]
    _apps(monkeypatch, radarr=radarr)
    db = _database(tmp_path)
    with contextlib.closing(open_thread_connection(db)) as conn:
        film = store.add_movie(conn, tmdb_id=2001, title="Asked", now="2026")
        conn.commit()
        grab = state.begin_grab(
            conn, tracking_id="t", kind="movie", title_id=film, release_title="R",
            origin="press", now="2026", movie_id=film,
        )  # fmt: skip
        _apply(db, None, RADARR)
        waits = store.get_movie(conn, film)["file_id"], state.get_grab(conn, grab)["state"]
        state.set_grab_state(conn, grab, "failed", "2026")
        _apply(db, None, RADARR)

        assert waits == (None, "sending")
        assert store.get_movie(conn, film)["file_id"] is not None


def test_apply_leaves_the_write_lock_free_while_tmdb_is_asked_and_between_batches(
    tmp_path, monkeypatch
):
    tv, movies = _roots(tmp_path, "tv", "movies")
    # A show the app holds no TMDB id for, so TMDB is asked.
    unnumbered = {
        "id": 9, "title": "Example Show 9", "tvdbId": 70002, "qualityProfileId": 1,
        "path": f"{tv}/Example Show 9",
    }  # fmt: skip
    _apps(monkeypatch, FakeSonarr(tv, 0, extra=[unnumbered]), FakeRadarr(movies, 2, with_files=2))
    db = _database(tmp_path)
    asked: list[bool] = []
    between: list[bool] = []

    class Tmdb:
        def find_by_tvdb(self, tvdb_id):
            asked.append(_locked(db))
            return FindResult(series_tmdb_id=80002)

    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: Tmdb())
    # A batch ends after its time whatever its count: here, after every title.
    monkeypatch.setattr(service, "BATCH_TITLES", 1000)
    monkeypatch.setattr(service, "BATCH_SECONDS", 0.0)
    monkeypatch.setattr(time, "sleep", lambda seconds: between.append(_locked(db)))

    _apply(db, SONARR, RADARR)

    assert asked == [False]
    assert len(between) >= 3 and not any(between)
    assert _query(db, "SELECT tmdb_id FROM engine_series") == [(80002,)]


def test_a_root_not_on_disk_that_holds_no_title_does_not_stop_the_move(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")

    class Leftover(FakeRadarr):
        def root_folders(self):
            return [*super().root_folders(), {"path": str(tmp_path / "old-movies")}]

    _apps(monkeypatch, radarr=Leftover(movies, 1, with_files=1))

    summary = _apply(_database(tmp_path), radarr=RADARR)

    assert summary["movies"] == 1
    assert service.unseen_roots(summary) == []


def test_a_dry_run_removes_the_copies_a_killed_run_left_but_not_a_live_one(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    old = time.time() - 2 * 3600
    for name in (".migrate-dry-run-a.db", ".migrate-dry-run-a.db-wal", ".migrate-dry-run-a.db-shm"):
        (tmp_path / name).write_bytes(b"x")
        os.utime(tmp_path / name, (old, old))
    # A live run's database may be old while its -wal is still being written.
    for name in (".migrate-dry-run-b.db", ".migrate-dry-run-b.db-wal"):
        (tmp_path / name).write_bytes(b"x")
    os.utime(tmp_path / ".migrate-dry-run-b.db", (old, old))

    service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)

    left = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".migrate-dry-run-"))
    assert left == [".migrate-dry-run-b.db", ".migrate-dry-run-b.db-wal"]


def test_a_dry_run_is_refused_when_the_volume_has_no_room_for_the_copy(tmp_path, monkeypatch):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(service.shutil, "disk_usage", lambda _path: usage(10**9, 10**9, 1024))

    with pytest.raises(service.NoRoomForCopy):
        service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)

    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".migrate-dry-run-")] == []


@pytest.mark.parametrize("fails", [False, True], ids=["ends", "fails"])
def test_a_dry_run_keeps_its_copy_beside_the_data_and_leaves_none(tmp_path, monkeypatch, fails):
    _, movies = _roots(tmp_path, "movies")
    _apps(monkeypatch, radarr=FakeRadarr(movies, 1, with_files=1))
    db = _database(tmp_path)
    worked_on: list[str] = []

    def adopt(conn, *args, **kwargs):
        worked_on.append(conn.execute("PRAGMA database_list").fetchone()[2])
        if fails:
            raise RuntimeError("adoption failed")

    monkeypatch.setattr(service, "adopt_titles", adopt)

    with pytest.raises(RuntimeError) if fails else contextlib.nullcontext():
        service.dry_run(db, SECRET_KEY, None, RADARR, _no_progress)

    (copy,) = worked_on
    assert os.path.realpath(os.path.dirname(copy)) == os.path.realpath(tmp_path)
    assert os.path.basename(copy).startswith(".migrate-dry-run-")
    assert list(tmp_path.glob(".migrate-dry-run-*")) == []
