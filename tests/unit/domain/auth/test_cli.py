from __future__ import annotations

import io
import sys

import pytest

from mediaman.domain.auth import cli as cli_mod
from mediaman.domain.auth.login_lockout import login_ip_key, reauth_key, record_failure
from mediaman.domain.auth.password_hash import authenticate, create_user
from mediaman.domain.auth.session_store import create_session, stage_of
from mediaman.domain.auth.sign_in_policy import after_password, proof_needed
from mediaman.platform.db import init_db
from mediaman.shared.settings_reader import get_string_setting


def _enable_config(monkeypatch, tmp_path):
    """Set the env vars load_config() needs to succeed."""
    # 64 hex chars, 16 unique — passes the entropy check.
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "0123456789abcdef" * 4)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))


class TestCreateUserCli:
    """Verify the create-user CLI matches the README's "no flags" example."""

    def test_username_optional_prompts_interactively(self, monkeypatch, tmp_path, capsys):
        """``mediaman-create-user`` with no flags must prompt."""
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user"])
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

        # Replace stdin so input() returns the username.
        monkeypatch.setattr("builtins.input", lambda *_a, **_kw: "alice")
        # Replace getpass for the password.
        monkeypatch.setattr(
            cli_mod.getpass, "getpass", lambda *_a, **_kw: "Correct-Horse-Battery-9!"
        )

        # Stub the actual user creation so we don't write a real DB row;
        # the test is about argparse + prompt wiring, not the auth path.
        recorded = {}

        def fake_create_user(conn, username, password, **_):
            recorded["username"] = username
            recorded["password"] = password

        monkeypatch.setattr(cli_mod, "create_user", fake_create_user)

        cli_mod.create_user_cli()

        assert recorded["username"] == "alice"
        assert recorded["password"] == "Correct-Horse-Battery-9!"
        out = capsys.readouterr().out
        assert "alice" in out

    def test_empty_interactive_username_after_three_attempts_aborts(self, monkeypatch, tmp_path):
        """Three blank username inputs in a row exit non-zero."""
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user"])
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda *_a, **_kw: "")
        monkeypatch.setattr(cli_mod.getpass, "getpass", lambda *_a, **_kw: "x")

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()
        assert excinfo.value.code == 1

    def test_no_terminal_exits_one_line_naming_the_non_interactive_flags(
        self, monkeypatch, tmp_path, capsys
    ):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user"])
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # closed stdin: input() hits EOF

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()

        assert excinfo.value.code == 1
        err = capsys.readouterr().err.strip()
        assert len(err.splitlines()) == 1
        assert "--username" in err and "--password-stdin" in err

    def test_closed_stdin_counts_as_no_terminal(self, monkeypatch, tmp_path, capsys):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user"])
        monkeypatch.setattr(sys, "stdin", None)

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()

        assert excinfo.value.code == 1
        assert "--password-stdin" in capsys.readouterr().err

    def test_ctrl_d_at_the_password_prompt_exits_the_same_way(self, monkeypatch, tmp_path, capsys):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user", "--username", "bob"])
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

        def eof(*_a, **_kw):
            raise EOFError

        monkeypatch.setattr(cli_mod.getpass, "getpass", eof)

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()

        assert excinfo.value.code == 1
        assert "--password-stdin" in capsys.readouterr().err

    def test_no_terminal_prints_nothing_before_the_error(self, monkeypatch, tmp_path, capsys):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user"])
        monkeypatch.setattr(sys, "stdin", io.StringIO("alice\nCorrect-Horse-Battery-9!\n"))

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()

        assert excinfo.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert len(captured.err.strip().splitlines()) == 1

    def test_no_terminal_for_the_password_prompt_prints_no_getpass_warning(
        self, monkeypatch, tmp_path, capsys
    ):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-create-user", "--username", "bob"])
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()

        assert excinfo.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert len(captured.err.strip().splitlines()) == 1
        assert "--password-stdin" in captured.err

    def test_password_stdin_reads_one_line(self, monkeypatch, tmp_path):
        """``--password-stdin`` consumes a single line from stdin."""
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            ["mediaman-create-user", "--username", "bob", "--password-stdin"],
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO("Correct-Horse-Battery-9!\n"))

        recorded = {}

        def fake_create_user(conn, username, password, **_):
            recorded["username"] = username
            recorded["password"] = password

        monkeypatch.setattr(cli_mod, "create_user", fake_create_user)

        cli_mod.create_user_cli()

        assert recorded["username"] == "bob"
        assert recorded["password"] == "Correct-Horse-Battery-9!"

    def test_password_and_password_stdin_are_mutually_exclusive(self, monkeypatch, tmp_path):
        """Setting both flags is a hard error — neither option should win."""
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "mediaman-create-user",
                "--username",
                "carol",
                "--password",
                "x",
                "--password-stdin",
            ],
        )

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()
        assert excinfo.value.code == 2

    def test_duplicate_username_exits_cleanly_without_traceback(
        self, monkeypatch, tmp_path, capsys
    ):
        """Creating an existing user must exit(1) with a clean message.

        ``create_user`` raises ``UserExistsError`` (an ``Exception``
        subclass, not ``ValueError``) on a duplicate, so the CLI must
        catch it explicitly — otherwise the operator gets a raw
        traceback instead of "Error: User 'x' already exists".
        """
        from mediaman.domain.auth.password_hash import UserExistsError

        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "mediaman-create-user",
                "--username",
                "alice",
                "--password",
                "Correct-Horse-Battery-9!",
            ],
        )

        def fake_create_user(conn, username, password, **_):
            raise UserExistsError(f"User '{username}' already exists")

        monkeypatch.setattr(cli_mod, "create_user", fake_create_user)

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "already exists" in err

    def test_config_error_exits_cleanly(self, monkeypatch, tmp_path, capsys):
        """A missing MEDIAMAN_SECRET_KEY prints an actionable error."""
        # Deliberately do NOT call _enable_config — load_config() will raise.
        monkeypatch.delenv("MEDIAMAN_SECRET_KEY", raising=False)
        # An existing database with no key file is an install that lost its key.
        (tmp_path / "mediaman.db").touch()
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "mediaman-create-user",
                "--username",
                "dave",
                "--password",
                "Correct-Horse-Battery-9!",
            ],
        )

        with pytest.raises(SystemExit) as excinfo:
            cli_mod.create_user_cli()
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "configuration is invalid" in err


