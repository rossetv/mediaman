"""Tests for the generic ScrubFilter logging filter."""

from __future__ import annotations

import io
import logging
import logging.config
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mediaman.shared import scrub_filter
from mediaman.shared.scrub_filter import AccessLogFilter, ScrubFilter, install_root_filter


def _make_record(msg: str, args: tuple | None = None) -> logging.LogRecord:
    """Create a minimal LogRecord suitable for passing to ScrubFilter.filter."""
    record = logging.LogRecord(
        name="test",
        level=logging.DEBUG,
        pathname="",
        lineno=0,
        msg=msg,
        args=args,
        exc_info=None,
    )
    return record


# Prints how long AccessLogFilter takes on the request target it reads from stdin.
_TIME_REDACTION = """
import logging, sys, time
from mediaman.shared.scrub_filter import AccessLogFilter
record = logging.LogRecord("t", logging.INFO, "", 0, "%s", (sys.stdin.read(),), None)
start = time.perf_counter()
AccessLogFilter().filter(record)
print(time.perf_counter() - start)
"""
# Logging as a real start sets it up: ours, then uvicorn with no config, then the MCP server's build.
_LOG_AS_STARTED = """
import logging
import uvicorn
from mediaman.shared.scrub_filter import install_root_filter
from mediaman.web.mcp.build import build_app
install_root_filter(secrets=["tok-start-7e2a"])
uvicorn.Config(None, log_config=None, access_log=False)
build_app()
for name in ("mediaman.x", "apscheduler.scheduler", "somelib", "uvicorn.error"):
    logging.getLogger(name).info("note tok-start-7e2a")
    logging.getLogger(name).warning("alarm tok-start-7e2a")
"""
# The source tree this test imports, so the child process times the same code.
_SRC = str(Path(scrub_filter.__file__).parents[2])


class TestScrubFilterRedaction:
    def test_redacts_secret_in_message(self) -> None:
        f = ScrubFilter(secrets=["my-secret-token"])
        record = _make_record("GET http://example.com?token=my-secret-token")
        f.filter(record)
        assert "my-secret-token" not in record.msg
        assert "***REDACTED***" in record.msg

    def test_redacts_secret_in_args(self) -> None:
        f = ScrubFilter(secrets=["s3kr3t"])
        record = _make_record("Request URL: %s", args=("https://api.example.com?key=s3kr3t",))
        f.filter(record)
        assert isinstance(record.args, tuple)
        assert "s3kr3t" not in record.args[0]
        assert "***REDACTED***" in record.args[0]

    def test_redacts_multiple_secrets(self) -> None:
        f = ScrubFilter(secrets=["alpha", "beta"])
        record = _make_record("alpha and beta both present")
        f.filter(record)
        assert "alpha" not in record.msg
        assert "beta" not in record.msg
        assert record.msg.count("***REDACTED***") == 2

    def test_custom_replacement(self) -> None:
        f = ScrubFilter(secrets=["hunter2"], replacement="<hidden>")
        record = _make_record("password=hunter2")
        f.filter(record)
        assert "hunter2" not in record.msg
        assert "<hidden>" in record.msg

    def test_non_string_args_untouched(self) -> None:
        f = ScrubFilter(secrets=["secret"])
        record = _make_record("count=%d", args=(42,))
        f.filter(record)
        assert record.args == (42,)

    def test_returns_true_always(self) -> None:
        f = ScrubFilter(secrets=["x"])
        record = _make_record("no secrets here")
        assert f.filter(record) is True

    def test_returns_true_even_when_message_is_not_str(self) -> None:
        f = ScrubFilter(secrets=["x"])
        record = _make_record("placeholder")
        record.msg = 12345  # type: ignore[assignment]  # simulate non-str msg
        assert f.filter(record) is True

    def test_empty_secret_ignored(self) -> None:
        """An empty string secret must not be applied (would redact everything)."""
        f = ScrubFilter(secrets=["", "real-secret"])
        assert "" not in f._secrets
        record = _make_record("hello real-secret world")
        f.filter(record)
        assert "real-secret" not in record.msg

    def test_dict_args_scrubbed(self) -> None:
        """Dict-style args (used by some formatters) are also scrubbed."""
        f = ScrubFilter(secrets=["topsecret"])
        # LogRecord.__init__ chokes on a dict passed as args via the constructor
        # on Python 3.13+, so build the record first and patch args afterwards.
        record = _make_record("%(url)s")
        record.args = {"url": "http://x.com?k=topsecret"}  # type: ignore[assignment]
        f.filter(record)
        assert isinstance(record.args, dict)
        assert "topsecret" not in record.args["url"]


