"""Activity's history after the readings stop for a while: every step that had readings is
still rolled up into the coarser ones once they come back."""

from __future__ import annotations

from mediaman.domain.library.activity import history

# Noon on a set day, on a whole hour.
NOON = 1_795_867_200


def point(down: float) -> dict[str, object]:
    return {"down": down, "up": 1.0, "cpu": 50.0, "apps": {}}


def kept(conn, tier: int) -> list[int]:
    return [p["at"] for p in history.rows(conn, tier, 0)]


def test_the_minute_before_a_pause_is_rolled_up_when_the_readings_come_back(conn):
    for i in range(4):
        history.store(conn, point(10), NOON + i * 15)
    history.store(conn, point(20), NOON + 180)  # back three minutes later
    assert NOON in kept(conn, 1)


def test_after_an_outage_of_hours_each_coarser_step_still_has_what_came_before_it(conn):
    # Readings for ten minutes from noon, then nothing until half past two.
    for i in range(40):
        history.store(conn, point(i), NOON + i * 15)
    history.store(conn, point(99), NOON + 2.5 * 3600)
    assert kept(conn, 1)[:10] == [NOON + m * 60 for m in range(10)]
    assert kept(conn, 2) == [NOON]
    assert kept(conn, 3) == [NOON]
    week = history.period(conn, "7d", NOON + 2.5 * 3600)
    assert [p["at"] for p in week][:1] == [NOON]


def test_a_step_already_rolled_up_is_not_made_again(conn):
    for i in range(10):
        history.store(conn, point(i), NOON + i * 15)
    before = history.rows(conn, 1, NOON, NOON + 60)
    history.store(conn, point(500), NOON + 600)
    assert history.rows(conn, 1, NOON, NOON + 60) == before
