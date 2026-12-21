"""Recognising a film's download id."""

from __future__ import annotations

from mediaman.shared.media_ids import is_film_id


def test_a_film_id_of_the_title_is_one():
    assert is_film_id("radarr:Heat#949", "Heat")


def test_another_titles_id_a_non_number_or_a_plain_id_is_not():
    assert not is_film_id("radarr:Heat#949", "Ronin")
    assert not is_film_id("radarr:Heat#abc", "Heat")
    assert not is_film_id("sonarr:Heat", "Heat")
