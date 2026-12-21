"""Activity's history: a point a step, averaged into coarser steps, pruned, and read by period."""

from __future__ import annotations

import itertools
import json

import pytest

from mediaman.domain.library.activity import history

# Noon on a set day, on a whole hour.
NOON = 1_795_867_200


def point(down: float, cpu: float | None = 50.0, sonarr: float | None = 1.0) -> dict[str, object]:
    return {"down": down, "up": 1.0, "cpu": cpu, "mem": 8.0, "apps": {"sonarr": [sonarr, 100.0]}}


def count(conn, tier: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM activity_samples WHERE tier=?", (tier,)).fetchone()[0]


def test_no_more_than_one_point_is_kept_a_step(conn):
    assert history.store(conn, point(1), NOON)
    assert not history.store(conn, point(2), NOON + 5)
    assert history.store(conn, point(3), NOON + 15)
    assert count(conn, 0) == 2


def test_a_minute_that_ended_is_kept_as_the_mean_of_its_points(conn):
    for i, down in enumerate((10, 20, 30, 40)):
        history.store(conn, point(down, cpu=None if i == 0 else 60.0, sonarr=i), NOON + i * 15)
    history.store(conn, point(99), NOON + 60)
    (minute,) = history.rows(conn, 1, NOON)
    assert minute["at"] == NOON
    assert minute["down"] == 25
    assert minute["cpu"] == 60  # a figure not known is left out of the mean, not counted as 0
    assert minute["apps"] == {"sonarr": [1.5, 100.0]}


def test_each_step_keeps_only_its_own_span_so_the_table_stays_bounded(conn):
    for i in range(int(2.5 * 3600 / 15)):
        history.store(conn, point(i), NOON + i * 15)
    assert count(conn, 0) <= 3600 // 15 + 1
    assert count(conn, 1) == 2.5 * 60 - 1
    assert count(conn, 2) == 2.5 * 6 - 1
    assert count(conn, 3) == 2  # two whole hours have ended
    oldest = conn.execute("SELECT MIN(at) FROM activity_samples WHERE tier=0").fetchone()[0]
    assert oldest >= NOON + 2.5 * 3600 - 15 - 3600


def test_a_day_reaches_the_present_with_a_newest_bucket_made_from_the_finer_steps(conn):
    for i in range(10):
        history.store(conn, point(i), NOON + i * 15)
    got = history.period(conn, "24h", NOON + 9 * 15)
    # Two whole minutes and the minute since, each its own mean as it will be kept, in one
    # bucket that is still filling.
    assert [(p["at"], p["down"], p.get("partial")) for p in got] == [
        (NOON, (1.5 + 5.5 + 8.5) / 3, True)
    ]


def test_a_period_is_drawn_with_at_most_a_point_a_step(conn):
    for i in range(int(1.5 * 3600 / 15)):
        history.store(conn, point(i), NOON + i * 15)
    got = history.period(conn, "1h", NOON + 1.5 * 3600)
    step = history.PERIODS["1h"][2]
    assert len(got) <= 3600 // step + 1
    assert all(p["at"] % step == 0 for p in got)


def test_an_hour_read_once_a_minute_has_a_point_in_every_bucket(conn):
    # A reading a minute, a few seconds late now and then, as when nobody has the tab open.
    for i in range(2 * 60):
        history.store(conn, point(float(i)), NOON + i * 60 + (i * 7) % 5)
    got = [p for p in history.period(conn, "1h", NOON + 2 * 3600 - 30) if not p.get("partial")]
    step = history.PERIODS["1h"][2]

    assert step == 30
    assert len(got) > 110
    assert [b["at"] - a["at"] for a, b in itertools.pairwise(got)] == [step] * (len(got) - 1)


def test_a_gap_of_a_few_minutes_in_the_readings_is_left_empty_not_carried_across(conn):
    for at in (NOON, NOON + 60, NOON + 600, NOON + 660):
        history.store(conn, point(1.0), at)
    got = history.period(conn, "1h", NOON + 700)

    assert [p["at"] for p in got if p["at"] < NOON + 300] == [NOON, NOON + 30, NOON + 60]


def jittered(conn, start: float, end: float) -> None:
    """A reading every 15 s or so, up to a few seconds late, as the scheduler keeps them."""
    t, i = start, 0
    while t < end:
        history.store(conn, point(float(i % 17), cpu=float(i % 5) * 10), t + (i * 7) % 5)
        t, i = t + 15, i + 1


def final(points) -> dict:
    return {p["at"]: p for p in points if not p.get("partial")}


@pytest.mark.parametrize("name", ["1h", "24h"])
def test_a_bucket_drawn_once_keeps_its_values_as_readings_come_in(conn, name):
    jittered(conn, NOON, NOON + 2 * 3600)
    a = final(history.period(conn, name, NOON + 2 * 3600 + 3))
    jittered(conn, NOON + 2 * 3600, NOON + 2 * 3600 + 7 * 60)
    now = NOON + 2 * 3600 + 7 * 60 + 11
    b = final(history.period(conn, name, now))
    shared = [at for at in a if at >= now - history.PERIODS[name][1]]
    assert len(shared) > 15
    assert all(b.get(at) == a[at] for at in shared)


def test_the_same_data_read_at_two_moments_gives_the_same_buckets(conn):
    # No reading comes between the two reads: only the moment of asking moves.
    conn.executemany(
        "INSERT INTO activity_samples (tier, at, data) VALUES (1, ?, ?)",
        [(NOON + m * 60, json.dumps(point(float(m % 11)))) for m in range(24 * 60)],
    )
    conn.commit()
    end = NOON + 24 * 3600
    a = final(history.period(conn, "24h", end + 2))
    b = final(history.period(conn, "24h", end + 200))
    common = set(a) & set(b)
    assert len(common) > 200
    assert all(a[at] == b[at] for at in common)


@pytest.mark.parametrize("name", ["7d", "30d"])
def test_a_long_period_keeps_its_buckets_when_read_again_later(conn, name):
    hour = 3600
    start = NOON - 8 * 24 * hour
    conn.executemany(
        "INSERT INTO activity_samples (tier, at, data) VALUES (3, ?, ?)",
        [(start + h * hour, json.dumps(point(float(h % 13)))) for h in range(8 * 24)],
    )
    conn.commit()
    jittered(conn, NOON, NOON + 2 * hour)
    got = history.period(conn, name, NOON + 2 * hour)
    jittered(conn, NOON + 2 * hour, NOON + 2 * hour + 20 * 60)
    again = history.period(conn, name, NOON + 2 * hour + 20 * 60 + 9)
    a, b = final(got), final(again)
    common = set(a) & set(b)
    _, span, step = history.PERIODS[name]
    assert len(common) >= min(span, 8 * 24 * hour) / step - 2
    assert all(a[at] == b[at] for at in common)
    assert got[-1].get("partial")  # the hour still being filled is said to be


def test_a_bucket_nobody_measured_is_left_out_not_drawn_across(conn):
    history.store(conn, point(1), NOON)
    history.store(conn, point(2), NOON + 15)
    history.store(conn, point(3), NOON + 600)  # the server was off for nine minutes
    history.store(conn, point(4), NOON + 615)
    got = history.period(conn, "1h", NOON + 620)
    assert [p["at"] for p in got] == [NOON, NOON + 600]


def test_since_is_the_oldest_point_kept(conn):
    assert history.since(conn) is None
    history.store(conn, point(1), NOON)
    history.store(conn, point(1), NOON + 30)
    assert history.since(conn) == NOON


def test_since_is_when_the_first_reading_was_taken_after_its_hour_is_rolled_up(conn):
    first = NOON + 37 * 60
    for i in range(int(2 * 3600 / 15)):
        history.store(conn, point(i), first + i * 15)
    history.store(conn, point(1), first + 29 * 24 * 3600)  # the finer steps are gone
    assert history.since(conn) == first
