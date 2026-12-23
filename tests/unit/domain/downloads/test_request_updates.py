"""The one mail a requester gets while a title is not there."""

from __future__ import annotations

import logging
import smtplib
import time
from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import request_updates
from mediaman.domain.downloads._notification_claims import _claim_pending_notifications
from mediaman.domain.downloads.request_updates import Sought
from mediaman.domain.engine.api import SeasonState, TitleKey
from mediaman.domain.mail.plaintext import html_to_text
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_download_notification
from tests.helpers.fake_engine import FakeEngine

NOW = time.time()
HOUR = 3600


def _iso(seconds_ago: float) -> str:
    return datetime.fromtimestamp(NOW - seconds_ago, UTC).isoformat()


@pytest.fixture
def mailgun(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda conn, key: client)
    return client


def _film(searching_for: float = 2 * HOUR, **fields) -> Sought:
    return Sought(TitleKey("movie", 42), NOW - searching_for, **fields)


def _season(number: int, with_file: int = 0, aired: int = 9, **fields) -> SeasonState:
    counts = {"episodes": aired, "missing": aired - with_file, "stopped": 0} | fields
    return SeasonState(
        number, wanted=True, evicted=False, aired=aired, with_file=with_file, next_airing=None,
        active=True, **counts,
    )  # fmt: skip


def _show(season: int = 1, *states: SeasonState, **fields) -> Sought:
    seasons = states or (_season(1), _season(2, aired=0))
    return Sought(TitleKey("tv", 4), NOW - 2 * HOUR, season, 99, seasons=seasons, **fields)


def _ask(conn, **fields) -> int:
    row = {"email": "a@example.com", "title": "Dune", "tmdb_id": 42, "created_at": _iso(2 * HOUR)}
    return insert_download_notification(conn, **{**row, **fields})


def _ask_show(conn, season_number=None) -> int:
    return _ask(
        conn,
        title="Severance",
        media_type="tv",
        service="sonarr",
        tmdb_id=None,
        tvdb_id=99,
        season_number=season_number,
    )


def _pass(conn, searched) -> None:
    request_updates.send_request_updates(conn, "key", searched, now=NOW)


def _subjects(mailgun) -> list[str]:
    return [c.kwargs["subject"] for c in mailgun.send.call_args_list]


def _row(conn, row_id):
    return conn.execute("SELECT * FROM download_notifications WHERE id = ?", (row_id,)).fetchone()


def test_an_episode_found_and_in_line_is_not_looked_for():
    engine = FakeEngine(now=datetime(2026, 1, 1, tzinfo=UTC))
    key = TitleKey("tv", 4)
    engine.know_show(4, "Salt Road", tvdb_id=99, seasons={1: [date(2020, 1, 1)]})
    engine.add_title(key)
    engine.searched(key, 1, outcome="in_line")

    assert request_updates.sought(engine, date(2026, 1, 1)) == []


@pytest.mark.parametrize(
    ("searched_ago", "mails"), [(10, 1), (HOUR, 0)], ids=["since-the-ask", "before-the-ask"]
)
def test_only_left_out_posts_are_mailed_at_once_after_a_search_of_the_ask_s_own(
    conn, mailgun, searched_ago, mails
):
    now = datetime.fromtimestamp(NOW - searched_ago, UTC)
    engine = FakeEngine(now=now)
    key = TitleKey("movie", 42)
    engine.know_movie(42, "Dune", year=2024)
    engine.add_title(key)
    engine.searched(key, outcome="all_left_out")
    _ask(conn, created_at=_iso(600))

    _pass(conn, request_updates.sought(engine, now.date()))

    assert mailgun.send.call_count == mails


def test_nothing_is_mailed_as_not_found_before_a_search_has_ended_with_nothing(conn, mailgun):
    _ask(conn)

    _pass(conn, [_film(sought=False)])

    assert mailgun.send.call_count == 0


