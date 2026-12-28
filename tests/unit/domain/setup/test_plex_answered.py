"""When Plex last answered is kept, and no oftener than once a minute."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mediaman.domain.setup import plex_server


def test_the_last_answer_is_kept_and_not_written_again_within_a_minute(conn, monkeypatch):
    now = [datetime(2026, 1, 1, 21, 40, tzinfo=UTC)]
    monkeypatch.setattr(plex_server, "now_utc", lambda: now[0])
    assert plex_server.last_answered(conn) is None

    plex_server.note_answered(conn)
    now[0] += timedelta(seconds=30)
    plex_server.note_answered(conn)
    assert plex_server.last_answered(conn) == datetime(2026, 1, 1, 21, 40, tzinfo=UTC)

    now[0] += timedelta(seconds=30)
    plex_server.note_answered(conn)
    assert plex_server.last_answered(conn) == datetime(2026, 1, 1, 21, 41, tzinfo=UTC)
