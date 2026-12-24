"""The rows people wait on and their ready mail: what the engine holds decides when it goes, and a
row is claimed, freed or closed so that it goes once.
"""

from __future__ import annotations

import smtplib
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EpisodeRef, QueueStatus, Release, TitleKey
from tests.helpers.factories import insert_download_notification, insert_settings
from tests.helpers.fake_engine import FakeEngine


@pytest.fixture
def engine(monkeypatch):
    """The engine on, tracking nothing yet."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=datetime.now(UTC))
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _raise_engine_error(*_args, **_kwargs):
    raise EngineError("cannot tell")


def _import(engine, key, episodes=()):
    engine.add_title(key)
    engine.offer(
        Release(
            key=key,
            guid=f"{key.kind}-{key.tmdb_id}",
            indexer_id=1,
            indexer="Indexer A",
            name=f"Release.{key.tmdb_id}.1080p",
            quality="1080p",
            size_bytes=1000,
            age_days=1,
            episodes=episodes,
            season_pack=len(episodes) > 1,
        )
    )
    engine.run_searches()
    for item in engine.queue():
        if item.key == key and item.status is not QueueStatus.SEARCHING:
            engine.finish(item.ref)


def _have_film(engine, tmdb_id):
    engine.know_movie(tmdb_id, f"Film {tmdb_id}", year=2025)
    _import(engine, TitleKey("movie", tmdb_id))


def _have_show(engine, tvdb_id, tmdb_id=900):
    engine.know_show(tmdb_id, "Severance", tvdb_id=tvdb_id, seasons={1: [date(2025, 1, 1)]})
    _import(engine, TitleKey("tv", tmdb_id), (EpisodeRef(1, 1),))


class TestShowRows:
    """A show's row may carry only its TVDB id, and is matched by it."""

    def _setup(self, tmp_path, monkeypatch):
        """Wire a minimal DB and stub out Mailgun; return conn and what it sent."""
        from unittest.mock import MagicMock

        from mediaman.platform.db import init_db

        conn = init_db(str(tmp_path / "mm.db"))

        # Settings needed by the module — Mailgun must be configured
        # enough to proceed past the early-bail guard (domain, key, AND from).
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
        )

        # Stub Mailgun so the test never hits the network.
        # ``check_download_notifications`` imports ``MailgunClient`` inside
        # the function body, so we patch the source module attribute —
        # that's what the local import resolves.
        sent_calls: list[dict] = []
        mailgun_stub = MagicMock()
        mailgun_stub.send.side_effect = lambda to, subject, html, **_: sent_calls.append(
            {"to": to, "subject": subject}
        )
        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient",
            lambda *a, **kw: mailgun_stub,
        )

        return conn, sent_calls

    def test_a_row_with_only_a_tvdb_id_is_matched(self, tmp_path, monkeypatch, engine):
        from mediaman.domain.downloads.notifications import check_download_notifications

        conn, sent = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Severance",
            media_type="tv",
            tvdb_id=370524,
            service="sonarr",
        )
        _have_show(engine, 370524)

        check_download_notifications(conn, secret_key="x" * 64)

        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        assert row["notified"] == 1
        assert sent, "Mailgun send should have been invoked"

    def test_the_log_of_a_sent_notice_masks_the_address(
        self, tmp_path, monkeypatch, caplog, engine
    ):
        from mediaman.domain.downloads.notifications import check_download_notifications

        conn, sent = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Severance",
            media_type="tv",
            tvdb_id=370524,
            service="sonarr",
        )
        _have_show(engine, 370524)

        with caplog.at_level("INFO", logger="mediaman.domain.downloads"):
            check_download_notifications(conn, secret_key="x" * 64)

        assert sent
        assert "user@example.com" not in caplog.text
        assert "u***@example.com" in caplog.text

    def test_a_row_whose_send_raises_value_error_is_skipped_and_the_rest_still_go(
        self, tmp_path, monkeypatch, caplog, engine
    ):
        conn, sent = self._setup(tmp_path, monkeypatch)
        for who in ("first", "middle", "last"):
            insert_download_notification(
                conn,
                email=f"{who}@example.com",
                title="Example Show",
                media_type="tv",
                tvdb_id=1000,
                service="sonarr",
            )

        from mediaman.domain.downloads.notifications import check_download_notifications
        from mediaman.domain.mail import mailgun as mailgun_module

        mailgun = mailgun_module.MailgunClient()

        def send(to, subject, html, **_):
            if to == "middle@example.com":
                raise ValueError("bad address")
            sent.append({"to": to, "subject": subject})

        mailgun.send.side_effect = send
        _have_show(engine, 1000)

        with caplog.at_level("INFO", logger="mediaman.domain.downloads"):
            check_download_notifications(conn, secret_key="x" * 64)

        assert [c["to"] for c in sent] == ["first@example.com", "last@example.com"]
        # An address Mailgun can never take is given up, not tried again each tick.
        left = conn.execute(
            "SELECT email FROM download_notifications WHERE notified != 1"
        ).fetchall()
        assert [r["email"] for r in left] == []
        assert "middle@example.com" not in caplog.text
        assert "m***@example.com" in caplog.text
        assert not any(r.exc_info for r in caplog.records)

    @pytest.mark.parametrize(
        ("refusal", "given_up"),
        [
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"5.1.1 no such user")}), True),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"5.7.1 relay denied")}), False),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (451, b"4.2.0 try later")}), False),
            (
                smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"relay not permitted")}),
                False,
            ),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (552, b"5.2.2 mailbox full")}), False),
            (
                smtplib.SMTPRecipientsRefused({"a@example.com": (554, b"Client host blocked")}),
                False,
            ),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"5.4.1 no route")}), False),
        ],
    )
    def test_an_smtp_server_refusing_the_address_for_good_is_given_up_not_tried_for_months(
        self, tmp_path, monkeypatch, refusal, given_up, engine
    ):

        from mediaman.domain.downloads.notifications import check_download_notifications
        from mediaman.domain.mail import mailgun as mailgun_module
        from mediaman.domain.mail.sending import MailTransportError

        conn, _ = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="a@example.com",
            title="Example Show",
            media_type="tv",
            tvdb_id=1000,
            service="sonarr",
        )
        error = MailTransportError("x")
        error.__cause__ = refusal
        mailgun_module.MailgunClient().send.side_effect = error
        _have_show(engine, 1000)

        check_download_notifications(conn, secret_key="x" * 64)

        notified = conn.execute("SELECT notified FROM download_notifications").fetchone()[0]
        assert (notified == 1) is given_up

    def test_the_log_of_an_smtp_give_up_masks_the_address(
        self, tmp_path, monkeypatch, caplog, engine
    ):

        from mediaman.domain.downloads.notifications import check_download_notifications
        from mediaman.domain.mail import mailgun as mailgun_module
        from mediaman.domain.mail.sending import MailTransportError

        conn, _ = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="a@example.com",
            title="Example Show",
            media_type="tv",
            tvdb_id=1000,
            service="sonarr",
        )
        error = MailTransportError("x")
        error.__cause__ = smtplib.SMTPRecipientsRefused(
            {"a@example.com": (550, b"5.1.1 a@example.com no such user")}
        )
        mailgun_module.MailgunClient().send.side_effect = error
        _have_show(engine, 1000)

        with caplog.at_level("INFO", logger="mediaman.domain.downloads"):
            check_download_notifications(conn, secret_key="x" * 64)

        assert "giving it up" in caplog.text
        assert "a@example.com" not in caplog.text

    def test_an_email_that_went_out_is_not_sent_again_where_its_end_could_not_be_written(
        self, tmp_path, monkeypatch, engine
    ):
        conn, sent = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Severance",
            media_type="tv",
            tvdb_id=370524,
            service="sonarr",
        )
        conn.execute(
            "CREATE TRIGGER no_write BEFORE UPDATE OF notified ON download_notifications "
            "WHEN NEW.notified = 1 BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END"
        )
        _have_show(engine, 370524)
        for _tick in range(2):
            self._run(conn)
        conn.execute("DROP TRIGGER no_write")
        conn.execute(
            "UPDATE download_notifications SET claimed_at = '2026-01-01', ready_sent_at = '2026-01-01'"
        )
        self._run(conn)

        assert len(sent) == 1
        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        assert row["notified"] == 1

    def _run(self, conn):
        from mediaman.domain.downloads._notification_backoff import _backoff_state
        from mediaman.domain.downloads.notifications import check_download_notifications

        _backoff_state.clear()
        check_download_notifications(conn, secret_key="x" * 64)

    def test_a_title_the_engine_does_not_track_leaves_the_row_pending(
        self, tmp_path, monkeypatch, engine
    ):
        conn, sent = self._setup(tmp_path, monkeypatch)
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Nobody Home",
            media_type="tv",
            tvdb_id=999999,
            service="sonarr",
        )
        _have_show(engine, 111)

        self._run(conn)

        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        assert row["notified"] == 0
        assert not sent

    def test_an_engine_that_cannot_answer_releases_the_claim_and_backs_the_row_off(
        self, tmp_path, monkeypatch, engine
    ):
        from mediaman.domain.downloads._notification_backoff import _is_backed_off

        conn, sent = self._setup(tmp_path, monkeypatch)
        row_id = insert_download_notification(
            conn, email="user@example.com", title="Item", tmdb_id=1
        )
        _have_film(engine, 1)
        monkeypatch.setattr(engine, "title_for", _raise_engine_error)

        self._run(conn)

        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        assert row["notified"] == 0 and not sent
        assert _is_backed_off(row_id, datetime.now(UTC))

    @pytest.mark.parametrize("mode", ["off"])
    def test_with_downloads_switched_off_nothing_is_claimed_so_no_mail_is_lost(
        self, tmp_path, monkeypatch, engine, mode
    ):
        conn, sent = self._setup(tmp_path, monkeypatch)
        insert_download_notification(conn, email="user@example.com", title="Item", tmdb_id=1)
        _have_film(engine, 1)
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

        self._run(conn)

        row = conn.execute("SELECT notified, claimed_at FROM download_notifications").fetchone()
        assert (row["notified"], row["claimed_at"]) == (0, None)
        assert not sent

    def test_concurrent_check_does_not_double_send(self, tmp_path, monkeypatch):
        """A second pass while the first is still working
        must not pick up the same row.

        Simulates a scheduler tick that re-enters before the previous
        tick has finished by manually claiming the row first, then
        running ``check_download_notifications``: nothing should be
        sent because all rows are already claimed.
        """
        from unittest.mock import MagicMock

        from mediaman.domain.downloads.notifications import (
            _claim_pending_notifications,
            check_download_notifications,
        )
        from mediaman.platform.db import init_db

        conn = init_db(str(tmp_path / "mm.db"))
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
        )
        insert_download_notification(conn, email="user@example.com", title="Item", tmdb_id=1)

        # Worker A claims the row first.
        claimed = _claim_pending_notifications(conn)
        assert len(claimed) == 1

        # Worker B then runs — must find nothing to do.
        sent_calls: list[dict] = []
        mailgun_stub = MagicMock()
        mailgun_stub.send.side_effect = lambda to, subject, html, **_: sent_calls.append(
            {"to": to, "subject": subject}
        )
        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient",
            lambda *a, **kw: mailgun_stub,
        )
        check_download_notifications(conn, secret_key="x" * 64)
        assert sent_calls == []

    def test_claim_then_release_allows_retry(self, tmp_path):
        """Releasing a claim must roll the row back to notified=0."""
        from mediaman.domain.downloads.notifications import (
            _claim_pending_notifications,
            _release_claim,
        )
        from mediaman.platform.db import init_db

        conn = init_db(str(tmp_path / "mm.db"))
        insert_download_notification(conn, email="user@example.com", title="Item", tmdb_id=1)

        rows = _claim_pending_notifications(conn)
        assert len(rows) == 1
        _release_claim(conn, rows[0])

        # Visible to a follow-up claim again.
        rows2 = _claim_pending_notifications(conn)
        assert len(rows2) == 1

    def test_mailgun_failure_releases_claim(self, tmp_path, monkeypatch):
        """A Mailgun-misconfigured run must release every claim it took."""
        from mediaman.domain.downloads.notifications import (
            check_download_notifications,
        )
        from mediaman.platform.db import init_db

        conn = init_db(str(tmp_path / "mm.db"))
        # No Mailgun config at all — settings table empty.
        insert_download_notification(conn, email="user@example.com", title="Item", tmdb_id=1)

        check_download_notifications(conn, secret_key="x" * 64)

        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        # Row must be returned to notified=0 so a future tick (after
        # Mailgun is configured) can pick it up.
        assert row["notified"] == 0


