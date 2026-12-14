"""Tests for bootstrap configuration."""

from __future__ import annotations

import os
import secrets

import pytest

from mediaman.config import _SECRET_KEY_FILE_MAX_BYTES, ConfigError, load_config

_GOOD_KEY = "0123456789abcdef" * 4  # 64 hex chars, 16 unique — passes entropy check


class TestLoadConfig:
    def test_loads_secret_key_from_env(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", "/tmp/test")
        cfg = load_config()
        assert cfg.secret_key == _GOOD_KEY

    def test_loads_port_with_default(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        cfg = load_config()
        assert cfg.port == 8282

    def test_loads_port_from_env(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_PORT", "9090")
        cfg = load_config()
        assert cfg.port == 9090

    def test_loads_data_dir_with_default(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        cfg = load_config()
        assert cfg.data_dir == "/data"

    def test_raises_without_secret_key(self, monkeypatch, tmp_path):
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY", raising=False)
        # An existing database with no key file is an install that lost its key.
        (tmp_path / "mediaman.db").touch()
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        with pytest.raises(ConfigError, match="MEDIAMAN_SECRET_KEY_FILE must be set"):
            load_config()

    def test_rejects_short_secret_key(self, monkeypatch):
        """A too-short secret is rejected for insufficient entropy."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "too-short")
        with pytest.raises(ConfigError):
            load_config()

    def test_rejects_low_entropy_32_char_key(self, monkeypatch):
        """A 32-char single-character string is trivially weak and must be rejected."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "a" * 32)
        with pytest.raises(ConfigError, match="weak"):
            load_config()

    def test_accepts_strong_hex_key(self, monkeypatch):
        """A 64-char hex key (from secrets.token_hex(32)) is accepted."""
        key = secrets.token_hex(32)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", key)
        cfg = load_config()
        assert cfg.secret_key == key

    def test_accepts_strong_urlsafe_key(self, monkeypatch):
        """A URL-safe base64 key (from secrets.token_urlsafe(32)) is accepted."""
        key = secrets.token_urlsafe(32)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", key)
        cfg = load_config()
        assert cfg.secret_key == key

    def test_config_has_no_delete_roots_field(self, monkeypatch):
        """Config carries no delete_roots.

        ``MEDIAMAN_DELETE_ROOTS`` is read at the deletion call site
        (scanner.repository) so the env var is the single source of
        truth. A stale Config field would imply two sources and risk
        them drifting apart.
        """
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        cfg = load_config()
        assert not hasattr(cfg, "delete_roots")

    def test_port_value_error_chained_with_from_exc(self, monkeypatch):
        """ConfigError raised on bad port is chained."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_PORT", "not-a-port")
        with pytest.raises(ConfigError) as excinfo:
            load_config()
        assert excinfo.value.__cause__ is not None
        assert isinstance(excinfo.value.__cause__, ValueError)

    def test_rejects_trivial_repetition(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "a" * 64)
        with pytest.raises(ConfigError, match="weak"):
            load_config()

    def test_rejects_mediaman_string(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "mediamanmediamanmediamanmediaman")
        with pytest.raises(ConfigError, match="weak"):
            load_config()

    def test_accepts_hex_key(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", secrets.token_hex(32))
        cfg = load_config()
        assert cfg.secret_key


class TestPatternedSecretKey:
    """A key that passes the bar but follows a pattern is warned of, never refused."""

    @pytest.mark.parametrize(
        "key",
        [
            "0123456789" * 7,
            "0123456789abcdef" * 4,
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
            "3141592653589793238462643383279502884197169399375105820974944592",
        ],
    )
    def test_a_patterned_key_starts_with_a_warning(self, monkeypatch, caplog, key):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", key)
        with caplog.at_level("WARNING", logger="mediaman.config"):
            cfg = load_config()
        assert cfg.secret_key == key
        assert any("pattern" in r.getMessage() for r in caplog.records)

    def test_a_random_key_starts_without_a_warning(self, monkeypatch, caplog):
        monkeypatch.setenv(
            "MEDIAMAN_SECRET_KEY",
            "9f1c4e7a2b8d3f60c5e1a947d2b6f8031e7c5a9d4b2f6e8a0c3d7b1f5e9a2c48",
        )
        with caplog.at_level("WARNING", logger="mediaman.config"):
            load_config()
        assert not caplog.records


class TestSecretKeyFile:
    """``MEDIAMAN_SECRET_KEY_FILE`` reads the key from a file, as Docker secrets mount it."""

    @pytest.fixture(autouse=True)
    def _no_env_key(self, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY", raising=False)

    def _key_file(self, tmp_path, content: str | bytes):
        path = tmp_path / "mediaman_secret_key"
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
        return path

    def test_reads_key_from_file(self, monkeypatch, tmp_path):
        key = secrets.token_hex(32)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, key)))
        assert load_config().secret_key == key

    def test_strips_trailing_newline_and_whitespace(self, monkeypatch, tmp_path):
        """``openssl rand -hex 32 > file`` leaves a newline; it is not part of the key."""
        key = secrets.token_urlsafe(32)
        path = self._key_file(tmp_path, f"  {key}\r\n\n")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(path))
        assert load_config().secret_key == key

    def test_follows_a_symlink(self, monkeypatch, tmp_path):
        """Kubernetes mounts a secret as a symlink to the real file."""
        target = self._key_file(tmp_path, _GOOD_KEY)
        link = tmp_path / "link"
        link.symlink_to(target)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(link))
        assert load_config().secret_key == _GOOD_KEY

    def test_both_set_is_refused(self, monkeypatch, tmp_path):
        """Neither one is guessed to win: the start stops."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, _GOOD_KEY)))
        with pytest.raises(ConfigError, match="both set"):
            load_config()

    def test_empty_env_key_counts_as_unset(self, monkeypatch, tmp_path):
        """docker-compose.yml passes ``MEDIAMAN_SECRET_KEY=`` blank when only the file is used."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, _GOOD_KEY)))
        assert load_config().secret_key == _GOOD_KEY

    def test_missing_file_names_the_path(self, monkeypatch, tmp_path):
        path = tmp_path / "absent"
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(path))
        with pytest.raises(ConfigError, match="cannot be read") as excinfo:
            load_config()
        assert str(path) in str(excinfo.value)

    def test_directory_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(tmp_path))
        with pytest.raises(ConfigError, match="not a regular file"):
            load_config()

    def test_device_is_refused_without_reading(self, monkeypatch):
        """A path pointed at ``/dev/zero`` must not stream zeroes into memory."""
        if not os.path.exists("/dev/zero"):
            pytest.skip("no /dev/zero on this platform")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", "/dev/zero")
        with pytest.raises(ConfigError, match="not a regular file"):
            load_config()

    def test_fifo_is_refused_without_blocking(self, monkeypatch, tmp_path):
        """A FIFO with no writer would block a plain ``open`` for ever."""
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs on this platform")
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(fifo))
        with pytest.raises(ConfigError, match="not a regular file"):
            load_config()

    @pytest.mark.parametrize("content", ["", "\n", "  \n\t\n"])
    def test_empty_file_is_refused(self, monkeypatch, tmp_path, content):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, content)))
        with pytest.raises(ConfigError, match="is empty"):
            load_config()

    def test_weak_key_in_file_is_refused_without_echoing_it(self, monkeypatch, tmp_path):
        weak = "mediaman-weak-key-do-not-print"
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, weak)))
        with pytest.raises(ConfigError, match="weak") as excinfo:
            load_config()
        assert "MEDIAMAN_SECRET_KEY_FILE" in str(excinfo.value)
        assert weak not in str(excinfo.value)

    def test_oversize_file_is_refused(self, monkeypatch, tmp_path):
        content = _GOOD_KEY + "\n" + "x" * _SECRET_KEY_FILE_MAX_BYTES
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, content)))
        with pytest.raises(ConfigError, match="larger than") as excinfo:
            load_config()
        assert _GOOD_KEY not in str(excinfo.value)

    def test_file_at_the_cap_is_read(self, monkeypatch, tmp_path):
        """The cap is inclusive: padding up to it does not stop the start."""
        content = _GOOD_KEY + "\n" * (_SECRET_KEY_FILE_MAX_BYTES - len(_GOOD_KEY))
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, content)))
        assert load_config().secret_key == _GOOD_KEY

    def test_non_utf8_file_is_refused_without_the_bytes(self, monkeypatch, tmp_path):
        """The decode error carries the raw bytes, so it must be neither cause nor context."""
        path = self._key_file(tmp_path, b"\xff\xfe" + _GOOD_KEY.encode())
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(path))
        with pytest.raises(ConfigError, match="not UTF-8") as excinfo:
            load_config()
        assert excinfo.value.__cause__ is None
        assert excinfo.value.__context__ is None

    def test_unreadable_file_is_refused(self, monkeypatch, tmp_path):
        if os.geteuid() == 0:
            pytest.skip("root reads a file whatever its mode")
        path = self._key_file(tmp_path, _GOOD_KEY)
        path.chmod(0)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_FILE", str(path))
        with pytest.raises(ConfigError, match="cannot be read") as excinfo:
            load_config()
        assert _GOOD_KEY not in str(excinfo.value)


_WIDE = ["0.0.0.0/1", "1.0.0.0/7", "::/1", "::/6", "::ffff:0:0/97", "10.0.0.0/8,128.0.0.0/1"]
_NARROW = ["10.0.0.0/8", "192.168.0.0/16", "fd00::/8", "10.0.0.5", "::1", "10.0.0.0/8, 172.16.0.1"]


class TestTrustedProxyWidth:
    @pytest.mark.parametrize("value", _WIDE)
    def test_too_wide_range_is_refused(self, monkeypatch, value):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", value)
        with pytest.raises(ConfigError, match="too wide"):
            load_config()

    @pytest.mark.parametrize("value", _NARROW)
    def test_reasonable_range_is_accepted(self, monkeypatch, value):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", value)
        assert load_config().trusted_proxies == value

    @pytest.mark.parametrize("value", ["*", "0.0.0.0/0", "::/0"])
    def test_catch_all_is_left_to_the_startup_validator(self, monkeypatch, value):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", value)
        assert load_config().trusted_proxies == value


_OTHER_GOOD_KEY = "fedcba9876543210" * 4


class TestPreviousSecretKey:
    def test_unset_means_no_rotation(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY_PREVIOUS", raising=False)
        assert load_config().secret_key_previous is None

    def test_empty_counts_as_unset(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", "")
        assert load_config().secret_key_previous is None

    def test_loads_a_strong_previous_key(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", _OTHER_GOOD_KEY)
        cfg = load_config()
        assert cfg.secret_key == _GOOD_KEY
        assert cfg.secret_key_previous == _OTHER_GOOD_KEY

    def test_rejects_a_previous_key_equal_to_the_current_one(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", _GOOD_KEY)
        with pytest.raises(ConfigError, match="MEDIAMAN_SECRET_KEY_PREVIOUS is the same"):
            load_config()

    @pytest.mark.parametrize("weak", ["too-short", "a" * 64, "deadbeef" * 8])
    def test_rejects_a_weak_previous_key_and_names_it(self, monkeypatch, weak):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", weak)
        with pytest.raises(ConfigError, match="MEDIAMAN_SECRET_KEY_PREVIOUS looks weak") as exc:
            load_config()
        assert weak not in str(exc.value)

    def test_the_current_key_is_checked_first(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "a" * 64)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", _OTHER_GOOD_KEY)
        with pytest.raises(ConfigError, match="^MEDIAMAN_SECRET_KEY looks weak"):
            load_config()

    def test_neither_key_is_in_repr(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", _OTHER_GOOD_KEY)
        shown = repr(load_config())
        assert _GOOD_KEY not in shown
        assert _OTHER_GOOD_KEY not in shown


class TestPreviousSecretKeyFile:
    """``MEDIAMAN_SECRET_KEY_PREVIOUS_FILE`` reads the old key from a file, by the same rules."""

    def _key_file(self, tmp_path, content: str, name: str = "old_key"):
        path = tmp_path / name
        path.write_text(content)
        return path

    def test_reads_previous_key_from_file(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        path = self._key_file(tmp_path, _OTHER_GOOD_KEY + "\n")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        assert load_config().secret_key_previous == _OTHER_GOOD_KEY

    def test_both_keys_from_files(self, monkeypatch, tmp_path):
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY", raising=False)
        monkeypatch.setenv(
            "MEDIAMAN_SECRET_KEY_FILE", str(self._key_file(tmp_path, _GOOD_KEY, "new_key"))
        )
        monkeypatch.setenv(
            "MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(self._key_file(tmp_path, _OTHER_GOOD_KEY))
        )
        cfg = load_config()
        assert (cfg.secret_key, cfg.secret_key_previous) == (_GOOD_KEY, _OTHER_GOOD_KEY)

    def test_both_set_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", _OTHER_GOOD_KEY)
        path = self._key_file(tmp_path, _OTHER_GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        with pytest.raises(
            ConfigError,
            match="MEDIAMAN_SECRET_KEY_PREVIOUS and MEDIAMAN_SECRET_KEY_PREVIOUS_FILE are both set",
        ):
            load_config()

    def test_empty_env_previous_counts_as_unset(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS", "")
        path = self._key_file(tmp_path, _OTHER_GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        assert load_config().secret_key_previous == _OTHER_GOOD_KEY

    def test_empty_file_variable_counts_as_unset(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", "")
        assert load_config().secret_key_previous is None

    def test_equal_to_the_current_key_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        path = self._key_file(tmp_path, _GOOD_KEY)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        with pytest.raises(ConfigError, match="MEDIAMAN_SECRET_KEY_PREVIOUS_FILE is the same"):
            load_config()

    def test_weak_key_names_the_path_not_the_key(self, monkeypatch, tmp_path):
        weak = "mediaman-weak-old-key-do-not-print"
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        path = self._key_file(tmp_path, weak)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        with pytest.raises(
            ConfigError, match="MEDIAMAN_SECRET_KEY_PREVIOUS_FILE .* looks weak"
        ) as exc:
            load_config()
        assert str(path) in str(exc.value)
        assert weak not in str(exc.value)

    def test_unreadable_file_names_the_path_not_the_key(self, monkeypatch, tmp_path):
        if os.geteuid() == 0:
            pytest.skip("root reads a file whatever its mode")
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _GOOD_KEY)
        path = self._key_file(tmp_path, _OTHER_GOOD_KEY)
        path.chmod(0)
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY_PREVIOUS_FILE", str(path))
        with pytest.raises(
            ConfigError, match="^MEDIAMAN_SECRET_KEY_PREVIOUS_FILE .* cannot be read"
        ) as exc:
            load_config()
        assert str(path) in str(exc.value)
        assert _OTHER_GOOD_KEY not in str(exc.value)