class TestUnlockUserCli:
    """``mediaman-unlock-user <name>`` clears a login lockout without a prompt."""

    def _run(self, monkeypatch, tmp_path, *argv):
        _enable_config(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "argv", ["mediaman-unlock-user", *argv])
        cli_mod.unlock_user_cli()

    @staticmethod
    def _db(tmp_path):
        return init_db(str(tmp_path / "mediaman.db"))

    def test_locked_user_is_unlocked_and_can_log_in_again(self, monkeypatch, tmp_path, capsys):
        conn = self._db(tmp_path)
        create_user(conn, "alice", "correct-password-123", enforce_policy=False)
        for ip in ("203.0.113.7", "198.51.100.4"):
            for _ in range(15):
                assert authenticate(conn, "alice", "wrong-password", client_ip=ip) is False
            assert authenticate(conn, "alice", "correct-password-123", client_ip=ip) is False
        conn.close()

        self._run(monkeypatch, tmp_path, "alice")

        assert "alice" in capsys.readouterr().out
        conn = self._db(tmp_path)
        assert authenticate(conn, "alice", "correct-password-123", client_ip="203.0.113.7") is True
        assert authenticate(conn, "alice", "correct-password-123", client_ip="198.51.100.4") is True
        audit = conn.execute(
            "SELECT 1 FROM audit_log WHERE action = 'sec:user.unlocked'"
        ).fetchone()
        assert audit is not None
        conn.close()

    def test_unknown_user_exits_non_zero_and_changes_nothing(self, monkeypatch, tmp_path, capsys):
        conn = self._db(tmp_path)
        create_user(conn, "alice", "correct-password-123", enforce_policy=False)
        for _ in range(5):
            authenticate(conn, "alice", "wrong-password", client_ip="203.0.113.7")
        before = conn.execute("SELECT * FROM login_failures").fetchall()
        audits = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        conn.close()

        with pytest.raises(SystemExit) as excinfo:
            self._run(monkeypatch, tmp_path, "nobody")

        assert excinfo.value.code == 1
        assert "nobody" in capsys.readouterr().err
        conn = self._db(tmp_path)
        assert conn.execute("SELECT * FROM login_failures").fetchall() == before
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == audits
        conn.close()

    def test_user_who_is_not_locked_exits_zero_and_says_so(self, monkeypatch, tmp_path, capsys):
        conn = self._db(tmp_path)
        create_user(conn, "alice", "correct-password-123", enforce_policy=False)
        conn.close()

        self._run(monkeypatch, tmp_path, "alice")  # returns, no SystemExit

        assert "not locked" in capsys.readouterr().out

    def test_failures_without_a_lock_are_reported_as_such(self, monkeypatch, tmp_path, capsys):
        conn = self._db(tmp_path)
        create_user(conn, "alice", "correct-password-123", enforce_policy=False)
        for _ in range(2):
            authenticate(conn, "alice", "wrong-password", client_ip="203.0.113.7")
        conn.close()

        self._run(monkeypatch, tmp_path, "alice")

        out = capsys.readouterr().out
        assert "was not locked" in out
        assert "Cleared the login lockout" not in out
        conn = self._db(tmp_path)
        assert conn.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0] == 0
        conn.close()

    def test_locked_user_is_reported_as_a_cleared_lockout(self, monkeypatch, tmp_path, capsys):
        conn = self._db(tmp_path)
        create_user(conn, "alice", "correct-password-123", enforce_policy=False)
        for _ in range(5):
            authenticate(conn, "alice", "wrong-password", client_ip="203.0.113.7")
        conn.close()

        self._run(monkeypatch, tmp_path, "alice")

        assert "Cleared the login lockout" in capsys.readouterr().out


