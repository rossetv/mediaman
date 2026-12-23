"""Newznab client: caps, search routing, result parsing, errors and NZB fetch."""

from __future__ import annotations

import contextlib
import io
import socket
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.engine.indexers.newznab import (
    NewznabClient,
    NewznabConfig,
    NewznabCredentialsError,
    NewznabError,
    NewznabIndexerError,
    NewznabNotNzbError,
    NewznabRateLimitedError,
    NewznabRedirectRefusedError,
    NewznabUnsupportedSearchError,
    SearchKind,
)
from mediaman.domain.engine.indexers.search import IndexerSlot, SearchRequest, search_all
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.platform.http.client import SafeHTTPError, SafeHTTPRateLimited, _core

FIX = Path(__file__).parent / "fixtures"
KEY = "sekrit-key-123"


def _resp(body: bytes | str) -> MagicMock:
    r = MagicMock()
    r.content = body.encode() if isinstance(body, str) else body
    return r


def _fix(name: str) -> bytes:
    return (FIX / name).read_bytes()


def _client(*bodies: bytes | str) -> tuple[NewznabClient, MagicMock]:
    http = MagicMock()
    http.get.side_effect = [_resp(b) for b in bodies]
    cfg = NewznabConfig(
        base_url="https://indexer.example.invalid", api_key=KEY, name="Example", id=4
    )
    return NewznabClient(cfg, http=http), http


def _params(http: MagicMock, call: int = -1) -> dict:
    return http.get.call_args_list[call].kwargs["params"]


def test_caps_parse_modes_and_categories() -> None:
    c, _ = _client(_fix("caps.xml"))
    caps = c.caps()
    assert caps.tv_search == frozenset({"q", "season", "ep", "tvdbid", "imdbid"})
    assert caps.movie_search == frozenset({"q", "imdbid"})
    assert caps.search == frozenset({"q"})
    tv = next(cat for cat in caps.categories if cat.id == 5000)
    assert [s.id for s in tv.subcats] == [5030, 5040]


def test_caps_cached_per_client() -> None:
    c, http = _client(_fix("caps.xml"))
    c.caps()
    c.caps()
    assert http.get.call_count == 1


_BAD_CAPS = b"<html><body>Down for maintenance</body></html>"


def test_an_answer_with_no_search_by_id_is_not_kept_for_good() -> None:
    now = [0.0]
    http = MagicMock()
    http.get.side_effect = [
        _resp(b)
        for b in (_BAD_CAPS, _fix("results.xml"), _fix("results.xml"), _fix("caps.xml"),
                  _fix("results.xml"))
    ]  # fmt: skip
    c = NewznabClient(
        NewznabConfig("https://indexer.example.invalid", KEY, "Example", 4),
        http=http,
        clock=lambda: now[0],
    )
    ask = {"ids": {"tvdbid": 1}, "query": "Show"}

    # Meanwhile the search goes by the name, and the indexer is not asked each time.
    c.search(SearchKind.TV, **ask)
    c.search(SearchKind.TV, **ask)
    assert _params(http)["q"] == "Show"
    now[0] = 3600.0
    c.search(SearchKind.TV, **ask)

    assert _params(http)["tvdbid"] == "1"


def test_capabilities_that_cannot_be_asked_for_again_stay_as_they_were() -> None:
    now = [0.0]
    http = MagicMock()
    http.get.side_effect = [
        _resp(_fix("caps_minimal.xml")),
        SafeHTTPError(500, "", "https://indexer.example.invalid"),
        _resp(_fix("results.xml")),
    ]
    c = NewznabClient(
        NewznabConfig("https://indexer.example.invalid", KEY, "Example", 4),
        http=http,
        clock=lambda: now[0],
    )
    c.caps()
    now[0] = 3600.0

    assert len(c.search(SearchKind.TV, query="Show")) == 2


@pytest.mark.parametrize(
    ("total", "limit", "next_offset"),
    [(176, 100, 52), (52, 100, None), (52, 2, 52), (None, 100, None), (None, 2, 52)],
)
def test_a_page_says_where_the_next_starts_even_when_the_indexer_sends_short_ones(
    total: int | None, limit: int, next_offset: int | None
) -> None:
    body = _fix("results.xml").decode()
    said = "" if total is None else (
        '<n:response xmlns:n="http://www.newznab.com/DTD/2010/feeds/attributes/"'
        f' offset="50" total="{total}"/>'
    )  # fmt: skip
    c, _ = _client(_fix("caps.xml"), body.replace("<item>", said + "<item>", 1))

    page = c.search(SearchKind.TV, ids={"tvdbid": 1}, offset=50, limit=limit)

    assert (len(page), page.next_offset, page.by_id) == (2, next_offset, True)
    assert not page.hollow


