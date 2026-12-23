"""The mail that warns admins before an indexer expires: each mark once per indexer and date."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
import requests

from mediaman.domain.engine import config_store
from mediaman.domain.mail import indexer_expiry
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_settings

KEY = "test-secret-key-0123456789abcdef0123456789abcdef"
EXPIRES = date(2028, 1, 3)


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []
        self.down = False
        self.refuses: set[str] = set()
        self.during = lambda: None

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        self.during()
        if self.down or to in self.refuses:
            raise MailTransportError("down")
        self.sent.append({"to": to, "subject": subject, "html": html})


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")


@pytest.fixture
def conn(db_path):
    connection = init_db(str(db_path))
    connection.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role, email)"
        " VALUES (?, 'x', '2026-01-01', ?, ?)",
        [
            ("amy", "admin", "amy@example.test"),
            ("dan", "admin", None),
            ("bob", "viewer", "bob@example.test"),
        ],
    )
    insert_settings(connection, base_url="https://media.example.test/")
    return connection


@pytest.fixture
def mailer(monkeypatch):
    fake = _Mailer()
    monkeypatch.setattr(indexer_expiry, "load_mailer", lambda conn, key, **kw: fake)
    return fake


def _before(days: int) -> date:
    return EXPIRES - timedelta(days=days)


def _indexer(conn, name="Example", *, expires=EXPIRES, typed=None, **options) -> int:
    indexer_id = config_store.add_indexer(
        conn,
        KEY,
        name=name,
        base_url="https://idx.example",
        api_key="k",
        now="2026-01-01T00:00:00+00:00",
        **options,
    )
    config_store.set_indexer_expiry(conn, indexer_id, expires, typed or _before(200))
    return indexer_id


def _check(conn, today: date) -> int:
    return indexer_expiry.mail_expiring_indexers(conn, KEY, today=today)


def test_each_mark_is_mailed_once_and_not_again_after_a_restart(conn, db_path, mailer):
    _indexer(conn)

    assert _check(conn, _before(31)) == 0
    for mark in (30, 14, 7):
        assert _check(conn, _before(mark)) == 1
        restarted = init_db(str(db_path))
        assert _check(restarted, _before(mark)) == 0
        assert _check(restarted, _before(mark - 1)) == 0
        restarted.close()

    for mark, mail in zip((30, 14, 7), mailer.sent, strict=True):
        assert f"ends in {mark} days" in mail["subject"]
    assert _check(conn, _before(0)) == 0


def _link(indexer_id: int) -> str:
    page = f"%2F%3Fyou%3Dsettings%2Fdownloading%2Findexer-{indexer_id}"
    return f'href="https://media.example.test/login?next={page}"'


def test_the_mail_names_the_indexer_the_date_and_links_to_its_page(conn, mailer):
    indexer_id = _indexer(conn, "Tom's <Index>")

    _check(conn, _before(14))

    (mail,) = mailer.sent
    assert mail["to"] == "amy@example.test"
    assert "Tom&#39;s &lt;Index&gt;" in mail["html"] and "<Index>" not in mail["html"]
    assert "3 January 2028" in mail["html"]
    assert mail["subject"] == "Tom's <Index> ends in 14 days"
    assert _link(indexer_id) in mail["html"]


def test_a_mail_about_two_leads_to_the_page_that_lists_them(conn, mailer):
    ids = [_indexer(conn, "First"), _indexer(conn, "Second", expires=EXPIRES + timedelta(days=7))]

    _check(conn, _before(7))

    (mail,) = mailer.sent
    assert mail["subject"] == "2 indexers are ending soon"
    page = "https://media.example.test/login?next=%2F%3Fyou%3Dsettings%2Fdownloading"
    assert mail["html"].count(f'href="{page}"') == 1
    assert [_link(i) in mail["html"] for i in ids] == [False, False]


@pytest.mark.parametrize(("days", "when"), [(0, "today"), (1, "tomorrow")])
def test_the_last_two_days_are_named(conn, mailer, days, when):
    _indexer(conn)

    _check(conn, _before(days))

    (mail,) = mailer.sent
    assert mail["subject"] == f"Example ends {when}"


def test_with_no_address_set_the_mail_says_where_to_go_and_has_no_button(conn, mailer):
    conn.execute("DELETE FROM settings WHERE key = 'base_url'")
    conn.commit()
    _indexer(conn)

    _check(conn, _before(14))

    (mail,) = mailer.sent
    assert "Settings, Downloading" in mail["html"]
    assert "<a " not in mail["html"]


def test_marks_missed_while_off_are_one_mail_with_the_true_days_left(conn, mailer):
    _indexer(conn)

    assert _check(conn, _before(10)) == 1
    assert mailer.sent[0]["subject"] == "Example ends in 10 days"
    assert _check(conn, _before(9)) == 0
    assert _check(conn, _before(7)) == 1


def test_a_new_date_starts_the_notices_afresh_and_the_same_one_does_not(conn, mailer):
    indexer_id = _indexer(conn)
    assert _check(conn, _before(30)) == 1

    config_store.set_indexer_expiry(conn, indexer_id, EXPIRES, _before(30))
    assert _check(conn, _before(30)) == 0

    renewed = EXPIRES + timedelta(days=365)
    config_store.set_indexer_expiry(conn, indexer_id, renewed, _before(29))
    assert _check(conn, renewed - timedelta(days=30)) == 1


def test_a_date_typed_with_ten_days_left_is_mailed_only_at_seven(conn, mailer):
    _indexer(conn, typed=_before(10))

    assert _check(conn, _before(10)) == 0
    assert _check(conn, _before(8)) == 0
    assert _check(conn, _before(7)) == 1


def test_a_date_typed_on_the_day_of_a_mark_is_mailed_that_mark(conn, mailer):
    _indexer(conn, typed=_before(14))

    assert _check(conn, _before(14)) == 1


def _switch_off(conn, indexer_id):
    config_store.update_indexer(conn, KEY, indexer_id, enabled=False)


def _clear(conn, indexer_id):
    config_store.set_indexer_expiry(conn, indexer_id, None, _before(20))


@pytest.mark.parametrize(
    ("change", "today"),
    [
        (_switch_off, _before(14)),
        (config_store.delete_indexer, _before(14)),
        (_clear, _before(14)),
        (lambda conn, indexer_id: None, _before(-1)),
    ],
    ids=["switched off", "deleted", "no date", "expired"],
)
def test_nothing_is_sent_for_an_indexer_that_does_not_count(conn, mailer, change, today):
    change(conn, _indexer(conn))

    assert _check(conn, today) == 0
    assert mailer.sent == []


def test_nothing_is_sent_while_downloads_are_switched_off(conn, mailer, monkeypatch):
    _indexer(conn)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    assert _check(conn, _before(14)) == 0


def test_a_mail_that_could_not_be_sent_is_tried_at_the_next_check(conn, mailer):
    _indexer(conn)
    mailer.down = True
    assert _check(conn, _before(14)) == 0

    mailer.down = False
    assert _check(conn, _before(13)) == 1
    assert _check(conn, _before(12)) == 0


def test_a_mail_that_got_no_answer_may_be_out_and_is_not_sent_again(conn, mailer, monkeypatch):
    _indexer(conn)
    tries = []

    def silence(**mail):
        tries.append(mail["to"])
        raise requests.exceptions.ReadTimeout("no answer")

    monkeypatch.setattr(mailer, "send", silence)

    _check(conn, _before(14))
    _check(conn, _before(13))

    assert tries == ["amy@example.test"]


class _Killed(BaseException):
    """The process ended here."""


def _second_admin(conn) -> None:
    with conn:
        conn.execute("UPDATE admin_users SET email = 'dan@example.test' WHERE username = 'dan'")


def test_a_kill_while_a_mail_goes_out_sends_nobody_a_second_one(conn, mailer, monkeypatch):
    _indexer(conn)
    _second_admin(conn)
    out = []

    def killed(**mail):
        out.append(mail["to"])
        raise _Killed

    monkeypatch.setattr(mailer, "send", killed)
    with pytest.raises(_Killed):
        _check(conn, _before(14))
    monkeypatch.setattr(mailer, "send", lambda **mail: out.append(mail["to"]))
    _check(conn, _before(14))
    _check(conn, _before(13))

    assert out == ["amy@example.test", "dan@example.test"]


def test_a_mail_that_cannot_be_written_down_does_not_go_and_the_others_do(conn, mailer):
    _indexer(conn)
    _second_admin(conn)
    conn.execute(
        "CREATE TRIGGER busy BEFORE INSERT ON engine_meta WHEN NEW.key LIKE '%amy@%'"
        " BEGIN SELECT RAISE(ABORT, 'database is locked'); END"
    )

    assert _check(conn, _before(14)) == 1
    assert [m["to"] for m in mailer.sent] == ["dan@example.test"]

    conn.execute("DROP TRIGGER busy")
    assert _check(conn, _before(14)) == 1
    assert mailer.sent[1]["to"] == "amy@example.test"


def test_a_refused_mail_leaves_the_record_of_the_mark_mailed_before_it(conn, mailer):
    _indexer(conn)
    _check(conn, _before(14))
    recorded = "SELECT key, value FROM engine_meta ORDER BY key"
    before = [tuple(r) for r in conn.execute(recorded)]
    mailer.down = True

    _check(conn, _before(7))

    assert [tuple(r) for r in conn.execute(recorded)] == before


def test_one_admins_failed_mail_is_tried_again_without_mailing_the_others_twice(conn, mailer):
    _indexer(conn)
    conn.execute("UPDATE admin_users SET email = 'dan@example.test' WHERE username = 'dan'")
    conn.commit()
    mailer.refuses = {"dan@example.test"}
    assert _check(conn, _before(14)) == 1
    assert _check(conn, _before(13)) == 0

    mailer.refuses = set()
    assert _check(conn, _before(12)) == 1
    assert _check(conn, _before(11)) == 0
    assert [mail["to"] for mail in mailer.sent] == ["amy@example.test", "dan@example.test"]


def test_a_date_typed_again_before_a_retry_still_reaches_the_admin_whose_mail_failed(conn, mailer):
    indexer_id = _indexer(conn)
    conn.execute("UPDATE admin_users SET email = 'dan@example.test' WHERE username = 'dan'")
    conn.commit()
    mailer.refuses = {"dan@example.test"}
    assert _check(conn, _before(14)) == 1

    config_store.set_indexer_expiry(conn, indexer_id, None, _before(13))
    config_store.set_indexer_expiry(conn, indexer_id, EXPIRES, _before(13))
    mailer.refuses = set()

    assert _check(conn, _before(13)) == 1
    assert mailer.sent[-1]["to"] == "dan@example.test"


def test_an_address_written_in_other_letter_case_is_not_mailed_the_notice_again(conn, mailer):
    _indexer(conn)
    assert _check(conn, _before(14)) == 1
    conn.execute("UPDATE admin_users SET email = 'Amy@Example.test' WHERE username = 'amy'")
    conn.execute("UPDATE engine_indexers SET expiry_notice = NULL")
    conn.commit()

    assert _check(conn, _before(14)) == 0


@pytest.mark.parametrize("between", [None, EXPIRES + timedelta(days=365)], ids=["cleared", "other"])
def test_a_date_typed_again_is_not_mailed_a_notice_that_already_went_out(conn, mailer, between):
    indexer_id = _indexer(conn)
    assert _check(conn, _before(14)) == 1

    config_store.set_indexer_expiry(conn, indexer_id, between, _before(14))
    config_store.set_indexer_expiry(conn, indexer_id, EXPIRES, _before(14))

    assert _check(conn, _before(14)) == 0
    assert _check(conn, _before(7)) == 1


def test_a_date_changed_while_the_mail_goes_out_keeps_its_own_notices(conn, mailer):
    indexer_id = _indexer(conn)
    renewed = EXPIRES + timedelta(days=365)
    mailer.during = lambda: config_store.set_indexer_expiry(conn, indexer_id, renewed, _before(14))
    assert _check(conn, _before(14)) == 1

    mailer.during = lambda: None
    assert _check(conn, renewed - timedelta(days=30)) == 1


def test_records_of_sent_notices_go_with_their_indexer_or_a_year_after_their_date(conn, mailer):
    removed, kept = _indexer(conn, "First"), _indexer(conn, "Second")
    _check(conn, _before(14))

    def recorded() -> set[int]:
        rows = conn.execute("SELECT key FROM engine_meta WHERE value = '14'")
        return {int(row[0].split(":")[1]) for row in rows}

    assert recorded() == {removed, kept}
    config_store.delete_indexer(conn, removed)
    _check(conn, EXPIRES + timedelta(days=365))
    assert recorded() == {kept}
    _check(conn, EXPIRES + timedelta(days=366))
    assert recorded() == set()


def test_nothing_is_marked_as_mailed_while_no_admin_can_be_reached(conn, mailer):
    _indexer(conn)
    conn.execute("UPDATE admin_users SET email = NULL WHERE username = 'amy'")
    conn.commit()
    assert _check(conn, _before(14)) == 0

    conn.execute("UPDATE admin_users SET email = 'amy@example.test' WHERE username = 'amy'")
    conn.commit()
    assert _check(conn, _before(13)) == 1


def test_indexers_due_the_same_day_share_one_mail(conn, mailer):
    _indexer(conn, "First")
    _indexer(conn, "Second", expires=EXPIRES + timedelta(days=7))

    assert _check(conn, _before(7)) == 1

    html = mailer.sent[0]["html"]
    assert "First" in html and "Second" in html
    assert "in 7 days" in html and "in 14 days" in html


def test_days_are_counted_in_the_time_zone_of_the_daily_jobs(conn):
    noon = datetime(2027, 12, 31, 12, 0, tzinfo=UTC)
    assert indexer_expiry.local_today(conn, noon) == date(2027, 12, 31)

    insert_settings(conn, scan_timezone="Pacific/Auckland")
    assert indexer_expiry.local_today(conn, noon) == date(2028, 1, 1)
