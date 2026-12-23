"""What the name and the length of a file say against its being what the download was for."""

from __future__ import annotations

from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing.run import Folder, Result, is_not_placed
from mediaman.domain.engine.importing.select import (
    Elsewhere,
    Reason,
    VideoFile,
    find_grab,
    select_files,
)
from mediaman.domain.engine.library import store
from mediaman.domain.engine.reasons import plain_reason
from tests.unit.domain.engine.test_shows_of_one_name import World

NOW = "2026-01-01T12:00:00+00:00"


def _pick(conn, files, *, had=None):
    """What is chosen of *files*, each a name with its size and the minutes it runs, for the grab
    begun last; *had* is how many minutes the library's file of it runs, 0 for one that cannot be
    read."""
    job = DownloadJob("7", "t", "any", JobStatus.COMPLETED, "any", 1, 0, True)
    found = [VideoFile(Path("/job") / name, name, size) for name, (size, _m) in files.items()]
    runs = {Path("/job") / name: m and m * 60.0 for name, (_size, m) in files.items()}
    library = Elsewhere(library=lambda _ids: had * 60.0 if had else None)
    if had is not None:
        grab = find_grab(conn, job)
        if grab.kind == "movie":
            store.add_movie_file(conn, grab.movie_id, "old.mkv", NOW)
        else:
            store.add_episode_file(conn, [e.id for e in grab.episodes], "old.mkv", NOW)
    selection = select_files(found, find_grab(conn, job), read=runs.get, elsewhere=library)
    return {c.file.relative: c.episode_ids for c in selection.chosen}, {
        f.file.relative: f for f in selection.flagged
    }


def _film(conn, release="Lantern.2019.1080p.WEB-DL-GRP", title="Lantern", year=2019, aliases=()):
    movie = store.add_movie(conn, tmdb_id=9, title=title, now=NOW, year=year, runtime_minutes=100)
    for alias in aliases:
        store.add_alias(conn, "movie", movie, alias, "tmdb")
    state.begin_grab(
        conn, tracking_id="t", kind="movie", title_id=movie, release_title=release,
        movie_id=movie, origin="press", now=NOW,
    )  # fmt: skip


#: The titles of the show's first season, in order.
TITLES = ("Low Tide", "The Herring Queen", "The South Mole", "Fog (1)", "Fog (2)", "Pier", None)


def _show(
    conn,
    release,
    wanted=(1,),
    title="Pier",
    aliases=(),
    titles=TITLES,
    kind="standard",
    minutes=23,
    picked=0,
    year=None,
    aired=None,
):
    """The ids of the episodes, by number, of a show with a download begun of those *wanted*."""
    show = store.add_series(
        conn, tmdb_id=1, title=title, now=NOW, runtime_minutes=minutes, series_type=kind, year=year
    )
    for alias in aliases:
        store.add_alias(conn, "series", show, alias, "tmdb")
    ids = {
        n: store.add_episode(conn, show, 1, n, title=name, absolute_number=n, air_date_utc=aired)
        for n, name in enumerate(titles, 1)
    }
    state.begin_grab(
        conn, tracking_id="t", kind="tv", title_id=show, release_title=release,
        episode_ids=[ids[n] for n in wanted], origin="press", now=NOW, asked=picked, picked=picked,
    )  # fmt: skip
    return ids


# === Films ===


