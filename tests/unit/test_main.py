"""``cli_main`` refuses an old database before uvicorn starts."""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from mediaman import main

_SECRET = "0123456789abcdef" * 4


def _stamp(path, version: int) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE admin_users (id INTEGER PRIMARY KEY, username TEXT)")
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    conn.close()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _SECRET)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["mediaman"])
    return tmp_path


@pytest.fixture
def uvicorn_run(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: calls.append(kw))
    # Its hooks are the whole process's too; a child process tests them.
    monkeypatch.setattr(main, "_set_up_logging", lambda: None)
    # The interval is the whole process's: left set, it would slow the tests run after these.
    monkeypatch.setattr(main.sys, "setswitchinterval", lambda _interval: None)
    return calls


def test_an_argument_is_refused_before_anything_starts(data_dir, uvicorn_run, monkeypatch, capsys):
    """An old command typed in a running container must not start a second app."""
    monkeypatch.setattr("sys.argv", ["mediaman", "create-user"])
    monkeypatch.setattr(main, "create_app", lambda: pytest.fail("the app was built"))

    with pytest.raises(SystemExit) as excinfo:
        main.cli_main()

    assert excinfo.value.code == 2
    assert uvicorn_run == []
    assert "mediaman-create-user" in capsys.readouterr().err


@pytest.mark.parametrize("version", [1, 35])
def test_an_old_database_stops_startup_before_uvicorn_with_no_traceback(
    data_dir, uvicorn_run, capsys, version
):
    db = data_dir / "mediaman.db"
    _stamp(db, version)
    before = db.read_bytes()

    with pytest.raises(SystemExit) as excinfo:
        main.cli_main()

    assert excinfo.value.code == 1
    assert uvicorn_run == []
    err = capsys.readouterr().err
    assert f"at schema version {version}" in err
    assert "Traceback" not in err
    assert db.read_bytes() == before
    # SQLite may leave empty -wal/-shm files beside a WAL database it reads.
    assert {p.name for p in data_dir.iterdir()} <= {
        "mediaman.db",
        "mediaman.db-wal",
        "mediaman.db-shm",
    }


@pytest.mark.parametrize("version", [0, 36])
def test_a_current_database_reaches_uvicorn(data_dir, uvicorn_run, version):
    _stamp(data_dir / "mediaman.db", version)

    main.cli_main()

    assert len(uvicorn_run) == 1


