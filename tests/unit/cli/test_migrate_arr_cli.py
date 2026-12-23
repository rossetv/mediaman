"""Tests for the ``mediaman-migrate-arr`` command."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import time
from collections import namedtuple

import pytest
import requests

from mediaman.cli import migrate_arr
from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata.tmdb import FindResult, TmdbMetadataClient
from mediaman.domain.engine.migrate import service
from mediaman.domain.engine.migrate.arr_read import ArrReadError
from mediaman.platform.db import init_db
from mediaman.platform.http.client import _core as http_core

SECRET_KEY = "6a1f9c3e8b2d7f405e9c1a6b3d8f2e7c0b5a9d4e1f6c3b8a2d7e0f5c9b4a1e63"
SONARR_KEY = "sonarr-key-for-tests-1111"
RADARR_KEY = "radarr-key-for-tests-2222"


@pytest.fixture(autouse=True)
def _apps_tell_what_they_are(monkeypatch):
    """Stand in for asking each address what it is: its host says."""

    def identify(targets, check):
        found = {("sonarr" if "sonarr" in t.url else "radarr"): t for t in targets}
        return found.get("sonarr"), found.get("radarr")

    monkeypatch.setattr(migrate_arr, "identify", identify)


@pytest.fixture
def data_dir(tmp_path):
    init_db(str(tmp_path / "mediaman.db")).close()
    return tmp_path


def _env(monkeypatch, data_dir, *args: str, keys: bool = True) -> None:
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))
    for name, value in (
        ("MEDIAMAN_IMPORT_KEY", SONARR_KEY),
        ("MEDIAMAN_IMPORT_KEY_2", RADARR_KEY),
    ):
        if keys:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["mediaman-import", *args])


def _settings(data_dir) -> dict[str, str]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        return dict(conn.execute("SELECT key, value FROM settings").fetchall())
    finally:
        conn.close()


PROFILES = {"sonarr": {4: 9}, "radarr": {}}


def _fake_apps(monkeypatch, answer) -> None:
    """Stand *answer* (url, headers) -> (status, body) in for the network under the outbound
    client, with every address taken as safe."""

    def dispatch(caller, method, url, *, headers=None, **_):
        status, body = answer(url, headers or {})
        reply = requests.Response()
        reply.status_code, reply.raw = status, io.BytesIO(json.dumps(body).encode())
        return reply

    monkeypatch.setattr(http_core, "_dispatch", dispatch)
    monkeypatch.setattr(http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None))


def _adopters(monkeypatch, seen: list, data=None, fail_in: str | None = None):
    """Stand-in adopters: each writes one setting, and notes its name and keyword arguments."""

    def make(name):
        def adopt(conn, data, report, now, **kwargs):
            seen.append((name, kwargs))
            conn.execute(
                "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, 'x', 0, ?)",
                (name, now),
            )
            if name == fail_in:
                raise ValueError("boom")
            conn.commit()  # a careless adopter must not make a dry run write
            report.adopted(name, 3)
            return PROFILES if name == "adopt_config" else None

        return adopt

    for name in ("adopt_config", "adopt_titles", "adopt_blocklist"):
        monkeypatch.setattr(service, name, make(name))
    arr_data = {"sonarr_series": []} if data is None else data
    monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr, report: arr_data)


def _numbering(monkeypatch, calls: list, fail: bool = False):
    def compare(conn, data, report, tmdb, tvmaze):
        calls.append((tmdb, tvmaze))
        if fail:
            raise RuntimeError("unexpected")
        report.numbering_difference("Example Show: S01E02 differs")

    monkeypatch.setattr(service, "compare_numbering", compare)


def _save_tmdb_token(data_dir) -> None:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('tmdb_read_token', 'tmdb-token-for-tests', 0, '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()


class TestMigrateArrCli:
    def test_a_dry_run_reports_and_changes_nothing(self, data_dir, monkeypatch, capsys):
        seen: list = []
        _adopters(monkeypatch, seen)
        _numbering(monkeypatch, [])
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        out = capsys.readouterr().out
        assert "adopt_config: 3 adopted" in out and "adopt_titles: 3 adopted" in out
        assert "Dry run" in out
        assert _settings(data_dir) == {}

    def test_apply_runs_config_titles_then_blocklist_commits_and_audits(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        _adopters(monkeypatch, seen)
        _env(monkeypatch, data_dir, "--url", "http://radarr.test:7878", "--apply")

        migrate_arr.migrate_arr_cli()

        assert [name for name, _ in seen] == ["adopt_config", "adopt_titles", "adopt_blocklist"]
        assert set(_settings(data_dir)) == {"adopt_config", "adopt_titles", "adopt_blocklist"}
        conn = sqlite3.connect(str(data_dir / "mediaman.db"))
        events = [r[0] for r in conn.execute("SELECT action FROM audit_log")]
        conn.close()
        assert any("migrate.arr_applied" in e for e in events)
        assert "Applied." in capsys.readouterr().out

    def test_titles_get_the_profile_map_and_no_tmdb_client_without_a_key(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        _adopters(monkeypatch, seen, data={"sonarr_series": [{"id": 1, "tvdbId": 70}]})
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")

        migrate_arr.migrate_arr_cli()

        titles = dict(seen)["adopt_titles"]
        assert titles["tmdb_ids"] is None and titles["profiles"] == PROFILES
        assert "no TMDB Read Token is set" in capsys.readouterr().out

    def test_a_saved_tmdb_token_gives_titles_and_the_numbering_check_a_client(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        calls: list = []
        _save_tmdb_token(data_dir)
        _adopters(monkeypatch, seen, data={"sonarr_series": [{"id": 1}]})
        _numbering(monkeypatch, calls)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        assert dict(seen)["adopt_titles"]["tmdb_ids"] == {}
        assert calls and isinstance(calls[0][0], TmdbMetadataClient) and calls[0][1] is not None
        out = capsys.readouterr().out
        assert "no TMDB key" not in out
        assert "Example Show: S01E02 differs" in out

    def test_the_numbering_check_runs_on_a_dry_run_only(self, data_dir, monkeypatch, capsys):
        calls: list = []
        _adopters(monkeypatch, [])
        _numbering(monkeypatch, calls)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")

        migrate_arr.migrate_arr_cli()

        assert calls == []

    def test_a_numbering_check_that_breaks_does_not_stop_the_dry_run(
        self, data_dir, monkeypatch, capsys
    ):
        _adopters(monkeypatch, [])
        _numbering(monkeypatch, [], fail=True)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        out = capsys.readouterr().out
        assert "Numbering could not be compared" in out and "Dry run" in out

    def test_an_adopter_that_fails_on_apply_keeps_the_steps_before_and_says_run_again(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        _adopters(monkeypatch, seen, data={}, fail_in="adopt_titles")
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit) as code:
            migrate_arr.migrate_arr_cli()

        assert code.value.code == 1
        assert [name for name, _ in seen] == ["adopt_config", "adopt_titles"]
        assert set(_settings(data_dir)) == {"adopt_config"}
        assert "run it again" in capsys.readouterr().err

    def test_an_audit_entry_that_cannot_be_written_is_said_after_the_copy_is_kept(
        self, data_dir, monkeypatch, capsys
    ):
        def refuse(conn, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        _adopters(monkeypatch, [])
        monkeypatch.setattr(migrate_arr, "security_event_or_raise", refuse)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert set(_settings(data_dir)) == {"adopt_config", "adopt_titles", "adopt_blocklist"}
        assert "audit entry could not be written" in capsys.readouterr().err

    def test_a_dry_run_brings_only_its_copy_up_to_date_never_the_file(
        self, data_dir, monkeypatch, capsys
    ):
        conn = sqlite3.connect(str(data_dir / "mediaman.db"))
        conn.execute("DROP TABLE arr_id_map")
        conn.commit()
        conn.close()
        _adopters(monkeypatch, [])
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        conn = sqlite3.connect(str(data_dir / "mediaman.db"))
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        conn.close()
        assert "arr_id_map" not in tables
        assert "Dry run" in capsys.readouterr().out

    @pytest.mark.parametrize("fail", [False, True])
    def test_a_dry_run_works_on_a_temporary_file_beside_the_data_and_removes_it(
        self, data_dir, monkeypatch, fail
    ):
        copies: list = []

        def watch(conn, data, report, now, **kwargs):
            copies.append(conn.execute("PRAGMA database_list").fetchone()["file"])
            if fail:
                raise ValueError("boom")

        _adopters(monkeypatch, [])
        monkeypatch.setattr(service, "adopt_titles", watch)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

        if fail:
            with pytest.raises(SystemExit):
                migrate_arr.migrate_arr_cli()
        else:
            migrate_arr.migrate_arr_cli()

        (copy,) = copies
        assert copy and copy != str(data_dir / "mediaman.db")
        assert os.path.realpath(os.path.dirname(copy)) == os.path.realpath(data_dir)
        left = [p.name for p in data_dir.iterdir() if p.suffix != ".txt"]
        assert [n for n in left if not n.startswith("mediaman.db")] == []

    def test_the_full_report_is_written_to_a_file_and_its_path_printed(
        self, data_dir, monkeypatch, tmp_path, capsys
    ):
        def many_lines(conn, data, report, now, **kwargs):
            for n in range(250):
                report.unresolved("movie", f"Invented Film {n}: no path")

        _adopters(monkeypatch, [])
        monkeypatch.setattr(service, "adopt_titles", many_lines)
        report_file = tmp_path / "report.txt"
        _env(
            monkeypatch,
            data_dir,
            "--url",
            "http://sonarr.test:8989",
            "--report-file",
            str(report_file),
        )

        migrate_arr.migrate_arr_cli()

        out = capsys.readouterr().out
        assert "Invented Film 249" not in out and str(report_file) in out
        assert "Invented Film 249: no path" in report_file.read_text()

    def test_an_app_that_cannot_be_read_stops_the_run_before_any_write(
        self, data_dir, monkeypatch, capsys
    ):
        def refuse(sonarr, radarr, report):
            raise ArrReadError("Sonarr refused the API key (HTTP 401)")

        monkeypatch.setattr(migrate_arr, "read_arrs", refuse)
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit) as code:
            migrate_arr.migrate_arr_cli()

        assert code.value.code == 1
        assert "refused the API key" in capsys.readouterr().err

    def test_a_missing_key_is_named_by_variable_and_stops(self, data_dir, monkeypatch, capsys):
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", keys=False)

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert "MEDIAMAN_IMPORT_KEY" in capsys.readouterr().err

    def test_apply_goes_ahead_with_the_engine_on(self, data_dir, monkeypatch, capsys):
        _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989", "--apply")
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        seen: list = []
        _adopters(monkeypatch, seen)

        migrate_arr.migrate_arr_cli()

        assert [name for name, _ in seen] == ["adopt_config", "adopt_titles", "adopt_blocklist"]
        assert "Applied." in capsys.readouterr().out

    def test_neither_address_given_is_an_error(self, data_dir, monkeypatch, capsys):
        _env(monkeypatch, data_dir)

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert "--url" in capsys.readouterr().err

    def test_keys_from_files_are_sent_as_headers_and_never_printed(
        self, data_dir, monkeypatch, tmp_path, capsys
    ):
        key_file = tmp_path / "radarr.key"
        key_file.write_text(RADARR_KEY + "\n")
        sent: list[tuple[str, str]] = []

        def answer(url, headers):
            sent.append((url.rsplit("/", 1)[-1], headers["X-Api-Key"]))
            if url.endswith("system/status"):
                return 200, {"appName": "Radarr"}
            return 200, {"totalRecords": 0, "records": []} if url.endswith("blocklist") else []

        _fake_apps(monkeypatch, answer)
        monkeypatch.setattr(migrate_arr, "identify", service.identify)
        _env(
            monkeypatch,
            data_dir,
            "--url",
            "http://radarr.test:7878",
            "--key-file",
            str(key_file),
            keys=False,
        )

        migrate_arr.migrate_arr_cli()

        captured = capsys.readouterr()
        assert {"movie", "blocklist", "qualityprofile"} <= {p for p, _ in sent}
        assert {k for _, k in sent} == {RADARR_KEY}
        assert RADARR_KEY not in captured.out + captured.err


def test_a_blocklist_the_app_does_not_have_is_a_note_in_the_report(data_dir, monkeypatch, capsys):
    _fake_apps(monkeypatch, lambda url, headers: (404 if url.endswith("blocklist") else 200, []))
    _env(monkeypatch, data_dir, "--url", "http://radarr.test:7878")

    migrate_arr.migrate_arr_cli()

    assert "The films app has no blocklist to read" in capsys.readouterr().out


def _arr_library(base) -> dict:
    """A small invented Sonarr and Radarr library under *base*, as the apps' v3 API returns it."""

    def profile(names):
        return {
            "id": 1,
            "name": "Example HD",
            "cutoff": 2,
            "upgradeAllowed": True,
            "items": [
                {"quality": {"id": n, "name": name}, "allowed": True}
                for n, name in enumerate(names, 1)
            ],
        }

    tv, movies = base / "tv", base / "movies"
    data = service._empty_data()
    data |= {
        "sonarr_rootfolders": [{"path": str(tv)}],
        "radarr_rootfolders": [{"path": str(movies)}],
        "sonarr_profiles": [profile(["HDTV-720p", "Bluray-1080p"])],
        "radarr_profiles": [profile(["Bluray-720p", "Bluray-1080p"])],
        "sonarr_series": [
            {
                "id": 11, "title": "Example Show", "tmdbId": 80001, "tvdbId": 70001,
                "path": str(tv / "Example Show"), "qualityProfileId": 1, "monitored": True,
                "seasons": [{"seasonNumber": 1, "monitored": True}],
            },
            {
                "id": 12, "title": "Example Older Show", "tvdbId": 70002,
                "path": str(tv / "Example Older Show"), "qualityProfileId": 1,
            },
        ],
        "sonarr_episodes": {
            11: [{"id": 101, "seasonNumber": 1, "episodeNumber": 1, "monitored": True}]
        },
        "radarr_movies": [
            {
                "id": 21, "title": "Example Film", "tmdbId": 60001, "monitored": True,
                "path": str(movies / "Example Film (2020)"), "qualityProfileId": 1,
            }
        ],
        "radarr_blocklist": [
            {"movieId": 21, "sourceTitle": "Example.Film.2020.1080p-GRP",
             "date": "2026-01-01T00:00:00Z"}
        ],
    }  # fmt: skip
    return data