class TestReconcileStrandedNotifications:
    """A startup sweep recovers rows stranded at notified=2 after a crash.

    The atomic claim flips ``notified=0 → 2`` before
    the actual mail attempt.  An OOM, container restart, or SIGKILL
    between claim and send leaves the row pinned at ``notified=2`` because
    the in-process release path only fires on Python-level exceptions.
    A startup reconcile resets such rows back to ``notified=0`` based on
    the new ``claimed_at`` timestamp.
    """

    def _make_conn(self, tmp_path):
        from mediaman.platform.db import init_db

        return init_db(str(tmp_path / "mm.db"))

    def _insert(self, conn, *, notified, claimed_at=None):
        row_id = insert_download_notification(
            conn,
            email="u@x",
            title="T",
            tmdb_id=1,
            notified=notified,
            claimed_at=claimed_at,
            created_at="2026-01-01",
        )
        return row_id

    def test_stranded_claim_is_reset(self, tmp_path):
        """notified=2 with a stale claimed_at → reset to notified=0."""
        from datetime import datetime

        from mediaman.domain.downloads.notifications import (
            STRANDED_CLAIM_GRACE_SECONDS,
            reconcile_stranded_notifications,
        )

        conn = self._make_conn(tmp_path)
        stale = (
            datetime.now(UTC) - timedelta(seconds=STRANDED_CLAIM_GRACE_SECONDS + 60)
        ).isoformat()
        row_id = self._insert(conn, notified=2, claimed_at=stale)

        reset = reconcile_stranded_notifications(conn)
        assert reset == 1

        row = conn.execute(
            "SELECT notified, claimed_at FROM download_notifications WHERE id=?",
            (row_id,),
        ).fetchone()
        assert row["notified"] == 0
        assert row["claimed_at"] is None

    def test_fresh_claim_is_not_reset(self, tmp_path):
        """notified=2 with a fresh claimed_at — still in flight, leave it."""
        from datetime import datetime

        from mediaman.domain.downloads.notifications import (
            reconcile_stranded_notifications,
        )

        conn = self._make_conn(tmp_path)
        fresh = datetime.now(UTC).isoformat()
        row_id = self._insert(conn, notified=2, claimed_at=fresh)

        reset = reconcile_stranded_notifications(conn)
        assert reset == 0

        row = conn.execute(
            "SELECT notified, claimed_at FROM download_notifications WHERE id=?",
            (row_id,),
        ).fetchone()
        assert row["notified"] == 2

    def test_notified_zero_not_touched(self, tmp_path):
        from mediaman.domain.downloads.notifications import (
            reconcile_stranded_notifications,
        )

        conn = self._make_conn(tmp_path)
        row_id = self._insert(conn, notified=0, claimed_at=None)

        assert reconcile_stranded_notifications(conn) == 0
        row = conn.execute(
            "SELECT notified FROM download_notifications WHERE id=?", (row_id,)
        ).fetchone()
        assert row["notified"] == 0

    def test_notified_one_not_touched(self, tmp_path):
        """Already-sent rows must never be reset."""
        from mediaman.domain.downloads.notifications import (
            reconcile_stranded_notifications,
        )

        conn = self._make_conn(tmp_path)
        row_id = self._insert(conn, notified=1, claimed_at=None)

        assert reconcile_stranded_notifications(conn) == 0
        row = conn.execute(
            "SELECT notified FROM download_notifications WHERE id=?", (row_id,)
        ).fetchone()
        assert row["notified"] == 1

    def test_legacy_null_claimed_at_is_swept(self, tmp_path):
        """A row stranded before the claimed_at column existed has NULL.

        The reconcile predicate treats NULL as 'old enough' so legacy
        stranded rows are recovered the first time the new code runs.
        """
        from mediaman.domain.downloads.notifications import (
            reconcile_stranded_notifications,
        )

        conn = self._make_conn(tmp_path)
        row_id = self._insert(conn, notified=2, claimed_at=None)

        assert reconcile_stranded_notifications(conn) == 1
        row = conn.execute(
            "SELECT notified FROM download_notifications WHERE id=?", (row_id,)
        ).fetchone()
        assert row["notified"] == 0

    def test_atomic_claim_populates_claimed_at(self, tmp_path):
        """The claim path must stamp claimed_at so the reconcile predicate works."""
        from mediaman.domain.downloads.notifications import (
            _claim_pending_notifications,
            record_download_notification,
        )

        conn = self._make_conn(tmp_path)
        record_download_notification(
            conn,
            email="u@x",
            title="T",
            media_type="movie",
            tmdb_id=1,
            service="radarr",
        )
        conn.commit()

        rows = _claim_pending_notifications(conn)
        assert len(rows) == 1

        row = conn.execute(
            "SELECT notified, claimed_at FROM download_notifications WHERE id=?",
            (rows[0].id,),
        ).fetchone()
        assert row["notified"] == 2
        assert row["claimed_at"] is not None
        assert row["claimed_at"] != ""


