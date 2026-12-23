"""The grey copy and the band's colour made of a stored poster."""

from __future__ import annotations

import colorsys
import hashlib
import io

import pytest
import requests
from PIL import Image

from mediaman.domain.library import pictures
from mediaman.platform.storage import disk_cache


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    disk_cache.init(tmp_path)


def _poster(colour, mode="RGB", kind="JPEG", size=(300, 450)) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, kind)
    return out.getvalue()


@pytest.fixture
def tmdb(monkeypatch):
    asked: list[tuple[str, str]] = []
    held = {"red.jpg": _poster((200, 40, 30))}

    def fetch(size, name):
        asked.append((size, name))
        if name not in held:
            raise requests.ConnectionError("down")
        return held[name], "image/jpeg"

    monkeypatch.setattr(pictures, "fetch_tmdb_image", fetch)
    fetch.asked, fetch.held = asked, held  # type: ignore[attr-defined]
    return fetch


def _hls(colour: str) -> tuple[float, float, float]:
    return colorsys.rgb_to_hls(*(int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)))


def test_the_grey_copy_is_made_once_from_the_stored_picture(tmdb, monkeypatch):
    pictures.tmdb_picture("w500", "red.jpg")
    made = []
    real = pictures._greyed
    monkeypatch.setattr(pictures, "_greyed", lambda c: made.append(1) or real(c))

    first, info = pictures.tmdb_picture("w500", "red.jpg", grey=True)
    second, _ = pictures.tmdb_picture("w500", "red.jpg", grey=True)

    assert first == second and made == [1] and tmdb.asked == [("w500", "red.jpg")]
    assert info == {"mime": "image/jpeg"}
    with Image.open(io.BytesIO(first)) as grey:
        assert (grey.mode, grey.size) == ("L", (300, 450))


@pytest.mark.parametrize("mode", ["RGBA", "P", "LA"])
def test_a_picture_of_any_kind_has_a_grey_copy(tmdb, mode):
    colour = {"RGBA": (200, 40, 30, 120), "P": 1, "LA": (90, 200)}[mode]
    tmdb.held["odd.png"] = _poster(colour, mode, "PNG")

    grey, _ = pictures.tmdb_picture("w500", "odd.png", grey=True)

    with Image.open(io.BytesIO(grey)) as picture:
        assert (picture.format, picture.mode) == ("JPEG", "L")


def test_one_no_grey_copy_can_be_made_of_is_shown_as_it_is(tmdb):
    tmdb.held["broken.jpg"] = b"\xff\xd8\xff not a picture"

    assert pictures.tmdb_picture("w500", "broken.jpg", grey=True)[0] == tmdb.held["broken.jpg"]


def test_a_grey_copy_is_not_fetched_for_where_that_is_refused(tmdb):
    with pytest.raises(disk_cache.Refused):
        pictures.tmdb_picture("w500", "red.jpg", grey=True, may_fetch=False)
    assert tmdb.asked == []


@pytest.mark.parametrize(
    "colour", [(250, 250, 250), (200, 40, 30), (0, 255, 60), (0, 0, 0), (12, 20, 120)]
)
def test_white_words_are_easy_to_read_on_any_poster_s_band(tmdb, colour):
    tmdb.held["any.jpg"] = _poster(colour)

    _, lightness, strength = _hls(pictures.tmdb_band("w500", "any.jpg"))

    assert lightness == pytest.approx(0.16, abs=0.01)
    assert strength <= 0.43


def test_the_band_takes_the_colour_of_the_poster_s_colourful_part(tmdb):
    picture = Image.new("RGB", (300, 450), (120, 120, 120))
    picture.paste((20, 60, 220), (0, 0, 300, 90))
    out = io.BytesIO()
    picture.save(out, "PNG")
    tmdb.held["sea.png"] = out.getvalue()

    hue = _hls(pictures.tmdb_band("w500", "sea.png"))[0]

    assert hue == pytest.approx(0.63, abs=0.05)


def test_the_band_is_worked_out_once(tmdb, monkeypatch):
    band = pictures.tmdb_band("w500", "red.jpg")
    monkeypatch.setattr(pictures, "_band", None)

    assert pictures.tmdb_band("w500", "red.jpg") == band != pictures.PLAIN_BAND


@pytest.mark.parametrize("held", [None, b"no picture"])
def test_without_a_poster_the_band_is_the_app_s_dark_grey(tmdb, held):
    if held:
        tmdb.held["x.jpg"] = held

    assert pictures.tmdb_band("w500", "x.jpg") == "#1d1d1f"


@pytest.mark.parametrize("name", ["900", "900:w600", "900:w360", "900:original"])
def test_a_library_title_s_band_comes_from_whichever_poster_is_stored(tmp_path, name):
    from mediaman.platform.db import init_db

    conn = init_db(str(tmp_path / "mm.db"))
    assert pictures.library_band(conn, "900") == "#1d1d1f"
    disk_cache._failed.clear()

    # As the poster route names it.
    folder = tmp_path / "poster_cache"
    folder.mkdir()
    file = folder / f"{hashlib.sha256(name.encode()).hexdigest()}.jpg"
    file.write_bytes(_poster((200, 40, 30)))

    assert _hls(pictures.library_band(conn, "900"))[0] == pytest.approx(0.01, abs=0.02)
    conn.close()
