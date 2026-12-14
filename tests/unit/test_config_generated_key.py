"""Tests for the secret key mediaman makes for itself on a first start."""

from __future__ import annotations

import os
import stat
import time

import pytest

from mediaman.config import ConfigError, load_config

_GOOD_KEY = "0123456789abcdef" * 4


@pytest.fixture
def no_env_key(monkeypatch, tmp_path):
    for name in (
        "MEDIAMAN_SECRET_KEY",
        "MEDIAMAN_SECRET_KEY_FILE",
        "MEDIAMAN_SECRET_KEY_PREVIOUS",
        "MEDIAMAN_SECRET_KEY_PREVIOUS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
    return tmp_path


def test_a_fresh_install_gets_a_key_only_its_owner_can_read(no_env_key):
    cfg = load_config()

    key_file = no_env_key / "secret.key"
    assert key_file.read_text().strip() == cfg.secret_key
    assert len(cfg.secret_key) == 64
    int(cfg.secret_key, 16)
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600


def test_the_next_start_keeps_the_same_key(no_env_key):
    first = load_config().secret_key
    (no_env_key / "mediaman.db").write_bytes(b"")

    assert load_config().secret_key == first


def test_a_missing_data_dir_is_created_for_the_key(monkeypatch, no_env_key):
    data_dir = no_env_key / "new" / "data"
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))

    cfg = load_config()

    assert (data_dir / "secret.key").read_text().strip() == cfg.secret_key


def test_an_existing_database_without_its_key_refuses_to_start(no_env_key):
    (no_env_key / "mediaman.db").write_bytes(b"")

    with pytest.raises(ConfigError, match="secret.key") as exc:
        load_config()

    assert "MEDIAMAN_SECRET_KEY" in str(exc.value)
    assert not (no_env_key / "secret.key").exists()


def test_a_key_from_the_environment_writes_no_file(monkeypatch, no_env_key):
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)

    assert load_config().secret_key == _GOOD_KEY
    assert not (no_env_key / "secret.key").exists()


def test_a_weak_key_file_is_refused_without_echoing_it(no_env_key):
    (no_env_key / "secret.key").write_text("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n")

    with pytest.raises(ConfigError, match="weak") as exc:
        load_config()

    assert "aaaaaaaa" not in str(exc.value)


def test_a_data_dir_that_cannot_hold_the_key_names_both_ways_out(monkeypatch, no_env_key):
    blocker = no_env_key / "file"
    blocker.write_text("")
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(blocker / "data"))

    with pytest.raises(ConfigError, match="MEDIAMAN_SECRET_KEY"):
        load_config()


_OTHER_KEY = "fedcba9876543210" * 4


def test_an_env_key_unlike_the_key_file_warns_without_showing_either(
    monkeypatch, no_env_key, caplog
):
    (no_env_key / "secret.key").write_text(_OTHER_KEY + "\n")
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)

    with caplog.at_level("WARNING", logger="mediaman.config"):
        assert load_config().secret_key == _GOOD_KEY

    warned = [r.getMessage() for r in caplog.records if "secret.key" in r.getMessage()]
    assert len(warned) == 1
    assert _GOOD_KEY not in warned[0]
    assert _OTHER_KEY not in warned[0]


def test_an_env_key_that_matches_the_key_file_says_nothing(monkeypatch, no_env_key, caplog):
    (no_env_key / "secret.key").write_text(_GOOD_KEY + "\n")
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)

    with caplog.at_level("WARNING", logger="mediaman.config"):
        load_config()

    assert not [r for r in caplog.records if "secret.key" in r.getMessage()]


def _no_hard_links(*_args):
    raise PermissionError(1, "Operation not permitted")


def test_a_data_dir_without_hard_links_still_gets_a_private_key(monkeypatch, no_env_key):
    monkeypatch.setattr(os, "link", _no_hard_links)

    cfg = load_config()

    key_file = no_env_key / "secret.key"
    assert key_file.read_text().strip() == cfg.secret_key
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
    assert [p.name for p in no_env_key.iterdir()] == ["secret.key"]


def test_without_hard_links_a_start_that_loses_the_race_takes_the_winners_key(
    monkeypatch, no_env_key
):
    def other_start_wins(*_args):
        (no_env_key / "secret.key").write_text(_OTHER_KEY + "\n")
        _no_hard_links()

    monkeypatch.setattr(os, "link", other_start_wins)

    assert load_config().secret_key == _OTHER_KEY
    assert (no_env_key / "secret.key").read_text().strip() == _OTHER_KEY


def _empty_key_file(data_dir, age_seconds: float):
    key_file = data_dir / "secret.key"
    key_file.write_bytes(b"")
    then = time.time() - age_seconds
    os.utime(key_file, (then, then))
    return key_file


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr("mediaman.config.time.sleep", lambda _s: None)


def test_an_empty_key_file_left_by_a_killed_first_start_is_replaced(no_env_key, no_waiting):
    key_file = _empty_key_file(no_env_key, age_seconds=60)

    cfg = load_config()

    assert key_file.read_text().strip() == cfg.secret_key
    assert len(cfg.secret_key) == 64


def test_an_empty_key_file_beside_a_database_still_refuses_to_start(no_env_key, no_waiting):
    key_file = _empty_key_file(no_env_key, age_seconds=60)
    (no_env_key / "mediaman.db").write_bytes(b"")

    with pytest.raises(ConfigError, match="empty"):
        load_config()

    assert key_file.read_bytes() == b""


def test_a_key_file_another_start_is_still_writing_is_waited_for(monkeypatch, no_env_key):
    key_file = _empty_key_file(no_env_key, age_seconds=0)

    def other_start_writes(_seconds):
        key_file.write_text(_OTHER_KEY + "\n")

    monkeypatch.setattr("mediaman.config.time.sleep", other_start_writes)

    assert load_config().secret_key == _OTHER_KEY


@pytest.mark.parametrize(("mode", "warned"), [(0o600, False), (0o640, True), (0o604, True)])
def test_a_key_file_others_can_read_is_warned_about_once(no_env_key, caplog, mode, warned):
    key_file = no_env_key / "secret.key"
    key_file.write_text(_GOOD_KEY + "\n")
    key_file.chmod(mode)

    with caplog.at_level("WARNING", logger="mediaman.config"):
        assert load_config().secret_key == _GOOD_KEY

    hits = [r.getMessage() for r in caplog.records if "chmod 600" in r.getMessage()]
    assert len(hits) == (1 if warned else 0)
    assert not warned or str(key_file) in hits[0]
    assert stat.S_IMODE(os.stat(key_file).st_mode) == mode
