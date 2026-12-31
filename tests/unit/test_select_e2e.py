"""Which browser tests a change reaches (scripts/select_e2e.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "select_e2e.py"
_spec = importlib.util.spec_from_file_location("select_e2e", _SCRIPT)
assert _spec and _spec.loader
select_e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(select_e2e)

W = "src/mediaman/web/"
AUTH = "src/mediaman/domain/auth/"
E2E = "tests/e2e/"
TV = [
    f"{E2E}test_tv.py",
    f"{E2E}test_tv_adapt.py",
    f"{E2E}test_tv_long_row.py",
    f"{E2E}test_tv_pointer.py",
]
SETUP = f"{E2E}test_setup.py"
PANEL = [
    f"{E2E}watch/test_panel_disk.py",
    f"{E2E}watch/test_panel_disks.py",
    f"{E2E}watch/test_panel_everywhere.py",
    f"{E2E}watch/test_panel_moves.py",
    f"{E2E}watch/test_panel_people.py",
    f"{E2E}watch/test_panel_settings.py",
]
SETTINGS = [SETUP, *PANEL, f"{E2E}watch/test_title_quality.py"]
SIGN_IN = [SETUP, f"{E2E}watch/test_sign_in.py", f"{E2E}watch/test_smoke.py"]


def test_a_backend_only_change_runs_no_browser_test():
    changed = [
        "src/mediaman/domain/mail/newsletter/weekly.py",
        f"{W}repository/newsletter.py",
        "tests/unit/web/test_tv_playback_js.py",
        "README.md",
    ]
    assert select_e2e.select(changed) == []


def test_a_tv_script_change_runs_the_tv_tests_only():
    assert select_e2e.select([f"{W}static/js/tv.js"]) == TV


def test_a_changed_browser_test_runs_itself_alone():
    assert select_e2e.select([f"{E2E}test_tv_long_row.py"]) == [f"{E2E}test_tv_long_row.py"]
    got = select_e2e.select([f"{E2E}watch/test_search.py", f"{W}templates/setup_list.html"])
    assert got == [SETUP, f"{E2E}watch/test_search.py"]


def test_a_route_runs_its_areas_tests():
    got = select_e2e.select([f"{W}routes/tv_app.py"])
    assert got == [*TV, f"{E2E}watch/test_remote_card.py"]


def test_a_route_no_row_names_runs_the_watch_tests_only():
    got = select_e2e.select([f"{W}routes/watch/pages.py"])
    assert f"{E2E}watch/test_search.py" in got
    assert not set(got) & {*TV, SETUP}


def test_two_areas_run_both_and_nothing_else():
    got = select_e2e.select([f"{W}static/css/tv-rows.css", f"{W}templates/setup_list.html"])
    assert got == sorted([*TV, SETUP])


@pytest.mark.parametrize(
    ("changed", "tests"),
    [
        (f"{W}static/js/watch/search.js", [f"{E2E}watch/test_broken_pictures.py", f"{E2E}watch/test_search.py"]),
        (f"{W}routes/search/detail.py", [f"{E2E}watch/test_broken_pictures.py", f"{E2E}watch/test_search.py"]),
        (f"{W}static/css/_watch_asked.css", [f"{E2E}watch/test_asked_cards.py", f"{E2E}watch/test_asked_row.py"]),
        (f"{W}static/js/watch/you.js", [f"{E2E}watch/test_broken_pictures.py", *PANEL, f"{E2E}watch/test_title_quality.py", f"{E2E}watch/test_top_bar_panels.py", f"{E2E}watch/test_you_cast.py", f"{E2E}watch/test_you_email.py", f"{E2E}watch/test_you_focus.py", f"{E2E}watch/test_you_open.py"]),
        (f"{W}static/js/account.js", [f"{E2E}watch/test_broken_pictures.py", *PANEL, f"{E2E}watch/test_title_quality.py", f"{E2E}watch/test_top_bar_panels.py", f"{E2E}watch/test_you_cast.py", f"{E2E}watch/test_you_email.py", f"{E2E}watch/test_you_focus.py", f"{E2E}watch/test_you_open.py"]),
        (f"{W}static/js/watch/detail.js", [f"{E2E}watch/test_broken_pictures.py", f"{E2E}watch/test_title_away.py", f"{E2E}watch/test_title_close_focus.py", f"{E2E}watch/test_title_deep_link.py", f"{E2E}watch/test_title_downloads_link.py", f"{E2E}watch/test_title_episode_rows.py", f"{E2E}watch/test_title_facts_room.py", f"{E2E}watch/test_title_presses.py", f"{E2E}watch/test_title_quality.py", f"{E2E}watch/test_title_season_bar_narrow.py", f"{E2E}watch/test_title_season_change.py"]),
    ],
)  # fmt: skip
def test_a_watch_feature_runs_its_own_tests(changed, tests):
    assert select_e2e.select([changed]) == tests


@pytest.mark.parametrize(
    "changed",
    [
        f"{W}static/css/_watch_search.css",
        f"{W}static/js/watch/languages.js",
        f"{W}static/js/profile-taste-checkin.js",
    ],
)
def test_a_part_the_failed_pictures_are_seen_in_runs_their_test(changed):
    assert f"{E2E}watch/test_broken_pictures.py" in select_e2e.select([changed])


@pytest.mark.parametrize(
    "changed",
    [
        f"{W}static/js/watch/preview.js",
        f"{W}static/js/watch/carry.js",
        f"{W}static/css/_watch_preview.css",
        f"{W}static/js/watch/hover-play.js",
        f"{W}routes/watch/hover_api.py",
        "src/mediaman/domain/library/metadata/plex_hover.py",
    ],
)
def test_a_part_of_a_cards_hover_runs_its_test(changed):
    assert f"{E2E}watch/test_up_next_hover.py" in select_e2e.select([changed])


def test_the_player_runs_every_watch_test_and_its_own():
    got = select_e2e.select([f"{W}static/js/player.js"])
    assert f"{E2E}test_player.py" in got and f"{E2E}watch/test_search.py" in got
    assert not set(got) & set(TV)


def test_a_file_watch_features_share_runs_every_watch_test():
    got = select_e2e.select([f"{W}static/js/watch/core.js"])
    assert len(got) > 15
    assert all(t.startswith(f"{E2E}watch/") for t in got)


@pytest.mark.parametrize(
    ("changed", "tests"),
    [
        (f"{AUTH}tv_viewer.py", sorted([*TV, *SIGN_IN])),
        (f"{W}models/settings.py", SETTINGS),
        (f"{W}static/js/panel/downloading/nzbget.js", SETTINGS),
        (f"{W}templates/panes/_p_downloads.html", SETTINGS),
        (f"{W}templates/settings/_logos.html", SETTINGS),
        (f"{W}routes/panes/disk.py", SETTINGS),
        (f"{W}routes/settings/engine_downloading.py", SETTINGS),
        ("src/mediaman/domain/tv/codes.py", TV),
        ("src/mediaman/domain/setup/code.py", [SETUP]),
    ],
)
def test_code_behind_a_page_runs_that_pages_tests(changed, tests):
    assert select_e2e.select([changed]) == tests


@pytest.mark.parametrize(
    "changed",
    [
        "src/mediaman/domain/tv/cast/tickets.py",
        "src/mediaman/domain/tv/cast/tracks.py",
    ],
)
def test_a_tv_cast_change_runs_no_browser_test(changed):
    assert select_e2e.select([changed]) == []


@pytest.mark.parametrize(
    "shared",
    [
        f"{W}templates/base.html",
        f"{W}static/css/_tokens.css",
        f"{AUTH}middleware.py",
        f"{AUTH}reauth.py",
        f"{AUTH}cli.py",
        f"{W}middleware/csrf.py",
        f"{E2E}conftest.py",
        f"{E2E}watch/states.py",
    ],
)
def test_a_shared_part_runs_everything(shared):
    assert select_e2e.select([f"{W}static/js/tv.js", shared]) == select_e2e.ALL


@pytest.mark.parametrize(
    ("changed", "tests"),
    [
        (".github/workflows/browser-tests.yml", [f"{E2E}watch/test_smoke.py"]),
        (".github/workflows/ci.yml", []),
        ("scripts/select_e2e.py", []),
    ],
)
def test_a_ci_change_runs_only_what_it_touches(changed, tests):
    assert select_e2e.select([changed]) == tests


@pytest.mark.parametrize(
    "bundled",
    [
        "css/_watch.css",
        "css/_login.css",
        "css/_tv_remote.css",
        "js/tv-remote.js",
        "js/watch/tracks.js",
        "js/watch/play-on.js",
    ],
)
def test_a_file_in_a_bundle_every_page_loads_runs_everything(bundled):
    assert select_e2e.select([f"{W}static/{bundled}"]) == select_e2e.ALL


def test_a_file_added_to_a_shared_bundle_is_shared_and_a_page_bundles_is_not():
    source = """