@pytest.mark.parametrize(
    "files",
    [
        {"Lantern.2019.mkv": (5000, 100), "Lantern.Rising.2021.mkv": (9000, 110)},
        {"Lantern.1080p.mkv": (5000, 100), "Lantern.2.1080p.mkv": (9000, 110)},
        {"Lantern (2019)/a8f3k2.mkv": (5000, 100), "Lantern Rising (2021)/b7.mkv": (9000, 110)},
        {"Lantern 1.mkv": (5000, 100), "Lantern 2.mkv": (9000, 110), "Lantern 3.mkv": (9000, 110)},
        {"01 - Lantern.1080p.mkv": (5000, 100), "02 - Lantern.Rising.1080p.mkv": (9000, 110)},
        {"Lantern.2019.mkv": (5000, 100), "Lantern.Rising.2020.PROPER.mkv": (9000, 110)},
        # A little short of what is listed, beside a far longer one.
        {"Lantern.2019.mkv": (5000, 80), "Lantern.Rising.2021.mkv": (9000, 130)},
    ],
)
def test_the_film_asked_for_is_the_one_taken_from_a_pack(conn, files):
    _film(conn, "Lantern.2019.Trilogy")
    assert set(_pick(conn, files)[0]) == {next(iter(files))}


def test_a_pack_whose_names_do_not_say_which_film_is_which_is_left_for_a_person(conn):
    _film(conn, "Lantern.2019.Trilogy")
    chosen, left = _pick(conn, {"a8f3k2.mkv": (5000, 100), "b7c1d9.mkv": (9000, 110)})
    assert chosen == {}
    assert {f.reason for f in left.values()} == {Reason.AMBIGUOUS}
    assert all(f.detail for f in left.values())


@pytest.mark.parametrize(
    "name",
    [
        "Other.Film.2007.mkv",
        "Other.Film.1080p.BluRay.x264-GRP.mkv",
        "Other Film.mkv",
        "Other.Film.2007/a8f3k2.mkv",
        "Lighthouse.2007.mkv",
        # The next one, and an older one of the very name.
        "Lantern.2.2021.mkv",
        "Lantern.Part.2.1080p.mkv",
        "Lantern.Rising.2021.mkv",
        "Lantern.1987.mkv",
    ],
)
def test_a_file_named_as_another_film_is_left_for_a_person(conn, name):
    _film(conn)
    chosen, left = _pick(conn, {name: (5000, 100)})
    assert chosen == {}
    assert left[name].detail.startswith("its name says ")


@pytest.mark.parametrize(
    "name",
    [
        "a8f3k2.mkv",
        "Xk3bQpL9zzTa.mkv",
        "qwkjhtrpzlaeo.mkv",
        "3f2a9c1e-77aa-4c1e-9f1b-0a1b2c3d4e5f.mkv",
        "kq3vt.2007.mkv",
        "movie.mkv",
        "Main Movie.mkv",
        "movie-interview.mkv",
        "lighthouse.1080p.mkv",
        "title_t00.mkv",
        "1080p.mkv",
        "Lantern.mkv",
        "Lantern.1080p.mkv",
        "The.Lantern.2019.mkv",
        "Lantern.2020.mkv",
        "Lanterne.2019.mkv",
        "ltrn.2019.mkv",
        "grp-lantern.1080p.mkv",
        "grp-ltrn-1080p.mkv",
        "GRP.1080p.mkv",
        "Lantern.Extended.2019.mkv",
        "Lantern.2019.Directors.Cut.mkv",
        "Lantern.Directors.Cut.1080p.mkv",
        "Lantern.Part.One.2019.mkv",
        "Lantern.1987.Remastered.2019.mkv",
        "La.Farola.2019.mkv",
        "La.Farola.AKA.Lantern.2019.mkv",
        "Harbour.Tales.Lantern.2019.mkv",
        # The film's other name in letters nothing here can weigh.
        "Фонарь.2019.mkv",
    ],
)
def test_a_name_that_says_nothing_or_says_this_film_is_taken(conn, name):
    _film(conn, aliases=("La Farola", "灯籠"))
    assert set(_pick(conn, {name: (5000, 130)})[0]) == {name}


