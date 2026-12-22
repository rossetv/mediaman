import pytest

from mediaman.domain.library.seasons import ShowSeasons, is_refused_start, is_still_to_air


@pytest.mark.parametrize(("monitored", "started"), [(False, {1, 3}), (True, set())])
def test_adding_a_season_starts_the_other_wanted_ones_only_of_an_unmonitored_show(
    monitored, started
):
    show = ShowSeasons({}, whole=True, wanted=frozenset({1, 2, 3}), monitored=monitored)

    assert show.started_with(2) == started


@pytest.mark.parametrize(
    ("refused", "named", "is_admin", "stops"),
    [
        (set(), set(), True, False),
        ({1}, {1}, True, True),
        (set(), set(), False, True),
        (set(), {1}, False, False),
    ],
)
def test_other_seasons_stop_an_add_when_refused_or_unasked_by_a_viewer(
    refused, named, is_admin, stops
):
    assert is_refused_start({1}, refused, named, is_admin=is_admin) is stops


@pytest.mark.parametrize(
    ("air_date", "still"),
    [("2026-03-11", True), ("2026-03-10", False), ("", None), ("soon", None), (None, None)],
)
def test_a_date_after_today_is_still_to_air(freezer, air_date, still):
    freezer.move_to("2026-03-10 12:00:00")

    assert is_still_to_air(air_date) is still