def _real_run(monkeypatch, data_dir, data, *extra: str) -> None:
    monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr, report: data)
    _env(
        monkeypatch,
        data_dir,
        "--url",
        "http://sonarr.test:8989",
        "--url",
        "http://radarr.test:7878",
        *extra,
    )


def _can_write_now(data_dir) -> bool:
    """Whether another connection can take the write lock at once, as mediaman's would."""
    other = sqlite3.connect(str(data_dir / "mediaman.db"), timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        other.close()


class LockCheckingTmdb:
    """Finds TMDB id 80002 for any TVDB id, noting each time whether the write lock was free."""

    def __init__(self, data_dir) -> None:
        self.data_dir = data_dir
        self.lock_free: list[bool] = []

    def find_by_tvdb(self, tvdb_id: int) -> FindResult:
        self.lock_free.append(_can_write_now(self.data_dir))
        return FindResult(series_tmdb_id=80002)


def _counts(data_dir, *tables: str) -> dict[str, int]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    finally:
        conn.close()


def test_the_real_adopters_run_end_to_end_on_a_fresh_database(
    data_dir, monkeypatch, tmp_path, capsys
):
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    tmdb = LockCheckingTmdb(data_dir)
    pauses: list[bool] = []
    monkeypatch.setattr(migrate_arr, "tmdb_client", lambda conn, key: tmdb)
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    monkeypatch.setattr(time, "sleep", lambda s: pauses.append(_can_write_now(data_dir)))
    _real_run(monkeypatch, data_dir, _arr_library(tmp_path), "--apply")

    migrate_arr.migrate_arr_cli()

    assert _counts(
        data_dir,
        "engine_root_folders",
        "engine_quality_profiles",
        "engine_series",
        "engine_episodes",
        "engine_movies",
        "engine_blocklist",
    ) == {
        "engine_root_folders": 2,
        # The two a new database starts with, and the two the apps gave.
        "engine_quality_profiles": 4,
        "engine_series": 2,
        "engine_episodes": 1,
        "engine_movies": 1,
        "engine_blocklist": 1,
    }
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    profiles = conn.execute(
        "SELECT profile_id FROM engine_series UNION ALL SELECT profile_id FROM engine_movies"
    ).fetchall()
    found = conn.execute("SELECT 1 FROM engine_series WHERE tmdb_id = 80002").fetchone()
    conn.close()
    # No Plex library is linked here, so each title keeps its arr profile.
    assert all(p[0] is not None for p in profiles)
    assert found is not None
    # TMDB is asked, and each batch of titles ends, with the write lock free for mediaman.
    assert tmdb.lock_free == [True]
    assert pauses == [True, True]
    out = capsys.readouterr().out
    assert "Applied." in out and "Full report: " in out


def test_a_batch_ends_after_its_time_whatever_its_count(data_dir, monkeypatch, tmp_path, capsys):
    data = _five_films_the_fourth_failing(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "BATCH_TITLES", 1000)
    monkeypatch.setattr(service, "BATCH_SECONDS", 0.0)
    _real_run(monkeypatch, data_dir, data, "--apply")

    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()

    # Every title was its own batch, so only the failing one was lost.
    assert _counts(data_dir, "engine_movies") == {"engine_movies": 3}


def test_apply_refuses_before_any_write_when_a_root_titles_use_is_not_on_disk(
    data_dir, monkeypatch, tmp_path, capsys
):
    (tmp_path / "tv").mkdir()
    _real_run(monkeypatch, data_dir, _arr_library(tmp_path), "--apply")

    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()

    assert _counts(data_dir, "engine_root_folders", "engine_quality_profiles") == {
        "engine_root_folders": 0,
        # Only the two a new database starts with.
        "engine_quality_profiles": 2,
    }
    err = capsys.readouterr().err
    assert str(tmp_path / "movies") in err and str(tmp_path / "tv") not in err


def test_apply_goes_ahead_when_the_only_root_not_on_disk_holds_no_title(
    data_dir, monkeypatch, tmp_path, capsys
):
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    data = _every_title_adoptable(_arr_library(tmp_path))
    data["radarr_rootfolders"].append({"path": str(tmp_path / "old-movies")})
    _real_run(monkeypatch, data_dir, data, "--apply")

    migrate_arr.migrate_arr_cli()

    out = capsys.readouterr().out
    assert "Applied." in out and f"Root folder {tmp_path / 'old-movies'} is not a folder" in out


def test_a_dry_run_lists_the_roots_titles_use_that_are_not_on_disk(
    data_dir, monkeypatch, tmp_path, capsys
):
    (tmp_path / "tv").mkdir()
    _real_run(monkeypatch, data_dir, _arr_library(tmp_path))

    migrate_arr.migrate_arr_cli()

    out = capsys.readouterr().out
    assert f"Root folder {tmp_path / 'movies'}, which 1 title goes in" in out
    assert "Dry run" in out


def _five_films_the_fourth_failing(monkeypatch, tmp_path) -> dict:
    """Five films on disk-backed roots; adding the fourth fails as an unexpected error would."""
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    data = _arr_library(tmp_path)
    data["sonarr_series"] = []
    data["radarr_movies"] = [
        {
            "id": n, "title": f"Example Film {n}", "tmdbId": 60000 + n, "qualityProfileId": 1,
            "path": str(tmp_path / "movies" / f"Example Film {n}"),
        }
        for n in range(1, 6)
    ]  # fmt: skip
    real_add_movie = store.add_movie

    def add_movie(conn, **fields):
        if fields["tmdb_id"] == 60004:
            raise RuntimeError("disk went away")
        return real_add_movie(conn, **fields)

    monkeypatch.setattr(store, "add_movie", add_movie)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return data


def test_a_failure_part_way_keeps_the_batches_committed_and_says_run_again(
    data_dir, monkeypatch, tmp_path, capsys
):
    data = _five_films_the_fourth_failing(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "BATCH_TITLES", 2)
    monkeypatch.setattr(service, "BATCH_SECONDS", 3600.0)
    _real_run(monkeypatch, data_dir, data, "--apply")

    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()

    # Films 1 and 2 were one committed batch; film 3 shared the failed one and rolled back.
    assert _counts(data_dir, "engine_movies", "engine_root_folders") == {
        "engine_movies": 2,
        "engine_root_folders": 2,
    }
    assert "run it again" in capsys.readouterr().err


def _dry_run(monkeypatch, data_dir) -> None:
    _adopters(monkeypatch, [])
    _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")
    migrate_arr.migrate_arr_cli()


def test_a_dry_run_removes_the_copies_a_killed_run_left_but_not_a_recent_one(data_dir, monkeypatch):
    old = time.time() - 2 * 3600
    for name in (".migrate-dry-run-a.db", ".migrate-dry-run-a.db-wal", ".migrate-dry-run-a.db-shm"):
        (data_dir / name).write_bytes(b"x")
        os.utime(data_dir / name, (old, old))
    # A live run's database may be old while its -wal is still being written.
    for name in (".migrate-dry-run-b.db", ".migrate-dry-run-b.db-wal"):
        (data_dir / name).write_bytes(b"x")
    os.utime(data_dir / ".migrate-dry-run-b.db", (old, old))

    _dry_run(monkeypatch, data_dir)

    left = sorted(p.name for p in data_dir.iterdir() if p.name.startswith(".migrate-dry-run-"))
    assert left == [".migrate-dry-run-b.db", ".migrate-dry-run-b.db-wal"]


def test_a_dry_run_is_refused_when_the_volume_has_no_room_for_the_copy(
    data_dir, monkeypatch, capsys
):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(service.shutil, "disk_usage", lambda _path: usage(10**9, 10**9, 1024))
    _adopters(monkeypatch, [])
    _env(monkeypatch, data_dir, "--url", "http://sonarr.test:8989")

    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()

    assert "not enough free space" in capsys.readouterr().err
    assert [p.name for p in data_dir.iterdir() if p.name.startswith(".migrate-dry-run-")] == []


def _engine_roots(data_dir) -> list[str]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        return sorted(r[0] for r in conn.execute("SELECT path FROM engine_root_folders"))
    finally:
        conn.close()


def _audit_actions(data_dir) -> list[str]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        return [r[0] for r in conn.execute("SELECT action FROM audit_log")]
    finally:
        conn.close()


def _every_title_adoptable(data: dict) -> dict:
    """*data* without its show that has no TMDB id, which no token here can look up."""
    data["sonarr_series"] = [s for s in data["sonarr_series"] if s.get("tmdbId")]
    return data


def _adopted_library(data_dir, monkeypatch, tmp_path) -> dict:
    """The invented library adopted, its folders then also mounted under media/."""
    for name in ("tv", "movies", "media/tv", "media/movies"):
        (tmp_path / name).mkdir(parents=True)
    data = _every_title_adoptable(_arr_library(tmp_path))
    _real_run(monkeypatch, data_dir, data, "--apply")
    migrate_arr.migrate_arr_cli()
    return data


def test_a_refresh_with_a_root_map_renames_the_roots_and_brings_in_what_sonarr_added(
    data_dir, monkeypatch, tmp_path, capsys
):
    data = _adopted_library(data_dir, monkeypatch, tmp_path)
    data["sonarr_episodes"][11].append(
        {"id": 102, "seasonNumber": 1, "episodeNumber": 2, "monitored": True}
    )
    media = tmp_path / "media"
    _real_run(
        monkeypatch, data_dir, data, "--refresh", "--apply",
        "--root-map", f"{tmp_path / 'tv'}={media / 'tv'}",
        "--root-map", f"{tmp_path / 'movies'}={media / 'movies'}",
    )  # fmt: skip

    migrate_arr.migrate_arr_cli()

    assert _engine_roots(data_dir) == [str(media / "movies"), str(media / "tv")]
    assert _counts(data_dir, "engine_series", "engine_episodes", "engine_movies") == {
        "engine_series": 1,
        "engine_episodes": 2,
        "engine_movies": 1,
    }
    assert f"Root folder {tmp_path / 'tv'} is now {media / 'tv'}." in capsys.readouterr().out


def test_a_refresh_is_refused_once_the_engine_was_switched_on(
    data_dir, monkeypatch, tmp_path, capsys
):
    data = _adopted_library(data_dir, monkeypatch, tmp_path)
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', 'x')")
    conn.commit()
    conn.close()
    data["sonarr_episodes"][11].append({"id": 102, "seasonNumber": 1, "episodeNumber": 2})
    media = tmp_path / "media"
    _real_run(monkeypatch, data_dir, data, "--refresh", "--apply",
              "--root-map", f"{tmp_path / 'tv'}={media / 'tv'}")  # fmt: skip

    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()

    assert _counts(data_dir, "engine_episodes") == {"engine_episodes": 1}
    assert str(media / "tv") not in _engine_roots(data_dir)
    assert "switched on" in capsys.readouterr().err


def test_a_root_map_alone_renames_the_adopted_roots_only_with_apply(
    data_dir, monkeypatch, tmp_path, capsys
):
    _adopted_library(data_dir, monkeypatch, tmp_path)
    before = _engine_roots(data_dir)
    pair = f"{tmp_path / 'tv'}={tmp_path / 'media' / 'tv'}"
    _env(monkeypatch, data_dir, "--root-map", pair)
    migrate_arr.migrate_arr_cli()
    assert _engine_roots(data_dir) == before

    _env(monkeypatch, data_dir, "--root-map", pair, "--apply")
    migrate_arr.migrate_arr_cli()

    assert _engine_roots(data_dir) == [str(tmp_path / "media" / "tv"), str(tmp_path / "movies")]
    assert "sec:migrate.roots_mapped" in _audit_actions(data_dir)


def test_undo_rekey_turns_the_rows_back_to_arr_ids(data_dir, monkeypatch, capsys):
    conn = init_db(str(data_dir / "mediaman.db"))
    film = store.add_movie(conn, tmdb_id=60001, title="Example Film", now="2026-01-01T00:00:00Z")
    conn.execute(
        "INSERT INTO arr_id_map (service, arr_kind, arr_id, engine_id) VALUES ('radarr', 'movie', 21, ?)",
        (film,),
    )
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
        " release_languages, quality, asked_at, state)"
        " VALUES ('admin', 'rk', 'movie', 'fr', 'radarr', ?, '[]', 'WEBDL-1080p', 'x', 'ready')",
        (film,),
    )
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('arr_rekeyed_at', 'x')")
    conn.commit()
    conn.close()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    _env(monkeypatch, data_dir, "--undo-rekey", "--apply")

    migrate_arr.migrate_arr_cli()

    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    assert conn.execute("SELECT arr_id FROM language_copies").fetchone()[0] == 21
    conn.close()
    assert "sec:migrate.rekey_undone" in _audit_actions(data_dir)