@pytest.mark.parametrize(
    ("title", "year", "name"),
    [
        ("Harbour 2049", 2017, "Harbour.2049.mkv"),
        ("Harbour 2049", 2017, "Harbour.2049.2017.mkv"),
        ("1931", 2019, "1931.2019.mkv"),
        ("Lantern 2", 2021, "Lantern.II.2021.mkv"),
        ("Lantern 2", 2021, "Lantern.Part.Two.2021.mkv"),
        ("Eleven Lanterns", 2001, "11.Lanterns.2001.mkv"),
        ("The Lantern of the North Shore", 2001, "tlotns.2001.mkv"),
    ],
)
def test_a_number_in_a_films_own_title_is_not_held_against_it(conn, title, year, name):
    _film(conn, f"{title.replace(' ', '.')}.{year}-GRP", title, year)
    assert set(_pick(conn, {name: (5000, 100)})[0]) == {name}


def test_a_release_taken_by_its_id_vouches_for_the_name_its_file_has(conn):
    _film(conn, "Ajeno.Titulo.2019.1080p-GRP")
    assert _pick(conn, {"Ajeno.Titulo.2019.1080p-GRP.mkv": (5000, 100)})[0]


# === Episodes ===


@pytest.mark.parametrize(
    "name",
    [
        "Other.Show.S01E01.mkv",
        "Lighthouse.S01E01.1080p.mkv",
        "[Grp] Other Show - 01 [1080p].mkv",
    ],
)
def test_a_file_named_as_another_show_is_left_for_a_person(conn, name):
    _show(conn, "Pier.S01E01.1080p-GRP")
    chosen, left = _pick(conn, {name: (900, 58)})
    assert chosen == {}
    assert left[name].detail.startswith("its name says ")


def test_a_smaller_nameless_video_is_not_taken_beside_a_larger_one_of_another_title(conn):
    _show(conn, "Pier.S01E01.1080p-GRP")
    files = {"Other.Show.S01E01.mkv": (900, 23), "a8f3k2.mkv": (300, 23)}
    assert _pick(conn, files)[0] == {}
    files["a8f3k2.mkv"] = (1200, 23)
    assert set(_pick(conn, files)[0]) == {"a8f3k2.mkv"}


@pytest.mark.parametrize(
    "name",
    [
        "a8f3k2.mkv",
        "a8f3k2.S01E01.mkv",
        "xkqtrwz.S01E01.mkv",
        "S01E01.mkv",
        "Episode 1.mkv",
        "1080p.BluRay.S01E01.mkv",
        "pr.s01e01.mkv",
        "grp-pr.s01e01.mkv",
        "grp-pier.s01e01.720p.mkv",
        "GRP.S01E01.mkv",
        "The.Pier.S01E01.mkv",
        "Pier.UK.S01E01.mkv",
        "Pier.2019.S01E01.mkv",
        "Harbour.Tales.Pier.S01E01.mkv",
        "El.Muelle.S01E01.mkv",
        "[Grp] Hatoba - 01 [1080p].mkv",
        # The episode's title may stand where the show's does.
        "Low.Tide.S01E01.mkv",
    ],
)
def test_a_name_that_says_nothing_or_says_this_show_is_taken(conn, name):
    ids = _show(conn, "Pier.S01E01.1080p-GRP", aliases=("El Muelle", "Hatoba", "波止場"))
    assert _pick(conn, {name: (900, 23)})[0] == {name: (ids[1],)}


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Harbour Patrol: Special Rescue Unit", "Harbour.Patrol.SRU.S01E01.mkv"),
        ("9-1-1", "Nine.One.One.S01E01.mkv"),
        ("The Grey Harbour", "The.Gray.Harbor.S01E01.mkv"),
        ("Sea-Patrol", "SeaPatrol.S01E01.mkv"),
        ("Harbour Patrol", "Harbour.Patrol.2.S01E01.mkv"),
    ],
)
def test_another_spelling_of_a_shows_name_is_no_other_show(conn, title, name):
    _show(conn, f"{title.replace(' ', '.')}.S01E01-GRP", title=title)
    assert _pick(conn, {name: (900, 23)})[0]


