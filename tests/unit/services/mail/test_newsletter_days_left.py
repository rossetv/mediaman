"""Each scheduled item in the newsletter shows the days left until its own deadline."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from mediaman.db import init_db
from mediaman.services.mail.newsletter import send_newsletter
from tests.helpers.factories import insert_media_item, insert_scheduled_action, insert_subscriber

_SECRET_KEY = "0123456789abcdef" * 4
_DISK = {"total_bytes": 10 << 40, "used_bytes": 5 << 40, "free_bytes": 5 << 40}


@pytest.fixture
def conn(db_path):
    conn = init_db(str(db_path))
    now = datetime.now(UTC).isoformat()
    for key, value in (
        ("mailgun_domain", "mg.example.com"),
        ("mailgun_api_key", "key-testvalue"),
        ("mailgun_from_address", "media@example.com"),
        ("base_url", "http://mediaman.local"),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (key, value, now),
        )
    conn.commit()
    insert_subscriber(conn, email="alice@example.com")
    yield conn
    conn.close()


def _queue(conn, title: str, *, days_into_grace: float, grace_days: int = 7) -> None:
    """Queue *title* for deletion *days_into_grace* days ago, with a *grace_days* grace period."""
    insert_media_item(conn, id=title, title=title, plex_rating_key=title)
    scheduled_at = datetime.now(UTC) - timedelta(days=days_into_grace)
    insert_scheduled_action(
        conn,
        media_item_id=title,
        scheduled_at=scheduled_at.isoformat(),
        execute_at=(scheduled_at + timedelta(days=grace_days)).isoformat(),
        token=f"tok-{title}",
    )


def _cards(conn, *, manual: bool) -> dict[str, str]:
    """Send the newsletter and return each item's card text, keyed by title."""
    mailgun = MagicMock()
    with (
        patch("mediaman.services.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.services.infra.get_aggregate_disk_usage", return_value=_DISK),
        patch("mediaman.services.arr.build.build_radarr_from_db", return_value=None),
        patch("mediaman.services.arr.build.build_sonarr_from_db", return_value=None),
    ):
        if manual:
            send_newsletter(
                conn, _SECRET_KEY, recipients=["alice@example.com"], mark_notified=False
            )
        else:
            send_newsletter(conn, _SECRET_KEY)
    html = mailgun.send.call_args.kwargs["html"]
    cards = {}
    for chunk in html.split('class="item"')[1:]:
        chunk = chunk.split("</tbody>")[0]
        title = re.search(r'<div class="t1"[^>]*>([^<]*)<', chunk).group(1)
        cards[title] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", chunk))
    return cards


@pytest.mark.parametrize("manual", [False, True], ids=["scan_send", "manual_send"])
def test_each_item_shows_the_days_left_of_its_own_deadline(conn, manual):
    _queue(conn, "Five Days In", days_into_grace=5)
    _queue(conn, "One Day In", days_into_grace=1)
    _queue(conn, "Long Grace", days_into_grace=5, grace_days=30)

    cards = _cards(conn, manual=manual)

    assert "Leaving in 2 days" in cards["Five Days In"]
    assert "Leaving in 6 days" in cards["One Day In"]
    assert "Leaving in 25 days" in cards["Long Grace"]
    assert "Leaving in 14 days" not in "".join(cards.values())


@pytest.mark.parametrize("manual", [False, True], ids=["scan_send", "manual_send"])
def test_an_item_of_a_library_not_selected_is_not_listed_as_leaving(conn, manual):
    _queue(conn, "Leaving", days_into_grace=1)
    _queue(conn, "Staying", days_into_grace=1)
    conn.execute("UPDATE media_items SET plex_library_id = 2 WHERE id = 'Staying'")
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at) "
        "VALUES ('plex_libraries', '[\"1\"]', '2026')"
    )
    conn.commit()

    assert list(_cards(conn, manual=manual)) == ["Leaving"]


def test_a_season_zero_about_to_leave_is_called_specials(conn):
    _queue(conn, "Extras", days_into_grace=1)
    _queue(conn, "Second", days_into_grace=1)
    with conn:
        conn.execute("UPDATE media_items SET media_type = 'tv_season', season_number = 0")
        conn.execute("UPDATE media_items SET season_number = 2 WHERE id = 'Second'")

    cards = _cards(conn, manual=True)

    assert "TV · Specials" in cards["Extras"]
    assert "TV · Season 2" in cards["Second"]


def test_the_last_day_reads_singular(conn):
    _queue(conn, "Last Day", days_into_grace=6)

    assert "Leaving tomorrow" in _cards(conn, manual=False)["Last Day"]


def test_a_deadline_already_passed_reads_any_day_not_today_and_no_count(conn):
    _queue(conn, "Overdue", days_into_grace=10)

    card = _cards(conn, manual=False)["Overdue"]

    assert "Leaving any day" in card
    assert "today" not in card
    assert "Leaving in" not in card
    assert "-3" not in card


@pytest.mark.parametrize(
    ("hours_away", "expected", "not_expected"),
    [(4, "Leaving today", "Leaving tomorrow"), (26, "Leaving tomorrow", "Leaving in 2 days")],
    ids=["same_utc_date", "next_utc_date"],
)
def test_days_left_counts_utc_calendar_days_not_hours(conn, hours_away, expected, not_expected):
    now = datetime(2030, 6, 10, 10, 0, tzinfo=UTC)
    insert_media_item(conn, id="Soon", title="Soon", plex_rating_key="Soon")
    insert_scheduled_action(
        conn,
        media_item_id="Soon",
        scheduled_at=(now - timedelta(days=3)).isoformat(),
        execute_at=(now + timedelta(hours=hours_away)).isoformat(),
        token="tok-Soon",
    )

    with patch("mediaman.services.mail.newsletter.now_utc", return_value=now):
        card = _cards(conn, manual=False)["Soon"]

    assert expected in card
    assert not_expected not in card


def test_a_list_too_long_for_one_mail_is_sent_in_short_rows_after_the_soonest(conn):
    for number in range(100):
        _queue(conn, f"Title {number:03}", days_into_grace=1, grace_days=10 + number)

    cards = _cards(conn, manual=True)

    assert sorted(cards) == [f"Title {number:03}" for number in range(len(cards))]
    assert 0 < len(cards) < 100


def test_leaving_soon_is_listed_by_days_left_then_oldest_added(conn):
    _queue(conn, "Later", days_into_grace=1)
    _queue(conn, "Sooner New", days_into_grace=5)
    _queue(conn, "Sooner Old", days_into_grace=5)
    _queue(conn, "Sooner Unknown", days_into_grace=5)
    with conn:
        conn.execute("UPDATE media_items SET added_at = ? WHERE id = 'Later'", ("2020-01-01",))
        conn.execute("UPDATE media_items SET added_at = ? WHERE id = 'Sooner New'", ("2024-01-01",))
        conn.execute("UPDATE media_items SET added_at = ? WHERE id = 'Sooner Old'", ("2022-01-01",))
        conn.execute("UPDATE media_items SET added_at = 'garbage' WHERE id = 'Sooner Unknown'")

    assert list(_cards(conn, manual=True)) == [
        "Sooner Old",
        "Sooner New",
        "Sooner Unknown",
        "Later",
    ]
