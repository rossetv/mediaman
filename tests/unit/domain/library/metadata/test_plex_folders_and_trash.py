"""What mediaman asks of Plex about folders, moved files and the trash, against a Plex that keeps
and drops titles as the real one does."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.library.metadata.plex import PlexClient
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

FILM = "Night Ferry (2019)"


def _put_film(folder: Path, name: str = FILM, content: bytes = b"film") -> Path:
    file = folder / name / f"{name}.mkv"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)
    return file


@pytest.fixture
def disks(tmp_path) -> tuple[Path, Path]:
    """The films folder of two disks, each with its marker."""
    folders = tmp_path / "Media" / "films", tmp_path / "Archive" / "films"
    for folder in folders:
        folder.mkdir(parents=True)
        (folder / ".mediaman-root").write_text("x")
    return folders


@pytest.fixture
def plex(monkeypatch, disks) -> FakeMediaPlex:
    fake = FakeMediaPlex().install(monkeypatch)
    fake.add_section("1", "movie", disks)
    return fake


@pytest.fixture
def client(plex) -> PlexClient:
    return PlexClient(SERVER, TOKEN)


def _watched_film(plex, folder: Path) -> str:
    file = _put_film(folder)
    plex.scan("1")
    item = plex.item_of(file)
    item.view_offset, item.view_count = 90_000, 2
    return item.key


def _move(plex, client, old: Path, new: Path) -> None:
    """A copy on the second disk, seen by Plex, then the original gone and its folder scanned."""
    shutil.copytree(old / FILM, new / FILM)
    client.scan("1", str(new / FILM))
    shutil.rmtree(old / FILM)
    client.scan("1", str(old / FILM))


def test_a_moved_film_keeps_its_item_once_plexs_emptying_is_off(plex, client, disks):
    media, archive = disks
    key = _watched_film(plex, media)

    assert client.trash_stays() is True
    assert plex.auto_empty is False
    _move(plex, client, media, archive)

    item = plex.items[key]
    assert (item.view_offset, item.view_count) == (90_000, 2)
    assert [f.path for f in client.files_of(key)] == [str(archive / FILM / f"{FILM}.mkv")]


def test_with_plexs_emptying_on_the_scan_of_the_old_folder_takes_the_moved_title(
    plex, client, disks
):
    media, archive = disks
    key = _watched_film(plex, media)

    _move(plex, client, media, archive)

    assert key not in plex.items


def test_the_emptying_is_left_alone_where_it_is_already_off(plex, client):
    plex.auto_empty = False

    assert client.trash_stays() is True
    assert not [url for method, url in plex.paths() if method == "PUT"]


@pytest.mark.parametrize(
    ("method", "answer"),
    [("GET", ConnectionError("down")), ("GET", (500, "")), ("PUT", (200, ""))],
    ids=["no-answer", "error", "not-taken"],
)
def test_the_trash_is_not_said_to_stay_unless_plex_shows_it(plex, client, method, answer):
    if isinstance(answer, ConnectionError):
        answer = requests.ConnectionError("down")
    plex.answers[method, f"{SERVER}/:/prefs"] = answer

    assert client.trash_stays() is False


def test_every_folder_is_sent_with_the_agent_and_read_back(plex, client, disks, tmp_path):
    third = tmp_path / "Garage" / "films & more"

    client.set_folders("1", [str(d) for d in (*disks, third)])

    assert client.folders("1") == [str(d) for d in (*disks, third)]
    (sent,) = [query for method, _, _, query in plex.calls if method == "PUT"]
    assert sent["agent"] == ["tv.plex.agents.movie"]


@pytest.mark.parametrize("paths", [[], [""], ["/disks/Media/films", ""]])
def test_a_library_is_never_sent_without_its_folders(plex, client, paths):
    with pytest.raises(ValueError):
        client.set_folders("1", paths)

    assert not [method for method, _ in plex.paths() if method == "PUT"]


def test_folders_plex_did_not_take_are_an_error(plex, client, disks):
    plex.answers["PUT", f"{SERVER}/library/sections/1"] = (200, "")

    with pytest.raises(PlexApiException):
        client.set_folders("1", [str(disks[0])])


def test_a_folder_left_out_marks_its_titles_until_the_trash_is_emptied(plex, client, disks):
    media, archive = disks
    key = _watched_film(plex, media)
    plex.auto_empty = False

    client.set_folders("1", [str(archive)])
    client.scan("1", str(archive))
    assert key in plex.items

    client.empty_trash("1")
    assert key not in plex.items

    client.set_folders("1", [str(media), str(archive)])
    client.scan("1", str(media))
    returned = plex.item_of(media / FILM / f"{FILM}.mkv")
    assert returned.key != key
    assert (returned.view_offset, returned.view_count) == (90_000, 2)


def test_an_emptied_folder_drops_its_titles_only_once_something_is_in_it(plex, client, disks):
    media, _ = disks
    key = _watched_film(plex, media)
    shutil.rmtree(media / FILM)
    (media / ".mediaman-root").unlink()

    client.scan("1", str(media))
    client.empty_trash("1")
    assert key in plex.items

    (media / ".mediaman-root").write_text("x")
    client.scan("1", str(media))
    assert key not in plex.items


def test_a_copy_of_a_hand_matched_film_is_joined_to_the_original(plex, client, disks):
    media, archive = disks
    key = _watched_film(plex, media)
    plex.items[key].by_hand = True
    shutil.copytree(media / FILM, archive / FILM)
    client.scan("1", str(archive / FILM))
    copy = plex.item_of(archive / FILM / f"{FILM}.mkv")
    assert copy.key != key

    client.join(key, copy.key)

    assert copy.key not in plex.items
    assert len(client.files_of(key)) == 2
    assert plex.items[key].view_offset == 90_000


def test_a_folder_is_found_only_where_plex_lists_it(client, disks, tmp_path):
    (tmp_path / "Garage").mkdir()

    assert client.finds_folder(f"{tmp_path / 'Garage'}/")
    assert client.finds_folder(str(disks[0]))
    assert not client.finds_folder(str(tmp_path / "Shoebox" / "films"))


def test_a_library_being_scanned_is_said_to_be(plex, client):
    assert not client.scanning("1")

    plex.sections["1"].refreshing = True

    assert client.scanning("1")


def test_a_file_that_is_gone_is_not_there(plex, client, disks):
    key = _watched_film(plex, disks[0])
    (disks[0] / FILM / f"{FILM}.mkv").unlink()

    assert [f.there for f in client.files_of(key)] == [False]
    assert client.files_of("999999") == []


def test_plex_is_asked_for_a_piece_from_the_middle_of_the_file(plex, client, disks):
    file = _put_film(disks[0], content=bytes(200_000))
    plex.scan("1")
    key = plex.item_of(file).key

    assert client.reads(key, str(file))

    assert plex.calls[-1][2]["Range"] == "bytes=67232-132767"


def test_a_file_plex_cannot_send_is_not_read(plex, client, disks):
    file = _put_film(disks[0], content=bytes(200_000))
    plex.scan("1")
    key = plex.item_of(file).key

    assert not client.reads(key, str(file.with_name("another.mkv")))
    file.write_bytes(bytes(100_000))
    assert not client.reads(key, str(file)), "cut short"
    file.unlink()
    assert not client.reads(key, str(file)), "gone"


def test_each_version_of_a_title_is_listed_with_its_files(plex, client, disks):
    media, archive = disks
    _put_film(media)
    _put_film(archive, content=b"the second copy")
    plex.scan("1")

    (film,) = client.get_movie_items("1")

    first = str(media / FILM / f"{FILM}.mkv")
    assert film["versions"] == [
        [{"path": first, "size": 4}],
        [{"path": str(archive / FILM / f"{FILM}.mkv"), "size": 15}],
    ]
    assert (film["file_path"], film["file_size_bytes"]) == (first, 4)


def test_a_season_over_two_disks_lists_both_versions_of_an_episode(plex, client, tmp_path):
    folders = [tmp_path / disk / "tv" for disk in ("Media", "Archive")]
    for folder in folders:
        episode = folder / "Harbour" / "Season 1" / "Harbour S01E01.mkv"
        episode.parent.mkdir(parents=True)
        episode.write_bytes(b"e1")
    plex.add_section("2", "show", folders)
    plex.scan("2")

    (season,) = client.get_show_seasons("2")

    assert [len(e["versions"]) for e in season["episodes"]] == [2]