@pytest.mark.parametrize(("total", "hollow"), [(240, True), (0, False), (None, False)])
def test_a_page_with_no_posts_says_whether_there_are_said_to_be_some(
    total: int | None, hollow: bool
) -> None:
    said = "" if total is None else (
        '<n:response xmlns:n="http://www.newznab.com/DTD/2010/feeds/attributes/"'
        f' offset="0" total="{total}"/>'
    )  # fmt: skip
    c, _ = _client(_fix("caps.xml"), f"<rss><channel>{said}</channel></rss>")

    page = c.search(SearchKind.TV, ids={"tvdbid": 1})

    assert (len(page), page.next_offset, page.hollow) == (0, None, hollow)


def test_the_next_page_starts_after_every_post_received_not_only_those_kept() -> None:
    body = _fix("results.xml").decode()
    post = body[body.index("<item>") : body.index("</item>") + len("</item>")]
    c, _ = _client(_fix("caps.xml"), body.replace(post, post * 400, 1))

    page = c.search(SearchKind.TV, ids={"tvdbid": 1})

    assert (len(page), page.next_offset) == (300, 401)


def test_tv_search_uses_only_supported_ids_and_strips_tt() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    items = c.search(
        SearchKind.TV,
        ids={"tvdbid": 81189, "imdbid": "tt0903747", "tmdbid": 1, "tvmazeid": 2},
        season=1,
        episode=2,
    )
    p = _params(http)
    assert p["t"] == "tvsearch"
    assert p["tvdbid"] == "81189"
    assert "tmdbid" not in p and "tvmazeid" not in p
    assert p["season"] == "1" and p["ep"] == "2"
    assert "5030" in p["cat"].split(",")
    assert len(items) == 2


@pytest.mark.parametrize(
    ("caps", "sent"),
    [
        ("caps.xml", {"t": "tvsearch", "tvdbid": "1", "season": "2026", "ep": "12/01"}),
        ("caps_minimal.xml", {"t": "search", "q": "Show 2026 12 01"}),
    ],
)
def test_an_episode_is_asked_for_by_its_year_and_day(caps, sent) -> None:
    c, http = _client(_fix(caps), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, query="Show", season=2026, episode="12/01")
    assert sent.items() <= _params(http).items()


def test_a_year_of_dated_posts_is_asked_for_in_words_as_the_year() -> None:
    c, http = _client(_fix("caps_minimal.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, query="Show", season=2026)
    assert _params(http)["q"] == "Show 2026"


def test_imdb_only_is_sent_without_tt_prefix() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.MOVIE, ids={"imdbid": "tt0137523", "tmdbid": 550})
    p = _params(http)
    assert p["t"] == "movie"
    assert p["imdbid"] == "0137523"
    assert "tmdbid" not in p


def test_season_zero_is_sent_as_00() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, season=0)
    assert _params(http)["season"] == "00"


def test_falls_back_to_plain_search_when_mode_unsupported() -> None:
    c, http = _client(_fix("caps_minimal.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, query="Show", season=1, episode=2)
    p = _params(http)
    assert p["t"] == "search"
    assert p["q"] == "Show S01E02"
    assert "tvdbid" not in p


def test_falls_back_to_q_when_no_usable_id() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.MOVIE, ids={"tmdbid": 550}, query="Fight Club")
    p = _params(http)
    assert p["t"] == "movie" and p["q"] == "Fight Club" and "tmdbid" not in p


def test_no_id_and_no_query_is_refused() -> None:
    c, _ = _client(_fix("caps.xml"))
    with pytest.raises(NewznabUnsupportedSearchError):
        c.search(SearchKind.MOVIE, ids={"tmdbid": 550})


def test_anime_defaults_to_anime_category() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.ANIME, ids={"tvdbid": 1})
    assert _params(http)["cat"] == "5070"


def test_paging_params_are_sent() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, offset=100, limit=50, categories=[5040])
    p = _params(http)
    assert (p["offset"], p["limit"], p["cat"]) == ("100", "50", "5040")


def test_items_are_parsed() -> None:
    c, _ = _client(_fix("caps.xml"), _fix("results.xml"))
    tv, movie = c.search(SearchKind.TV, ids={"tvdbid": 1})
    assert tv.title == "Show.S01E02.1080p"
    assert tv.guid == "abc123"
    assert tv.size == 1500
    assert tv.pubdate == datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    assert tv.indexer_id == 4
    assert tv.categories == (5000, 5040)
    assert tv.grabs == 7
    assert tv.tvdbid == 81189 and tv.imdbid == "0903747"
    assert movie.size == 9000 and movie.tmdbid == 550 and movie.grabs is None


