from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pytest

from mediaman.domain.disks import rules

GB = 1024**3
NOON = datetime(2026, 3, 2, 12, tzinfo=UTC)


class Disk(NamedTuple):
    name: str
    speed: int | None


def _names(groups):
    return [[disk.name for disk in group] for group in groups]


def test_disks_of_much_the_same_speed_share_a_group_fastest_first():
    disks = [Disk("Garage", 100), Disk("Flash", 400), Disk("Media", 180), Disk("Archive", 150)]
    assert _names(rules.by_speed(disks)) == [["Flash"], ["Media", "Archive"], ["Garage"]]


def test_a_group_is_measured_from_its_fastest_disk_not_from_its_neighbour():
    disks = [Disk("Media", 100), Disk("Archive", 75), Disk("Garage", 60)]
    assert _names(rules.by_speed(disks)) == [["Media", "Archive"], ["Garage"]]


def test_a_disk_with_no_figure_yet_counts_as_the_slowest():
    disks = [Disk("Passport", None), Disk("Media", 20), Disk("Shoebox", None)]
    assert _names(rules.by_speed(disks)) == [["Media"], ["Passport", "Shoebox"]]


@pytest.mark.parametrize(
    ("total", "room"),
    [
        (100 * GB, 25 * GB),
        (300 * GB, 50 * GB),
        (1000 * GB, 100 * GB),
        (8000 * GB, 200 * GB),
    ],
)
def test_room_kept_ready_is_a_tenth_within_its_bounds(total, room):
    assert rules.ready_room(total) == room


@pytest.mark.parametrize(
    ("name", "slug"),
    [("Films d'été", "films-d-ete"), ("  Kids  TV! ", "kids-tv"), ("Garage 2", "garage-2")],
)
def test_a_folder_name_is_plain_ascii(name, slug):
    assert rules.slug(name, ()) == slug


def test_a_name_with_nothing_plain_in_it_still_gives_a_folder_name():
    assert rules.slug("映画", ()) == "disk"


def test_a_taken_name_gets_the_next_free_number():
    assert rules.slug("Garage", {"garage", "garage-2"}) == "garage-3"


@pytest.mark.parametrize(
    ("hours_ago", "failing"),
    [([1], False), ([23, 1], True), ([25, 1], False), ([80, 79], False)],
)
def test_two_errors_within_a_day_make_a_disk_failing(hours_ago, failing):
    errors = [NOON - timedelta(hours=hours) for hours in hours_ago]
    assert rules.is_failing(errors, NOON) is failing
