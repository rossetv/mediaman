"""Whether an app was moved in, and the hold on deletes while an import is applied."""

from __future__ import annotations

import pytest

from mediaman.domain.media_actions.deletion import DeleteRefused, delete_preview
from mediaman.shared.arr_move import (
    _moved_in,
    applying_an_import,
    library_still_in_arr,
)
from mediaman.shared.audit import security_event


def _rows(conn, *apps):
    for app, kind in (("sonarr", "series"), ("radarr", "movie")):
        if app in apps:
            conn.execute(
                "INSERT INTO arr_id_map (service, arr_kind, arr_id, engine_id) VALUES (?, ?, 1, 1)",
                (app, kind),
            )
    conn.commit()


def _line(conn, event="migrate.arr_applied", **detail):
    security_event(conn, event=event, actor="cli", detail=detail)


_SHOWS = {"series": {"adopted": 3, "skipped": 0, "unresolved": 0}}
_FILMS = {"movie": {"adopted": 0, "skipped": 2, "unresolved": 1}}


def _shows(conn):
    _line(conn, **_SHOWS)


def _films(conn):
    _line(conn, **_FILMS)


def _cut_off(conn):
    _line(conn, event="migrate.arr_started", apps=["sonarr", "radarr"])


def _both_rows(conn):
    _rows(conn, "sonarr", "radarr")


def _whole(conn):
    _shows(conn)
    _films(conn)
    _both_rows(conn)


def _failed(conn):
    _line(conn, failed=True)


_BOTH = ["sonarr", "radarr"]


@pytest.mark.parametrize(
    ("steps", "moved"),
    [
        ([], []),
        # Each app needs its own titles brought in.
        ([_shows, lambda c: _rows(c, "sonarr")], ["sonarr"]),
        ([_whole], _BOTH),
        ([lambda c: _line(c, **_SHOWS, **_FILMS)], _BOTH),
        # An import that lists the apps it read counts one that held nothing.
        ([lambda c: _line(c, apps=_BOTH)], _BOTH),
        ([_cut_off, lambda c: _line(c, apps=["sonarr"])], ["sonarr"]),
        # An older import whose audit line was lost.
        ([_both_rows], _BOTH),
        # One cut off, or one that failed part-way, is no move.
        ([_cut_off, _both_rows], []),
        ([_cut_off, _both_rows, _failed], []),
        ([lambda c: _rows(c, "sonarr"), lambda c: _line(c, failed=True, **_SHOWS)], []),
        # A later try that stops takes nothing back.
        ([_whole, _cut_off], _BOTH),
        ([_whole, _failed], _BOTH),
    ],
)
def test_an_app_is_moved_in_only_once_an_import_of_it_has_finished(conn, steps, moved):
    for step in steps:
        step(conn)

    assert [app for app in _BOTH if _moved_in(conn, app)] == moved


def _delete(conn):
    return delete_preview(conn, ["m1"], [], user="amy", role="admin", reauthed=True, secret_key="k")


def test_a_delete_by_hand_waits_only_while_an_import_is_being_applied(conn):
    with applying_an_import(), pytest.raises(DeleteRefused) as refused:
        _delete(conn)

    assert refused.value.error == "library_not_moved_in"
    assert "being brought in" in str(refused.value.message)
    assert not library_still_in_arr(conn)


def test_of_two_imports_the_first_to_end_leaves_the_hold(conn):
    with applying_an_import():
        with pytest.raises(RuntimeError), applying_an_import():
            raise RuntimeError
        held = library_still_in_arr(conn)

    assert held and not library_still_in_arr(conn)