def test_rss_has_no_query_and_is_newest_first() -> None:
    c, http = _client(_fix("results.xml"))
    items = c.rss()
    p = _params(http)
    assert p["t"] == "search" and "q" not in p
    assert [i.guid for i in items] == ["def456", "abc123"]


def test_rss_asks_for_the_page_at_its_offset() -> None:
    c, http = _client(_fix("results.xml"))
    c.rss(limit=50, offset=100)
    p = _params(http)
    assert (p["offset"], p["limit"]) == ("100", "50")


def test_credentials_error_codes() -> None:
    err = '<error code="100" description="Incorrect user credentials"/>'
    c, _ = _client(err)
    with pytest.raises(NewznabCredentialsError):
        c.caps()


def test_other_error_codes_are_indexer_errors() -> None:
    c, _ = _client('<error code="500" description="Request limit reached"/>')
    with pytest.raises(NewznabIndexerError) as e:
        c.caps()
    assert not isinstance(e.value, NewznabCredentialsError)
    assert e.value.code == 500


def test_rate_limit_passes_through() -> None:
    http = MagicMock()
    http.get.side_effect = SafeHTTPRateLimited(429, "", "https://x.example.invalid/api", 12.0)
    c = NewznabClient(NewznabConfig("https://x.example.invalid", KEY, "X", 1), http=http)
    with pytest.raises(SafeHTTPRateLimited) as e:
        c.caps()
    assert e.value.retry_after == 12.0


def test_api_key_never_in_errors_or_repr() -> None:
    cfg = NewznabConfig("https://x.example.invalid", KEY, "X", 1)
    assert KEY not in repr(cfg)
    c, _ = _client(f'<error code="500" description="bad key {KEY}"/>')
    with pytest.raises(NewznabIndexerError) as e:
        c.caps()
    assert KEY not in str(e.value)


def test_malformed_xml_is_indexer_error() -> None:
    c, _ = _client("<caps><unclosed>")
    with pytest.raises(NewznabIndexerError):
        c.caps()


def test_xml_entity_bombs_are_refused() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><caps>&a;</caps>'
    c, _ = _client(bomb)
    with pytest.raises(NewznabIndexerError):
        c.caps()


def test_fetch_nzb_returns_bytes_and_follows_redirects() -> None:
    nzb = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"></nzb>'
    c, http = _client(nzb)
    assert c.fetch_nzb("https://indexer.example.invalid/getnzb/a.nzb") == nzb
    kw = http.get.call_args.kwargs
    assert kw["follow_redirects"] is True and kw["max_bytes"] == 50 * 1024 * 1024


def test_fetch_nzb_gives_a_hung_host_a_short_read_timeout_and_a_total_one() -> None:
    c, http = _client(b"<nzb></nzb>")
    c.fetch_nzb("https://indexer.example.invalid/getnzb/a.nzb")
    kw = http.get.call_args.kwargs
    assert max(kw["timeout"]) <= 5
    assert kw["total_timeout"] is not None and kw["total_timeout"] <= 10


def test_fetch_nzb_refuses_html() -> None:
    c, _ = _client(b"<html><body>Please log in</body></html>")
    with pytest.raises(NewznabNotNzbError):
        c.fetch_nzb("https://indexer.example.invalid/getnzb/a.nzb")


def test_fetch_nzb_surfaces_error_xml() -> None:
    c, _ = _client('<error code="100" description="Incorrect user credentials"/>')
    with pytest.raises(NewznabCredentialsError):
        c.fetch_nzb("https://indexer.example.invalid/getnzb/a.nzb")


def _http_failing(exc: Exception) -> NewznabClient:
    http = MagicMock()
    http.get.side_effect = exc
    return NewznabClient(NewznabConfig("https://x.example.invalid", KEY, "X", 1), http=http)


def test_every_call_is_a_single_attempt() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"), b"<nzb></nzb>")
    c.search(SearchKind.TV, ids={"tvdbid": 1})
    c.fetch_nzb("https://indexer.example.invalid/getnzb/a.nzb")
    assert [call.kwargs["retry"] for call in http.get.call_args_list] == [False] * 3


def test_http_401_with_error_xml_is_a_credentials_error() -> None:
    body = '<error code="100" description="Incorrect user credentials"/>'
    c = _http_failing(SafeHTTPError(401, body, "https://x.example.invalid/api"))
    with pytest.raises(NewznabCredentialsError):
        c.caps()
    with pytest.raises(NewznabCredentialsError):
        c.fetch_nzb("https://x.example.invalid/getnzb/a.nzb")