class TestScrubFilterAttach:
    @pytest.fixture(autouse=True)
    def _clear_logger_filters(self):
        """Ensure the test logger starts with no filters."""
        logger = logging.getLogger("test.scrub_attach")
        logger.filters.clear()

    def test_attach_adds_filter(self) -> None:
        ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        logger = logging.getLogger("test.scrub_attach")
        assert any(isinstance(f, ScrubFilter) for f in logger.filters)

    def test_attach_is_idempotent(self) -> None:
        """Calling attach twice with the same secrets must not double-stack."""
        ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        logger = logging.getLogger("test.scrub_attach")
        scrub_filters = [f for f in logger.filters if isinstance(f, ScrubFilter)]
        assert len(scrub_filters) == 1

    def test_attach_different_secrets_adds_new_filter(self) -> None:
        """Two attach calls with different secrets each add their own filter."""
        ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        ScrubFilter.attach("test.scrub_attach", secrets=["xyz"])
        logger = logging.getLogger("test.scrub_attach")
        scrub_filters = [f for f in logger.filters if isinstance(f, ScrubFilter)]
        assert len(scrub_filters) == 2

    def test_attach_returns_scrub_filter_instance(self) -> None:
        f = ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        assert isinstance(f, ScrubFilter)

    def test_attach_second_call_returns_existing_instance(self) -> None:
        first = ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        second = ScrubFilter.attach("test.scrub_attach", secrets=["abc"])
        assert first is second

    def test_attach_empty_secret_guard(self) -> None:
        """Empty strings passed as secrets must be silently dropped."""
        f = ScrubFilter.attach("test.scrub_attach", secrets=["", "real"])
        assert "" not in f._secrets
        assert "real" in f._secrets

    @pytest.mark.parametrize("logger_name", ["mediaman", "urllib3.connectionpool"])
    def test_attach_target_loggers(self, logger_name: str) -> None:
        """attach works on the same loggers used in production."""
        target = logging.getLogger(logger_name)
        before = len(target.filters)
        ScrubFilter.attach(logger_name, secrets=["dummy-secret-xyz"])
        after = len(target.filters)
        assert after >= before + 1 or any(
            isinstance(f, ScrubFilter) and "dummy-secret-xyz" in f._secrets for f in target.filters
        )
        # Cleanup — remove any filter we added so other tests aren't affected.
        target.filters = [
            f
            for f in target.filters
            if not (isinstance(f, ScrubFilter) and "dummy-secret-xyz" in f._secrets)
        ]


class TestScrubFilterExceptionSwallow:
    def test_filter_returns_true_on_scrub_error(self) -> None:
        """filter() must return True even when _scrub raises internally."""
        f = ScrubFilter(secrets=["secret"])
        record = _make_record("placeholder")
        # Patch _scrub to raise to simulate an unexpected scrub failure.
        original_scrub = f._scrub

        def _boom(text: str) -> str:
            raise RuntimeError("simulated scrub failure")

        f._scrub = _boom  # type: ignore[method-assign]
        result = f.filter(record)
        assert result is True
        f._scrub = original_scrub  # type: ignore[method-assign]

    def test_unexpected_exception_propagates_outside_filter(self) -> None:
        """Exceptions raised OUTSIDE filter() (e.g. in register_secret) propagate normally."""
        f = ScrubFilter(secrets=["x"])
        # register_secret with a valid string must not raise.
        f.register_secret("new-secret")
        assert "new-secret" in f._secrets


