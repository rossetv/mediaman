"""``mediaman-move-title``: finding the title by name, and following the move it queues."""

from __future__ import annotations

import sys

import pytest

from mediaman.cli import move_title
from tests.unit.domain.disks.test_moves import FILM, Rig


@pytest.fixture
def rig(conn, tmp_path, tmp_data_dir, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_data_dir))
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", secret_key)
    monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    return Rig(conn, tmp_path, monkeypatch)


def _call(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["mediaman-move-title", *args])
    move_title.move_title_cli()


def test_it_queues_the_move_and_says_how_it_goes(rig, monkeypatch, capsys):
    rig.film()
    monkeypatch.setattr(move_title.time, "sleep", lambda seconds: rig.run())

    _call(monkeypatch, "night ferry", "--to", "Archive")

    assert rig.copy().exists() and not rig.original().exists()
    out = capsys.readouterr().out
    assert f"Moving {FILM} from media to archive." in out
    assert out.rstrip().endswith("Done.")


def test_two_titles_that_fit_are_listed_and_neither_is_moved(rig, monkeypatch, capsys):
    rig.film()
    rig.film(name="Night Ferry Returns (2004)", tmdb=2, item="m2")

    with pytest.raises(SystemExit) as ended:
        _call(monkeypatch, "Night Ferry", "--to", "archive")

    assert ended.value.code == 1
    said = capsys.readouterr().err
    assert "TMDB 1" in said and "TMDB 2" in said
    assert rig.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 0


def test_a_disk_that_has_all_of_it_already_is_said(rig, monkeypatch, capsys):
    rig.film()

    with pytest.raises(SystemExit):
        _call(monkeypatch, "1", "--to", "media")

    assert "anywhere but on media" in capsys.readouterr().err
