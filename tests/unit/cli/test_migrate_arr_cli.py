"""Tests for the ``mediaman-migrate-arr`` command."""

from __future__ import annotations

import sqlite3
import sys

import pytest
import requests

from mediaman.cli import migrate_arr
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


def _adopters(monkeypatch, seen: list):
    """Stand-in adopters: each writes one setting, and notes the data and the order."""

    def make(name):
        def adopt(conn, data, report, now):
            seen.append((name, sorted(data), now))
            conn.execute(
                "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, 'x', 0, ?)",
                (name, now),
            )
            conn.commit()  # a careless adopter must not make a dry run write
            report.adopted(name, 3)

        return adopt

    monkeypatch.setattr(migrate_arr, "_adopter", lambda module, function: make(function))
    monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr: {"sonarr_series": []})


class TestMigrateArrCli:
    def test_a_dry_run_reports_and_changes_nothing(self, data_dir, monkeypatch, capsys):
        seen: list = []
        _adopters(monkeypatch, seen)
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        out = capsys.readouterr().out
        assert "adopt_config: 3 adopted" in out and "adopt_titles: 3 adopted" in out
        assert "Dry run" in out
        assert _settings(data_dir) == {}

    def test_apply_runs_config_then_titles_commits_and_audits(self, data_dir, monkeypatch, capsys):
        seen: list = []
        _adopters(monkeypatch, seen)
        _env(monkeypatch, data_dir, "--radarr-url", "http://radarr.test:7878", "--apply")

        migrate_arr.migrate_arr_cli()

        assert [name for name, _, _ in seen] == ["adopt_config", "adopt_titles"]
        assert set(_settings(data_dir)) == {"adopt_config", "adopt_titles"}
        conn = sqlite3.connect(str(data_dir / "mediaman.db"))
        events = [r[0] for r in conn.execute("SELECT action FROM audit_log")]
        conn.close()
        assert any("migrate.arr_applied" in e for e in events)
        assert "Applied." in capsys.readouterr().out

    def test_an_adopter_that_fails_on_apply_leaves_the_database_as_it_was(
        self, data_dir, monkeypatch, capsys
    ):
        calls: list = []

        def adopter(module, function):
            def adopt(conn, data, report, now):
                calls.append(function)
                conn.execute(
                    "INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('a','x',0,?)",
                    (now,),
                )
                if function == "adopt_titles":
                    raise ValueError("boom")

            return adopt

        monkeypatch.setattr(migrate_arr, "_adopter", adopter)
        monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr: {})
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989", "--apply")

        with pytest.raises(SystemExit) as code:
            migrate_arr.migrate_arr_cli()

        assert code.value.code == 1
        assert calls == ["adopt_config", "adopt_titles"]
        assert _settings(data_dir) == {}
        assert "Nothing was changed" in capsys.readouterr().err

    def test_an_adopter_that_is_not_there_yet_is_reported_not_fatal(
        self, data_dir, monkeypatch, capsys
    ):
        monkeypatch.setattr(migrate_arr, "_adopter", lambda module, function: None)
        monkeypatch.setattr(migrate_arr, "read_arrs", lambda sonarr, radarr: {})
        _env(monkeypatch, data_dir, "--sonarr-url", "http://sonarr.test:8989")

        migrate_arr.migrate_arr_cli()

        assert "not available" in capsys.readouterr().out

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

        def fake_get(self, url, params=None, timeout=None):
            sent.append((url.rsplit("/", 1)[-1], self.headers["X-Api-Key"]))

            class Reply:
                status_code = 200

                def json(self_inner):
                    if url.endswith(("history", "blocklist")):
                        return {"totalRecords": 0, "records": []}
                    return {} if url.endswith("naming") else []

            return Reply()

        monkeypatch.setattr(requests.Session, "get", fake_get)
        monkeypatch.setattr(migrate_arr, "_adopter", lambda module, function: None)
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
        assert {"movie", "history", "blocklist", "qualityprofile"} <= {p for p, _ in sent}
        assert {k for _, k in sent} == {RADARR_KEY}
        assert RADARR_KEY not in captured.out + captured.err