@pytest.mark.parametrize(
    "name",
    [
        "Pier.S01E01.The.South.Mole.mkv",
        "Pier.1x01.South.Mole.1080p.WEB-DL-GRP.mkv",
        "Pier - S01E01 - The South Mole [WEBDL-1080p].mkv",
        "Pier.S01E01.The.South.Mole-GRP.mkv",
    ],
)
def test_an_episode_whose_title_is_anothers_alone_is_left_for_a_person(conn, name):
    ids = _show(conn, "Pier.S01.1080p-GRP", wanted=(1, 2))
    chosen, left = _pick(conn, {name: (900, 23), "Pier.S01E02.mkv": (900, 23)})
    assert chosen == {"Pier.S01E02.mkv": (ids[2],)}
    assert left[name].reason is Reason.AMBIGUOUS
    assert "episode 3 of season 1" in left[name].detail


@pytest.mark.parametrize(
    ("name", "titles"),
    [
        ("Pier.S01E01.Low.Tide.1080p.mkv", TITLES),
        # Nothing known by that title, and more than one known by it.
        ("Pier.S01E01.The.Long.Jetty.1080p.mkv", TITLES),
        ("Pier.S01E01.Fog.1080p.mkv", TITLES),
        # Nothing known of this episode's own title.
        ("Pier.S01E01.The.South.Mole.mkv", (None, *TITLES[1:])),
        ("Pier.S01E01.The.South.Mole.mkv", ("Episode 1", *TITLES[1:])),
        ("Pier.S01E01.The.South.Mole.mkv", ("The South Mole", *TITLES[1:])),
        # A title many shows use, the show's own name, and words that go on after a title.
        ("Pier.S01E01.Pilot.mkv", ("Low Tide", "Pilot")),
        ("Pier.S01E01.Pier.1080p.mkv", TITLES),
        ("Pier.S01E01.The.South.Mole.And.Beyond.mkv", TITLES),
    ],
)
def test_an_episode_title_that_proves_nothing_is_no_doubt(conn, name, titles):
    ids = _show(conn, "Pier.S01E01-GRP", titles=titles)
    assert _pick(conn, {name: (900, 23)})[0] == {name: (ids[1],)}


def test_an_episode_dropped_by_the_source_has_no_title_to_claim(conn):
    ids = _show(conn, "Pier.S01E01-GRP")
    conn.execute("UPDATE engine_episodes SET gone_from_source_at = ? WHERE id = ?", (NOW, ids[3]))
    conn.commit()
    assert _pick(conn, {"Pier.S01E01.The.South.Mole.mkv": (900, 23)})[0]


def test_a_double_episode_may_carry_the_title_of_either(conn):
    ids = _show(conn, "Pier.S01E02E03-GRP", wanted=(2, 3))
    name = "Pier.S01E02E03.The.South.Mole.mkv"
    assert _pick(conn, {name: (900, 46)}, had=46)[0] == {name: (ids[2], ids[3])}


def test_a_far_longer_video_does_not_hold_back_the_episode_beside_it(conn):
    _show(conn, "Pier.S01E01-GRP")
    files = {"b7c1d9.mkv": (900, 58), "a8f3k2.mkv": (300, 23)}
    assert set(_pick(conn, files, had=23)[0]) == {"a8f3k2.mkv"}


def test_an_anime_batch_by_absolute_number_is_taken_whole(conn):
    ids = _show(conn, "[Grp] Harbour Watch (01-02) [1080p]", (1, 2), "Harbour Watch", kind="anime")
    files = {
        "[Grp] Harbour Watch - 01 [1080p].mkv": (900, 23),
        "[Grp] Harbour Watch - 02 [1080p].mkv": (900, 23),
    }
    assert set(_pick(conn, files)[0].values()) == {(ids[1],), (ids[2],)}


# === Length ===


@pytest.mark.parametrize("name", ["a8f3k2.mkv", "Pier.S01E01.1080p.mkv"])
def test_a_video_twice_as_long_never_takes_the_place_of_a_file_that_runs_as_listed(conn, name):
    _show(conn, "Pier.S01E01-GRP")
    chosen, left = _pick(conn, {name: (900, 58)}, had=22)
    assert chosen == {}
    assert left[name].detail == "it runs 58 minutes, and the file there 22"