class TestStillLooking:
    def test_goes_once_the_title_has_been_searched_for_an_hour(self, conn, mailgun):
        _ask(conn)

        _pass(conn, [_film(searching_for=HOUR - 60)])
        assert mailgun.send.call_count == 0

        _pass(conn, [_film(searching_for=HOUR + 60)])
        assert _subjects(mailgun) == ["Still looking: Dune"]
        assert mailgun.send.call_args.kwargs["to"] == "a@example.com"

    def test_a_second_pass_sends_none(self, conn, mailgun):
        _ask(conn)

        _pass(conn, [_film()])
        _pass(conn, [_film()])

        assert mailgun.send.call_count == 1

    def test_a_restart_sends_none_again(self, db_path, mailgun):
        first = init_db(str(db_path))
        _ask(first)
        _pass(first, [_film()])
        first.close()

        again = init_db(str(db_path))
        _pass(again, [_film()])
        again.close()

        assert mailgun.send.call_count == 1

    def test_a_request_made_within_the_hour_waits(self, conn, mailgun):
        _ask(conn, created_at=_iso(HOUR - 60))

        _pass(conn, [_film(searching_for=30 * HOUR)])

        assert mailgun.send.call_count == 0

    @pytest.mark.parametrize("notified", [1, 2])
    def test_a_request_sent_or_being_sent_gets_none(self, conn, mailgun, notified):
        _ask(conn, notified=notified)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0

    def test_another_title_gets_none(self, conn, mailgun):
        _ask(conn, tmdb_id=43)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0

    def test_a_show_mails_the_rows_of_the_seasons_looked_for(self, conn, mailgun):
        whole = _ask_show(conn)
        first = _ask_show(conn, season_number=1)
        unaired = _ask_show(conn, season_number=2)
        other = _ask_show(conn, season_number=3)

        _pass(conn, [_show()])

        # The whole show covers the season asked for beside it.
        assert _subjects(mailgun) == ["Still looking: Severance"]
        sent = {i for i in (whole, first, unaired, other) if _row(conn, i)["looking_sent_at"]}
        assert sent == {whole, first}

    def test_a_failed_send_is_tried_again_next_pass(self, conn, mailgun):
        _ask(conn)
        mailgun.send.side_effect = [SafeHTTPError(503, "", "mailgun"), None]

        _pass(conn, [_film()])
        _pass(conn, [_film()])

        assert mailgun.send.call_count == 2

    def test_nothing_is_sent_or_claimed_without_mail_set_up(self, conn, monkeypatch):
        monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda conn, key: None)
        row_id = _ask(conn)

        _pass(conn, [_film()])

        assert _row(conn, row_id)["looking_sent_at"] is None

    def test_an_address_mailgun_refuses_is_given_up_and_not_logged(self, conn, mailgun, caplog):
        row_id = _ask(conn, email="bad@example.com")
        mailgun.send.side_effect = SafeHTTPError(
            400, "{'message': \"'to' parameter is not a valid address. bad@example.com\"}", "x"
        )

        with caplog.at_level(logging.INFO):
            _pass(conn, [_film()])
            _pass(conn, [_film()])

        assert mailgun.send.call_count == 1
        assert _row(conn, row_id)["notified"] == 1
        assert "bad@example.com" not in caplog.text

    @pytest.mark.parametrize(
        ("refusal", "given_up"),
        [
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"5.1.1 no such user")}), True),
            (smtplib.SMTPDataError(554, b"5.1.3 bad address syntax"), True),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"5.7.1 relay denied")}), False),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (451, b"4.2.0 try later")}), False),
            (smtplib.SMTPSenderRefused(550, b"5.1.8 bad sender", "m@example.com"), False),
            (
                smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"relay not permitted")}),
                False,
            ),
            (smtplib.SMTPRecipientsRefused({"a@example.com": (552, b"5.2.2 mailbox full")}), False),
            (
                smtplib.SMTPRecipientsRefused({"a@example.com": (554, b"Client host blocked")}),
                False,
            ),
        ],
    )
    def test_an_smtp_server_refusing_the_address_for_good_is_given_up(
        self, conn, mailgun, refusal, given_up
    ):
        row_id = _ask(conn, email="bad@example.com")
        error = MailTransportError("x")
        error.__cause__ = refusal
        mailgun.send.side_effect = error

        _pass(conn, [_film()])
        _pass(conn, [_film()])

        assert mailgun.send.call_count == (1 if given_up else 2)
        assert (_row(conn, row_id)["notified"] == 1) is given_up


