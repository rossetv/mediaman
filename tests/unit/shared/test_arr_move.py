"""How far an import from another app got, and the hold on deletes while one is applied."""

from __future__ import annotations

import pytest

from mediaman.domain.media_actions.deletion import DeleteRefused, delete_preview
from mediaman.shared.arr_move import (
    ARR_SETTING_KEYS,
    _moved_in,
    applying_an_import,
    library_still_in_arr,
    moves_with_more,
    saved_apps,
)
from mediaman.shared.audit import security_event
from tests.helpers.factories import insert_settings


def _saved(conn):
    insert_settings(conn, sonarr_url="http://sonarr", sonarr_api_key="k")


def _saved_both(conn):
    _saved(conn)
    insert_settings(conn, radarr_url="http://radarr", radarr_api_key="k")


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


def _gave_up(conn):
    security_event(conn, event="settings.write", detail={"removed": list(ARR_SETTING_KEYS)})


@pytest.mark.parametrize(
    ("steps", "waiting"),
    [
        # An import begun with the addresses typed, not saved: until it finishes or is given up.
        ([_cut_off], True),
        ([_cut_off, lambda c: _rows(c, "sonarr", "radarr"), lambda c: _line(c, failed=True)], True),
        ([_cut_off, lambda c: _line(c, apps=["sonarr"])], True),
        ([_cut_off, lambda c: _line(c, apps=["sonarr", "radarr"])], False),
        ([_cut_off, _gave_up], False),
        ([_gave_up, _cut_off], True),
        (
            [_cut_off, lambda c: security_event(c, event="settings.write", detail={"keys": []})],
            True,
        ),
        # Nothing saved, and saved with nothing brought in.
        ([], False),
        ([_saved], True),
        # Each app saved needs its own titles brought in.
        ([_saved_both, _shows, lambda c: _rows(c, "sonarr")], True),
        ([_saved_both, _shows, _films, lambda c: _rows(c, "sonarr", "radarr")], False),
        ([_saved_both, lambda c: _line(c, **_SHOWS, **_FILMS)], False),
        # An import that lists the apps it read counts one that held nothing.
        ([_saved_both, lambda c: _line(c, apps=["sonarr", "radarr"])], False),
        # An older import whose audit line was lost.
        ([_saved_both, lambda c: _rows(c, "sonarr", "radarr")], False),
        ([_saved_both, lambda c: _rows(c, "sonarr")], True),
        # One cut off, or one that failed part-way, is no move.
        ([_saved_both, _cut_off, lambda c: _rows(c, "sonarr", "radarr")], True),
        ([_saved, lambda c: _rows(c, "sonarr"), lambda c: _line(c, failed=True, **_SHOWS)], True),
        # A later try that stops takes nothing back.
        ([_saved_both, _shows, _films, _cut_off], False),
        ([_saved_both, _shows, _films, lambda c: _line(c, failed=True)], False),
    ],
)
def test_an_app_still_saved_or_an_import_cut_off_is_still_to_bring_in(conn, steps, waiting):
    for step in steps:
        step(conn)

    saved_and_not_in = not all(_moved_in(conn, app) for app in saved_apps(conn))
    assert (saved_and_not_in or bool(moves_with_more(conn))) is waiting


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
