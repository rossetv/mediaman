"""A photo is made as small as it is drawn: square, upright and without metadata."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from mediaman.services.avatars import photo
from tests.unit.services.avatars import photos

_SECRET = "GPS 51.5N 0.12W"


def _picture(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


@pytest.mark.parametrize("kind", ["JPEG", "WEBP"])
def test_a_photo_is_cut_to_a_square_of_the_side_asked_for_in_its_own_type(kind):
    small = _picture(photo.shrink(photos.real(kind, 1200, 800), 224))

    assert (small.format, small.size) == (kind, (224, 224))


def test_a_png_with_nothing_see_through_is_made_a_jpeg():
    small = photo.shrink(photos.real("PNG", 1200, 800), 400)

    assert (_picture(small).format, _picture(small).size) == ("JPEG", (400, 400))
    assert photo.content_type(small) == "image/jpeg"


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
def test_a_turned_photo_is_stood_upright_and_loses_its_metadata(kind):
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = _SECRET
    turned = photos.real(kind, 600, 400, exif=exif.tobytes())

    out = photo.shrink(turned, 400)
    small = _picture(out).convert("RGB")

    # Turned a quarter clockwise, the red top half stands on the right.
    assert small.getpixel((50, 200)) == pytest.approx((0, 0, 255), abs=40)
    assert small.getpixel((350, 200)) == pytest.approx((255, 0, 0), abs=40)
    assert _SECRET.encode() not in out
    assert not _picture(out).getexif()


def test_a_photo_already_square_and_small_enough_is_given_back_as_it_is():
    data = photos.real("JPEG", 200, 200)

    assert photo.shrink(data, 224) is data


def test_a_photo_smaller_than_asked_is_cut_square_but_never_stretched():
    assert _picture(photo.shrink(photos.real("PNG", 300, 200), 400)).size == (200, 200)


def test_a_transparent_photo_stays_transparent():
    clear = Image.new("RGBA", (600, 600), (255, 0, 0, 0))
    out = io.BytesIO()
    clear.save(out, "PNG")

    small = _picture(photo.shrink(out.getvalue(), 96))

    assert small.format == "PNG"
    assert small.convert("RGBA").getpixel((48, 48))[3] == 0


def test_a_picture_too_big_to_unpack_is_refused_before_its_pixels_are_read():
    with pytest.raises(photo.PhotoError, match="too_large"):
        photo.shrink(photos.png(5000, 5000), 400)


@pytest.mark.parametrize("data", [photos.webp(), photos.webp_lossless(200, 200), b"<svg/>"])
def test_a_photo_whose_pixels_cannot_be_read_is_refused(data):
    with pytest.raises(photo.PhotoError, match="not_a_photo"):
        photo.shrink(data, 400)


def test_a_png_with_every_pixel_opaque_but_an_alpha_channel_is_made_a_jpeg():
    for width in (600, 200):
        opaque = Image.new("RGBA", (width, width), (255, 0, 0, 255))
        out = io.BytesIO()
        opaque.save(out, "PNG")

        assert photo.content_type(photo.shrink(out.getvalue(), 224)) == "image/jpeg"
