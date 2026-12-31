"""Letting go of a file, taking it back, and settling two copies of one film."""

from __future__ import annotations

from datetime import timedelta

from mediaman.domain.engine.library import parted, store
from mediaman.domain.library.activity.sources import PlexSession
from tests.unit.domain.disks import test_absence as absent
from tests.unit.domain.disks.test_absence import NOW, World

# The two disks and the Plex over them, as the tests of a disk's absence have them.
world = absent.world
DAY = timedelta(days=1, minutes=1)


def _again(world: World, quality: str = "WEBDL-1080p", new_quality: str = "WEBDL-1080p"):
    """A film got again on Media while Garage was away, which is now back."""
    movie, old_id, old = world.film("Garage", "Orbit Seven", quality_name=quality)
    world.unplug()
    world.look()
    parted.part(world.conn, "movie", [movie])
    _, new_id, new = world.film("Media", "Orbit Seven", movie=movie, quality_name=new_quality)
    world.plug()
    world.look()
    return movie, (old_id, old), (new_id, new)


def _current(world: World) -> int:
    return world.one("SELECT file_id FROM engine_movies")[0]


def test_the_better_copy_stays_once_the_disk_has_been_back_a_day(world):
    _, (old_id, old), (new_id, new) = _again(world, quality="Bluray-2160p")

    world.look()
    assert old.exists() and new.exists() and _current(world) == new_id

    world.look(DAY)

    assert _current(world) == old_id
    assert old.exists() and not new.exists()
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 0
    assert world.one("SELECT COUNT(*) FROM engine_movie_files")[0] == 1


def test_of_equal_copies_the_one_on_the_disk_that_stayed_wins(world):
    _, (_, old), (new_id, new) = _again(world)

    world.look(DAY)

    assert _current(world) == new_id and new.exists() and not old.exists()


def test_nothing_is_deleted_while_the_title_is_watched(world, monkeypatch):
    _, (_, old), (_, new) = _again(world)
    key = world.plex.item_of(str(new)).key
    session = PlexSession(rating_key=key, season_key=None, show_key=None)
    monkeypatch.setattr(parted, "plex_sessions", lambda conn, secret: [session])

    world.look(DAY)

    assert old.exists() and new.exists()


def test_the_copy_to_stay_has_to_be_whole(world):
    _, (_, old), (_, new) = _again(world)
    new.write_bytes(b"x")

    world.look(DAY)

    assert old.exists() and new.exists()


def test_a_copy_retagged_by_hand_still_settles_the_two(world):
    _, (_, old), (new_id, new) = _again(world)
    new.write_bytes(new.read_bytes() + b"tags")

    world.look(DAY)

    assert _current(world) == new_id and new.exists() and not old.exists()
    (size,) = world.one("SELECT size_bytes FROM engine_movie_files WHERE id = ?", new_id)
    assert size == new.stat().st_size


def test_the_copy_to_stay_has_to_be_one_plex_reaches(world, monkeypatch):
    _, (_, old), (_, new) = _again(world)
    monkeypatch.setattr(world.client, "files_of", lambda key: [])

    world.look(DAY)

    assert old.exists() and new.exists()


def test_a_disk_back_during_the_new_download_waits_for_it_to_end(world):
    movie, old_id, old = world.film("Garage", "Orbit Seven")
    world.unplug()
    world.look()
    parted.part(world.conn, "movie", [movie])
    grab = world.conn.execute(
        "INSERT INTO engine_grabs (kind, title_id, release_title, state, created_at,"
        " updated_at, state_since, origin, tracking_id) VALUES ('movie', ?, 'Orbit.Seven',"
        " 'downloading', ?, ?, ?, 'request', 't1')",
        (movie, *[NOW.isoformat()] * 3),
    ).lastrowid
    world.conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, ?, 1)",
        (grab, movie),
    )
    world.plug()

    world.look()
    assert _current(world) is None
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 1

    world.conn.execute("UPDATE engine_grab_items SET active = 0")
    world.conn.commit()
    world.look()

    assert _current(world) == old_id


def test_a_file_that_is_not_on_the_returned_disk_is_forgotten(world):
    movie, _, old = world.film("Garage", "Orbit Seven")
    parted.part(world.conn, "movie", [movie])
    old.unlink()

    parted.rejoin(world.conn, world.disks["Garage"])

    assert _current(world) is None
    assert world.one("SELECT COUNT(*) FROM engine_parted_files")[0] == 0
    assert world.one("SELECT COUNT(*) FROM engine_movie_files")[0] == 0


def _gone_and_back(world: World, meanwhile=lambda: None) -> None:
    world.conn.commit()
    world.unplug()
    world.missing_for(absent.WEEK)
    assert world.disk()["state"] == "gone"
    meanwhile()
    world.plug()
    world.look()


def test_films_back_from_a_gone_disk_are_looked_for_as_much_as_before(world):
    films = {
        (kept, before): world.film("Garage", f"Film {kept} {before}", kept=kept)[0]
        for kept in (False, True)
        for before in (0, 1)
    }
    again = world.film("Garage", "Got Again", kept=True)[0]
    asked = world.film("Garage", "Asked For")[0]
    for (_, before), movie in films.items():
        world.conn.execute("UPDATE engine_movies SET monitored = ? WHERE id = ?", (before, movie))
    world.conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id IN (?, ?)", (again, asked))

    def meanwhile():
        world.film("Media", "Got Again", movie=again)
        world.conn.execute(
            "UPDATE engine_movies SET evicted_at = NULL, monitored = 1 WHERE id = ?", (asked,)
        )
        world.conn.commit()

    _gone_and_back(world, meanwhile)

    rows = world.conn.execute("SELECT id, monitored FROM engine_movies WHERE file_id IS NOT NULL")
    wanted = {row["id"]: row["monitored"] for row in rows}
    assert wanted == {movie: before for (_, before), movie in films.items()} | {again: 0, asked: 1}


def test_a_season_back_from_a_gone_disk_has_the_episodes_wanted_that_were(world):
    show, (first, second) = world.season(["Garage", "Garage"])
    missing, unwanted = (store.add_episode(world.conn, show, 1, n) for n in (3, 4))
    world.conn.execute(
        "UPDATE engine_episodes SET monitored = 0 WHERE id IN (?, ?)", (first, unwanted)
    )

    _gone_and_back(world)

    assert world.one("SELECT evicted_at, monitored FROM engine_seasons")[:] == (None, 1)
    rows = world.conn.execute("SELECT id FROM engine_episodes WHERE monitored = 1")
    assert {row["id"] for row in rows} == {second, missing}


def test_a_season_nobody_followed_is_not_followed_once_its_disk_is_back(world):
    world.season(["Garage"])
    world.conn.execute("UPDATE engine_seasons SET monitored = 0")

    _gone_and_back(world)

    assert world.one("SELECT evicted_at, monitored FROM engine_seasons")[:] == (None, 0)