def test_undo_rekey_lists_the_engine_downloads_to_cancel_in_the_download_client(
    data_dir, monkeypatch, capsys
):
    conn = init_db(str(data_dir / "mediaman.db"))
    film = store.add_movie(conn, tmdb_id=60001, title="Example Film", now="2026-01-01T00:00:00Z")
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin,"
        " state_since, created_at, updated_at, client_job_id) VALUES ('trk-1', 'movie', ?,"
        " 'Example.Film.2020.1080p', 'press', 'x', 'x', 'x', '42')",
        (film,),
    )
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " download_id, pressed_at, updated_at)"
        " VALUES ('rk', 'admin', 'Example Film', 'm', 'radarr', ?, 'downloading', 'trk-1',"
        " 'x', 'x')",
        (film,),
    )
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('arr_rekeyed_at', 'x')")
    conn.commit()
    conn.close()
    before = _digest(data_dir)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    _env(monkeypatch, data_dir, "--undo-rekey")

    migrate_arr.migrate_arr_cli()

    out = capsys.readouterr().out
    assert "NZBGet" in out and "Example.Film.2020.1080p" in out and "42" in out
    assert _digest(data_dir) == before


def _digest(data_dir) -> list:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                                             " AND name NOT LIKE 'sqlite_%'")]  # fmt: skip
        return [(t, sorted(map(repr, conn.execute(f'SELECT * FROM "{t}"')))) for t in tables]
    finally:
        conn.close()