def test_http_error_without_error_xml_is_an_indexer_error() -> None:
    c = _http_failing(
        SafeHTTPError(502, "<html>Bad gateway</html>", "https://x.example.invalid/api")
    )
    with pytest.raises(NewznabIndexerError) as e:
        c.caps()
    assert not isinstance(e.value, NewznabCredentialsError)


def test_http_error_with_other_error_xml_keeps_its_code() -> None:
    body = '<error code="500" description="Request limit reached"/>'
    c = _http_failing(SafeHTTPError(503, body, "https://x.example.invalid/api"))
    with pytest.raises(NewznabIndexerError) as e:
        c.caps()
    assert e.value.code == 500


def test_an_empty_api_key_does_not_blank_the_description() -> None:
    http = MagicMock()
    http.get.side_effect = [_resp('<error code="500" description="Request limit"/>')]
    cfg = NewznabConfig("https://x.example.invalid", "", "X", 1)
    with pytest.raises(NewznabIndexerError, match="Request limit"):
        NewznabClient(cfg, http=http).caps()


_NZB = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"></nzb>'
_LAN_BASE = "http://10.0.0.5:9117"


def _lan_transport(
    monkeypatch: pytest.MonkeyPatch, routes: dict[str, requests.Response]
) -> list[str]:
    """Serve *routes* in place of the network, with the real egress guard; return the hits."""
    hit: list[str] = []

    def dispatch(caller, method, url, **kwargs):  # type: ignore[no-untyped-def]
        hit.append(url)
        return routes[url]

    monkeypatch.setattr(_core, "_dispatch", dispatch)
    return hit


def _wire(body: bytes = b"", *, status: int = 200, location: str | None = None):  # type: ignore[no-untyped-def]
    r = requests.Response()
    r.status_code = status
    if location:
        r.headers["Location"] = location
    r.raw = io.BytesIO(body)
    r.close = MagicMock()  # type: ignore[method-assign]
    return r


def _lan_client() -> NewznabClient:
    return NewznabClient(NewznabConfig(_LAN_BASE, KEY, "Home", 7, inside_address=True))


def test_a_lan_indexer_can_serve_its_own_nzb_link(monkeypatch: pytest.MonkeyPatch) -> None:
    link = f"{_LAN_BASE}/dl/a.nzb"
    hit = _lan_transport(monkeypatch, {link: _wire(_NZB)})
    assert _lan_client().fetch_nzb(link) == _NZB
    assert hit == [link]


@pytest.mark.parametrize("link", ["http://10.0.0.6:9117/dl/a.nzb", "http://10.0.0.5:9999/dl/a.nzb"])
def test_a_link_to_another_lan_host_or_port_is_refused(
    monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    hit = _lan_transport(monkeypatch, {link: _wire(_NZB)})
    with pytest.raises(NewznabIndexerError):
        _lan_client().fetch_nzb(link)
    assert hit == []


def test_a_redirect_from_the_indexer_to_another_lan_host_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = f"{_LAN_BASE}/dl/a.nzb"
    other = "http://10.0.0.6:9117/steal.nzb"
    hit = _lan_transport(monkeypatch, {link: _wire(status=302, location=other), other: _wire(_NZB)})
    with pytest.raises(NewznabIndexerError):
        _lan_client().fetch_nzb(link)
    assert hit == [link]


def test_a_redirect_within_the_indexers_own_host_is_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = f"{_LAN_BASE}/dl/a.nzb"
    final = f"{_LAN_BASE}/files/a.nzb"
    hit = _lan_transport(
        monkeypatch, {link: _wire(status=302, location="/files/a.nzb"), final: _wire(_NZB)}
    )
    assert _lan_client().fetch_nzb(link) == _NZB
    assert hit == [link, final]


_KEY_LINK = f"{_LAN_BASE}/getnzb/abc.nzb&i=42&r=FAKEKEY123"


def _everywhere(exc: BaseException, caplog: pytest.LogCaptureFixture) -> str:
    """Every place a caller or an operator could read the failure."""
    return f"{exc!s} {getattr(exc, 'url', '')} {exc!r} {caplog.text}"


def test_a_429_on_a_key_in_the_path_link_does_not_carry_the_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _lan_transport(monkeypatch, {_KEY_LINK: _wire(status=429)})
    with caplog.at_level("DEBUG"), pytest.raises(SafeHTTPRateLimited) as e:
        _lan_client().fetch_nzb(_KEY_LINK)
    assert "FAKEKEY123" not in _everywhere(e.value, caplog)


def test_a_failed_download_on_a_key_in_the_path_link_does_not_leak_the_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*a: object, **k: object) -> None:
        raise requests.ConnectionError(f"Max retries exceeded with url: {_KEY_LINK}")

    monkeypatch.setattr(_core, "_dispatch", refuse)
    with caplog.at_level("DEBUG"), pytest.raises(NewznabIndexerError) as e:
        _lan_client().fetch_nzb(_KEY_LINK)
    assert "FAKEKEY123" not in _everywhere(e.value, caplog)


