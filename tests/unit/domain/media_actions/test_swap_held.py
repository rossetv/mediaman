"""The old file a swap holds apart is never let go while its library name is empty and mediaman
did not delete the title: it is put back, or kept and told to an admin."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef
from mediaman.domain.engine.migrate import rekey
from mediaman.domain.media_actions import swap
from mediaman.shared.audit import log_audit

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PRESSED = "2026-02-01T12:00:00+00:00"
BEFORE = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def film(tmp_path, monkeypatch):
    """A film's library name, empty, and the only copy held apart by a safety link."""
    movies = tmp_path / "movies"
    original = movies / "Film" / "Film.mkv"
    original.parent.mkdir(parents=True)
    link = movies / swap.SAFETY_FOLDER / "Film.mkv"
    link.parent.mkdir()
    link.write_bytes(b"only copy")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(movies))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    return original, link


@pytest.fixture
def scanned(monkeypatch):
    found: list[tuple[str, str]] = []
    monkeypatch.setattr(
        swap, "_scan", lambda conn, key, section, folder: found.append((section, folder))
    )
    return found


def _holding(conn, film, *, step="replacing", arr_id=5, linked=True):
    original, link = film
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, section_id, service,"
        " arr_id, step, old_file_id, old_path, safety_link, pressed_at, updated_at)"
        " VALUES ('101', 'u', 'Film', '101', '1', 'radarr', ?, ?, 99, ?, ?, ?, ?)",
        (arr_id, step, str(original), str(link) if linked else None, PRESSED, PRESSED),
    )
    conn.commit()


def _row(conn):
    return tuple(conn.execute("SELECT step, safety_link FROM title_swaps").fetchone())


def _run(conn, monkeypatch, *, plex_has_it: bool, imported: dict | None = None):
    """Carry the swap on against an engine that has no file of the film."""
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, 'x')", (rekey.REKEYED_KEY,))
    conn.commit()
    engine = SimpleNamespace(
        files_of=lambda *a: [], cancel=lambda ref: None, imported_at=lambda: imported or {}
    )
    monkeypatch.setattr(current, "_published", [engine])
    key = SimpleNamespace(kind="movie")
    ids = SimpleNamespace(title=5, files={}, episodes={})
    monkeypatch.setattr(swap, "_engine_title", lambda c, e, s: (key, ids))

    def plex_file(c, secret, rating_key):
        if not plex_has_it:
            raise swap._NotInPlex
        return swap._File(0, "/gone/Film.mkv", None, size=9)

    monkeypatch.setattr(swap, "_plex_file", plex_file)
    swap.run(conn, "secret", "101")


@pytest.mark.parametrize("plex_has_it", [False, True], ids=["not-in-plex", "no-engine-file"])
def test_a_swap_that_closes_with_its_old_file_gone_puts_the_file_back(
    conn, film, scanned, monkeypatch, plex_has_it
):
    original, link = film
    _holding(conn, film)

    _run(conn, monkeypatch, plex_has_it=plex_has_it)

    assert original.read_bytes() == b"only copy" and not link.exists()
    assert _row(conn) == ("not_in_arr", None)
    assert scanned == [("1", str(original.parent))]


def test_a_file_that_cannot_be_put_back_stays_held_and_is_told_to_an_admin(
    conn, film, scanned, monkeypatch, tmp_path
):
    original, link = film
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    _holding(conn, film)

    _run(conn, monkeypatch, plex_has_it=False)

    assert link.read_bytes() == b"only copy" and not original.exists()
    assert _row(conn) == ("not_in_arr", str(link))
    assert swap.held_apart(conn) == [("Film", str(link), "failed")]
    assert scanned == []


def test_a_finished_swap_lets_go_of_the_old_file_once_the_new_one_is_there(conn, film, monkeypatch):
    original, link = film
    original.write_bytes(b"new copy")
    _holding(conn, film)
    new = swap._File(7, str(original), None, size=8)
    monkeypatch.setattr(swap, "_engine_file", lambda *a: new)
    monkeypatch.setattr(swap, "_wait_for_plex", lambda *a: None)
    monkeypatch.setattr(swap, "_scan", lambda *a: None)
    engine = SimpleNamespace(ids_of=lambda key: SimpleNamespace(episodes={}))

    swap._finish_engine(conn, engine, swap.load(conn, "101"), SimpleNamespace(), "secret")

    assert not link.exists() and original.read_bytes() == b"new copy"
    assert _row(conn) == ("done", None)


@pytest.mark.parametrize("matched", [True, False], ids=["matched", "unmatched"])
def test_the_re_key_puts_back_the_old_file_of_a_swap_no_app_will_finish(conn, film, matched):
    original, link = film
    _holding(conn, film, arr_id=7)
    if matched:
        conn.execute("INSERT INTO arr_id_map VALUES ('radarr', 'movie', 7, 5)")
        conn.commit()

    done = rekey.rekey(conn, now=NOW.isoformat())

    assert original.read_bytes() == b"only copy" and not link.exists()
    assert _row(conn) == ("retry" if matched else "not_in_arr", None)
    assert done.put_back == [("1", str(original.parent))]