class TestScrubFilterThreadSafety:
    def test_concurrent_register_secret_no_duplicates(self) -> None:
        """Concurrent register_secret calls must not produce duplicate entries."""
        f = ScrubFilter(secrets=[])
        errors: list[Exception] = []
        barrier = threading.Barrier(20)

        def _register() -> None:
            try:
                barrier.wait()
                f.register_secret("shared-secret")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_register) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert f._secrets.count("shared-secret") == 1

    def test_a_line_logged_while_the_same_thread_holds_the_lock_comes_through(self) -> None:
        # As from a destructor the garbage collector runs in the middle of another line.
        scrub = ScrubFilter(secrets=["made-up-secret"])
        record = _make_record("made-up-secret")

        def log_inside() -> None:
            with scrub._lock:
                scrub.filter(record)

        thread = threading.Thread(target=log_inside, daemon=True)
        thread.start()
        thread.join(timeout=5)

        assert not thread.is_alive()
        assert record.msg == "***REDACTED***"

    def test_concurrent_filter_and_register_no_crash(self) -> None:
        """Concurrent filter() and register_secret() must not raise or corrupt state."""
        f = ScrubFilter(secrets=["initial"])
        errors: list[Exception] = []
        stop = threading.Event()

        def _filter_loop() -> None:
            try:
                while not stop.is_set():
                    record = _make_record("message with initial secret")
                    f.filter(record)
            except Exception as exc:
                errors.append(exc)

        def _register_loop() -> None:
            try:
                for i in range(50):
                    f.register_secret(f"secret-{i}")
            except Exception as exc:
                errors.append(exc)

        reader = threading.Thread(target=_filter_loop)
        writer = threading.Thread(target=_register_loop)
        reader.start()
        writer.start()
        writer.join()
        stop.set()
        reader.join()

        assert not errors


class TestInstalledRootFilter:
    """Records logged through the ``mediaman`` logger as the app configures it."""

    SECRET = "tok-installed-filter-9f3a"

    def test_secret_in_message_is_scrubbed_on_stderr(self, capsys) -> None:
        install_root_filter(secrets=[self.SECRET])
        logging.getLogger("mediaman.scrubtest").info(f"token is {self.SECRET}")
        err = capsys.readouterr().err
        assert "token is ***REDACTED***" in err
        assert self.SECRET not in err

    def test_secret_in_exception_arg_is_scrubbed_on_stderr(self, capsys) -> None:
        install_root_filter(secrets=[self.SECRET])
        exc = RuntimeError(f"401 for key={self.SECRET}")
        logging.getLogger("mediaman.scrubtest").warning("call failed: %s", exc)
        err = capsys.readouterr().err
        assert "call failed: 401 for key=***REDACTED***" in err
        assert self.SECRET not in err

    def test_secret_in_traceback_is_scrubbed_on_stderr(self, capsys) -> None:
        install_root_filter(secrets=[self.SECRET])
        try:
            raise ValueError(f"bad token {self.SECRET}")
        except ValueError:
            logging.getLogger("mediaman.scrubtest").exception("lookup crashed")
        err = capsys.readouterr().err
        assert "lookup crashed" in err
        assert "ValueError: bad token ***REDACTED***" in err
        assert self.SECRET not in err

    def test_info_line_is_emitted_exactly_once_after_installing_twice(self, capsys) -> None:
        install_root_filter()
        install_root_filter()
        logging.getLogger("mediaman.scrubtest").info("started marker 51c2")
        assert capsys.readouterr().err.count("started marker 51c2") == 1


class TestPercentRArgs:
    def test_raising_repr_does_not_stop_other_args_being_scrubbed(self) -> None:
        class Broken:
            def __str__(self) -> str:
                return "broken token=repr-secret-77"

            def __repr__(self) -> str:
                raise RuntimeError("no repr")

        f = ScrubFilter(secrets=["repr-secret-77"])
        record = _make_record("%s then %s", args=(Broken(), "repr-secret-77"))
        f.filter(record)
        assert record.getMessage() == "broken token=***REDACTED*** then ***REDACTED***"

    def test_raising_str_does_not_stop_other_args_being_scrubbed(self) -> None:
        class Broken:
            def __str__(self) -> str:
                raise RuntimeError("no str")

        f = ScrubFilter(secrets=["str-secret-91"])
        record = _make_record("%s then %s", args=(Broken(), "str-secret-91"))
        f.filter(record)
        message = record.getMessage()
        assert "str-secret-91" not in message
        assert message.endswith("then ***REDACTED***")

    def test_secret_only_in_repr_is_scrubbed_for_percent_r(self) -> None:
        class Client:
            def __str__(self) -> str:
                return "client"

            def __repr__(self) -> str:
                return "Client(token='repr-secret-77')"

        f = ScrubFilter(secrets=["repr-secret-77"])
        record = _make_record("using %r", args=(Client(),))
        f.filter(record)
        assert record.getMessage() == "using Client(token='***REDACTED***')"


