"""Integration: scan → DB → /api/downloads seam.

Full cycle:
1. Seed Plex library items via a fake Plex client.
2. Run ScanEngine.run_scan() with fake Arr/newsletter stubs.
3. Assert media_items table is populated.
4. Hit GET /api/downloads with a valid session.
5. Assert the JSON response structure spans scanner→DB→route.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from mediaman.domain.engine import config_store
from mediaman.domain.engine.adopt_plex import adopt_from_plex
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.web.routes.downloads import router as downloads_router
from tests.helpers.factories import insert_settings
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

_NOW = "2026-03-01T12:00:00+00:00"


def _fake_plex(items: list[dict]) -> MagicMock:
    """Minimal Plex client stub that returns the given movie items."""
    plex = MagicMock()
    plex.get_movie_items.return_value = items
    plex.get_show_seasons.return_value = []
    plex.get_watch_history.return_value = []
    plex.get_season_watch_history.return_value = []
    plex.get_ratings.return_value = []
    return plex


class TestScanToQueueFlow:
    def test_scanner_populates_db_and_the_downloads_list_answers(
        self, app_factory, authed_client, conn, db_path, secret_key, monkeypatch
    ):
        """ScanEngine upserts items; /api/downloads answers from the same database."""
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", secret_key)
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(db_path.parent))

        plex_items = [
            {
                "plex_rating_key": "101",
                "title": "Dune Part Two",
                "year": 2024,
                "file_path": "/media/movies/Dune2",
                "file_size_bytes": 8_000_000_000,
                "added_at": "2024-01-01T00:00:00+00:00",
                "tmdb_id": 693134,
                "poster_url": None,
            }
        ]
        fake_plex = _fake_plex(plex_items)

        # Suppress newsletter and recommendations side-effects.
        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
            patch("mediaman.platform.storage.get_aggregate_disk_usage", return_value={}),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=fake_plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key=secret_key,
            )
            engine.run_scan()

        # Assert DB has the item.
        row = conn.execute("SELECT title FROM media_items WHERE plex_rating_key='101'").fetchone()
        assert row is not None
        assert row["title"] == "Dune Part Two"

        # Hit the downloads API — should return the expected shape.
        app = app_factory(downloads_router, conn=conn)
        client = authed_client(app, conn)
        resp = client.get("/api/downloads")
        assert resp.status_code == 200
        body = resp.json()
        # What the scan found is held, not on its way: the list has no row of it.
        assert body["ok"] and body["admin"]
        assert body["items"] == []

    def test_scanner_does_not_orphan_real_items(self, conn, secret_key):
        """Two sequential scans: items present in both are retained."""
        plex_items = [
            {
                "plex_rating_key": "202",
                "title": "Oppenheimer",
                "year": 2023,
                "file_path": "/media/movies/Oppenheimer",
                "file_size_bytes": 10_000_000_000,
                "added_at": "2023-07-21T00:00:00+00:00",
                "tmdb_id": 872585,
                "poster_url": None,
            }
        ]
        fake_plex = _fake_plex(plex_items)

        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=fake_plex,
                library_ids=["2"],
                library_types={"2": "movie"},
                secret_key=secret_key,
            )
            engine.run_scan()
            engine.run_scan()  # second pass — item must survive

        count = conn.execute(
            "SELECT COUNT(*) FROM media_items WHERE plex_rating_key='202'"
        ).fetchone()[0]
        assert count == 1


class TestALibraryOnTwoDisks:
    """Films on two disks, one of which goes, is counted gone and comes back."""

    def test_a_film_leaves_only_with_its_disk_and_returns_as_it_was_kept(
        self, conn, tmp_path, secret_key, monkeypatch
    ):
        media, flash = tmp_path / "media" / "films", tmp_path / "flash" / "films"
        for folder, film in ((media, "Dune (2021)"), (flash, "Arrival (2016)")):
            (folder / film).mkdir(parents=True)
            (folder / film / f"{film}.mkv").write_bytes(b"x" * 100)
            (folder / ".mediaman-root").write_text("")
        home = store.add_root_folder(conn, "movie", str(media), _NOW)
        other = store.add_root_folder(conn, "movie", str(flash), _NOW)
        config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=home)
        for disk, root in ((1, home), (2, other)):
            conn.execute(
                "INSERT INTO engine_disks (id, name, path, shared, added_at)"
                " VALUES (?, ?, ?, 1, ?)",
                (disk, f"disk {disk}", str(tmp_path / ("media", "flash")[disk - 1]), _NOW),
            )
            conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
                (disk, root),
            )
        insert_settings(conn, setup_plex_locations=json.dumps({"1": [str(media), str(flash)]}))
        fake = FakeMediaPlex().install(monkeypatch)
        fake.add_section("1", "movie", [media, flash])
        fake.auto_empty = False
        on_deck = ("GET", f"{SERVER}/library/sections/1/onDeck")
        fake.answers[on_deck] = (200, "<MediaContainer/>")
        fake.scan("1")
        for number, item in enumerate(sorted(fake.items.values(), key=lambda i: i.title)):
            item.ids = [f"tmdb://{number + 1}"]
        client = PlexClient(SERVER, TOKEN)

        adopt_from_plex(conn, client, None, now=_NOW)

        adopted = conn.execute(
            "SELECT title, root_folder_id, path FROM engine_movies ORDER BY title"
        ).fetchall()
        assert [tuple(row) for row in adopted] == [
            ("Arrival", other, "Arrival (2016)"),
            ("Dune", home, "Dune (2021)"),
        ]

        def sync():
            ScanEngine(
                conn=conn,
                plex_client=client,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key=secret_key,
            ).sync_library(full=True)

        def listed():
            rows = conn.execute("SELECT id, title FROM media_items ORDER BY title")
            return {row["title"]: row["id"] for row in rows}

        sync()
        key = listed()["Arrival"]
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token)"
            " VALUES (?, 'protected_forever', ?, 't')",
            (key, _NOW),
        )
        conn.commit()

        flash.rename(tmp_path / "unplugged")
        fake.scan("1")
        sync()
        assert set(listed()) == {"Arrival", "Dune"}

        conn.execute("UPDATE engine_disks SET state = 'gone' WHERE id = 2")
        conn.commit()
        fake.set_folders("1", [str(media)])
        fake.empty_trash("1")
        sync()
        assert set(listed()) == {"Dune"}

        (tmp_path / "unplugged").rename(flash)
        conn.execute("UPDATE engine_disks SET state = 'in_use' WHERE id = 2")
        conn.commit()
        fake.set_folders("1", [str(media), str(flash)])
        fake.scan("1")
        returned = next(i for i in fake.items.values() if i.title == "Arrival")
        returned.ids = ["tmdb://1"]
        sync()

        new_key = listed()["Arrival"]
        assert new_key != key
        kept = conn.execute(
            "SELECT action FROM scheduled_actions WHERE media_item_id = ?", (new_key,)
        ).fetchall()
        assert [row["action"] for row in kept] == ["protected_forever"]
