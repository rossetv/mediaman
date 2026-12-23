"""One check sends a person one mail of a kind, whatever number of titles it is about, and never
one of them twice."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.downloads import _notification_backoff, request_updates
from mediaman.domain.downloads._notification_claims import STRANDED_CLAIM_GRACE_SECONDS
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.mail.choices import set_choices
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_admin_user, insert_download_notification, insert_settings

KEY = "k" * 64
SITE = "https://media.example.com"
NOW = datetime.now(UTC)


class Killed(BaseException):
    """The process ended here."""


@pytest.fixture
def path(tmp_path) -> str:
    return str(tmp_path / "mm.db")


@pytest.fixture
def conn(path):
    conn = init_db(path)
    with conn:
        insert_settings(conn, base_url=SITE)
    for name in ("mia", "ben"):
        insert_admin_user(conn, username=name, role="viewer")
        with conn:
            conn.execute(
                "UPDATE admin_users SET email = ? WHERE username = ?",
                (f"{name}@example.com", name),
            )
    yield conn
    conn.close()


@pytest.fixture
def mailer(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda *a, **k: client)
    return client


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(_notification_backoff, "_backoff_state", {})


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine(now=NOW)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _film_is_here(engine: FakeEngine, tmdb_id: int) -> None:
    key = TitleKey("movie", tmdb_id)
    engine.know_movie(tmdb_id, f"Film {tmdb_id}", year=2025)
    engine.add_title(key)
    engine.offer(Release(key, f"g{tmdb_id}", 1, "Indexer A", f"Film.{tmdb_id}", "1080p", 1000, 1))
    engine.run_searches()
    for item in engine.queue():
        engine.finish(item.ref)


def _ask(conn, tmdb_id: int, who: str = "mia", **fields) -> int:
    row = {"title": f"Film {tmdb_id}", "tmdb_id": tmdb_id, "username": who}
    created = (NOW - timedelta(hours=2)).isoformat()
    return insert_download_notification(
        conn, **({**row, "email": f"{who}@example.com", "created_at": created} | fields)
    )


def _check(conn) -> None:
    check_download_notifications(conn, KEY)


def _sent(mailer) -> list[tuple[str, str]]:
    return [(c.kwargs["to"], c.kwargs["subject"]) for c in mailer.send.call_args_list]


def _waiting(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM download_notifications WHERE notified != 1"
    ).fetchone()[0]


def _an_hour_on(conn) -> None:
    """What was claimed or sent now, was so before the grace a crashed worker's rows get."""
    old = (datetime.now(UTC) - timedelta(seconds=STRANDED_CLAIM_GRACE_SECONDS + 60)).isoformat()
    conn.execute(
        "UPDATE download_notifications SET claimed_at = ?,"
        " ready_sent_at = CASE WHEN ready_sent_at IS NOT NULL THEN ? END WHERE notified = 2",
        (old, old),
    )
    conn.commit()
    _notification_backoff._backoff_state.clear()


