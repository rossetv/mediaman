"""Tests for the secret key mediaman makes for itself on a first start."""

from __future__ import annotations

import os
import stat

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