class TestNamedCredentials:
    """Values hidden by what they are called, with no secret registered."""

    @pytest.mark.parametrize(
        ("line", "shown"),
        [
            ("GET /a?apikey=Zq7,x}&n=1", "GET /a?apikey=***&n=1"),
            ("GET /a?api_key=Zq7 (Caused by", "GET /a?api_key=*** (Caused by"),
            ("/a?n=1&r=Zq7&sig=Zq8", "/a?n=1&r=***&sig=***"),
            ("/a?back=%3Ftoken%3DZq7", "/a?back=%3Ftoken%3D***"),
            ("X-Plex-Token=Zq7", "X-Plex-Token=***"),
            ("X-Plex-Token: Zq7", "X-Plex-Token: ***"),
            ("login password='Zq 7'", "login password='***'"),
            ("{'X-Api-Key': 'Zq7', 'n': 1}", "{'X-Api-Key': '***', 'n': 1}"),
            ("Authorization: Bearer Zq7", "Authorization: Bearer ***"),
            ("{'Authorization': 'Basic Zq7=='}", "{'Authorization': 'Basic ***'}"),
            ("http://bob:Zq@7@host.invalid/x", "http://***@host.invalid/x"),
        ],
    )
    def test_the_value_is_hidden_and_the_name_left(self, line: str, shown: str) -> None:
        record = _make_record("%s", args=(line,))
        f = ScrubFilter(secrets=[], replacement="***")
        f.filter(record)
        f.filter(record)  # A line passes the filter once for each handler.
        assert record.getMessage() == shown

    def test_a_name_in_the_message_and_its_value_in_an_argument(self) -> None:
        record = _make_record("%d tries, token=%s", args=(3, "Zq7"))
        record.color_message = "%d tries, token=%s"
        ScrubFilter(secrets=[], replacement="***").filter(record)
        assert record.getMessage() == "3 tries, token=***"
        assert not hasattr(record, "color_message")

    def test_a_line_with_nothing_to_hide_is_left_as_it_came(self) -> None:
        line = "bad token: expired, key=%s, 4 tokens: %d, see http://host.invalid/a@2x"
        record = _make_record(line, args=("title", 2))
        ScrubFilter(secrets=[]).filter(record)
        assert (record.msg, record.args) == (line, ("title", 2))

    @pytest.mark.parametrize(
        "said",
        [
            "Invalid character(s) in header value: 'Zq7 madeup'",
            "Illegal header value b'Zq7madeup\\'s'",
        ],
    )
    def test_a_value_quoted_from_a_header_is_hidden(self, said: str) -> None:
        try:
            raise ValueError(said)
        except ValueError:
            failed = sys.exc_info()
        for msg, args in ((said, None), ("failed: %s", (ValueError(said),))):
            record = _make_record(msg, args)
            record.exc_info = failed
            ScrubFilter(secrets=[]).filter(record)
            written = logging.Formatter().format(record)
            assert "Zq7" not in written
            assert written.count("***REDACTED***") == 2  # The line and its traceback.

    def test_a_librarys_traceback_is_scrubbed(self, server_logs, capsys) -> None:
        try:
            raise ValueError("no answer from http://host.invalid/a?apikey=Zq7madeup")
        except ValueError:
            logging.getLogger("apscheduler.executors.default").exception("Job raised")
        err = capsys.readouterr().err
        assert "Job raised" in err
        assert "/a?apikey=***REDACTED***" in err
        assert "Zq7madeup" not in err