def test_an_item_hit_and_result_do_not_show_the_download_link_in_their_repr() -> None:
    from mediaman.domain.engine.indexers.search import SearchHit, SearchResult

    c, _ = _client(_fix("caps.xml"), _fix("results.xml"))
    items = c.search(SearchKind.TV, ids={"tvdbid": 1})
    link = items[0].link
    assert link
    hit = SearchHit(items[0], 4, 25)
    for obj in (items[0], hit, SearchResult(hits=[hit])):
        assert link not in repr(obj)


def test_a_redirect_from_another_host_to_the_indexers_own_host_stays_strict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = "http://93.184.216.34/x"
    own = f"{_LAN_BASE}/a.nzb"
    hit = _lan_transport(monkeypatch, {first: _wire(status=302, location=own), own: _wire(_NZB)})
    with pytest.raises(NewznabIndexerError):
        _lan_client().fetch_nzb(first)
    assert hit == [first]


@pytest.mark.parametrize("link", ["http://[::1", "http://10.0.0.5:99999/a.nzb"])
def test_a_malformed_link_is_a_typed_error(link: str) -> None:
    with pytest.raises(NewznabError):
        _lan_client().fetch_nzb(link)


def test_a_malformed_redirect_location_is_a_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    link = f"{_LAN_BASE}/dl"
    _lan_transport(monkeypatch, {link: _wire(status=302, location="http://[::1")})
    with pytest.raises(NewznabError):
        _lan_client().fetch_nzb(link)


def test_request_limit_reached_is_a_rate_limit_not_a_plain_error() -> None:
    c, _ = _client('<error code="500" description="Request limit reached"/>')
    with pytest.raises(NewznabRateLimitedError) as e:
        c.caps()
    assert e.value.code == 500


def test_a_search_gives_the_http_call_the_timeout_it_was_given() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, timeout=3.0)
    assert [call.kwargs["timeout"] for call in http.get.call_args_list] == [(3.0, 3.0)] * 2


_GUID = "0123456789abcdef0123456789abcdef"
_PATH_KEY = "fedcba9876543210fedcba9876543210"
_PROWLARR_LINK = f"{_LAN_BASE}/fetch/{_GUID}/{_PATH_KEY}"


def _chain(exc: BaseException | None) -> str:
    """Every exception reachable through __cause__ and __context__, as text."""
    seen: list[str] = []
    while exc is not None and len(seen) < 10:
        seen.append(f"{exc!s} {exc!r} {getattr(exc, 'url', '')}")
        exc = exc.__cause__ or exc.__context__
    return " ".join(seen)


def _no_key(exc: BaseException, caplog: pytest.LogCaptureFixture, *keys: str) -> None:
    text = f"{_chain(exc)} {caplog.text}"
    for key in keys:
        assert key not in text


def test_a_path_segment_key_is_not_in_a_429(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _lan_transport(monkeypatch, {_PROWLARR_LINK: _wire(status=429)})
    with caplog.at_level("DEBUG"), pytest.raises(SafeHTTPRateLimited) as e:
        _lan_client().fetch_nzb(_PROWLARR_LINK)
    _no_key(e.value, caplog, _PATH_KEY)


def test_a_path_segment_key_is_not_in_the_transport_error_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*a: object, **k: object) -> None:
        raise requests.ConnectionError(f"Max retries exceeded with url: {_PROWLARR_LINK}")

    monkeypatch.setattr(_core, "_dispatch", refuse)
    with caplog.at_level("DEBUG"), pytest.raises(NewznabIndexerError) as e:
        _lan_client().fetch_nzb(_PROWLARR_LINK)
    assert "transport error" in caplog.text
    _no_key(e.value, caplog, _PATH_KEY)


