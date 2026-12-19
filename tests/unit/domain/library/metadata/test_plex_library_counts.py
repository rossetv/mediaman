"""How many titles each Plex library holds, read with the library list when asked for."""

from __future__ import annotations

import io

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from mediaman.domain.library.metadata import _plex_session as plex_session
from mediaman.domain.library.metadata import plex as plex_module
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.platform.http.client import _core as http_core

_SECTIONS = (
    '<MediaContainer><Directory key="1" type="movie" title="Films"/>'
    '<Directory key="2" type="show" title="TV"/></MediaContainer>'
)


@pytest.fixture
def asked(monkeypatch) -> list[str]:
    paths: list[str] = []

    def request(_session, method, url, **_kwargs):
        path = requests.utils.urlparse(url).path
        paths.append(path)
        status, body = 200, '<MediaContainer friendlyName="Living room"/>'
        if path == "/library/sections":
            body = _SECTIONS
        elif path == "/library/sections/1/all":
            body = '<MediaContainer size="0" totalSize="1204"/>'
        elif path == "/library/sections/2/all":
            status, body = 500, ""
        response = requests.Response()
        response.status_code = status
        response.headers = CaseInsensitiveDict({"Content-Type": "text/xml"})
        response.raw = io.BytesIO(body.encode())
        response.url = url
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    allow = lambda url, **kwargs: (True, None, None)  # noqa: E731
    for module in (http_core, plex_module, plex_session):
        monkeypatch.setattr(module, "resolve_safe_outbound_url", allow)
    return paths


def test_each_library_is_counted_and_one_that_fails_is_listed_without_a_count(asked):
    libraries = PlexClient("http://plex.test:32400", "tok").get_libraries(counts=True)

    assert libraries == [
        {"id": "1", "type": "movie", "title": "Films", "count": 1204},
        {"id": "2", "type": "show", "title": "TV"},
    ]


def test_the_plain_list_asks_nothing_per_library(asked):
    PlexClient("http://plex.test:32400", "tok").get_libraries()

    assert not [p for p in asked if p.endswith("/all")]