class TestClaimedNotificationRowDataclass:
    """_claim_pending_notifications must return ClaimedNotificationRow dataclasses,
    not raw sqlite3.Row objects.  Pins the field names and types so any future
    SELECT column change is caught at the dataclass boundary rather than propagating
    to call sites as a silent KeyError.
    """

    def _make_conn(self, tmp_path):
        from mediaman.platform.db import init_db

        return init_db(str(tmp_path / "mm.db"))

    def test_tvdb_and_tmdb_none_preserved(self, tmp_path):
        """NULL columns in DB must map to None, not 0 or empty string."""
        from mediaman.domain.downloads._notification_claims import (
            _claim_pending_notifications,
        )

        conn = self._make_conn(tmp_path)
        insert_download_notification(
            conn,
            email="tv@example.com",
            title="Severance",
            media_type="tv",
            tmdb_id=None,
            tvdb_id=370524,
            service="sonarr",
        )

        rows = _claim_pending_notifications(conn)
        row = rows[0]

        assert row.tmdb_id is None
        assert row.tvdb_id == 370524

    def test_claim_transaction_unchanged(self, tmp_path):
        """Introducing the dataclass must not alter the atomic claim semantics.

        After claim: notified=2, claimed_at is set.
        A second call to _claim_pending_notifications returns nothing.
        """
        from mediaman.domain.downloads._notification_claims import (
            _claim_pending_notifications,
        )

        conn = self._make_conn(tmp_path)
        insert_download_notification(conn, title="Atomic")

        first = _claim_pending_notifications(conn)
        assert len(first) == 1

        # DB row is now claimed at notified=2.
        db_row = conn.execute(
            "SELECT notified, claimed_at FROM download_notifications WHERE id=?",
            (first[0].id,),
        ).fetchone()
        assert db_row["notified"] == 2
        assert db_row["claimed_at"] is not None

        # Second call must find nothing — row is already claimed.
        second = _claim_pending_notifications(conn)
        assert second == []


