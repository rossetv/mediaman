"""The servers a setup sign-in finds at plex.tv, and how many of their addresses are tried."""

from __future__ import annotations

import pytest

from mediaman.domain.library.plex_link.plex_tv import PlexTv, PlexTvUnavailable, SignInToken
from mediaman.domain.setup import plex_servers
from mediaman.domain.setup.plex_servers import Server
from mediaman.platform.http import SafeHTTPError
from tests.helpers.fake_plex import TOKEN, FakePlex

TV = "https://plex.tv/api/v2"


@pytest.fixture
def plex(monkeypatch):
    return FakePlex().install(monkeypatch)


def test_resources_asks_for_https_addresses_with_the_token_in_a_header(plex, monkeypatch):
    sent: list[dict] = []

    def dispatch(caller, method, url, *, headers, params, **kwargs):
        sent.append({"headers": dict(headers), "params": dict(params or {})})
        return plex.dispatch(caller, method, url, headers=headers, params=params, **kwargs)

    monkeypatch.setattr("mediaman.platform.http.client._core._dispatch", dispatch)
    PlexTv("client-1", "mediaman").resources(SignInToken(TOKEN))
    assert plex.paths() == [("GET", f"{TV}/resources")]
    assert sent[0]["params"] == {"includeHttps": "1"}
    assert sent[0]["headers"]["X-Plex-Token"] == TOKEN


@pytest.mark.parametrize(
    ("answer", "raised"),
    [((401, {}), SafeHTTPError), ((500, {}), PlexTvUnavailable), ((200, {}), PlexTvUnavailable)],
)
def test_resources_tells_a_refused_token_from_plex_being_down(plex, answer, raised):
    plex.answers["GET", f"{TV}/resources"] = answer
    with pytest.raises(raised):
        PlexTv("client-1", "mediaman").resources(SignInToken(TOKEN))


def test_no_more_than_the_cap_of_addresses_is_tried():
    servers = [
        Server(f"s{n}", "t", tuple(f"http://10.0.{n}.{i}" for i in range(5))) for n in range(3)
    ]
    tried: list[str] = []
    assert plex_servers.first_answering(servers, lambda uri, _t: tried.append(uri) or False) is None
    assert len(tried) == plex_servers.MAX_TRIES


def test_the_setup_client_id_is_kept_and_apart_from_profile_linking(conn):
    from mediaman.domain.library.plex_link import repository

    first = plex_servers.client_id(conn)
    assert plex_servers.client_id(conn) == first
    assert repository.client_id(conn) != first