def _map_args(tmp_path, media_tv) -> tuple[str, ...]:
    return (
        "--root-map", f"{tmp_path / 'tv'}={media_tv}",
        "--root-map", f"{tmp_path / 'movies'}={tmp_path / 'media' / 'movies'}",
    )  # fmt: skip


def test_a_refresh_with_another_root_map_than_before_is_refused_and_changes_nothing(
    data_dir, monkeypatch, tmp_path, capsys
):
    data = _adopted_library(data_dir, monkeypatch, tmp_path)
    (tmp_path / "elsewhere").mkdir()
    _real_run(monkeypatch, data_dir, data, "--refresh", "--apply",
              *_map_args(tmp_path, tmp_path / "media" / "tv"))  # fmt: skip
    migrate_arr.migrate_arr_cli()
    capsys.readouterr()
    before = _digest(data_dir)
    _real_run(monkeypatch, data_dir, data, "--refresh", "--apply",
              *_map_args(tmp_path, tmp_path / "elsewhere"))  # fmt: skip

    with pytest.raises(SystemExit) as stopped:
        migrate_arr.migrate_arr_cli()

    assert stopped.value.code == 1
    assert _digest(data_dir) == before
    assert "--root-map" in capsys.readouterr().err


def test_a_root_map_alone_is_remembered_for_the_next_refresh(
    data_dir, monkeypatch, tmp_path, capsys
):
    data = _adopted_library(data_dir, monkeypatch, tmp_path)
    _env(monkeypatch, data_dir, *_map_args(tmp_path, tmp_path / "media" / "tv"), "--apply")
    migrate_arr.migrate_arr_cli()

    _real_run(monkeypatch, data_dir, data, "--refresh", "--apply")
    migrate_arr.migrate_arr_cli()

    assert capsys.readouterr().out.rstrip().endswith("Applied.")
    assert _engine_roots(data_dir) == [str(tmp_path / "media" / "movies"),
                                       str(tmp_path / "media" / "tv")]  # fmt: skip