def test_a_path_segment_key_is_not_in_a_404_or_its_chain(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _lan_transport(monkeypatch, {_PROWLARR_LINK: _wire(b"gone", status=404)})
    with caplog.at_level("DEBUG"), pytest.raises(NewznabIndexerError) as e:
        _lan_client().fetch_nzb(_PROWLARR_LINK)
    assert e.value.__cause__ is None and e.value.__context__ is None
    _no_key(e.value, caplog, _PATH_KEY)


def test_the_configured_key_is_redacted_wherever_it_sits_in_the_link(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Not hex, not after a known segment: only knowing the key can hide it.
    link = f"{_LAN_BASE}/dl/{KEY}.nzb"
    _lan_transport(monkeypatch, {link: _wire(status=429)})
    with caplog.at_level("DEBUG"), pytest.raises(SafeHTTPRateLimited) as e:
        _lan_client().fetch_nzb(link)
    _no_key(e.value, caplog, KEY)


def test_a_percent_encoded_key_tail_is_not_leaked(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    link = f"{_LAN_BASE}/getnzb/abc.nzb%26i=1%26r=FAKEKEY123"
    _lan_transport(monkeypatch, {link: _wire(status=429)})
    with caplog.at_level("DEBUG"), pytest.raises(SafeHTTPRateLimited) as e:
        _lan_client().fetch_nzb(link)
    _no_key(e.value, caplog, "FAKEKEY123")


def test_a_search_gives_the_http_call_a_total_read_deadline() -> None:
    c, http = _client(_fix("caps.xml"), _fix("results.xml"))
    c.search(SearchKind.TV, ids={"tvdbid": 1}, timeout=3.0)
    assert [call.kwargs["total_timeout"] for call in http.get.call_args_list] == [3.0] * 2


_PUBLIC_BASE = "https://api.indexer.example"


def _public_client() -> NewznabClient:
    return NewznabClient(NewznabConfig(_PUBLIC_BASE, KEY, "Public", 8, inside_address=False))


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every name resolves to one public address, so only the redirect rule can refuse."""

    def resolve(host, port, *args, **kwargs):  # type: ignore[no-untyped-def]
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.mark.parametrize(
    "final",
    [
        "https://api.indexer.example/files/a.nzb",
        "https://dl.indexer.example/files/a.nzb",
        "https://indexer.example/files/a.nzb",
        "https://cdn.dl.indexer.example/files/a.nzb",
    ],
)
def test_a_redirect_within_the_indexers_domain_is_followed(
    monkeypatch: pytest.MonkeyPatch, public_dns: None, final: str
) -> None:
    link = f"{_PUBLIC_BASE}/getnzb/a.nzb"
    hit = _lan_transport(monkeypatch, {link: _wire(status=302, location=final), final: _wire(_NZB)})
    assert _public_client().fetch_nzb(link) == _NZB
    assert hit == [link, final]


@pytest.mark.parametrize(
    "final",
    [
        "https://elsewhere.example/a.nzb",
        "https://evil-indexer.example/a.nzb",
        "https://indexer.example.attacker.example/a.nzb",
        "https://example/a.nzb",
        "https://93.184.216.34/a.nzb",
    ],
)
def test_a_redirect_off_the_indexers_domain_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch, public_dns: None, final: str
) -> None:
    link = f"{_PUBLIC_BASE}/getnzb/a.nzb&r={KEY}"
    hit = _lan_transport(monkeypatch, {link: _wire(status=302, location=final), final: _wire(_NZB)})
    with pytest.raises(NewznabRedirectRefusedError) as e:
        _public_client().fetch_nzb(link)
    assert hit == [link]
    assert e.value.host == final.split("/")[2]
    assert KEY not in _chain(e.value)


@pytest.mark.parametrize(
    ("base", "final"),
    [
        # A country's shared second level is not the indexer's own domain.
        ("https://nzb.co.uk", "https://other.co.uk/a.nzb"),
        # An address has no parent domain: only the same address may take the redirect.
        ("https://93.184.216.34", "https://1.184.216.34/a.nzb"),
    ],
)
def test_a_redirect_to_a_neighbour_under_a_public_suffix_or_address_is_refused(
    monkeypatch: pytest.MonkeyPatch, public_dns: None, base: str, final: str
) -> None:
    link = f"{base}/getnzb/a.nzb"
    _lan_transport(monkeypatch, {link: _wire(status=302, location=final), final: _wire(_NZB)})
    client = NewznabClient(NewznabConfig(base, KEY, "Public", 8))
    with pytest.raises(NewznabRedirectRefusedError):
        client.fetch_nzb(link)


def test_a_followed_redirect_logs_its_host_and_never_the_link(
    monkeypatch: pytest.MonkeyPatch, public_dns: None, caplog: pytest.LogCaptureFixture
) -> None:
    link = f"{_PUBLIC_BASE}/getnzb/a.nzb?apikey={KEY}"
    final = f"https://dl.indexer.example/a.nzb?r={KEY}"
    _lan_transport(monkeypatch, {link: _wire(status=302, location=final), final: _wire(_NZB)})
    with caplog.at_level("DEBUG"):
        _public_client().fetch_nzb(link)
    assert "dl.indexer.example" in caplog.text
    assert KEY not in caplog.text


def test_searches_at_once_on_a_new_client_ask_for_its_capabilities_once() -> None:
    together = threading.Barrier(2, timeout=0.2)
    caps_calls = []

    def answer(path, *, params, **_):
        if params["t"] != "caps":
            return _resp(_fix("results.xml"))
        caps_calls.append(1)
        with contextlib.suppress(threading.BrokenBarrierError):
            together.wait()
        return _resp(_fix("caps.xml"))

    client, http = _client()
    http.get.side_effect = answer
    threads = [
        threading.Thread(target=client.search, args=(SearchKind.TV,), kwargs={"query": "x"})
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(caps_calls) == 1


def _answer(*items: str) -> str:
    return f"<rss><channel>{''.join(items)}</channel></rss>"


def test_a_date_or_size_out_of_range_is_dropped_from_its_post() -> None:
    post = "<item><guid>a</guid><pubDate>{}</pubDate><enclosure length='{}'/></item>"
    c, _ = _client(
        _answer(
            post.format("Fri, 31 Dec 9999 23:59:00 -1400", 10**30),
            post.format("Mon, 14 Dec 2026 10:00:00 +99999999999999", -1),
            post.format("Mon, 14 Dec 2026 10:00:00 +0100", 1500),
        )
    )
    items = c.rss()
    assert [(i.pubdate, i.size) for i in items] == [
        (datetime(2026, 12, 14, 9, tzinfo=UTC), 1500),
        (None, None),
        (None, None),
    ]


def test_only_the_first_posts_of_an_overlong_answer_are_read() -> None:
    c, _ = _client(_answer(*(f"<item><guid>{n}</guid></item>" for n in range(1000))))
    assert [i.guid for i in c.rss()] == [str(n) for n in range(300)]


@pytest.mark.parametrize(
    ("ask", "body"),
    [
        (NewznabClient.rss, _answer(f"<item><description>{'x' * (3 * 1024 * 1024)}</description>")),
        (NewznabClient.caps, f"<caps><!--{'x' * (3 * 1024 * 1024)}--></caps>"),
    ],
    ids=["no whole post", "capabilities"],
)
def test_an_oversized_xml_answer_with_nothing_to_use_is_refused(
    monkeypatch: pytest.MonkeyPatch, ask: Callable[[NewznabClient], object], body: str
) -> None:
    _lan_transport(monkeypatch, {f"{_LAN_BASE}/api": _wire(body.encode())})
    with pytest.raises(NewznabIndexerError):
        ask(_lan_client())


def test_an_answer_nested_far_deeper_than_any_feed_is_refused() -> None:
    c, _ = _client(f"<rss>{'<a>' * 200}{'</a>' * 200}</rss>")
    with pytest.raises(NewznabIndexerError):
        c.rss()


def test_an_oversized_answer_gives_its_first_whole_posts_and_counts_as_answered(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    post = "<item><guid>{}</guid><description>" + "x" * 20_000 + "</description></item>"
    body = _answer(*(post.format(n) for n in range(200))).encode()

    def dispatch(caller, method, url, **kwargs):  # type: ignore[no-untyped-def]
        return _wire(_fix("caps.xml") if kwargs["params"]["t"] == "caps" else body)

    monkeypatch.setattr(_core, "_dispatch", dispatch)
    status = IndexerStatusService(InMemoryStatusStore())
    slot = IndexerSlot(id=7, name="Home", client=_lan_client())

    with caplog.at_level("INFO"):
        result = search_all([slot], SearchRequest(SearchKind.TV, query="x"), status=status)

    assert [o.status for o in result.outcomes] == ["ok"]
    # 2 MB holds 104 of these posts whole.
    assert [h.item.guid for h in result.hits] == [str(n) for n in range(104)]
    assert status.get(7).failure_count == 0
    (cut,) = [r.getMessage() for r in caplog.records if "104" in r.getMessage()]
    assert "Home" in cut


def test_an_oversized_error_answer_to_a_download_is_not_parsed() -> None:
    body = f"<error code='100' description='{'x' * (3 * 1024 * 1024)}'/>"
    c, _ = _client(body)
    with pytest.raises(NewznabNotNzbError):
        c.fetch_nzb("https://indexer.example.invalid/get/a")


def test_rss_gives_the_call_an_overall_time_limit() -> None:
    c, http = _client(_answer())
    c.rss()
    assert http.get.call_args.kwargs["total_timeout"] == 30


def _names(monkeypatch: pytest.MonkeyPatch, *answers: tuple[str, ...]) -> list[str]:
    """Give each lookup in turn the next of *answers*, the last one from then on; an empty
    answer is a failed lookup. Return the names looked up."""
    asked: list[str] = []

    def resolve(host, port, *args, **kwargs):  # type: ignore[no-untyped-def]
        answer = answers[min(len(asked), len(answers) - 1)]
        asked.append(host)
        if not answer:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0)) for ip in answer]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return asked


@pytest.mark.parametrize(
    "ask",
    [
        lambda c: c.fetch_nzb(f"{_PUBLIC_BASE}/api"),
        lambda c: c.search(SearchKind.TV, query="x"),
        NewznabClient.rss,
        NewznabClient.caps,
    ],
    ids=["download", "search", "feed", "capabilities"],
)
def test_a_public_indexer_is_never_reached_on_an_inside_address(
    monkeypatch: pytest.MonkeyPatch, ask: Callable[[NewznabClient], object]
) -> None:
    _names(monkeypatch, ("127.0.0.1",))
    hit = _lan_transport(monkeypatch, {f"{_PUBLIC_BASE}/api": _wire(_answer().encode())})
    with pytest.raises(NewznabIndexerError):
        ask(_public_client())
    assert hit == []


_NAMED_BASE = "http://indexer.home.example:9117"


def _unsettled_client(base: str, noted: list[bool]) -> NewznabClient:
    return NewznabClient(NewznabConfig(base, KEY, "Named", 9), note_inside=noted.append)


@pytest.mark.parametrize(
    ("base", "answer"),
    [
        ("http://indexer:9117", ("172.18.0.4",)),
        ("http://localhost:9117", ("127.0.0.1",)),
        (_NAMED_BASE, ("192.168.1.20",)),
        (_NAMED_BASE, ("93.184.216.34", "192.168.1.20")),
        ("http://host.docker.internal:9117", ()),
        ("http://192.168.1.20:9117", ()),
    ],
)
def test_an_inside_indexer_not_yet_settled_answers_from_the_first_request(
    monkeypatch: pytest.MonkeyPatch, base: str, answer: tuple[str, ...]
) -> None:
    _names(monkeypatch, answer)
    _lan_transport(monkeypatch, {f"{base}/api": _wire(_answer().encode())})
    noted: list[bool] = []
    assert _unsettled_client(base, noted).rss() == []
    assert noted == [True]


def test_an_indexer_whose_name_is_not_found_is_settled_once_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = f"{_NAMED_BASE}/api"
    noted: list[bool] = []
    client = _unsettled_client(_NAMED_BASE, noted)
    _names(monkeypatch, ())
    hit = _lan_transport(monkeypatch, {url: _wire(_answer().encode())})
    with pytest.raises(NewznabIndexerError):
        client.rss()
    assert (hit, noted) == ([], [])

    asked = _names(monkeypatch, ("192.168.1.20",))
    client.rss()
    # One lookup to settle it, and the one every request makes.
    assert (len(asked), noted) == (2, [True])

    _lan_transport(monkeypatch, {url: _wire(_answer().encode())})
    client.rss()
    assert (len(asked), noted) == (3, [True])


def test_an_indexer_settled_as_public_stays_so(monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, ("93.184.216.34",), ("192.168.1.20",))
    hit = _lan_transport(monkeypatch, {f"{_NAMED_BASE}/api": _wire(_answer().encode())})
    noted: list[bool] = []
    client = _unsettled_client(_NAMED_BASE, noted)
    for _ in range(2):
        with pytest.raises(NewznabIndexerError):
            client.rss()
    assert (hit, noted) == ([], [False])


def test_a_bare_name_with_a_public_answer_is_asked_but_not_settled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A stopped container's name can be answered by a wildcard of the DNS search domain.
    _names(monkeypatch, ("93.184.216.34",))
    _lan_transport(monkeypatch, {"http://indexer:9117/api": _wire(_answer().encode())})
    noted: list[bool] = []
    assert _unsettled_client("http://indexer:9117", noted).rss() == []
    assert noted == []


@pytest.mark.parametrize(
    ("said", "grab_max"),
    [
        ('apilimits apicurrent="3" grabcurrent="1" grabmax="50"', 50),
        ('apiLimits apiCurrent="3" grabMax="50"', 50),
        ('apilimits grabmax="1000000"', 1_000_000),
        ('apilimits apimax="100"', None),
        ('apilimits grabmax="0"', None),
        ('apilimits grabmax="-5"', None),
        ('apilimits grabmax="lots"', None),
        ('apilimits grabmax="1000001"', None),
    ],
)
def test_the_daily_download_limit_an_indexer_states_is_read_only_where_it_makes_sense(
    said: str, grab_max: int | None
) -> None:
    tag = f'<n:{said} xmlns:n="http://www.newznab.com/DTD/2010/feeds/attributes/"/>'
    c, _ = _client(_fix("caps.xml"), f"<rss><channel>{tag}</channel></rss>")

    assert c.search(SearchKind.TV, ids={"tvdbid": 1}).grab_max == grab_max