class TestOldDatabaseRefusal:
    """A database older than the supported schema is refused cleanly by both CLIs."""

    def _old_db(self, monkeypatch, tmp_path):
        import sqlite3

        _enable_config(monkeypatch, tmp_path)
        path = tmp_path / "mediaman.db"
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version=35")
        conn.close()
        return path

    @pytest.mark.parametrize(
        ("argv", "entry"),
        [
            (
                [
                    "mediaman-create-user",
                    "--username",
                    "alice",
                    "--password",
                    "Correct-Horse-Battery-9!",
                ],
                "create_user_cli",
            ),
            (["mediaman-unlock-user", "alice"], "unlock_user_cli"),
        ],
    )
    def test_cli_prints_the_refusal_and_leaves_the_file_alone(
        self, monkeypatch, tmp_path, capsys, argv, entry
    ):
        path = self._old_db(monkeypatch, tmp_path)
        before = path.read_bytes()
        monkeypatch.setattr(sys, "argv", argv)

        with pytest.raises(SystemExit) as excinfo:
            getattr(cli_mod, entry)()

        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "schema version 35" in err
        assert "Traceback" not in err
        assert path.read_bytes() == before


class TestResetSignInCli:
    def _db(self, monkeypatch, tmp_path):
        _enable_config(monkeypatch, tmp_path)
        conn = init_db(str(tmp_path / "mediaman.db"))
        create_user(conn, "amy", "Correct-Horse-Battery-9!", enforce_policy=False)
        create_user(conn, "bob", "Correct-Horse-Battery-9!", enforce_policy=False)
        return conn

    def _run(self, monkeypatch, *args):
        monkeypatch.setattr(sys, "argv", ["mediaman-reset-sign-in", *args])
        cli_mod.reset_sign_in_cli()

    def _sign_in_everything(self, conn, username):
        user_id = conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", (username,)
        ).fetchone()["id"]
        later = "2999-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
            " created_at) VALUES (?, ?, ?, x'00', 'media.example.com', 'Phone', ?)",
            (f"p-{username}", user_id, username.encode(), later),
        )
        conn.execute(
            "INSERT INTO sign_in_security (user_id, codes_saved_at, totp_secret, totp_on_at)"
            " VALUES (?, ?, 'sealed-with-a-lost-key', ?)",
            (user_id, later, later),
        )
        conn.execute("INSERT INTO recovery_codes VALUES (?, x'01', NULL)", (user_id,))
        conn.execute(
            "INSERT INTO sign_in_steps (token_hash, user_id, kind, expires_at)"
            " VALUES (?, ?, 'code', ?)",
            (f"s-{username}", user_id, later),
        )
        conn.execute(
            "INSERT INTO auth_challenges (id_hash, challenge, purpose, user_id, expires_at)"
            " VALUES (?, x'00', 'register', ?, ?)",
            (f"c-{username}", user_id, later),
        )
        token = create_session(conn, username)
        conn.execute(
            "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (f"t-{username}", username, later, later),
        )
        conn.execute(
            "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at)"
            " VALUES (?, 'page', 'Lounge', ?, ?)",
            (user_id, f"tv-{username}", later),
        )
        conn.execute(
            "INSERT INTO mcp_connections (public_id, user_id, client_id, display_name,"
            " created_at, refresh_hash, refresh_expires) VALUES (?, ?, 'c', 'Claude', ?, ?, ?)",
            (f"m-{username}", user_id, later, f"r-{username}", later),
        )
        conn.commit()
        for key in (login_ip_key(username, "203.0.113.5"), reauth_key(username)):
            for _ in range(5):
                record_failure(conn, key)
        return token

    def _counts(self, conn):
        tables = (
            "passkeys",
            "sign_in_security",
            "recovery_codes",
            "sign_in_steps",
            "auth_challenges",
            "admin_sessions",
            "reauth_tickets",
            "login_failures",
            "tvs",
            "mcp_connections",
            "admin_users",
        )
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}

    def test_removes_the_ways_in_and_keeps_password_tvs_and_claude(
        self, monkeypatch, tmp_path, capsys
    ):
        conn = self._db(monkeypatch, tmp_path)
        self._sign_in_everything(conn, "amy")
        bobs_token = self._sign_in_everything(conn, "bob")
        # The key the server had when two-step was set up is gone.
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "fedcba9876543210" * 4)

        self._run(monkeypatch, "AMY")

        assert self._counts(conn) == {
            "passkeys": 1,
            "sign_in_security": 1,
            "recovery_codes": 1,
            "sign_in_steps": 1,
            "auth_challenges": 1,
            "admin_sessions": 1,
            "reauth_tickets": 1,
            "login_failures": 2,
            "tvs": 2,
            "mcp_connections": 2,
            "admin_users": 2,
        }
        assert stage_of(conn, bobs_token) == "full"
        assert authenticate(conn, "amy", "Correct-Horse-Battery-9!", client_ip="203.0.113.5")
        audit = conn.execute(
            "SELECT actor, detail FROM audit_log WHERE action = 'sec:user.sign_in_reset'"
        ).fetchone()
        assert audit["actor"] == "cli"
        assert "amy" in audit["detail"]
        assert "1 passkey" in capsys.readouterr().out

    def test_unknown_user_exits_1_and_changes_nothing(self, monkeypatch, tmp_path, capsys):
        conn = self._db(monkeypatch, tmp_path)
        self._sign_in_everything(conn, "amy")
        before = self._counts(conn)

        with pytest.raises(SystemExit) as excinfo:
            self._run(monkeypatch, "carol")

        assert excinfo.value.code == 1
        assert self._counts(conn) == before
        assert "carol" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "address",
        [
            "",
            "media.example.com",
            "ftp://media.example.com",
            "https://amy@media.example.com",
            "https://media.example.com:99999",
            "https://media.example.com\r\nX-Injected: 1",
            "https://media.example.com/" + "a" * 2048,
        ],
    )
    def test_a_refused_address_changes_nothing(self, monkeypatch, tmp_path, address):
        conn = self._db(monkeypatch, tmp_path)
        self._run(monkeypatch, "--web-address", "https://media.example.com")

        with pytest.raises(SystemExit) as excinfo:
            self._run(monkeypatch, "--web-address", address)

        assert excinfo.value.code == 1
        assert get_string_setting(conn, "base_url") == "https://media.example.com"

    def test_the_right_address_lets_the_passkey_be_asked_for_again(
        self, monkeypatch, tmp_path, capsys
    ):
        conn = self._db(monkeypatch, tmp_path)
        self._sign_in_everything(conn, "amy")
        self._run(monkeypatch, "--web-address", "https://wrong.example.com")
        assert after_password(conn, "amy") == "recovery"
        capsys.readouterr()

        self._run(monkeypatch, "--web-address", "https://media.example.com")

        assert after_password(conn, "amy") == "passkey"
        assert proof_needed(conn, "amy") == "passkey"
        assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1
        assert "1 of 2 admins" in capsys.readouterr().out
        audit = conn.execute(
            "SELECT actor, detail FROM audit_log WHERE action = 'sec:settings.write'"
        ).fetchone()
        assert audit["actor"] == "cli"
        assert "base_url" in audit["detail"]

    def test_no_web_address_clears_it_and_keeps_the_passkeys(self, monkeypatch, tmp_path):
        conn = self._db(monkeypatch, tmp_path)
        self._sign_in_everything(conn, "amy")
        self._run(monkeypatch, "--web-address", "https://media.example.com")

        self._run(monkeypatch, "--no-web-address")

        assert get_string_setting(conn, "base_url") == ""
        assert after_password(conn, "amy") == "recovery"
        assert proof_needed(conn, "amy") == "password"
        assert conn.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1
