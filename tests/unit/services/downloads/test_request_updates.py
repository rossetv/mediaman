"""The "still looking" and "couldn't find it" mails a requester gets before a title is there."""

from __future__ import annotations

import logging
import smtplib
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from mediaman.db import init_db
from mediaman.services.downloads import request_updates
from mediaman.services.downloads._notification_claims import _claim_pending_notifications
from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail.sending import MailTransportError
from tests.helpers.factories import insert_download_notification

NOW = time.time()
HOUR = 3600


def _iso(seconds_ago: float) -> str:
    return datetime.fromtimestamp(NOW - seconds_ago, UTC).isoformat()


@pytest.fixture
def mailgun(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("mediaman.services.mail.provider.load_mailer", lambda conn, key: client)
    return client


def _film(searching_for: float = 2 * HOUR, **fields) -> dict:
    return {
        "kind": "movie",
        "dl_id": "radarr:Dune#42",
        "arr_id": 7,
        "tmdb_id": 42,
        "is_upcoming": False,
        "searching_since": NOW - searching_for,
        **fields,
    }


def _show(searching_for: float = 2 * HOUR) -> dict:
    return {
        "kind": "series",
        "dl_id": "sonarr:Severance",
        "arr_id": 9,
        "tvdb_id": 99,
        "is_upcoming": False,
        "searching_since": NOW - searching_for,
        "stuck_seasons": [
            {"number": 1, "missing_episodes": 9, "aired": 1, "monitored": 1},
            {"number": 2, "missing_episodes": 0, "aired": 0, "monitored": 1},
        ],
    }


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


def _pass(conn, cards) -> None:
    request_updates.send_request_updates(conn, "key", cards, now=NOW)


def _subjects(mailgun) -> list[str]:
    return [c.kwargs["subject"] for c in mailgun.send.call_args_list]


def _row(conn, row_id):
    return conn.execute("SELECT * FROM download_notifications WHERE id = ?", (row_id,)).fetchone()


class TestStillLooking:
    def test_goes_once_the_title_has_been_searched_for_an_hour(self, conn, mailgun):
        _ask(conn)

        _pass(conn, [_film(searching_for=HOUR - 60)])
        assert mailgun.send.call_count == 0

        _pass(conn, [_film(searching_for=HOUR + 60)])
        assert _subjects(mailgun) == ["Still looking for Dune"]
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

    def test_an_upcoming_title_gets_none(self, conn, mailgun):
        _ask(conn)

        _pass(conn, [_film(is_upcoming=True)])

        assert mailgun.send.call_count == 0

    @pytest.mark.parametrize("notified", [1, 2])
    def test_a_request_sent_or_being_sent_gets_none(self, conn, mailgun, notified):
        _ask(conn, notified=notified)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0

    def test_a_title_downloading_gets_none(self, conn, mailgun):
        _ask(conn)
        queued = _film()
        del queued["searching_since"]

        _pass(conn, [queued])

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

        assert sorted(_subjects(mailgun)) == [
            "Still looking for Severance",
            "Still looking for Severance season 1",
        ]
        sent = {i for i in (whole, first, unaired, other) if _row(conn, i)["looking_sent_at"]}
        assert sent == {whole, first}

    def test_a_failed_send_is_tried_again_next_pass(self, conn, mailgun):
        _ask(conn)
        mailgun.send.side_effect = [SafeHTTPError(503, "", "mailgun"), None]

        _pass(conn, [_film()])
        _pass(conn, [_film()])

        assert mailgun.send.call_count == 2

    def test_nothing_is_sent_or_claimed_without_mail_set_up(self, conn, monkeypatch):
        monkeypatch.setattr("mediaman.services.mail.provider.load_mailer", lambda conn, key: None)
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


class TestCouldNotFind:
    def test_an_abandoned_film_is_mailed_and_its_ready_mail_is_off(self, conn, mailgun):
        row_id = _ask(conn)

        request_updates.close_given_up(conn, _film(), None)
        _pass(conn, [])
        _pass(conn, [])

        assert _subjects(mailgun) == ["Couldn't find Dune"]
        assert _row(conn, row_id)["gave_up_at"] is not None
        assert _claim_pending_notifications(conn) == []

    def test_a_show_closes_only_the_seasons_given_up_and_names_them(self, conn, mailgun):
        whole = _ask_show(conn)
        given_up = _ask_show(conn, season_number=1)
        kept = _ask_show(conn, season_number=3)

        request_updates.close_given_up(conn, _show(), [1, 2])
        _pass(conn, [])

        assert sorted(_subjects(mailgun)) == [
            "Couldn't find Severance season 1",
            "Couldn't find Severance seasons 1 and 2",
        ]
        assert [_row(conn, i)["notified"] for i in (whole, given_up, kept)] == [1, 1, 0]

    def test_a_failed_send_is_tried_again_and_the_row_stays_closed(self, conn, mailgun):
        row_id = _ask(conn)
        mailgun.send.side_effect = [SafeHTTPError(503, "", "mailgun"), None]

        request_updates.close_given_up(conn, _film(), None)
        _pass(conn, [])
        assert _row(conn, row_id)["notified"] == 1
        _pass(conn, [])

        assert mailgun.send.call_count == 2
        assert _row(conn, row_id)["gave_up_sent_at"] is not None

    def test_a_give_up_older_than_a_week_is_no_longer_mailed(self, conn, mailgun):
        stale = _ask(conn, email="old@example.com")
        _ask(conn, email="new@example.com")
        request_updates.close_given_up(conn, _film(), None)
        conn.execute(
            "UPDATE download_notifications SET gave_up_at = CASE WHEN id = ? THEN ? ELSE ? END",
            (stale, _iso(8 * 24 * HOUR), _iso(6 * 24 * HOUR)),
        )
        conn.commit()

        _pass(conn, [])

        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["new@example.com"]

    def test_a_whole_show_request_stays_open_while_more_of_it_is_monitored(self, conn, mailgun):
        whole = _ask_show(conn)
        given_up = _ask_show(conn, season_number=1)

        request_updates.close_given_up(conn, _show(), [1])
        _pass(conn, [_show()])
        _pass(conn, [_show()])

        assert sorted(_subjects(mailgun)) == [
            "Couldn't find Severance season 1",
            "Couldn't find Severance season 1",
        ]
        assert [_row(conn, i)["notified"] for i in (whole, given_up)] == [0, 1]
        assert [r.id for r in _claim_pending_notifications(conn)] == [whole]

    def test_a_whole_show_request_closes_once_the_rest_is_given_up_with_one_mail(
        self, conn, mailgun
    ):
        whole = _ask_show(conn)
        show = _show()
        show["stuck_seasons"].append(
            {"number": 0, "missing_episodes": 3, "aired": 1, "monitored": 1}
        )

        request_updates.close_given_up(conn, show, [1])
        _pass(conn, [])
        show["stuck_seasons"][0]["monitored"] = 0
        request_updates.close_given_up(conn, show, [2])
        _pass(conn, [])

        assert _subjects(mailgun) == ["Couldn't find Severance season 1"]
        assert _row(conn, whole)["notified"] == 1

    def test_one_row_that_cannot_be_built_leaves_the_others_mailed(
        self, conn, mailgun, monkeypatch
    ):
        broken = _ask(conn, email="broken@example.com")
        _ask(conn, email="fine@example.com")
        render = request_updates.build_update_payload

        def render_or_fail(row, *args, **kwargs):
            if row.id == broken:
                raise KeyError("template")
            return render(row, *args, **kwargs)

        monkeypatch.setattr(request_updates, "build_update_payload", render_or_fail)
        request_updates.close_given_up(conn, _film(), None)

        _pass(conn, [])

        assert [c.kwargs["to"] for c in mailgun.send.call_args_list] == ["fine@example.com"]
        assert _row(conn, broken)["gave_up_sent_at"] is None


class TestTwoPassesAtOnce:
    """A pass that finds a row due while another is mailing it sends nothing more."""

    @pytest.fixture
    def overlapping(self, conn, monkeypatch):
        render = request_updates.build_update_payload
        nested = []

        def render_then_let_another_pass_run(*args, **kwargs):
            if not nested:
                nested.append(True)
                _pass(conn, [_film()])
            return render(*args, **kwargs)

        monkeypatch.setattr(
            request_updates, "build_update_payload", render_then_let_another_pass_run
        )

    def test_still_looking_goes_once(self, conn, mailgun, overlapping):
        _ask(conn)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 1

    def test_could_not_find_goes_once(self, conn, mailgun, overlapping):
        _ask(conn)
        request_updates.close_given_up(conn, _film(), None)

        _pass(conn, [])

        assert mailgun.send.call_count == 1

    def test_a_row_the_ready_mail_claims_meanwhile_gets_no_still_looking(
        self, conn, mailgun, monkeypatch
    ):
        render = request_updates.build_update_payload

        def render_while_the_ready_mail_claims(*args, **kwargs):
            _claim_pending_notifications(conn)
            return render(*args, **kwargs)

        monkeypatch.setattr(
            request_updates, "build_update_payload", render_while_the_ready_mail_claims
        )
        _ask(conn)

        _pass(conn, [_film()])

        assert mailgun.send.call_count == 0


class TestGivenUpRowsOnly:
    def test_a_row_mailed_ready_is_not_mailed_could_not_find(self, conn, mailgun):
        whole = _ask_show(conn)
        request_updates.close_given_up(conn, _show(), [1])
        conn.execute("UPDATE download_notifications SET notified = 1 WHERE id = ?", (whole,))
        conn.commit()

        _pass(conn, [])

        assert mailgun.send.call_count == 0

    def test_a_row_given_up_meanwhile_gets_no_still_looking(self, conn, mailgun, monkeypatch):
        _ask_show(conn)
        render = request_updates.build_update_payload
        closed = []

        def render_while_a_season_is_given_up(*args, **kwargs):
            if not closed:
                closed.append(True)
                request_updates.close_given_up(conn, _show(), [1])
            return render(*args, **kwargs)

        monkeypatch.setattr(
            request_updates, "build_update_payload", render_while_a_season_is_given_up
        )

        _pass(conn, [_show()])

        assert mailgun.send.call_count == 0

    def test_seasons_given_up_in_two_goes_are_mailed_together(self, conn, mailgun):
        _ask_show(conn)

        request_updates.close_given_up(conn, _show(), [1])
        request_updates.close_given_up(conn, _show(), [2])
        _pass(conn, [])

        assert _subjects(mailgun) == ["Couldn't find Severance seasons 1 and 2"]


class TestTheMails:
    @pytest.mark.parametrize("template", ["still_looking.html", "not_found.html"])
    def test_the_title_is_escaped(self, conn, template):
        from mediaman.services.downloads._notification_claims import ClaimedNotificationRow
        from mediaman.services.downloads._notification_email import build_update_payload

        row = ClaimedNotificationRow(
            id=1,
            email="a@example.com",
            title="<script>alert(1)</script>",
            media_type="movie",
            tmdb_id=None,
            tvdb_id=None,
            service="radarr",
            claimed_at="",
        )

        _, html = build_update_payload(row, template, "", {}, conn=conn)

        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_asking_again_after_a_give_up_waits_for_a_ready_mail(conn):
    from mediaman.services.downloads.notifications import record_notification_on_its_way

    _ask(conn)
    request_updates.close_given_up(conn, _film(), None)

    to_come = record_notification_on_its_way(
        conn,
        {"added": _iso(30 * 86_400), "hasFile": False},
        email="a@example.com",
        title="Dune",
        media_type="movie",
        service="radarr",
        tmdb_id=42,
    )

    assert to_come is True


def test_a_whole_show_request_partly_given_up_and_then_mailed_ready_counts_as_mailed(conn):
    from mediaman.services.downloads.notifications import record_notification_on_its_way

    whole = _ask_show(conn)
    request_updates.close_given_up(conn, _show(), [1])
    conn.execute("UPDATE download_notifications SET notified = 1 WHERE id = ?", (whole,))
    conn.commit()

    to_come = record_notification_on_its_way(
        conn,
        {"added": _iso(30 * 86_400), "seasons": []},
        email="a@example.com",
        title="Severance",
        media_type="tv",
        service="sonarr",
        tmdb_id=0,
        tvdb_id=99,
    )

    assert to_come is False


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
        monkeypatch.setattr("mediaman.services.mail.ses.SesClient", lambda *a, **kw: client)
        monkeypatch.setattr(
            "mediaman.services.mail.mailgun.MailgunClient",
            lambda *a, **kw: pytest.fail("Mailgun used though Amazon SES is chosen"),
        )
        return client

    def test_amazon_ses_sends_it(self, conn, ses):
        _ask(conn)

        _pass(conn, [_film()])

        assert _subjects(ses) == ["Still looking for Dune"]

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
        [record] = [r for r in caplog.records if "trying again later" in r.getMessage()]
        assert "HTTP 400" in record.getMessage()
        assert "EU-WEST-1: b***@example.com" in record.getMessage()
        assert record.exc_info is None
        assert "bob@example.com" not in caplog.text

    def test_an_smtp_failure_is_tried_again_and_logged_masked(self, conn, monkeypatch, caplog):
        import smtplib

        from mediaman.services.mail.sending import MailTransportError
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
        monkeypatch.setattr("mediaman.services.mail.smtp.SmtpClient", lambda *a, **kw: smtp)
        row_id = _ask(conn)

        _pass(conn, [_film()])

        assert _row(conn, row_id)["looking_sent_at"] is None
        [record] = [r for r in caplog.records if "trying again later" in r.getMessage()]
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

    def test_with_updates_off_no_couldnt_find_goes(self, conn, mailgun):
        self._user(conn, "new@example.com", updates=False)
        _ask(conn, username="casey")

        request_updates.close_given_up(conn, _film(), None)
        _pass(conn, [])

        assert mailgun.send.call_count == 0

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

    def test_a_couldnt_find_due_while_the_user_has_no_email_is_not_sent_once_they_add_one(
        self, conn, mailgun
    ):
        self._user(conn, None)
        _ask(conn, email="", username="casey")

        request_updates.close_given_up(conn, _film(), None)
        _pass(conn, [])
        conn.execute("UPDATE admin_users SET email = 'casey@example.com'")
        _pass(conn, [])

        assert mailgun.send.call_count == 0