@pytest.mark.parametrize("why", ["deleted", "another copy there"])
def test_the_re_key_lets_the_link_go_where_the_old_file_is_not_to_come_back(conn, film, why):
    original, link = film
    _holding(conn, film, arr_id=7)
    if why == "deleted":
        with conn:
            log_audit(conn, "101", "deleted", "Deleted: Film [rk:101]")
    else:
        original.write_bytes(b"new copy")

    done = rekey.rekey(conn, now=NOW.isoformat())

    assert not link.exists() and done.put_back == []
    assert original.exists() is (why != "deleted")
    assert why == "deleted" or original.read_bytes() == b"new copy"


def test_the_daily_look_puts_back_a_link_no_row_holds_of_a_swap_that_was_ended(
    conn, film, scanned, monkeypatch
):
    original, link = film
    _holding(conn, film, step="not_in_arr", linked=False)
    conn.execute(
        "INSERT INTO title_swap_links (link, original, made_at, rating_key)"
        " VALUES (?, ?, ?, '101')",
        (str(link), str(original), PRESSED),
    )
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, 'x')", (rekey.REKEYED_KEY,))
    conn.commit()
    monkeypatch.setattr(current, "_published", [SimpleNamespace()])

    swap.look_again(conn, "secret")

    assert original.read_bytes() == b"only copy" and not link.exists()
    assert scanned == [("1", str(original.parent))]


def _replaced_by_another_swap(conn):
    """A second swap of the same file, done since the first was pressed."""
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, section_id, service,"
        " arr_id, step, pressed_at, updated_at) VALUES ('102', 'u', 'Film', '101', '1',"
        " 'radarr', 5, 'done', ?, ?)",
        (PRESSED, NOW.isoformat()),
    )
    conn.commit()


@pytest.mark.parametrize("newer", [False, True], ids=["nothing-there", "newer-copy-there"])
def test_a_swap_another_one_finished_never_lets_go_of_the_only_copy_of_its_file(
    conn, film, scanned, monkeypatch, newer
):
    original, link = film
    original = original.with_name("Ember Coast (2019) 1080p.mkv")
    imported = {}
    if newer:
        beside = original.with_name("Ember Coast (2019) 2160p.mkv")
        beside.write_bytes(b"new copy")
        imported[str(beside)] = NOW
    _holding(conn, (original, link))
    _replaced_by_another_swap(conn)

    _run(conn, monkeypatch, plex_has_it=True, imported=imported)

    kept = link if newer else original
    assert kept.read_bytes() == b"only copy"
    assert original.exists() is not newer
    step, held = conn.execute(
        "SELECT step, safety_link FROM title_swaps WHERE rating_key = '101'"
    ).fetchone()
    assert (step, held) == ("done", str(link) if newer else None)


FILM, FILM_4K = "Ember Coast (2019).mkv", "Ember Coast (2019) WEBDL-2160p.mkv"


@pytest.mark.parametrize(
    ("service", "old", "beside", "imported", "put_back"),
    [
        ("radarr", FILM, FILM_4K, NOW, False),
        # One kept beside it since before the press, or not known to have come after, is no
        # newer copy.
        ("radarr", FILM, FILM_4K, BEFORE, True),
        ("radarr", FILM, FILM_4K, None, True),
        ("radarr", FILM, "Ember Coast (2019)-trailer.mkv", NOW, True),
        ("radarr", FILM, "Harbour Lights (2019).mkv", NOW, True),
        ("sonarr", "Show - S01E02 - Pilot.mkv", "Show - S01E02 2160p.mkv", NOW, False),
        ("sonarr", "Show - S01E02 - Pilot.mkv", "Show - S01E01E02.mkv", NOW, False),
        ("sonarr", "Show - S01E02 - Pilot.mkv", "Show - S01E03 - Next.mkv", NOW, True),
        # The only copy of its first episode.
        ("sonarr", "Show - S01E01E02.mkv", "Show - S01E02 2160p.mkv", NOW, True),
    ],
)
def test_an_old_file_is_not_put_back_beside_a_newer_copy_of_all_it_holds(
    conn, film, scanned, monkeypatch, service, old, beside, imported, put_back
):
    original, link = film
    original = original.with_name(old)
    new = original.with_name(beside)
    new.write_bytes(b"new copy")
    found = {} if imported is None else {str(new): imported}
    monkeypatch.setattr(current, "_published", [SimpleNamespace(imported_at=lambda: found)])
    _holding(conn, (original, link), step="retry")
    conn.execute("UPDATE title_swaps SET service = ?", (service,))
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, 'x')", (rekey.REKEYED_KEY,))
    conn.commit()

    swap.give_back_held(conn)

    assert original.exists() is put_back and link.exists() is not put_back
    assert swap.held_apart(conn) == ([] if put_back else [("Film", str(link), "newer")])