def test_a_new_install_reaches_uvicorn(data_dir, uvicorn_run):
    main.cli_main()

    assert len(uvicorn_run) == 1
    assert list(data_dir.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_unwritable_data_dir_reaches_the_app_for_its_own_error(data_dir, uvicorn_run):
    _stamp(data_dir / "mediaman.db", 0)
    for sidecar in ("-wal", "-shm"):
        (data_dir / f"mediaman.db{sidecar}").unlink(missing_ok=True)
    data_dir.chmod(0o500)
    try:
        main.cli_main()
    finally:
        data_dir.chmod(0o700)

    assert len(uvicorn_run) == 1


def test_a_corrupt_database_file_reaches_the_app_for_its_own_error(data_dir, uvicorn_run):
    (data_dir / "mediaman.db").write_bytes(b"this is not a database" * 100)

    main.cli_main()

    assert len(uvicorn_run) == 1


@pytest.mark.parametrize("proxies", ["", "10.0.0.1"])
def test_a_stop_waits_only_so_long_for_open_responses(data_dir, uvicorn_run, monkeypatch, proxies):
    """Docker kills at 10 seconds, and the streams on Plex are stopped after the wait."""
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", proxies)

    main.cli_main()

    (call,) = uvicorn_run
    assert call["proxy_headers"] is bool(proxies)
    assert call["timeout_graceful_shutdown"] == main._GRACEFUL_SHUTDOWN_SECONDS


@pytest.mark.parametrize("proxies", ["", "10.0.0.1"])
def test_the_server_writes_no_access_line_of_its_own(data_dir, uvicorn_run, monkeypatch, proxies):
    """The app logs each request once, with its time, and with any credential masked."""
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", proxies)

    main.cli_main()

    (call,) = uvicorn_run
    assert call["access_log"] is False
    # uvicorn's own log config would replace the app's handler with one that writes no time.
    assert call["log_config"] is None


def test_startup_shortens_the_gil_switch_interval(data_dir, uvicorn_run, monkeypatch):
    """A thread busy with Python must not hold the GIL for the default 5 ms at a time."""
    intervals: list[float] = []
    monkeypatch.setattr(main.sys, "setswitchinterval", intervals.append)

    main.cli_main()

    assert len(uvicorn_run) == 1
    assert len(intervals) == 1
    assert intervals[0] < 0.005


def test_a_configured_engine_at_another_schema_version_stops_startup_with_no_traceback(
    data_dir, uvicorn_run, capsys
):
    from mediaman.platform.db import init_db

    conn = init_db(str(data_dir / "mediaman.db"))
    conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES ('movie', '/media/films', 'x')"
    )
    conn.execute("UPDATE engine_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    with pytest.raises(SystemExit) as excinfo:
        main.cli_main()

    assert excinfo.value.code == 1
    assert uvicorn_run == []
    err = capsys.readouterr().err
    assert "engine schema changed" in err and "migration" in err
    assert "Traceback" not in err
    check = sqlite3.connect(data_dir / "mediaman.db")
    assert check.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 1
    check.close()


# A real start up to the server, which then logs what a running one would, with made-up secrets.
_START = """
import logging, threading, warnings
import uvicorn
from mediaman import main
from mediaman.config import load_config

def serve(app, **kwargs):
    uvicorn.Config(app, **kwargs)
    load_config()  # the lifespan reads it again
    server = logging.getLogger("uvicorn.error")
    server.info("Application startup complete.")
    server.error("refused http://host/x?token=made-up-one")
    try:
        raise ValueError("password='made-up-two'")
    except ValueError:
        server.exception("Exception in ASGI application")
    logging.getLogger("uvicorn.access").info("an access line")
    warnings.warn("a deprecation")

    def fail():
        raise ValueError("token=made-up-three")

    thread = threading.Thread(target=fail, name="worker")
    thread.start()
    thread.join()

    class Leaves:
        def __del__(self):
            raise ValueError("api_key='made-up-five'")

    Leaves()
    raise RuntimeError("secret=made-up-four")

uvicorn.run = serve
main.cli_main()
"""


def test_every_line_of_a_start_has_its_time_once_and_no_credential(tmp_path):
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(main.__file__).parents[1]),
        "MEDIAMAN_SECRET_KEY": _SECRET,
        "MEDIAMAN_DATA_DIR": str(tmp_path),
    }
    run = subprocess.run(
        [sys.executable, "-c", _START], env=env, capture_output=True, text=True, timeout=60
    )

    out = run.stdout + run.stderr
    timed = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (INFO|WARNING|ERROR|CRITICAL) ")
    # A traceback's own lines and a warning's source line follow the line that has the time.
    bare = [
        line
        for line in out.splitlines()
        if line
        and not timed.match(line)
        and not line.startswith(("  ", "Traceback", "ValueError:", "RuntimeError:"))
    ]
    assert bare == []
    assert out.count("follows a pattern") == 1
    assert out.count("Exception ignored") == 1
    assert "ERROR mediaman.main: Exception ignored" in out
    for said in (
        "Application startup complete.",
        "Exception in ASGI application",
        "a deprecation",
        "Unhandled error in thread worker",
        "CRITICAL mediaman.main: Unhandled error",
    ):
        assert out.count(said) == 1, said
    assert "made-up" not in out
    assert "an access line" not in out


def test_a_refused_config_is_said_to_the_console_in_one_bare_line(data_dir, monkeypatch, capsys):
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "short")
    monkeypatch.setattr(main, "_set_up_logging", lambda: None)

    with pytest.raises(SystemExit):
        main.cli_main()

    (line,) = capsys.readouterr().err.splitlines()
    assert line.startswith("Error: configuration is invalid: ")
