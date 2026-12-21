"""Tests for the ``mediaman-migrate-arr`` command."""

from __future__ import annotations

import sqlite3
import sys

import pytest
import requests

from mediaman.cli import migrate_arr
from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
from mediaman.domain.engine.migrate.arr_read import ArrReadError
from mediaman.platform.db import init_db

SECRET_KEY = "6a1f9c3e8b2d7f405e9c1a6b3d8f2e7c0b5a9d4e1f6c3b8a2d7e0f5c9b4a1e63"
SONARR_KEY = "sonarr-key-for-tests-1111"
RADARR_KEY = "radarr-key-for-tests-2222"


@pytest.fixture
def data_dir(tmp_path):
    init_db(str(tmp_path / "mediaman.db")).close()
    return tmp_path


def _env(monkeypatch, data_dir, *args: str, keys: bool = True) -> None:
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))
    for name, value in (
        ("MEDIAMAN_MIGRATE_SONARR_KEY", SONARR_KEY),
        ("MEDIAMAN_MIGRATE_RADARR_KEY", RADARR_KEY),
    ):
        if keys:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["mediaman-migrate-arr", *args])


def _settings(data_dir) -> dict[str, str]:
    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    try:
        return dict(conn.execute("SELECT key, value FROM settings").fetchall())
    finally:
        conn.close()


PROFILES = {"sonarr": {4: 9}, "radarr": {}}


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
            if fail_in is None:
                conn.commit()  # a careless adopter must not make a dry run write
            report.adopted(name, 3)
            return PROFILES if name == "adopt_config" else None

        return adopt

    for name in ("adopt_config", "adopt_titles", "adopt_blocklist"):
        monkeypatch.setattr(migrate_arr, name, make(name))
    arr_data = {"sonarr_series": []} if data is None else data
    monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr: arr_data)


def _numbering(monkeypatch, calls: list, fail: bool = False):
    def compare(conn, data, report, tmdb, tvmaze):
        calls.append((tmdb, tvmaze))
        if fail:
            raise RuntimeError("unexpected")
        report.numbering_difference("Example Show: S01E02 differs")

    monkeypatch.setattr(migrate_arr, "compare_numbering", compare)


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
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989")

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
        _env(monkeypatch, data_dir, "--radarr-url", "http://radarr.test:7878", "--apply")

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
        _adopters(monkeypatch, seen, data={"sonarr_series": [{"id": 1}]})
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        migrate_arr.migrate_arr_cli()

        titles = dict(seen)["adopt_titles"]
        assert titles == {"tmdb": None, "profiles": PROFILES}
        assert "no TMDB key is set" in capsys.readouterr().out

    def test_a_saved_tmdb_token_gives_titles_and_the_numbering_check_a_client(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        calls: list = []
        _save_tmdb_token(data_dir)
        _adopters(monkeypatch, seen, data={"sonarr_series": [{"id": 1}]})
        _numbering(monkeypatch, calls)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        tmdb = dict(seen)["adopt_titles"]["tmdb"]
        assert isinstance(tmdb, TmdbMetadataClient)
        assert calls and calls[0][0] is tmdb and calls[0][1] is not None
        out = capsys.readouterr().out
        assert "no TMDB key" not in out
        assert "Example Show: S01E02 differs" in out

    def test_the_numbering_check_runs_on_a_dry_run_only(self, data_dir, monkeypatch, capsys):
        calls: list = []
        _adopters(monkeypatch, [])
        _numbering(monkeypatch, calls)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        migrate_arr.migrate_arr_cli()

        assert calls == []

    def test_a_numbering_check_that_breaks_does_not_stop_the_dry_run(
        self, data_dir, monkeypatch, capsys
    ):
        _adopters(monkeypatch, [])
        _numbering(monkeypatch, [], fail=True)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        out = capsys.readouterr().out
        assert "Numbering could not be compared" in out and "Dry run" in out

    def test_an_adopter_that_fails_on_apply_leaves_the_database_as_it_was(
        self, data_dir, monkeypatch, capsys
    ):
        seen: list = []
        _adopters(monkeypatch, seen, data={}, fail_in="adopt_titles")
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit) as code:
            migrate_arr.migrate_arr_cli()

        assert code.value.code == 1
        assert [name for name, _ in seen] == ["adopt_config", "adopt_titles"]
        assert _settings(data_dir) == {}
        assert "Nothing was changed" in capsys.readouterr().err

    def test_an_audit_entry_that_cannot_be_written_leaves_the_database_as_it_was(
        self, data_dir, monkeypatch, capsys
    ):
        def refuse(conn, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        _adopters(monkeypatch, [], fail_in="none of them")
        monkeypatch.setattr(migrate_arr, "security_event_or_raise", refuse)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert _settings(data_dir) == {}
        assert "Nothing was changed" in capsys.readouterr().err

    def test_an_app_that_cannot_be_read_stops_the_run_before_any_write(
        self, data_dir, monkeypatch, capsys
    ):
        def refuse(sonarr, radarr):
            raise ArrReadError("Sonarr refused the API key (HTTP 401)")

        monkeypatch.setattr(migrate_arr, "read_arrs", refuse)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit) as code:
            migrate_arr.migrate_arr_cli()

        assert code.value.code == 1
        assert "refused the API key" in capsys.readouterr().err

    def test_a_missing_key_is_named_by_variable_and_stops(self, data_dir, monkeypatch, capsys):
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", keys=False)

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert "MEDIAMAN_MIGRATE_SONARR_KEY" in capsys.readouterr().err

    def test_neither_address_given_is_an_error(self, data_dir, monkeypatch, capsys):
        _env(monkeypatch, data_dir)

        with pytest.raises(SystemExit):
            migrate_arr.migrate_arr_cli()

        assert "--sonarr-url" in capsys.readouterr().err

    def test_keys_from_files_are_sent_as_headers_and_never_printed(
        self, data_dir, monkeypatch, tmp_path, capsys
    ):
        key_file = tmp_path / "radarr.key"
        key_file.write_text(RADARR_KEY + "\n")
        sent: list[tuple[str, str]] = []

        def fake_get(self, url, params=None, timeout=None, allow_redirects=True):
            sent.append((url.rsplit("/", 1)[-1], self.headers["X-Api-Key"]))

            class Reply:
                status_code = 200

                def json(self_inner):
                    if url.endswith("blocklist"):
                        return {"totalRecords": 0, "records": []}
                    return []

            return Reply()

        monkeypatch.setattr(requests.Session, "get", fake_get)
        _env(
            monkeypatch,
            data_dir,
            "--radarr-url",
            "http://radarr.test:7878",
            "--radarr-key-file",
            str(key_file),
            keys=False,
        )

        migrate_arr.migrate_arr_cli()

        captured = capsys.readouterr()
        assert {"movie", "blocklist", "qualityprofile"} <= {p for p, _ in sent}
        assert {k for _, k in sent} == {RADARR_KEY}
        assert RADARR_KEY not in captured.out + captured.err