class TestPollThrottleVsFailureBackoff:
    """In-progress poll throttle must NOT accumulate exponential delay.

    An item still downloading should be re-evaluated after ~60 s (short fixed
    poll interval), not after the 30-minute exponential backoff cap that is
    reserved for genuine *arr reachability failures.
    """

    def test_poll_attempt_does_not_accumulate_exponential_delay(self):
        """Repeated _record_poll_attempt calls must not grow the retry window.

        After N calls to _record_poll_attempt the next_retry_at should always
        be about _POLL_INTERVAL_SECONDS in the future — not 2×, 4×, 8×, etc.
        """
        from datetime import datetime

        from mediaman.domain.downloads._notification_backoff import (
            _BACKOFF_MAX_SECONDS,
            _POLL_INTERVAL_SECONDS,
            _backoff_state,
            _backoff_state_lock,
            _clear_backoff,
            _record_poll_attempt,
        )

        row_id = 99001  # Unique ID unlikely to collide with other tests.

        # Clean slate.
        _clear_backoff(row_id)

        try:
            base = datetime.now(UTC)
            for _ in range(10):
                _record_poll_attempt(row_id, base)

            with _backoff_state_lock:
                _attempts, next_retry_at = _backoff_state[row_id]

            delay = (next_retry_at - base).total_seconds()
            # Must be close to the short poll interval, not the 30-min cap.
            assert delay <= _POLL_INTERVAL_SECONDS + 1, (
                f"poll delay {delay}s exceeds poll interval {_POLL_INTERVAL_SECONDS}s"
            )
            assert delay < _BACKOFF_MAX_SECONDS, (
                f"poll delay {delay}s reached exponential-backoff cap {_BACKOFF_MAX_SECONDS}s"
            )
        finally:
            _clear_backoff(row_id)

    def test_the_failure_delay_doubles_up_to_half_an_hour(self):
        from mediaman.domain.downloads._notification_backoff import (
            _backoff_state,
            _clear_backoff,
            _record_failure,
        )

        row_id = 99002
        now = datetime(2026, 1, 1, tzinfo=UTC)
        try:
            delays = []
            for _ in range(7):
                _record_failure(row_id, now)
                delays.append((_backoff_state[row_id][1] - now).total_seconds())

            assert delays == [60, 120, 240, 480, 960, 1800, 1800]
        finally:
            _clear_backoff(row_id)

    def test_a_row_that_has_failed_for_weeks_still_waits_half_an_hour(self):
        from mediaman.domain.downloads._notification_backoff import (
            _backoff_state,
            _clear_backoff,
            _record_failure,
        )

        row_id = 99003
        now = datetime(2026, 1, 1, tzinfo=UTC)
        _backoff_state[row_id] = (1024, now)
        try:
            _record_failure(row_id, now)

            assert _backoff_state[row_id] == (1025, now + timedelta(minutes=30))
        finally:
            _clear_backoff(row_id)