def test_an_applied_run_with_a_title_not_adopted_exits_1_saying_so(
    data_dir, monkeypatch, tmp_path, capsys
):
    for name in ("tv", "movies"):
        (tmp_path / name).mkdir()
    # Its show with no TMDB id cannot be looked up without a token.
    _real_run(monkeypatch, data_dir, _arr_library(tmp_path), "--apply")

    with pytest.raises(SystemExit) as stopped:
        migrate_arr.migrate_arr_cli()

    said = capsys.readouterr()
    assert stopped.value.code == 1
    assert "Applied." not in said.out
    assert "1 title could not be adopted" in said.err
    assert _counts(data_dir, "engine_series", "engine_movies") == {
        "engine_series": 1,
        "engine_movies": 1,
    }


@pytest.mark.parametrize("also_failed", [False, True], ids=["only-left-out", "and-a-failure"])
def test_an_applied_run_leaving_out_only_titles_that_can_never_be_adopted_exits_3(
    data_dir, monkeypatch, tmp_path, capsys, also_failed
):
    for name in ("tv", "movies"):
        (tmp_path / name).mkdir()
    data = _arr_library(tmp_path)
    # A show with neither id can never be adopted; one with a TVDB id waits for a token.
    data["sonarr_series"][1]["tvdbId"] = None
    if also_failed:
        data["sonarr_series"].append({**data["sonarr_series"][1], "id": 13, "tvdbId": 70003})
    _real_run(monkeypatch, data_dir, data, "--apply")

    with pytest.raises(SystemExit) as stopped:
        migrate_arr.migrate_arr_cli()

    said = capsys.readouterr()
    assert stopped.value.code == (1 if also_failed else 3)
    assert ("The rest is in." in said.out) is not also_failed
    assert _counts(data_dir, "engine_series")["engine_series"] == 1


def test_undo_rekey_may_be_tried_while_the_engine_is_on_and_changes_nothing(
    data_dir, monkeypatch, capsys
):
    conn = init_db(str(data_dir / "mediaman.db"))
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('arr_rekeyed_at', 'x')")
    conn.execute("INSERT INTO engine_meta (key, value) VALUES ('switched_on_at', 'x')")
    conn.commit()
    conn.close()
    before = _digest(data_dir)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _env(monkeypatch, data_dir, "--undo-rekey")

    migrate_arr.migrate_arr_cli()

    out = capsys.readouterr().out
    assert "--apply is refused" in out and "Dry run" in out
    assert _digest(data_dir) == before
    _env(monkeypatch, data_dir, "--undo-rekey", "--apply")
    with pytest.raises(SystemExit):
        migrate_arr.migrate_arr_cli()
    assert _digest(data_dir) == before