@pytest.mark.parametrize(
    ("release", "minutes", "listed", "had"),
    [
        # With no file there, a wrong length in the source would leave the episode out for good.
        ("Pier.S01E01-GRP", 58, 23, None),
        # The file there shows what is listed to be wrong.
        ("Pier.S01E01-GRP", 58, 23, 55),
        ("Pier.S01E01-GRP", 58, None, 22),
        ("Pier.S01E01-GRP", 40, 23, 22),
        # The release says it is a double, though only one of the two is wanted.
        ("Pier.S01E01E02-GRP", 46, 23, 22),
    ],
)
def test_a_long_video_is_taken_where_its_length_proves_nothing(conn, release, minutes, listed, had):
    _show(conn, release, minutes=listed)
    assert _pick(conn, {"a8f3k2.mkv": (900, minutes)}, had=had)[0]


@pytest.mark.parametrize(("minutes", "taken"), [(165, True), (230, False)])
def test_a_longer_cut_of_a_film_replaces_it_but_not_one_of_twice_its_length(conn, minutes, taken):
    _film(conn)
    assert bool(_pick(conn, {"a8f3k2.mkv": (5000, minutes)}, had=100)[0]) is taken


def test_a_copy_a_person_picked_may_run_long_but_not_be_another_title(conn):
    _show(conn, "Pier.S01E01-GRP", picked=1)
    assert _pick(conn, {"a8f3k2.mkv": (900, 58)}, had=22)[0]
    assert _pick(conn, {"Other.Show.S01E01.mkv": (900, 23)}, had=22)[0] == {}


def test_a_person_is_told_what_the_file_that_was_left_says_it_is(conn, monkeypatch, tmp_path):
    world = World(conn, monkeypatch, tmp_path)
    old = world.file(world.old, [world.eps[0]], None)
    name = "Other.Show.S01E01.1080p.WEB-GRP.mkv"
    done, grab = world.download(
        "Harbour.Lights.S01E01.1080p.WEB-GRP", name, minutes=60, origin="upgrade"
    )
    assert (done.result, done.folder) == (Result.FAILED, Folder.KEPT)
    assert store.get_episode(conn, world.eps[0])["file_id"] == old and (world.job / name).exists()
    assert is_not_placed(grab["state"], grab["last_error"])
    assert plain_reason(grab["last_error"]).endswith("its name says Other Show")


# === A name that contradicts, beside a good file ===


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.S01E01.1080p.mkv",
        "Lantern.S01E01.mkv",
        "Quiet Orchard - 1x01.mkv",
        "Quiet.Orchard.S01E01/a8f3k2.mkv",
        "Lantern2.mkv",
        "Lantern.Returns.2020.mkv",
        "Lantern.Returns.1080p.mkv",
        "Other.Film.2007.mkv",
        "La Farola.mkv",
    ],
)
def test_no_file_named_as_something_else_replaces_a_film_it_runs_as_long_as(conn, name):
    _film(conn, "Lantern.2019.MULTi.1080p.WEB-GRP")
    chosen, left = _pick(conn, {name: (5000, 100)}, had=100)
    assert chosen == {}
    assert left[name].detail.startswith("its name says ")


@pytest.mark.parametrize(
    "name", ["Quiet.Orchard.S01E01.1080p.mkv", "Lantern.S01E01.mkv", "Lantern2.mkv"]
)
def test_an_episode_or_a_sequel_is_not_the_film_with_no_file_there_either(conn, name):
    _film(conn, "Lantern.2019.MULTi.1080p.WEB-GRP")
    assert _pick(conn, {name: (5000, 100)})[0] == {}