def test_an_old_file_no_one_has_tried_to_put_back_is_told_as_waiting(conn, film):
    _holding(conn, film)

    assert swap.held_apart(conn) == [("Film", str(film[1]), "waiting")]


ONE, TWO = EpisodeRef(1, 1), EpisodeRef(1, 2)


def _double_episode(conn, film, monkeypatch, now: dict, *, step="retry", linked=True, known="1,2"):
    """A swap of an episode whose file held two, its library name empty, against an engine that
    has put in the files *now*, by name, each of some episodes; the old file's place."""
    original, link = film
    original = original.with_name("Show - S01E01-E02.mkv")
    files = []
    for name, episodes in now.items():
        path = original.with_name(name)
        path.write_bytes(b"new copy")
        files.append(
            SimpleNamespace(path=str(path), episodes=episodes, release_name=name, size_bytes=8)
        )
    ids = SimpleNamespace(
        title=5, files={f.path: 7 + n for n, f in enumerate(files)}, episodes={ONE: 1, TWO: 2}
    )
    engine = SimpleNamespace(
        files_of=lambda *a: files,
        ids_of=lambda key: ids,
        cancel=lambda ref: None,
        imported_at=lambda: {f.path: NOW for f in files},
    )
    monkeypatch.setattr(current, "_published", [engine])
    monkeypatch.setattr(swap, "_engine_title", lambda c, e, s: (SimpleNamespace(kind="tv"), ids))
    monkeypatch.setattr(swap, "_wait_for_plex", lambda *a: None)
    monkeypatch.setattr(swap, "_plex_file", lambda *a: swap._File(0, files[0].path, None, size=8))
    _holding(conn, (original, link), step=step, linked=linked)
    conn.execute(
        "UPDATE title_swaps SET service = 'sonarr', episode_id = 1, episode_ids = ?", (known,)
    )
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, 'x')", (rekey.REKEYED_KEY,))
    conn.commit()
    return original


def _looks(conn):
    swap.run(conn, "secret", "101")


def _finishes(conn):
    key = SimpleNamespace(kind="tv")
    swap._finish_engine(conn, current.engine(), swap.load(conn, "101"), key, "secret")


@pytest.mark.parametrize("ends", [_looks, _finishes])
# A second press knows only the episode pressed.
@pytest.mark.parametrize("known", ["1,2", "1"])
def test_an_old_file_of_two_episodes_comes_back_where_only_one_of_them_has_a_new_copy(
    conn, film, scanned, monkeypatch, ends, known
):
    now = {"Show - S01E01 2160p.mkv": (ONE,)}
    original = _double_episode(conn, film, monkeypatch, now, known=known)

    ends(conn)

    assert original.read_bytes() == b"only copy" and not film[1].exists()
    assert original.with_name("Show - S01E01 2160p.mkv").read_bytes() == b"new copy"
    assert _row(conn) == ("done", None)


@pytest.mark.parametrize("ends", [_looks, _finishes])
def test_an_old_file_of_two_episodes_is_let_go_once_each_has_a_new_copy(
    conn, film, scanned, monkeypatch, ends
):
    now = {"Show - S01E01 2160p.mkv": (ONE,), "Show - S01E02 2160p.mkv": (TWO,)}
    original = _double_episode(conn, film, monkeypatch, now)

    ends(conn)

    assert not film[1].exists() and not original.exists()
    assert _row(conn) == ("done", None)


@pytest.mark.parametrize("ends", [_looks, _finishes])
def test_an_old_file_whose_name_a_copy_of_one_of_its_episodes_took_is_kept(
    conn, film, scanned, monkeypatch, ends
):
    original = _double_episode(conn, film, monkeypatch, {"Show - S01E01-E02.mkv": (ONE,)})

    ends(conn)

    assert film[1].read_bytes() == b"only copy" and original.read_bytes() == b"new copy"
    assert _row(conn) == ("done", str(film[1]))


def test_the_daily_look_puts_back_a_spare_link_of_two_episodes_of_which_one_was_replaced(
    conn, film, scanned, monkeypatch
):
    now = {"Show - S01E01 2160p.mkv": (ONE,)}
    original = _double_episode(conn, film, monkeypatch, now, step="done", linked=False)
    conn.execute(
        "INSERT INTO title_swap_links (link, original, made_at, rating_key)"
        " VALUES (?, ?, ?, '101')",
        (str(film[1]), str(original), PRESSED),
    )
    conn.commit()

    swap.look_again(conn, "secret")

    assert original.read_bytes() == b"only copy" and not film[1].exists()