class TestWhatItSays:
    def _told(self, mailgun) -> tuple[str, str]:
        said = mailgun.send.call_args.kwargs
        return said["subject"], html_to_text(said["html"])

    def test_one_given_up_is_told_at_once_and_its_ready_mail_still_waits(self, conn, mailgun):
        row_id = _ask(conn, created_at=_iso(60))

        _pass(conn, [_film(searching_for=60, gave_up=True)])
        _pass(conn, [_film(gave_up=True)])

        assert mailgun.send.call_count == 1
        subject, text = self._told(mailgun)
        assert subject == "Still looking: Dune"
        assert "No copy found yet. We’ll keep looking and tell you." in text
        assert [r.id for r in _claim_pending_notifications(conn)] == [row_id]

    @pytest.mark.parametrize("season", [1, None], ids=["season", "show"])
    def test_a_season_partly_here_says_how_much_is(self, conn, mailgun, season):
        _ask_show(conn, season)

        _pass(conn, [_show(1, _season(1, with_file=5, aired=6))])

        subject, text = self._told(mailgun)
        assert subject == "Still looking: Severance" + (", season 1" if season else "")
        assert "5 of 6 episodes are ready. We’ll keep looking for the rest and tell you." in text
        assert "Not available" not in text

    def test_a_show_with_more_on_its_way_waits_for_that(self, conn, mailgun):
        _ask_show(conn)

        _pass(conn, [_show(coming=frozenset({1}))])
        assert mailgun.send.call_count == 0

        _pass(conn, [_show()])
        assert mailgun.send.call_count == 1

    def test_missing_specials_are_no_news_to_who_asked_for_the_show(self, conn, mailgun):
        _ask_show(conn)

        _pass(conn, [_show(0, _season(0), _season(1, with_file=9))])

        assert mailgun.send.call_count == 0

    def test_one_mail_that_cannot_be_built_leaves_the_others_mailed(
        self, conn, mailgun, monkeypatch
    ):
        broken = _ask(conn, email="broken@example.com")
        _ask(conn, email="fine@example.com")
        render = request_updates.build_request_mail

        def render_or_fail(mail, news, *args, **kwargs):
            if news[0].row.id == broken:
                raise KeyError("template")
            return render(mail, news, *args, **kwargs)

        monkeypatch.setattr(request_updates, "build_request_mail", render_or_fail)

        _pass(conn, [_film()])

        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["fine@example.com"]
        assert _row(conn, broken)["looking_sent_at"] is None


class TestTwoPassesAtOnce:
    """A pass that finds a row due while another is mailing it sends nothing more."""

    @pytest.fixture
    def overlapping(self, conn, monkeypatch):
        render = request_updates.build_request_mail
        nested = []

        def render_then_let_another_pass_run(*args, **kwargs):
            if not nested:
                nested.append(True)
                _pass(conn, [_film()])
            return render(*args, **kwargs)

        monkeypatch.setattr(request_updates, "build_request_mail", render_then_let_another_pass_run)

    def test_still_looking_goes_once(self, conn, mailgun, overlapping):
        _ask(conn)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 1

    def test_a_row_the_ready_mail_claims_meanwhile_gets_no_still_looking(
        self, conn, mailgun, monkeypatch
    ):
        render = request_updates.build_request_mail

        def render_while_the_ready_mail_claims(*args, **kwargs):
            _claim_pending_notifications(conn)
            return render(*args, **kwargs)

        monkeypatch.setattr(
            request_updates, "build_request_mail", render_while_the_ready_mail_claims
        )
        _ask(conn)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0