@pytest.mark.parametrize(
    "name",
    [
        "The South Mole.mkv",
        "Pier - The South Mole.mkv",
        "03 - The South Mole.mkv",
        "[Grp] Pier - The South Mole [1080p].mkv",
        "The.South.Mole.S01E01.mkv",
        "Pier.The.South.Mole.S01E01.mkv",
        "Pier.1987.S01E01.mkv",
        "Pier (2024) - S01E01.mkv",
        "Pier.Returns.S01E01.mkv",
        "Other.Film.2007.mkv",
    ],
)
def test_no_file_named_as_something_else_replaces_an_episode_it_runs_as_long_as(conn, name):
    _show(conn, "Pier.S01E01.1080p-GRP", year=2005, aired="2005-03-01T00:00:00+00:00")
    chosen, left = _pick(conn, {name: (900, 23)}, had=23)
    assert chosen == {}
    assert left[name].detail.startswith("its name says ")


def test_an_episode_called_pilot_has_a_title_of_its_own(conn):
    _show(conn, "Pier.S01E01-GRP", titles=("Pilot", *TITLES[1:]))
    assert _pick(conn, {"Pier.S01E01.The.South.Mole.mkv": (900, 23)}, had=23)[0] == {}


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Pier", "Pier.2005.S01E01.mkv"),
        ("Pier", "Pier.2006.S01E01.mkv"),
        ("Pier", "Pier.2011.S01E01.mkv"),
        ("Pier 2049", "Pier.2049.S01E01.mkv"),
        ("Pier", "Low Tide.mkv"),
        ("Pier", "Pier - Low Tide.mkv"),
        ("Pier", "Pier.mkv"),
    ],
)
def test_a_year_or_a_title_of_its_own_replaces_the_episode(conn, title, name):
    _show(conn, "Pier.S01E01-GRP", title=title, year=2005, aired="2011-03-01T00:00:00+00:00")
    assert _pick(conn, {name: (900, 23)}, had=23)[0]


@pytest.mark.parametrize(
    "name",
    [
        "Encoded by Someone.mkv",
        "Ripped.By.Someone.Special.1080p.mkv",
        "[TeamName] video file.mkv",
        "video file [Team Name].mkv",
    ],
)
@pytest.mark.parametrize("kind", ["film", "episode"])
def test_a_note_or_a_tag_is_no_name(conn, name, kind):
    if kind == "film":
        _film(conn)
        assert _pick(conn, {name: (5000, 100)}, had=100)[0]
    else:
        _show(conn, "Pier.S01E01-GRP")
        assert _pick(conn, {name: (900, 23)}, had=23)[0]


# === A foreign name where no file is there ===


@pytest.mark.parametrize("tag", ["MULTi", "German", "TRUEFRENCH"])
@pytest.mark.parametrize(
    ("name", "minutes", "taken"),
    [
        ("La.Farola.2019.mkv", 130, True),
        ("La Farola Verde.mkv", 100, True),
        ("La.Farola.1080p.mkv", 97, True),
        ("La Farola Verde.mkv", 130, False),
        ("La.Farola.1987.mkv", 100, False),
    ],
)
def test_a_foreign_name_in_a_foreign_release_of_the_film_is_taken_where_it_fits(
    conn, tag, name, minutes, taken
):
    _film(conn, f"Lantern.2019.{tag}.1080p.WEB-GRP")
    assert bool(_pick(conn, {name: (5000, minutes)})[0]) is taken


@pytest.mark.parametrize(("minutes", "taken"), [(23, True), (58, False)])
def test_a_foreign_name_in_a_foreign_release_of_the_show_is_taken_where_it_fits(
    conn, minutes, taken
):
    _show(conn, "Pier.S01E01.GERMAN.1080p-GRP")
    files = {"Der.Alte.Hafen.S01E01.mkv": (900, minutes)}
    assert bool(_pick(conn, files)[0]) is taken


def test_a_long_video_replaces_no_file_whose_own_length_cannot_be_read(conn):
    _show(conn, "Pier.S01E01-GRP")
    chosen, left = _pick(conn, {"a8f3k2.mkv": (900, 58)}, had=0)
    assert chosen == {}
    assert left["a8f3k2.mkv"].detail == "it runs 58 minutes, not the 23 listed"
