from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mediaman.domain.disks import clock

START = datetime(2026, 3, 2, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class Run:
    """A disk looked at once a minute, the way the app's tick does it."""

    def __init__(self):
        self.now = START
        self.absence = clock.Absence()

    def look(self, *, missing=True, counts=True, after=MINUTE):
        self.now += after
        self.absence = clock.step(self.absence, missing=missing, counts=counts, now=self.now)

    def pass_time(self, span, **kwargs):
        for _ in range(span // MINUTE):
            self.look(**kwargs)

    def unplug(self):
        self.look()


def test_nobody_is_asked_in_the_first_hour():
    run = Run()
    run.unplug()
    run.pass_time(HOUR - MINUTE)
    assert not clock.asks(run.absence)
    run.look()
    assert clock.asks(run.absence)


def test_unplugged_for_a_few_days_answered_coming_then_plugged_back():
    run = Run()
    run.unplug()
    run.pass_time(2 * HOUR)
    run.absence = run.absence._replace(asked_at=run.now, answer="coming")
    run.pass_time(9 * DAY)
    assert not clock.asks(run.absence)
    assert not clock.is_gone(run.absence)

    run.look(missing=False)
    assert run.absence == clock.Absence(back_at=run.now)


def test_a_disk_counts_as_gone_after_seven_counted_days_and_not_before():
    run = Run()
    run.unplug()
    run.pass_time(7 * DAY - MINUTE)
    assert not clock.is_gone(run.absence)
    run.look()
    assert clock.is_gone(run.absence)


def test_fractions_of_a_second_never_add_up_to_more_than_the_time_passed():
    run = Run()
    run.unplug()
    for _ in range(100):
        run.look(after=timedelta(seconds=30.7))
    assert 3069 <= run.absence.away_seconds <= 3070


def test_eight_days_with_mediaman_off_count_for_nothing():
    run = Run()
    run.unplug()
    run.pass_time(HOUR)
    run.look(after=8 * DAY)
    assert run.absence.away_seconds == HOUR.total_seconds()
    assert not clock.is_gone(run.absence)
    run.look()
    assert run.absence.away_seconds == (HOUR + MINUTE).total_seconds()


def test_a_gap_of_five_minutes_is_taken_for_mediaman_being_off():
    run = Run()
    run.unplug()
    run.look(after=5 * MINUTE)
    assert run.absence.away_seconds == 0


def test_nothing_is_counted_while_no_other_disk_works():
    run = Run()
    run.unplug()
    run.pass_time(8 * DAY, counts=False)
    assert run.absence.away_since == START + MINUTE
    assert not clock.asks(run.absence)
    assert not clock.is_gone(run.absence)


def test_a_disk_that_comes_and_goes_starts_its_week_anew():
    run = Run()
    run.unplug()
    run.pass_time(4 * DAY)
    run.look(missing=False)
    back = run.now
    run.pass_time(HOUR, missing=False)
    assert run.absence.back_at == back

    run.unplug()
    assert run.absence.back_at is None
    run.pass_time(4 * DAY)
    assert not clock.is_gone(run.absence)


def test_the_date_it_counts_as_gone_moves_later_and_not_earlier():
    run = Run()
    run.unplug()
    first = clock.counts_on(run.absence, run.now)
    assert first == run.now + 7 * DAY
    run.pass_time(DAY)
    assert clock.counts_on(run.absence, run.now) == first
    run.look(after=2 * DAY)
    assert clock.counts_on(run.absence, run.now) == first + 2 * DAY


def test_a_second_copy_may_go_only_after_a_whole_day_back():
    assert not clock.may_drop_second_copy(None, START)
    assert not clock.may_drop_second_copy(START, START + DAY - MINUTE)
    assert clock.may_drop_second_copy(START, START + DAY)
