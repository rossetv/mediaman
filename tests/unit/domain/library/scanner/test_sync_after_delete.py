"""What mediaman deleted stays away while Plex still lists it, until its file is there again."""

from __future__ import annotations

from mediaman.platform.db import init_db
from mediaman.shared.audit import log_audit
from tests.unit.domain.library.scanner.test_sync_incremental import (
    _ids,
    _movie,
    _Plex,
    _season,
    _sync,
)


def _at(item, folder):
    """*item* with its files in *folder*, which stands beside another title's."""
    (folder.parent / "Another").mkdir(parents=True)
    files = [folder / entry["path"].rsplit("/", 1)[-1] for entry in item["tracked_files"]]
    item["tracked_files"] = [{"path": str(path), "size": 5} for path in files]
    item["file_path"] = str(folder)
    for episode, path in zip(item.get("episodes", ()), files, strict=False):
        episode["path"] = str(path)
    return files


def test_a_deleted_film_and_season_stay_away_until_their_files_are_back(tmp_path):
    conn = init_db(str(tmp_path / "m.db"))
    film, season = _movie("m1"), _season("A", 1, 2)
    files = _at(film, tmp_path / "films" / "Film")
    files += _at(season, tmp_path / "tv" / "Show" / "Season 1")
    plex = _Plex([film], [season])
    for key in ("m1", "A1"):
        log_audit(conn, key, "deleted", "Deleted")
    conn.commit()

    _sync(conn, plex)
    assert _ids(conn) == set()

    # Put there again, by whomever: Plex lists it by the same key.
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    _sync(conn, plex)
    assert _ids(conn) == {"m1", "A1"}


def test_a_deleted_title_whose_disk_tells_nothing_is_stored(tmp_path):
    conn = init_db(str(tmp_path / "m.db"))
    film = _movie("m1")
    _at(film, tmp_path / "films" / "Film")
    (tmp_path / "films" / "Another").rmdir()  # as the bare mount point of a disk that is away
    log_audit(conn, "m1", "deleted", "Deleted")
    conn.commit()

    _sync(conn, _Plex([film], []))
    assert _ids(conn) == {"m1"}
