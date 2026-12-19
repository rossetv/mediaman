"""A Plex picture asked for at a width comes from Plex's photo transcoder, else the original."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from mediaman.domain.library.metadata.plex_watch import (
    PlexItemNotFound,
    PlexUnavailable,
    PlexWatch,
    sized_image_path,
)
from mediaman.platform.http import SafeHTTPError

BASE = "http://plex.lan:32400"
TOKEN = "SECRET-TOKEN-123"
THUMB = "/library/metadata/101/thumb/9"


class _Resp:
    def __init__(self, body: bytes, content_type: str = "image/jpeg") -> None:
        self.content = body
        self.headers = {"Content-Type": content_type}

    def close(self) -> None:
        pass


class _Plex:
    """Answers the transcoder with *transcoded* and the original with its own bytes."""

    def __init__(self, transcoded: _Resp | Exception) -> None:
        self.transcoded = transcoded
        self.original = _Resp(b"original")
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def get(self, url: str, *, headers: dict[str, str], **_options: object) -> _Resp:
        self.urls.append(url)
        self.headers.append(headers)
        answer = self.transcoded if "/photo/:/transcode?" in url else self.original
        if isinstance(answer, Exception):
            raise answer
        return answer


def _fetch(http: _Plex, path: str) -> tuple[bytes, str]:
    return PlexWatch(BASE, TOKEN, http=http).fetch_image(path)  # type: ignore[arg-type]


def test_a_sized_picture_is_the_transcoders_copy_fitted_to_the_width() -> None:
    http = _Plex(_Resp(b"small"))

    assert _fetch(http, sized_image_path(THUMB, 360)) == (b"small", "image/jpeg")

    (url,) = http.urls
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{BASE}/photo/:/transcode"
    assert parse_qs(parts.query) == {
        "width": ["360"],
        "height": ["540"],
        "upscale": ["0"],
        "url": [THUMB],
    }
    assert TOKEN not in url
    assert http.headers == [{"X-Plex-Token": TOKEN}]


@pytest.mark.parametrize(
    "failure",
    [
        SafeHTTPError(500, "transcoder busy", BASE),
        SafeHTTPError(200, "response body too large: declared 9000000 > cap 8388608", BASE),
        SafeHTTPError(404, "not found", BASE),
    ],
)
def test_the_original_is_served_when_the_transcoder_fails(failure: Exception) -> None:
    http = _Plex(failure)

    assert _fetch(http, sized_image_path(THUMB, 360)) == (b"original", "image/jpeg")
    assert http.urls[-1] == f"{BASE}{THUMB}"


@pytest.mark.parametrize(
    "failure",
    [
        SafeHTTPError(0, "transport error: ConnectionError", BASE),
        SafeHTTPError(0, "transport error: ConnectTimeout", BASE),
        SafeHTTPError(0, "transport error: ReadTimeout", BASE),
        requests.ConnectionError("refused"),
        requests.ReadTimeout("timed out"),
    ],
)
def test_an_unreachable_plex_is_asked_once_not_for_the_original_too(failure: Exception) -> None:
    http = _Plex(failure)

    with pytest.raises(PlexUnavailable):
        _fetch(http, sized_image_path(THUMB, 360))
    assert len(http.urls) == 1


def test_a_picture_asked_with_no_width_is_the_original() -> None:
    http = _Plex(_Resp(b"small"))

    assert _fetch(http, THUMB) == (b"original", "image/jpeg")


@pytest.mark.parametrize(
    "path",
    [
        "/photo/:/transcode?width=360&height=540&upscale=0&url=%2Fstatus%2Fsessions",
        "/photo/:/transcode?width=360&height=540&upscale=0&url=http%3A%2F%2Fevil.example%2Flibrary%2Fx",
        "/photo/:/transcode?width=360&height=540&upscale=0&url=%2Flibrary%2F..%2Fstatus",
        "/photo/:/transcode?width=360&height=540&upscale=0",
        "/photo/:/transcode?width=360&height=540&upscale=1&url=%2Flibrary%2Fmetadata%2F1%2Fthumb",
        "/photo/:/transcode?width=wide&height=540&upscale=0&url=%2Flibrary%2Fmetadata%2F1%2Fthumb",
        "/photo/:/transcode?width=360&height=540&upscale=0&url=%2Flibrary%2Fa&url=%2Flibrary%2Fb",
        "/photo/:/transcode?width=360&height=540&upscale=0&url=%2Flibrary%2Fa&X-Plex-Token=abc",
    ],
)
def test_a_sized_path_that_is_not_one_of_a_library_picture_is_refused(path: str) -> None:
    http = _Plex(_Resp(b"small"))

    with pytest.raises(PlexItemNotFound):
        _fetch(http, path)
    assert http.urls == []