class TestUnknownServiceDrain:
    """A row with an unknown service value must be drained (notified=1),
    not left spinning in an infinite claim/release cycle.
    """

    def setup_method(self):
        """Clear in-memory backoff state so prior tests don't bleed into these."""
        from mediaman.domain.downloads._notification_backoff import (
            _backoff_state,
            _backoff_state_lock,
        )

        with _backoff_state_lock:
            _backoff_state.clear()

    def _make_conn(self, tmp_path):
        from mediaman.platform.db import init_db

        return init_db(str(tmp_path / "mm.db"))

    def test_unknown_service_marks_row_notified(self, tmp_path, monkeypatch, engine):
        """A notification row with service='unknown_future' must be marked notified=1."""
        from unittest.mock import MagicMock

        from mediaman.domain.downloads.notifications import (
            check_download_notifications,
        )

        conn = self._make_conn(tmp_path)
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
        )
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Mystery Item",
            media_type="movie",
            tmdb_id=99999,
            service="unknown_future_service",
        )

        # Stub out Mailgun so it doesn't actually send.
        mailgun_stub = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient",
            lambda *a, **kw: mailgun_stub,
        )
        check_download_notifications(conn, secret_key="x" * 64)

        row = conn.execute("SELECT notified FROM download_notifications").fetchone()
        assert row["notified"] == 1, (
            "unknown-service row must be drained to notified=1 rather than left spinning"
        )
        # No email should have been sent.
        mailgun_stub.send.assert_not_called()

    def test_unknown_service_logs_warning(self, tmp_path, monkeypatch, caplog, engine):
        """A WARNING must be emitted when a row has an unrecognised service."""
        import logging
        from unittest.mock import MagicMock

        from mediaman.domain.downloads.notifications import (
            check_download_notifications,
        )

        conn = self._make_conn(tmp_path)
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
        )
        insert_download_notification(
            conn,
            email="user@example.com",
            title="Ghost",
            media_type="movie",
            service="bad_service",
        )

        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient",
            lambda *a, **kw: MagicMock(),
        )
        with caplog.at_level(logging.WARNING, logger="mediaman.domain.downloads"):
            check_download_notifications(conn, secret_key="x" * 64)

        assert any("unknown service" in r.message.lower() for r in caplog.records), (
            "Expected a WARNING about unknown service, got: "
            + str([r.message for r in caplog.records])
        )


class TestNoticeWithoutEmailAddress:
    def test_row_queued_with_a_username_is_closed_without_sending(
        self, tmp_path, monkeypatch, caplog, engine
    ):
        from unittest.mock import MagicMock

        from mediaman.domain.downloads.notifications import check_download_notifications
        from mediaman.platform.db import init_db

        conn = init_db(str(tmp_path / "mm.db"))
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
        )
        mailgun_stub = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **kw: mailgun_stub
        )
        _have_film(engine, 2)
        row_id = insert_download_notification(conn, email="alice", title="Item", tmdb_id=1)
        good_id = insert_download_notification(conn, email="bob@example.com", title="Ok", tmdb_id=2)

        with caplog.at_level("WARNING"):
            check_download_notifications(conn, secret_key="x" * 64)

        notified = lambda i: conn.execute(  # noqa: E731
            "SELECT notified FROM download_notifications WHERE id=?", (i,)
        ).fetchone()["notified"]
        assert notified(row_id) == 1
        assert notified(good_id) != 1 or mailgun_stub.send.call_count == 1
        for call in mailgun_stub.send.call_args_list:
            assert call.kwargs["to"] != "alice"
        assert "alice" not in caplog.text
        assert sum("no email address" in r.message for r in caplog.records) == 1