class TestReady:
    def test_what_is_ready_in_one_check_is_one_mail_a_person(self, conn, engine, mailer):
        for tmdb_id in (1, 2, 3):
            _ask(conn, tmdb_id)
            _film_is_here(engine, tmdb_id)
        _ask(conn, 2, "ben")

        _check(conn)

        assert _sent(mailer) == [
            ("mia@example.com", "Ready: Film 1 and 2 more"),
            ("ben@example.com", "Ready: Film 2"),
        ]
        assert _waiting(conn) == 0

    def test_a_title_that_is_ready_waits_for_no_other(self, conn, engine, mailer):
        _ask(conn, 1)
        _ask(conn, 2)
        _film_is_here(engine, 1)

        _check(conn)
        assert _sent(mailer) == [("mia@example.com", "Ready: Film 1")]

        _film_is_here(engine, 2)
        _notification_backoff._backoff_state.clear()
        _check(conn)
        assert _sent(mailer)[1:] == [("mia@example.com", "Ready: Film 2")]

    def test_a_request_from_an_emailed_link_is_in_the_mail_of_the_account_it_went_to(
        self, conn, engine, mailer
    ):
        _ask(conn, 1)
        _ask(conn, 2, username=None, email="MIA@example.com")
        for tmdb_id in (1, 2):
            _film_is_here(engine, tmdb_id)

        _check(conn)

        assert _sent(mailer) == [("mia@example.com", "Ready: Film 1 and 1 more")]

    def test_two_seasons_of_one_show_are_one_title(self, conn, engine, mailer):
        engine.know_show(
            5, "Salt Road", tvdb_id=9, seasons={1: [date(2025, 1, 1)], 2: [date(2025, 2, 1)]}
        )
        key = TitleKey("tv", 5)
        engine.add_title(key)
        for season in (1, 2):
            _ask(
                conn,
                5,
                title="Salt Road",
                media_type="tv",
                service="sonarr",
                tvdb_id=9,
                season_number=season,
            )
            episodes = (EpisodeRef(season, 1),)
            engine.offer(
                Release(key, f"s{season}", 1, "Indexer A", "S", "1080p", 1000, 1, episodes)
            )
        engine.run_searches()
        for item in engine.queue():
            engine.finish(item.ref)

        _check(conn)

        assert _sent(mailer) == [("mia@example.com", "Ready: Salt Road, seasons 1 and 2")]

    def test_a_restart_in_the_middle_of_a_send_sends_nobody_a_second_one(
        self, conn, path, engine, mailer
    ):
        for tmdb_id, who in ((1, "mia"), (2, "mia"), (3, "ben")):
            _ask(conn, tmdb_id, who)
            _film_is_here(engine, tmdb_id)
        out: list[str] = []

        def die(**mail):
            out.append(mail["to"])
            raise Killed

        mailer.send.side_effect = die
        with pytest.raises(Killed):
            _check(conn)

        after = init_db(path)
        _an_hour_on(after)
        mailer.send.side_effect = lambda **mail: out.append(mail["to"])
        _check(after)
        _check(after)

        assert out == ["mia@example.com", "ben@example.com"]
        assert _waiting(after) == 0

    @pytest.mark.parametrize(
        ("failure", "comes_back"),
        [
            (SafeHTTPError(503, "down", "https://mail.example"), True),
            (SafeHTTPError(429, "slow down", "https://mail.example"), True),
            (requests.exceptions.ConnectTimeout("no route"), True),
            (requests.exceptions.SSLError("bad certificate"), True),
            (MailTransportError("SMTPServerDisconnected"), True),
            (requests.exceptions.ReadTimeout("no answer"), False),
            (requests.exceptions.ConnectionError("reset by peer"), False),
            (SafeHTTPError(504, "upstream timed out", "https://mail.example"), False),
            (MailTransportError("TimeoutError", maybe_sent=True), False),
        ],
        ids=lambda v: "" if isinstance(v, bool) else f"{type(v).__name__}-{v}"[:40],
    )
    def test_a_mail_is_tried_again_only_when_the_provider_surely_has_not_taken_it(
        self, conn, engine, mailer, failure, comes_back
    ):
        for tmdb_id in (1, 2):
            _ask(conn, tmdb_id)
            _film_is_here(engine, tmdb_id)
        mailer.send.side_effect = failure
        _check(conn)
        mailer.send.side_effect = None
        _an_hour_on(conn)

        _check(conn)

        assert _sent(mailer) == [("mia@example.com", "Ready: Film 1 and 1 more")] * (
            2 if comes_back else 1
        )
        assert _waiting(conn) == 0

    def test_a_failure_the_http_client_reports_counts_by_what_caused_it(self, conn, engine, mailer):
        _ask(conn, 1)
        _film_is_here(engine, 1)
        lost = SafeHTTPError(0, "transport error: ReadTimeout", "https://mail.example")
        lost.__cause__ = requests.exceptions.ReadTimeout("no answer")
        mailer.send.side_effect = lost

        _check(conn)
        _an_hour_on(conn)
        _check(conn)

        assert mailer.send.call_count == 1

    def test_nothing_goes_out_that_cannot_be_written_down_first(self, conn, engine, mailer):
        _ask(conn, 1)
        _film_is_here(engine, 1)
        conn.execute(
            "CREATE TRIGGER full BEFORE UPDATE OF ready_sent_at ON download_notifications"
            " WHEN NEW.ready_sent_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )

        _check(conn)
        assert _sent(mailer) == []

        conn.execute("DROP TRIGGER full")
        _notification_backoff._backoff_state.clear()
        _check(conn)
        assert _sent(mailer) == [("mia@example.com", "Ready: Film 1")]

    def test_one_taken_back_while_the_mail_is_made_is_left_out_of_it(
        self, conn, engine, mailer, monkeypatch
    ):
        from mediaman.domain.downloads import notifications

        first, second = _ask(conn, 1), _ask(conn, 2)
        for tmdb_id in (1, 2):
            _film_is_here(engine, tmdb_id)
        real = notifications.begin_send

        def begin(conn, rows):
            conn.execute(
                "UPDATE download_notifications SET notified = 1, claimed_at = NULL WHERE id = ?",
                (first,),
            )
            return real(conn, rows)

        monkeypatch.setattr(notifications, "begin_send", begin)

        _check(conn)

        assert _sent(mailer) == [("mia@example.com", "Ready: Film 2")]
        assert (
            conn.execute(
                "SELECT id FROM download_notifications WHERE ready_sent_at IS NOT NULL"
            ).fetchall()[0][0]
            == second
        )


def _searching(*tmdb_ids: int) -> list[dict]:
    since = NOW.timestamp() - 2 * 3600
    return [{"kind": "movie", "tmdb_id": n, "searching_since": since} for n in tmdb_ids]


def _pass(conn, *tmdb_ids: int) -> None:
    request_updates.send_request_updates(conn, KEY, _searching(*tmdb_ids), now=NOW.timestamp())


class TestUpdates:
    def test_still_looking_and_couldnt_find_are_one_mail_each(self, conn, mailer):
        for tmdb_id in (1, 2, 3, 4):
            _ask(conn, tmdb_id)
        _ask(conn, 1, "ben")
        for tmdb_id in (3, 4):
            request_updates.close_given_up(conn, {"kind": "movie", "tmdb_id": tmdb_id}, None)

        _pass(conn, 1, 2)
        _pass(conn, 1, 2)

        assert _sent(mailer) == [
            ("mia@example.com", "Couldn’t find: Film 3 and 1 more"),
            ("mia@example.com", "Still looking: Film 1 and 1 more"),
            ("ben@example.com", "Still looking: Film 1"),
        ]

    def test_a_restart_in_the_middle_of_a_send_sends_nobody_a_second_one(self, conn, path, mailer):
        _ask(conn, 1)
        _ask(conn, 2)
        mailer.send.side_effect = Killed
        with pytest.raises(Killed):
            _pass(conn, 1, 2)
        mailer.send.side_effect = None

        after = init_db(path)
        _pass(after, 1, 2)

        assert mailer.send.call_count == 1

    @pytest.mark.parametrize(
        ("failure", "sends"),
        [
            (SafeHTTPError(503, "down", "https://mail.example"), 2),
            (requests.exceptions.ReadTimeout("no answer"), 1),
        ],
    )
    def test_the_whole_mail_is_tried_again_only_when_it_surely_did_not_go(
        self, conn, mailer, failure, sends
    ):
        _ask(conn, 1)
        _ask(conn, 2)
        mailer.send.side_effect = failure
        _pass(conn, 1, 2)
        mailer.send.side_effect = None

        _pass(conn, 1, 2)

        assert _sent(mailer) == [("mia@example.com", "Still looking: Film 1 and 1 more")] * sends


class TestTheChoice:
    def test_a_stopped_address_gets_nothing_even_for_a_link_that_names_no_account(
        self, conn, engine, mailer
    ):
        _ask(conn, 1, username=None)
        _ask(conn, 2, username=None)
        _film_is_here(engine, 1)
        set_choices(conn, "mia", ready=False, updates=False)

        _check(conn)
        _pass(conn, 2)

        assert _sent(mailer) == []

    def test_each_mail_can_be_stopped_from_the_mail_program(self, conn, engine, mailer):
        from mediaman.platform.crypto import validate_unsubscribe_token

        _ask(conn, 1)
        _ask(conn, 2)
        _film_is_here(engine, 1)

        _check(conn)
        _pass(conn, 2)

        for call in mailer.send.call_args_list:
            link = call.kwargs["unsubscribe_url"]
            assert link.startswith(f"{SITE}/unsubscribe?token=") and link in call.kwargs["html"]
            payload = validate_unsubscribe_token(link.partition("token=")[2], KEY)
            assert payload is not None
            assert (payload["email"], payload["what"]) == ("mia@example.com", "asked")
        assert mailer.send.call_count == 2


_BEFORE = """
CREATE TABLE download_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, title TEXT NOT NULL,
    media_type TEXT NOT NULL, tmdb_id INTEGER, service TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, tvdb_id INTEGER,
    claimed_at TEXT, season_number INTEGER, username TEXT, looking_sent_at TEXT,
    gave_up_at TEXT, gave_up_seasons TEXT, gave_up_sent_at TEXT, unread_ask TEXT
);
"""


def test_after_the_update_what_a_killed_check_had_only_claimed_is_still_mailed(
    path, engine, mailer
):
    """The older version gave a row a stamp of its own just before its mail went, so rows that
    share one were claimed by one check and not mailed yet."""
    batch, own = ((NOW - timedelta(hours=h)).isoformat() for h in (3, 2))
    old = sqlite3.connect(path)
    old.executescript(_BEFORE)
    # Being mailed; two waiting their turn; one waiting beside a row its check closed unsent.
    other = (NOW - timedelta(hours=4)).isoformat()
    rows = [(1, 2, own), (2, 2, batch), (3, 2, batch), (4, 2, other), (5, 1, other)]
    old.executemany(
        "INSERT INTO download_notifications (email, title, media_type, service, created_at,"
        " tmdb_id, notified, claimed_at)"
        f" VALUES ('mia@example.com', 'Film', 'movie', 'radarr', '{other}', ?, ?, ?)",
        rows,
    )
    old.commit()
    old.close()
    conn = init_db(path)
    for tmdb_id in range(1, 6):
        _film_is_here(engine, tmdb_id)

    _check(conn)

    assert [subject for _, subject in _sent(mailer)] == ["Ready: Film and 2 more"]
    mailed = conn.execute(
        "SELECT tmdb_id FROM download_notifications WHERE ready_sent_at IS NOT NULL ORDER BY 1"
    ).fetchall()
    assert [r[0] for r in mailed] == [1, 2, 3, 4]


def test_after_the_update_nothing_the_older_version_mailed_is_mailed_again(path, engine, mailer):
    then = (NOW - timedelta(hours=3)).isoformat()
    old = sqlite3.connect(path)
    old.executescript(_BEFORE)
    # Mailed; on its way out as the older version ended; told of the search; still waiting.
    later = (NOW - timedelta(hours=2)).isoformat()
    rows = [(1, 1, then, None), (2, 2, later, None), (3, 0, None, then), (4, 0, None, None)]
    old.executemany(
        "INSERT INTO download_notifications (email, title, media_type, service, created_at,"
        " tmdb_id, notified, claimed_at, looking_sent_at)"
        f" VALUES ('mia@example.com', 'Film', 'movie', 'radarr', '{then}', ?, ?, ?, ?)",
        rows,
    )
    old.commit()
    old.close()
    conn = init_db(path)
    for tmdb_id in (1, 2, 4):
        _film_is_here(engine, tmdb_id)

    _check(conn)
    _pass(conn, 3)

    assert len(_sent(mailer)) == 1
    mailed = conn.execute(
        "SELECT tmdb_id FROM download_notifications WHERE ready_sent_at IS NOT NULL ORDER BY 1"
    ).fetchall()
    assert [r[0] for r in mailed] == [1, 2, 4]
