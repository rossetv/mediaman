"""Which browser tests a change reaches (scripts/select_e2e.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "select_e2e.py"
_spec = importlib.util.spec_from_file_location("select_e2e", _SCRIPT)
assert _spec and _spec.loader
select_e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(select_e2e)

TV = ["tests/e2e/test_tv.py", "tests/e2e/test_tv_long_row.py"]


def test_a_backend_only_change_runs_no_browser_test():
    changed = [
        "src/mediaman/services/mail/newsletter/weekly.py",
        "src/mediaman/web/repository/newsletter.py",
        "tests/unit/web/test_tv_playback_js.py",
        "README.md",
    ]
    assert select_e2e.select(changed) == []


def test_a_tv_script_change_runs_the_tv_tests_only():
    assert select_e2e.select(["src/mediaman/web/static/js/tv.js"]) == TV


def test_a_change_to_an_areas_own_browser_test_runs_that_area():
    assert select_e2e.select(["tests/e2e/test_tv_long_row.py"]) == TV


def test_a_route_runs_its_areas_tests():
    got = select_e2e.select(["src/mediaman/web/routes/tv_app.py"])
    assert got == [*TV, "tests/e2e/watch/test_remote_card.py"]


def test_a_route_no_row_names_runs_the_watch_tests_only():
    got = select_e2e.select(["src/mediaman/web/routes/search/detail.py"])
    assert "tests/e2e/watch/test_search.py" in got
    assert not set(got) & {*TV, "tests/e2e/test_setup.py"}


def test_two_areas_run_both_and_nothing_else():
    got = select_e2e.select(
        ["src/mediaman/web/static/css/tv-rows.css", "src/mediaman/web/templates/setup.html"]
    )
    assert got == sorted([*TV, "tests/e2e/test_setup.py"])


@pytest.mark.parametrize(
    "shared",
    [
        "src/mediaman/web/templates/base.html",
        "src/mediaman/web/static/css/_tokens.css",
        "src/mediaman/web/static/js/settings/savebar.js",
        "tests/e2e/conftest.py",
        "tests/e2e/watch/states.py",
        ".github/workflows/browser-tests.yml",
    ],
)
def test_a_shared_part_runs_everything(shared):
    assert select_e2e.select(["src/mediaman/web/static/js/tv.js", shared]) == select_e2e.ALL


def test_a_front_end_path_the_table_does_not_know_runs_everything():
    assert select_e2e.select(["src/mediaman/web/static/js/brand-new-page.js"]) == select_e2e.ALL


def test_the_selected_files_exist():
    root = _SCRIPT.parents[1]
    for _, tests in select_e2e.AREAS:
        for test in () if tests == select_e2e.ALL else tests:
            assert list(root.glob(test)), f"{test} names no browser test"


@pytest.mark.parametrize(
    ("selection", "shards"),
    [([], 0), (["a.py"], 1), (["a.py", "b.py", "c.py"], 2), (["x"] * 40, 6), ("all", 6)],
)
def test_the_shards_suit_the_number_of_files(selection, shards):
    assert select_e2e.shard_count(selection) == shards


def test_the_output_names_the_files_and_their_slices():
    out = select_e2e.outputs(["src/mediaman/web/static/js/tv.js"])
    assert out == f"tests={' '.join(TV)}\nshards=[1]\n"


def test_the_output_says_none_and_all():
    assert select_e2e.outputs(["src/mediaman/core/format.py"]) == "tests=none\nshards=[]\n"
    assert (
        select_e2e.outputs(["src/mediaman/web/templates/base.html"])
        == "tests=all\nshards=[1, 2, 3, 4, 5, 6]\n"
    )