class TestOneUnsentNoticePerRequest:
    """Asking again before the email is sent must not send the email twice."""

    @staticmethod
    def _record(conn, **fields):
        from mediaman.domain.downloads.notifications import record_download_notification

        row = {
            "email": "a@example.com",
            "title": "Dune",
            "media_type": "movie",
            "service": "radarr",
            "tmdb_id": 42,
            **fields,
        }
        record_download_notification(conn, **row)

    @staticmethod
    def _count(conn) -> int:
        return conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0]

    def test_a_second_request_for_an_unsent_notice_adds_none(self, conn):
        self._record(conn)
        self._record(conn, email="A@Example.com")
        assert self._count(conn) == 1

    def test_a_second_request_while_the_notice_is_being_checked_adds_none(self, conn):
        insert_download_notification(conn, email="a@example.com", tmdb_id=42, notified=2)
        self._record(conn)
        assert self._count(conn) == 1

    def test_a_series_known_by_either_id_is_the_same_request(self, conn):
        tv = {"title": "Show", "media_type": "tv", "service": "sonarr"}
        self._record(conn, **tv, tmdb_id=5, tvdb_id=9)
        self._record(conn, **tv, tmdb_id=None, tvdb_id=9)
        assert self._count(conn) == 1

    def test_a_request_after_the_email_was_sent_gets_its_own_notice(self, conn):
        insert_download_notification(conn, email="a@example.com", tmdb_id=42, notified=1)
        self._record(conn)
        assert self._count(conn) == 2

    def test_two_people_sharing_an_address_each_get_their_own_notice(self, conn):
        self._record(conn, username="casey")
        self._record(conn, username="robin")
        assert self._count(conn) == 2

    def test_a_person_the_emailed_link_already_asked_for_gets_no_second(self, conn):
        self._record(conn)
        self._record(conn, username="casey")
        self._record(conn)
        assert self._count(conn) == 1

    def test_another_person_title_service_or_season_gets_its_own_notice(self, conn):
        self._record(conn)
        self._record(conn, email="b@example.com")
        self._record(conn, tmdb_id=43)
        self._record(conn, service="sonarr", media_type="tv")
        for season in (None, 1, 2):
            self._record(
                conn,
                service="sonarr",
                media_type="tv",
                tmdb_id=None,
                tvdb_id=9,
                season_number=season,
            )
        assert self._count(conn) == 7

    def test_requests_without_any_id_are_never_taken_for_one_another(self, conn):
        self._record(conn, tmdb_id=None)
        self._record(conn, tmdb_id=None, title="Heat")
        assert self._count(conn) == 2


class TestClaimFreesStrandedRowsWhileRunning:
    """A claim held at a crash is freed by a later tick, without a restart."""

    def _stamp(self, conn, *, age_seconds):
        from datetime import datetime

        claimed_at = (datetime.now(UTC) - timedelta(seconds=age_seconds)).isoformat()
        return insert_download_notification(
            conn, email="u@x", title="T", tmdb_id=1, notified=2, claimed_at=claimed_at
        )

    def test_a_claim_older_than_the_grace_is_claimed_again_by_the_next_tick(self, conn):
        from mediaman.domain.downloads._notification_claims import (
            STRANDED_CLAIM_GRACE_SECONDS,
            _claim_pending_notifications,
        )

        row_id = self._stamp(conn, age_seconds=STRANDED_CLAIM_GRACE_SECONDS + 60)

        assert [r.id for r in _claim_pending_notifications(conn)] == [row_id]

    def test_a_claim_inside_the_grace_is_left_to_the_send_in_flight(self, conn):
        from mediaman.domain.downloads._notification_claims import (
            _claim_pending_notifications,
        )

        self._stamp(conn, age_seconds=60)

        assert _claim_pending_notifications(conn) == []