def _arr_library() -> dict:
    """A small invented Sonarr and Radarr library, as the apps' v3 API returns it."""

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

    data = migrate_arr._empty_data()
    data |= {
        "sonarr_rootfolders": [{"path": "/media/tv"}],
        "radarr_rootfolders": [{"path": "/media/movies"}],
        "sonarr_profiles": [profile(["HDTV-720p", "Bluray-1080p"])],
        "radarr_profiles": [profile(["Bluray-720p", "Bluray-1080p"])],
        "sonarr_series": [
            {
                "id": 11, "title": "Example Show", "tmdbId": 80001, "tvdbId": 70001,
                "path": "/media/tv/Example Show", "qualityProfileId": 1, "monitored": True,
                "seasons": [{"seasonNumber": 1, "monitored": True}],
            }
        ],
        "sonarr_episodes": {
            11: [{"id": 101, "seasonNumber": 1, "episodeNumber": 1, "monitored": True}]
        },
        "radarr_movies": [
            {
                "id": 21, "title": "Example Film", "tmdbId": 60001, "monitored": True,
                "path": "/media/movies/Example Film (2020)", "qualityProfileId": 1,
            }
        ],
        "radarr_blocklist": [
            {"movieId": 21, "sourceTitle": "Example.Film.2020.1080p-GRP",
             "date": "2026-01-01T00:00:00Z"}
        ],
    }  # fmt: skip
    return data


def test_the_real_adopters_run_end_to_end_on_a_fresh_database(data_dir, monkeypatch, capsys):
    data = _arr_library()
    monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr: data)
    _env(
        monkeypatch,
        data_dir,
        "--sonarr-url",
        "http://sonarr.test:8989",
        "--radarr-url",
        "http://radarr.test:7878",
        "--apply",
    )

    migrate_arr.migrate_arr_cli()

    conn = sqlite3.connect(str(data_dir / "mediaman.db"))
    counts = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "engine_root_folders",
            "engine_quality_profiles",
            "engine_series",
            "engine_episodes",
            "engine_movies",
            "engine_blocklist",
        )
    }
    profiles = conn.execute(
        "SELECT profile_id FROM engine_series UNION ALL SELECT profile_id FROM engine_movies"
    ).fetchall()
    conn.close()
    assert counts == {
        "engine_root_folders": 2,
        "engine_quality_profiles": 2,
        "engine_series": 1,
        "engine_episodes": 1,
        "engine_movies": 1,
        "engine_blocklist": 1,
    }
    # No Plex library is linked here, so each title keeps its arr profile.
    assert all(p[0] is not None for p in profiles)
    assert "Applied." in capsys.readouterr().out