_BASE = ("css/_a.css",)
BUNDLES: dict[str, tuple[str, ...]] = {
    "app.css": (*_BASE, "css/_new.css"),
    "tv.js": ("js/tv.js",),
}
"""
    assert select_e2e.shared_bundle_files(source) == {
        f"{W}static/css/_a.css",
        f"{W}static/css/_new.css",
    }


def test_a_front_end_path_the_table_does_not_know_runs_everything():
    assert select_e2e.select([f"{W}static/js/brand-new-page.js"]) == select_e2e.ALL


def test_the_selected_files_exist():
    root = _SCRIPT.parents[1]
    for _, tests in select_e2e.AREAS:
        for test in () if tests == select_e2e.ALL else tests:
            assert list(root.glob(test)), f"{test} names no browser test"


@pytest.mark.parametrize(
    ("selection", "shards"),
    [
        ([], 0),
        (["test_quick.py"], 1),
        (["test_slow.py"], 12),
        (["test_slow.py", "test_quick.py"], 12),
        (["test_new.py"], 7),
        ("all", 20),
    ],
)
def test_the_shards_suit_what_the_files_took(tmp_path, monkeypatch, selection, shards):
    took = {
        "e2e/test_quick.py": {"chromium": 5, "webkit": 5},
        "e2e/test_other.py": {"none": 330},
        "e2e/test_slow.py": {"chromium": 200, "webkit": 260},
        "nzbget/test_long.py": {"none": 9000},
    }
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/seconds.json").write_text(json.dumps(took))
    monkeypatch.setattr(select_e2e, "ROOT", tmp_path)
    if selection != "all":
        selection = [f"{E2E}{name}" for name in selection]
    assert select_e2e.shard_count(selection) == shards


def test_the_output_names_the_files_and_their_slices():
    out = select_e2e.outputs([f"{E2E}watch/test_smoke.py"])
    assert out == f"tests={E2E}watch/test_smoke.py\nshards=[1]\n"


def test_the_output_says_none_and_all():
    assert select_e2e.outputs(["src/mediaman/shared/format.py"]) == "tests=none\nshards=[]\n"
    assert select_e2e.outputs([f"{W}templates/base.html"]) == (
        f"tests=all\nshards={list(range(1, 21))}\n"
    )


def test_no_row_names_browser_tests_that_are_not_there():
    named = {test for _, tests in select_e2e.AREAS if tests != select_e2e.ALL for test in tests}
    assert [test for test in sorted(named) if not list(select_e2e.ROOT.glob(test))] == []