class TestAnOverlappingBatchOwnsWhatItClaimedAgain:
    """A batch over the grace period old has its waiting rows claimed by the next one."""

    def _two_claims(self, conn):
        from dataclasses import replace
        from datetime import datetime

        from mediaman.domain.downloads._notification_claims import (
            STRANDED_CLAIM_GRACE_SECONDS,
            _claim_pending_notifications,
        )

        insert_download_notification(conn, email="u@example.com", title="T", tmdb_id=1)
        [first] = _claim_pending_notifications(conn)
        old = (datetime.now(UTC) - timedelta(seconds=2 * STRANDED_CLAIM_GRACE_SECONDS)).isoformat()
        with conn:
            conn.execute("UPDATE download_notifications SET claimed_at = ?", (old,))
        [second] = _claim_pending_notifications(conn)
        return replace(first, claimed_at=old), second

    def _process(self, conn, row, mailgun, *, there=True):
        from datetime import datetime
        from unittest.mock import MagicMock

        from mediaman.domain.downloads import notifications
        from mediaman.domain.downloads._notification_email import Desk
        from mediaman.domain.engine.api import TitleStatus

        engine = MagicMock()
        state = MagicMock(status=TitleStatus.IN_LIBRARY if there else None, seasons=())
        engine.title_for.return_value.key = "film"
        engine.states.return_value = {"film": state}
        now = datetime.now(UTC)
        said = notifications._ready_for(conn, row, engine, now)
        for mail in notifications.by_person([said] if said else []):
            notifications._send_ready(conn, mail, Desk(conn, "", "k"), mailgun, now)

    def _state(self, conn):
        return tuple(
            conn.execute("SELECT notified, claimed_at FROM download_notifications").fetchone()
        )

    def test_the_email_goes_out_once(self, conn):
        from unittest.mock import MagicMock

        first, second = self._two_claims(conn)
        mailgun = MagicMock()

        self._process(conn, first, mailgun)
        assert mailgun.send.call_count == 0
        assert self._state(conn) == (2, second.claimed_at)
        self._process(conn, second, mailgun)

        assert mailgun.send.call_count == 1
        assert self._state(conn)[0] == 1

    def test_the_older_batch_does_not_send_what_the_newer_one_sent(self, conn):
        from unittest.mock import MagicMock

        first, second = self._two_claims(conn)
        mailgun = MagicMock()

        self._process(conn, second, mailgun)
        self._process(conn, first, mailgun)

        assert mailgun.send.call_count == 1
        assert self._state(conn)[0] == 1

    def test_the_older_batch_finding_no_file_leaves_the_newer_claim(self, conn):
        from unittest.mock import MagicMock

        first, second = self._two_claims(conn)

        self._process(conn, first, MagicMock(), there=False)

        assert self._state(conn) == (2, second.claimed_at)

    def test_the_older_batch_releasing_all_it_claimed_leaves_the_newer_claim(self, conn):
        from mediaman.domain.downloads._notification_claims import _release_claims_bulk

        first, second = self._two_claims(conn)

        _release_claims_bulk(conn, [first])
        assert self._state(conn) == (2, second.claimed_at)
        _release_claims_bulk(conn, [second])

        assert self._state(conn) == (0, None)

    def test_a_failed_send_frees_the_row_for_a_retry(self, conn):
        from unittest.mock import MagicMock

        from mediaman.platform.http import SafeHTTPError

        _, second = self._two_claims(conn)
        mailgun = MagicMock()
        mailgun.send.side_effect = SafeHTTPError(503, "", "mailgun")

        self._process(conn, second, mailgun)

        assert self._state(conn) == (0, None)


class TestUnsentNoticeIsAskedPerSeason:
    def _ask(self, conn, **kw):
        from mediaman.domain.downloads.notifications import has_unsent_notification

        return has_unsent_notification(
            conn, email="user@example.com", service="sonarr", tmdb_id=5, tvdb_id=9, **kw
        )

    def test_a_season_notice_does_not_cover_the_whole_show(self, conn):
        insert_download_notification(
            conn, media_type="tv", service="sonarr", tmdb_id=5, tvdb_id=9, season_number=2
        )

        assert self._ask(conn) is False
        assert self._ask(conn, season_number=2) is True
        assert self._ask(conn, season_number=3) is False

    def test_a_whole_show_notice_is_found_for_the_whole_show_only(self, conn):
        insert_download_notification(conn, media_type="tv", service="sonarr", tmdb_id=5, tvdb_id=9)

        assert self._ask(conn) is True
        assert self._ask(conn, season_number=2) is False


class TestAnAddressSharedByTwoAccounts:
    @staticmethod
    def _users(conn):
        conn.executemany(
            "INSERT INTO admin_users (username, password_hash, created_at, email)"
            " VALUES (?, 'h', '2026', ?)",
            [("amy", "shared@example.com"), ("bob", "shared@example.com")],
        )
        conn.commit()

    def test_another_accounts_pending_notice_at_the_same_address_is_not_this_persons(self, conn):
        from mediaman.domain.downloads.notifications import has_unsent_notification

        self._users(conn)
        insert_download_notification(conn, email="shared@example.com", username="amy", tmdb_id=42)

        assert not has_unsent_notification(
            conn,
            email="shared@example.com",
            username="bob",
            service="radarr",
            tmdb_id=42,
        )
        assert has_unsent_notification(
            conn,
            email="shared@example.com",
            username="amy",
            service="radarr",
            tmdb_id=42,
        )


