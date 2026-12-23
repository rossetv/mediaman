"""The Quality & Files states give the page what each promises to show. No browser: only the
app's own answers."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _read(app: WatchApp, state: str) -> dict[str, Any]:
    app.state(state)
    return app.get_json("/api/engine/quality-files", who="amy")


def test_files_has_every_part_of_the_page_to_show(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files")

    assert [lib["plex_library_id"] for lib in body["libraries"]] == ["1", "2", "3"]
    assert all(root["exists"] for root in body["roots"])
    assert [m["exists"] for m in body["mappings"]] == [True]
    assert body["trial"] is False
    # Files for every library, some below what its rules ask.
    wanted = {row["library"]: 0 for row in body["stock"]}
    for row in body["stock"]:
        wanted[row["library"]] += row["wanted"]
    assert set(wanted) == {"1", "2", "3"} and min(wanted.values()) > 20


def test_files_first_has_nothing_set_up_and_a_folder_guessed_for_each_library(
    watch_app: WatchApp,
) -> None:
    body = _read(watch_app, "files_first")
    plex = watch_app.get_json("/api/engine/libraries", who="amy")["libraries"]

    assert (body["libraries"], body["roots"], body["mappings"]) == ([], [], [])
    assert [lib["guess_path"] for lib in plex] == ["/media/movies", "/media/tv", "/media/tv"]


def test_files_wrong_has_a_full_locked_folder_and_two_missing_ones(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_wrong")

    roots = {root["path"]: root for root in body["roots"]}
    films = roots["/media/movies"]
    assert (films["free_bytes"], films["deletable"]) == (0, "no")
    assert roots["/media/tv"]["exists"] is False
    assert [m["exists"] for m in body["mappings"]] == [False]
    assert [lib["plex_library_id"] for lib in body["libraries"]] == ["1", "2"]


def test_files_many_has_long_lists(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_many")

    assert max(len(p["refused_terms"]) for p in body["profiles"]) >= 30


def test_files_long_has_names_and_paths_that_must_wrap(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_long")

    assert max(len(root["path"]) for root in body["roots"]) > 80
    assert body["mappings"][0]["remote_prefix"].startswith("D:\\")


def test_files_trial_is_the_engine_on_trial_and_the_next_state_is_not(
    watch_app: WatchApp,
) -> None:
    assert _read(watch_app, "files_trial")["trial"] is True

    body = _read(watch_app, "files")
    assert body["trial"] is False


def test_a_state_after_files_starts_with_none_of_its_rules_or_titles(watch_app: WatchApp) -> None:
    _read(watch_app, "files")
    body = _read(watch_app, "usual")

    assert sorted(p["name"] for p in body["profiles"]) == ["1080p TV", "1080p films"]
    assert (body["libraries"], body["roots"]) == ([], [])
