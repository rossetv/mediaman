import pytest

from mediaman.domain.library.seasons import is_still_to_air


@pytest.mark.parametrize(
    ("air_date", "still"),
    [("2026-03-11", True), ("2026-03-10", False), ("", None), ("soon", None), (None, None)],
)
def test_a_date_after_today_is_still_to_air(freezer, air_date, still):
    freezer.move_to("2026-03-10 12:00:00")

    assert is_still_to_air(air_date) is still
