from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mediaman.domain.engine.metadata.schedule import movie_due, series_due

NOW = datetime(2030, 6, 15, 12, 0, tzinfo=UTC)


def ago(**kw: float) -> str:
    return (NOW - timedelta(**kw)).isoformat()


def ahead(**kw: float) -> str:
    return (NOW + timedelta(**kw)).isoformat()


def ep(air: str | None, title: str = "Pilot", season: int = 1) -> dict:
    return {"season_number": season, "air_date_utc": air, "title": title}


# --- series -----------------------------------------------------------------


def test_series_never_refreshed_is_due():
    assert series_due(None, "Ended", [], NOW)


def test_series_older_than_30_days_is_due_even_when_ended():
    assert series_due(ago(days=30, seconds=1), "Ended", [], NOW)
    assert not series_due(ago(days=30), "Ended", [], NOW)


def test_series_refreshed_within_6_hours_is_not_due():
    assert not series_due(ago(hours=6), "Continuing", [], NOW)
    assert series_due(ago(hours=6, seconds=1), "Continuing", [], NOW)


def test_series_with_aired_episode_titled_tba_is_due_even_when_fresh():
    eps = [ep(ago(days=1), "TBA")]
    assert series_due(ago(minutes=1), "Ended", eps, NOW)


def test_tba_in_specials_or_unaired_episode_does_not_force_refresh():
    eps = [ep(ago(days=90), "TBA", season=0), ep(ahead(days=90), "TBA")]
    assert not series_due(ago(minutes=1), "Continuing", eps, NOW)


def test_series_with_episode_within_48_hours_is_due_hourly():
    soon = [ep(ahead(hours=48))]
    assert series_due(ago(hours=1, seconds=1), "Continuing", soon, NOW)
    assert not series_due(ago(hours=1), "Continuing", soon, NOW)
    assert series_due(ago(hours=2), "Continuing", [ep(ago(hours=48))], NOW)


def test_series_with_episode_beyond_48_hours_waits_for_six_hours():
    far = [ep(ahead(hours=48, seconds=1))]
    assert not series_due(ago(hours=2), "Continuing", far, NOW)


def test_continuing_series_is_due_after_6_hours():
    assert series_due(ago(hours=7), "Continuing", [ep(ago(days=400))], NOW)


def test_ended_series_is_due_only_while_its_last_episode_is_under_30_days_old():
    assert series_due(ago(hours=7), "Ended", [ep(ago(days=29)), ep(ago(days=300))], NOW)
    assert not series_due(ago(hours=7), "Ended", [ep(ago(days=30)), ep(ago(days=300))], NOW)
    assert not series_due(ago(hours=7), "Canceled", [], NOW)


def test_a_date_only_air_date_counts_from_midnight_utc():
    # TMDB gives an air date with no time of day.
    assert not series_due(ago(hours=2), "Continuing", [ep("2030-06-20")], NOW)
    assert series_due(ago(hours=2), "Continuing", [ep("2030-06-14")], NOW)


def test_unreadable_date_makes_the_series_due():
    assert series_due("not a date", "Ended", [], NOW)
    assert series_due(ago(hours=7), "Ended", [ep("garbage")], NOW)


# --- movies -----------------------------------------------------------------


def movie(last: str | None, cinema=None, digital=None, physical=None) -> bool:
    return movie_due(
        last, cinema_date=cinema, digital_date=digital, physical_date=physical, now=NOW
    )


def test_movie_never_refreshed_is_due():
    assert movie(None)


def test_movie_older_than_180_days_is_due():
    assert movie(ago(days=180, seconds=1), ago(days=999), ago(days=900), ago(days=900))
    assert not movie(ago(days=180), ago(days=999), ago(days=900), ago(days=900))


def test_movie_refreshed_within_12_hours_is_not_due_even_when_unreleased():
    assert not movie(ago(hours=12))
    assert movie(ago(hours=12, seconds=1))


def test_announced_and_in_cinemas_movies_are_due():
    stale = ago(days=1)
    assert movie(stale)
    assert movie(stale, cinema=ahead(days=10))
    assert movie(stale, cinema=ago(days=10), digital=ahead(days=20), physical=ahead(days=40))


def test_an_old_film_with_only_a_cinema_date_is_released_and_not_due():
    stale = ago(days=1)
    assert not movie(stale, cinema=ago(days=9000))
    # Counted as released 90 days after cinemas, then due for 30 days more.
    assert movie(stale, cinema=ago(days=119))
    assert not movie(stale, cinema=ago(days=121))


def test_released_movie_is_due_for_30_days_after_its_physical_release():
    stale = ago(days=1)
    assert movie(stale, physical=ago(days=30))
    assert not movie(stale, physical=ago(days=30, seconds=1))
    # Out digitally, the disc still to come: due until 30 days after the disc.
    assert movie(stale, digital=ago(days=60), physical=ahead(days=10))


def test_a_digital_only_release_stops_being_due_30_days_after_it():
    stale = ago(days=1)
    assert movie(stale, digital=ago(days=29))
    assert not movie(stale, digital=ago(days=31))


def test_unreadable_movie_date_makes_it_due():
    assert movie(ago(days=1), digital="garbage")