class TestANotificationWaitingForMonthsExpires:
    """One still unsent after 90 days is of a title that is not coming: it stops being checked."""

    @staticmethod
    def _days_old(days: int) -> str:
        from datetime import datetime

        return (datetime.now(UTC) - timedelta(days=days)).isoformat()

    def test_it_is_no_longer_claimed_to_be_checked(self, conn):
        from mediaman.domain.downloads._notification_claims import (
            _claim_pending_notifications,
        )

        insert_download_notification(conn, tmdb_id=1, created_at=self._days_old(91))
        young = insert_download_notification(conn, tmdb_id=2, created_at=self._days_old(89))

        assert [r.id for r in _claim_pending_notifications(conn)] == [young]

    def test_asking_for_the_title_again_starts_a_new_one(self, conn):
        from mediaman.domain.downloads.notifications import (
            has_unsent_notification,
            record_download_notification,
        )

        insert_download_notification(conn, tmdb_id=1, created_at=self._days_old(91))
        asked = {"email": "user@example.com", "service": "radarr", "tmdb_id": 1}
        assert not has_unsent_notification(conn, **asked)

        record_download_notification(conn, title="Test Movie", media_type="movie", **asked)

        assert has_unsent_notification(conn, **asked)
        assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 2


class TestReadyMailFollowsTheUser:
    """A ready mail goes to the asker's address and choice at send time."""

    @pytest.fixture
    def tick(self, conn, monkeypatch, engine):
        from unittest.mock import MagicMock

        from mediaman.domain.downloads import notifications
        from mediaman.domain.downloads.notifications import check_download_notifications

        monkeypatch.setattr(notifications, "_is_backed_off", lambda *a: False)
        insert_settings(
            conn,
            mailgun_domain="test.example.com",
            mailgun_api_key="dummy-key",
            mailgun_from_address="noreply@test.example.com",
            base_url="https://mm.example",
        )
        mailgun = MagicMock()
        monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **kw: mailgun)

        def run():
            check_download_notifications(conn, secret_key="x" * 64)
            return mailgun

        return run

    @staticmethod
    def _user(conn, email, **choices):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email, notify_ready)"
            " VALUES ('casey', 'x', '2026-01-01', ?, ?)",
            (email, int(choices.get("ready", True))),
        )

    @staticmethod
    def _ask(conn, email="old@example.com", username="casey"):
        return insert_download_notification(
            conn, email=email, title="Dune", tmdb_id=42, username=username
        )

    @staticmethod
    def _notified(conn, row_id):
        return conn.execute(
            "SELECT notified FROM download_notifications WHERE id = ?", (row_id,)
        ).fetchone()[0]

    def test_it_goes_to_the_address_the_user_has_now(self, conn, tick, engine):
        _have_film(engine, 42)
        self._user(conn, "new@example.com")
        self._ask(conn)

        mailgun = tick()

        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["new@example.com"]

    def test_a_row_that_names_nobody_keeps_its_stored_address(self, conn, tick, engine):
        _have_film(engine, 42)
        self._user(conn, "new@example.com")
        self._ask(conn, username=None)

        mailgun = tick()

        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["old@example.com"]

    def test_with_ready_mails_off_the_row_is_closed_unsent(self, conn, tick, engine):
        _have_film(engine, 42)
        self._user(conn, "new@example.com", ready=False)
        row_id = self._ask(conn)

        mailgun = tick()

        assert mailgun.send.call_count == 0
        assert self._notified(conn, row_id) == 1

    def test_a_user_with_no_email_waits_while_it_downloads(self, conn, tick, engine):
        self._user(conn, None)
        row_id = self._ask(conn, email="")
        mailgun = tick()
        assert mailgun.send.call_count == 0
        assert self._notified(conn, row_id) == 0

        conn.execute("UPDATE admin_users SET email = 'casey@example.com'")
        _have_film(engine, 42)
        tick()
        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["casey@example.com"]

    def test_a_user_with_no_email_when_it_is_ready_is_never_mailed_it(self, conn, tick, engine):
        _have_film(engine, 42)
        self._user(conn, None)
        row_id = self._ask(conn, email="")

        mailgun = tick()
        assert self._notified(conn, row_id) == 1

        conn.execute("UPDATE admin_users SET email = 'casey@example.com'")
        tick()
        assert mailgun.send.call_count == 0

    def test_the_foot_says_why_and_links_the_users_notification_settings(self, conn, tick, engine):
        _have_film(engine, 42)
        self._user(conn, "new@example.com")
        self._ask(conn)

        html = tick().send.call_args.kwargs["html"]

        assert "You get this because you asked for it." in html
        settings = "https://mm.example/login?next=%2F%3Fyou%3Dprofile%2Fnotifications"
        assert f'href="{settings}"' in html

    def test_a_mail_to_no_user_has_no_settings_link(self, conn, tick, engine):
        _have_film(engine, 42)
        self._ask(conn, username=None)

        html = tick().send.call_args.kwargs["html"]

        assert "Notification settings" not in html


class TestAnAddresslessRequest:
    @staticmethod
    def _record(conn, **fields):
        from mediaman.domain.downloads.notifications import record_download_notification

        row = {"title": "Dune", "media_type": "movie", "service": "radarr", "tmdb_id": 42}
        record_download_notification(conn, **(row | fields))

    def test_asking_again_after_adding_an_email_adds_no_second_notice(self, conn):
        self._record(conn, email="", username="casey")
        self._record(conn, email="casey@example.com", username="casey")

        assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 1

    def test_two_users_with_no_email_each_get_their_own_notice(self, conn):
        self._record(conn, email="", username="casey")
        self._record(conn, email="", username="robin")

        assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 2