class TestThroughTheChosenProvider:
    @pytest.fixture
    def ses(self, conn, monkeypatch):
        from tests.helpers.factories import insert_settings

        insert_settings(
            conn,
            mail_provider="ses",
            ses_region="eu-west-1",
            ses_access_key_id="AKIAIOSFODNN7EXAMPLE",
            ses_secret_access_key="ses-secret-test",
            ses_from_address="media@example.com",
            mailgun_domain="mg.example.com",
            mailgun_api_key="key-test",
            mailgun_from_address="media@example.com",
        )
        client = MagicMock()
        monkeypatch.setattr("mediaman.domain.mail.ses.SesClient", lambda *a, **kw: client)
        monkeypatch.setattr(
            "mediaman.domain.mail.mailgun.MailgunClient",
            lambda *a, **kw: pytest.fail("Mailgun used though Amazon SES is chosen"),
        )
        return client

    def test_amazon_ses_sends_it(self, conn, ses):
        _ask(conn)

        _pass(conn, [_film()])

        assert _subjects(ses) == ["Still looking: Dune"]

    def test_an_amazon_ses_refusal_is_tried_again_and_logged_masked_without_a_traceback(
        self, conn, ses, caplog
    ):
        row_id = _ask(conn, email="bob@example.com")
        ses.send.side_effect = [
            SafeHTTPError(
                400,
                '{"message":"Email address is not verified. The following identities failed '
                'the check in region EU-WEST-1: bob@example.com"}',
                "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails",
            ),
            None,
        ]

        _pass(conn, [_film()])
        assert _row(conn, row_id)["looking_sent_at"] is None
        _pass(conn, [_film()])

        assert ses.send.call_count == 2
        [record] = [r for r in caplog.records if "to be tried again" in r.getMessage()]
        assert "HTTP 400" in record.getMessage()
        assert "EU-WEST-1: b***@example.com" in record.getMessage()
        assert record.exc_info is None
        assert "bob@example.com" not in caplog.text

    def test_an_smtp_failure_is_tried_again_and_logged_masked(self, conn, monkeypatch, caplog):
        import smtplib

        from mediaman.domain.mail.sending import MailTransportError
        from tests.helpers.factories import insert_settings

        insert_settings(
            conn,
            mail_provider="smtp",
            smtp_host="smtp.example.com",
            smtp_from_address="media@example.com",
        )

        def refuse(**_kwargs):
            refused = smtplib.SMTPRecipientsRefused(
                {"a@example.com": (451, b"<a@example.com> later")}
            )
            raise MailTransportError(
                "SMTPRecipientsRefused", server="smtp.example.com:587"
            ) from refused

        smtp = MagicMock()
        smtp.send.side_effect = refuse
        monkeypatch.setattr("mediaman.domain.mail.smtp.SmtpClient", lambda *a, **kw: smtp)
        row_id = _ask(conn)

        _pass(conn, [_film()])

        assert _row(conn, row_id)["looking_sent_at"] is None
        [record] = [r for r in caplog.records if "to be tried again" in r.getMessage()]
        assert record.getMessage().endswith(": smtp.example.com:587 451 <a***@example.com> later")
        assert record.exc_info is None


class TestTheAskersChoice:
    @staticmethod
    def _user(conn, email, updates=True):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email, notify_updates)"
            " VALUES ('casey', 'x', '2026-01-01', ?, ?)",
            (email, int(updates)),
        )

    def test_it_goes_to_the_address_the_user_has_now(self, conn, mailgun):
        self._user(conn, "new@example.com")
        _ask(conn, username="casey")

        _pass(conn, [_film()])

        assert mailgun.send.call_args.kwargs["to"] == "new@example.com"

    def test_with_updates_off_none_goes_and_the_ready_mail_still_waits(self, conn, mailgun):
        self._user(conn, "new@example.com", updates=False)
        row_id = _ask(conn, username="casey")

        _pass(conn, [_film()])
        conn.execute("UPDATE admin_users SET notify_updates = 1")
        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0
        assert _row(conn, row_id)["notified"] == 0

    def test_an_update_due_while_the_user_has_no_email_is_not_sent_once_they_add_one(
        self, conn, mailgun
    ):
        self._user(conn, None)
        row_id = _ask(conn, email="", username="casey")

        _pass(conn, [_film()])
        conn.execute("UPDATE admin_users SET email = 'casey@example.com'")
        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0
        assert _row(conn, row_id)["notified"] == 0