@pytest.fixture
def server_logs():
    """Apply uvicorn's own log config and yield its (stdout, stderr) buffers.

    The loggers it touched are restored afterwards.
    """
    from uvicorn.config import LOGGING_CONFIG

    names = ["mediaman", "uvicorn", "uvicorn.error", "uvicorn.access", "apscheduler"]
    saved = {
        n: (
            list(logging.getLogger(n).handlers),
            list(logging.getLogger(n).filters),
            logging.getLogger(n).level,
            logging.getLogger(n).propagate,
        )
        for n in names
    }
    install_root_filter(secrets=[TestServerLogs.SECRET])
    # uvicorn.run applies this after the app (and so the filters) exists.
    logging.config.dictConfig(LOGGING_CONFIG)
    out, err = io.StringIO(), io.StringIO()
    logging.getLogger("uvicorn.access").handlers[0].setStream(out)
    logging.getLogger("uvicorn").handlers[0].setStream(err)
    yield out, err
    for n, (handlers, filters, level, propagate) in saved.items():
        logger = logging.getLogger(n)
        logger.handlers[:] = handlers
        logger.filters[:] = filters
        logger.setLevel(level)
        logger.propagate = propagate


class TestServerLogs:
    """uvicorn and APScheduler output once uvicorn has applied its log config."""

    SECRET = "tok-server-logs-4c1d"

    @pytest.mark.parametrize(
        ("method", "target", "shape"),
        [
            ("GET", "/keep/abc.DEF-123", "GET /keep/*** HTTP/1.1"),
            ("POST", "/keep/abc.DEF-123", "POST /keep/*** HTTP/1.1"),
            ("POST", "/api/keep/abc.DEF-123/forever", "POST /api/keep/***/forever HTTP/1.1"),
            ("GET", "/download/abc.DEF-123", "GET /download/*** HTTP/1.1"),
            ("GET", "/unsubscribe?token=abc.DEF-123", "GET /unsubscribe?token=*** HTTP/1.1"),
            ("GET", "/api/poster/42?sig=abc.DEF-123", "GET /api/poster/42?sig=*** HTTP/1.1"),
            ("GET", "/x?a=1&apikey=abc.DEF-123&b=2", "GET /x?a=1&apikey=***&b=2 HTTP/1.1"),
            (
                "GET",
                "/api/cast/abc.DEF-123/master.m3u8",
                "GET /api/cast/***/master.m3u8 HTTP/1.1",
            ),
            ("GET", "//API//cast//abc.DEF-123/x", "GET //API//cast//***/x HTTP/1.1"),
            (
                "GET",
                "/api/tv/device/avatar/7/abc.DEF-123?v=0a1b",
                "GET /api/tv/device/avatar/7/***?v=0a1b HTTP/1.1",
            ),
            (
                "GET",
                "//api//TV/device//avatar/7//abc.DEF-123",
                "GET //api//TV/device//avatar/7//*** HTTP/1.1",
            ),
            (
                "GET",
                "/api/tv/device/art/abc.DEF-123?v=1",
                "GET /api/tv/device/art/***?v=1 HTTP/1.1",
            ),
            (
                "GET",
                "//api//TV/device//art//abc.DEF-123",
                "GET //api//TV/device//art//*** HTTP/1.1",
            ),
            ("GET", "//keep/abc.DEF-123", "GET //keep/*** HTTP/1.1"),
            ("GET", "/keep//abc.DEF-123", "GET /keep//*** HTTP/1.1"),
            ("GET", "/KEEP/abc.DEF-123", "GET /KEEP/*** HTTP/1.1"),
            ("POST", "/api//keep/abc.DEF-123/forever", "POST /api//keep/***/forever HTTP/1.1"),
            ("GET", "//Download//abc.DEF-123", "GET //Download//*** HTTP/1.1"),
            ("GET", "/unsubscribe?%74oken=abc.DEF-123", "GET /unsubscribe?%74oken=*** HTTP/1.1"),
            ("GET", "/api/poster/42?s%69g=abc.DEF-123", "GET /api/poster/42?s%69g=*** HTTP/1.1"),
            ("GET", "/x?a=1&api%5Fkey=abc.DEF-123&b=2", "GET /x?a=1&api%5Fkey=***&b=2 HTTP/1.1"),
        ],
    )
    def test_access_log_masks_emailed_token(self, server_logs, method, target, shape) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", method, target, "1.1", 200
        )
        out = server_logs[0].getvalue()
        assert "abc.DEF-123" not in out
        assert f'{shape}" 200' in out

    def test_a_failed_device_image_is_logged_with_its_key_masked(self, server_logs) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "10.0.0.1:5000",
            "GET",
            "/api/tv/device/img/7/poster/42?k=abc.DEF-123&w=300",
            "1.1",
            404,
        )
        out = server_logs[0].getvalue()
        assert 'GET /api/tv/device/img/7/poster/42?k=***&w=300 HTTP/1.1" 404' in out
        assert "abc.DEF-123" not in out

    def test_a_routine_device_image_answer_is_not_logged(self, server_logs) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "10.0.0.1:5000",
            "GET",
            "/api/tv/device/img/7/poster/42?k=abc.DEF-123&w=300",
            "1.1",
            200,
        )
        assert server_logs[0].getvalue() == ""

    def test_a_refused_segment_is_logged_with_its_ticket_masked(self, server_logs) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "10.0.0.1:5000",
            "GET",
            "/api/cast/abc.DEF-123/seg/0.ts",
            "1.1",
            403,
        )
        out = server_logs[0].getvalue()
        assert 'GET /api/cast/***/seg/0.ts HTTP/1.1" 403' in out
        assert "abc.DEF-123" not in out

    @pytest.mark.parametrize(
        ("method", "target", "status", "kept"),
        [
            ("POST", "/api/tv/device/poll", 200, False),
            ("GET", "/api/tvs/7", 200, False),
            ("GET", "/healthz", 200, False),
            ("HEAD", "/healthz", 200, False),
            ("GET", "/api/cast/abc.DEF-123/seg/12.ts", 206, False),
            ("GET", "/api/watch/hover/abc.DEF-123/seg/00012.ts", 200, False),
            ("GET", "/api/tvs/7?x=1", 200, False),
            ("GET", "/api/downloads/strip", 200, False),
            ("GET", "/api/downloads/strip", 500, True),
            ("POST", "/api/downloads/strip", 200, True),
            ("POST", "/api/tv/device/poll", 409, True),
            ("GET", "/api/tvs/7", 404, True),
            ("GET", "/healthz", 503, True),
            ("GET", "/api/cast/abc.DEF-123/seg/12.ts", 403, True),
            ("GET", "/api/tvs", 200, True),
            ("POST", "/api/tvs/7/commands", 200, True),
            ("DELETE", "/api/tvs/7", 200, True),
            ("GET", "/api/cast/abc.DEF-123/master.m3u8", 200, True),
            ("GET", "/downloads", 200, True),
        ],
    )
    def test_only_routine_requests_that_succeeded_leave_the_access_log(
        self, server_logs, method, target, status, kept
    ) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", method, target, "1.1", status
        )
        assert (f'" {status}' in server_logs[0].getvalue()) is kept

    def test_set_up_after_the_servers_own_writes_a_line_once_and_scrubbed(
        self, server_logs, capsys
    ) -> None:
        _, err = server_logs
        install_root_filter()
        install_root_filter()
        logging.getLogger("uvicorn.error").error("refused %s", self.SECRET)
        written = err.getvalue() + capsys.readouterr().err
        assert written.count("refused") == 1
        assert self.SECRET not in written

    def test_access_log_keeps_tokenless_target(self, server_logs) -> None:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET", "/downloads?page=2", "1.1", 200
        )
        assert 'GET /downloads?page=2 HTTP/1.1" 200' in server_logs[0].getvalue()

    @pytest.mark.parametrize(
        ("target", "logged"),
        [
            ("/x?token=s1&token=s2", "/x?token=***&token=***"),
            ("/x?a=1&&sig=s1;b=2", "/x?a=1&&sig=***"),
            ("/x?%zz=1&apikey=s1#frag", "/x?%zz=1&apikey=***#frag"),
            ("/x?token&page=2", "/x?token&page=2"),
            ("/watch?q=a+secret+wish&view=list", "/watch?q=***&view=list"),
            ("/watch?%71=a+secret+wish", "/watch?%71=***"),
            ("/api/watch/search?q=a%20secret%20wish", "/api/watch/search?q=***"),
            ("/api/watch/search/tmdb?q=wish", "/api/watch/search/tmdb?q=***"),
            (
                "/watch/play/5?resume=1&from=%2Fwatch%3Fq%3Da%2Bwish",
                "/watch/play/5?resume=1&from=***",
            ),
            ("/login?next=/watch?q=a+wish", "/login?next=***"),
            ("/login?next=%2Fwatch%3Fview%3Dlist%26q%3Dwish", "/login?next=***"),
            (
                "/login?next=%2Fwatch%2Fplay%2F5%3Ffrom%3D%252Fwatch%253Fq%253Dwish",
                "/login?next=***",
            ),
            ("/login?next=%2Fwatch%3Fgenre%3Daction", "/login?next=%2Fwatch%3Fgenre%3Daction"),
            ("/watch/play/5?from=%2Fwatch%2Fshow%2F2", "/watch/play/5?from=%2Fwatch%2Fshow%2F2"),
        ],
    )
    def test_access_log_query_is_read_like_the_app_reads_it(self, target, logged) -> None:
        record = _make_record("%s", args=(target,))
        AccessLogFilter().filter(record)
        assert record.args == (logged,)

    @pytest.mark.parametrize(
        "target",
        [
            "?" * 100_000,
            "/keep/abc?" + "?a" * 50_000,
            "/x?" + "&" * 100_000,
            "/login?next=" + "%25" * 30_000,
        ],
    )
    def test_access_log_redaction_is_fast_on_a_huge_target(self, target) -> None:
        # In a process of its own: a regex holds the GIL, so only a kill can end a runaway
        # one. Linear work takes milliseconds here, a quadratic pattern seconds and a
        # backtracking one hours; the kill only stops a runaway one hanging the run.
        timed = subprocess.run(
            [sys.executable, "-c", _TIME_REDACTION],
            input=target,
            env={**os.environ, "PYTHONPATH": _SRC},
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        assert float(timed.stdout) < 1

    def test_cast_ticket_is_scrubbed_from_any_line(self, server_logs) -> None:
        ticket = "Abc-123_" * 5 + "xyz"
        logging.getLogger("uvicorn.error").warning("at %s", f"http://x/api/cast/{ticket}/seg/0.ts")
        err = server_logs[1].getvalue()
        assert "/api/cast/***REDACTED***/seg/0.ts" in err
        assert ticket not in err

    def test_uvicorn_error_traceback_is_scrubbed(self, server_logs) -> None:
        try:
            raise ValueError(f"bad token {self.SECRET}")
        except ValueError:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
        err = server_logs[1].getvalue()
        assert "Exception in ASGI application" in err
        assert "ValueError: bad token ***REDACTED***" in err
        assert self.SECRET not in err

    def test_apscheduler_job_traceback_is_scrubbed_once(self, server_logs, capsys) -> None:
        try:
            raise ValueError(f"bad token {self.SECRET}")
        except ValueError:
            logging.getLogger("apscheduler.executors.default").exception("Job raised")
        err = capsys.readouterr().err
        assert err.count("Job raised") == 1
        assert "ValueError: bad token ***REDACTED***" in err
        assert self.SECRET not in err

    def test_apscheduler_info_stays_silent(self, server_logs, capsys) -> None:
        logging.getLogger("apscheduler.scheduler").info("Added job marker 9e1")
        assert "marker 9e1" not in capsys.readouterr().err


def test_each_line_is_written_once_and_scrubbed_after_a_real_start() -> None:
    # A child process: pytest's own handlers on the root logger would hide a basicConfig call.
    run = subprocess.run(
        [sys.executable, "-c", _LOG_AS_STARTED],
        env={**os.environ, "PYTHONPATH": _SRC},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    lines = [re.sub(r"^[\d-]+ [\d:,]+ ", "", line) for line in run.stderr.splitlines()]
    assert run.stdout == ""
    assert lines == [
        "INFO mediaman.x: note ***REDACTED***",
        "WARNING mediaman.x: alarm ***REDACTED***",
        "WARNING apscheduler.scheduler: alarm ***REDACTED***",
        "WARNING somelib: alarm ***REDACTED***",
        "INFO uvicorn.error: note ***REDACTED***",
        "WARNING uvicorn.error: alarm ***REDACTED***",
    ]
