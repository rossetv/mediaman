"""Newznab indexer client over ``SafeHTTPClient``.

Adapted from Sonarr and Radarr (https://github.com/Sonarr/Sonarr,
https://github.com/Radarr/Radarr), Copyright (c) Team Sonarr and Team Radarr,
GPL-3.0: the choice of search mode and id parameters from the indexer's
capabilities (``NewznabRequestGenerator.cs``), the IMDb id sent without its
``tt`` prefix, and season 0 sent as ``00``. Deliberate differences: one id is
sent per search rather than an aggregate, and a search the indexer cannot answer
raises instead of returning nothing.

Nothing here logs the api key or puts it in an exception message.
"""

from __future__ import annotations

import contextlib
import io
import ipaddress
import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, ParseError

import requests
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeET

from mediaman.domain.engine.api import IndexerFailure
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.platform.http.client import SafeHTTPRateLimited
from mediaman.platform.http.url_safety import leads_inside

logger = logging.getLogger(__name__)

#: Largest NZB read; a very large release is still well under this.
_NZB_MAX_BYTES = 50 * 1024 * 1024
_NZB_SNIFF_BYTES = 4096
#: Most of an XML answer that is parsed, as its tree takes many times its size in memory. A
#: page of 100 posts with every attribute is a few hundred kilobytes.
_XML_MAX_BYTES = 2 * 1024 * 1024
#: Posts read from one answer; no search asks for more than 100.
_MAX_ITEMS = 300
#: A feed nests a handful of elements; deep nesting costs far more memory than its length.
_MAX_DEPTH = 100
#: Largest size of a post that the database can hold.
_MAX_SIZE = 2**63 - 1
#: The longest one read of a feed may take; one thread reads every feed in turn.
_RSS_TIMEOUT_S = 30.0
#: The longest a connect is given; the client's own default.
_CONNECT_TIMEOUT_S = 5.0
#: An NZB download waits this long to connect and for each answer, and this long for the whole
#: fetch, every redirect hop included, so a host that hangs or drips cannot hold a grab for
#: long. A fetch ends at most one read timeout past that, for a read already waiting at the end.
NZB_READ_TIMEOUT_S = 3.0
NZB_TIMEOUT_S = 6.0

_NS_NEWZNAB = "{http://www.newznab.com/DTD/2010/feeds/attributes/}"

#: How long capabilities that search by no id are trusted: an indexer that is half up can answer
#: that way for a while.
_POOR_CAPS_KEPT_S = 3600.0
#: How long a search waits for them to be asked for again.
_CAPS_AGAIN_TIMEOUT_S = 2.0

_TV_CATEGORIES = (5000, 5010, 5020, 5030, 5040, 5045, 5050, 5060, 5090)
_MOVIE_CATEGORIES = (2000, 2010, 2020, 2030, 2040, 2045, 2050, 2060, 2070, 2080)
_ANIME_CATEGORIES = (5070,)

# Id parameters to try, most trusted first; one is sent per search.
_TV_ID_ORDER = ("tvdbid", "tvmazeid", "imdbid", "tmdbid")
_MOVIE_ID_ORDER = ("imdbid", "tmdbid")


class NewznabError(Exception):
    """Base of every error this module raises (rate limits aside)."""


class NewznabCredentialsError(NewznabError):
    """The indexer refused the api key (Newznab codes 100-199, bar 101 and 102)."""


class NewznabIndexerError(NewznabError):
    """The indexer reported an error, or answered with something unreadable."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class NewznabRateLimitedError(NewznabIndexerError):
    """The indexer said its request limit is reached; it wants to be left alone for a while."""


class NewznabRedirectRefusedError(NewznabIndexerError):
    """The indexer redirected to a host outside its own domain; ``host`` names it."""

    def __init__(self, host: str) -> None:
        super().__init__(f"a redirect to {host or 'no host'} was refused: not the indexer's domain")
        self.host = host


class NewznabNotNzbError(NewznabError):
    """A download that was meant to be an NZB was something else."""


class NewznabUnsupportedSearchError(NewznabError):
    """The indexer supports no way to run the search that was asked for."""


class SearchKind(Enum):
    TV = "tv"
    ANIME = "anime"
    MOVIE = "movie"


@dataclass(frozen=True)
class NewznabConfig:
    base_url: str
    api_key: str = field(repr=False)
    name: str
    id: int
    api_path: str = "/api"
    #: Whether the saved address led to this machine or its network when it was first asked;
    #: None while it is not known yet.
    inside_address: bool | None = None


@dataclass(frozen=True)
class NewznabCategory:
    id: int
    name: str
    subcats: tuple[NewznabCategory, ...] = ()


@dataclass(frozen=True)
class NewznabCaps:
    """Search modes with their supported parameters; a mode that is absent or
    unavailable is an empty set."""

    search: frozenset[str]
    tv_search: frozenset[str]
    movie_search: frozenset[str]
    categories: tuple[NewznabCategory, ...]


@dataclass(frozen=True)
class NewznabItem:
    title: str
    guid: str
    link: str = field(repr=False)  # a download link often carries the api key
    size: int | None
    pubdate: datetime | None
    indexer_id: int
    categories: tuple[int, ...]
    grabs: int | None
    tvdbid: int | None
    imdbid: str | None
    tmdbid: int | None
    tvmazeid: int | None


class NewznabPage(list[NewznabItem]):
    """The posts of one answer to a search."""

    #: Where the next page starts; None when this one is the last.
    next_offset: int | None = None
    #: Whether one of the title's ids was asked for, not its name.
    by_id: bool = False
    #: Whether it is said to hold posts and gives none.
    hollow: bool = False
    #: The downloads a day the indexer says it gives; None where it says no usable figure.
    grab_max: int | None = None


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _stated_grab_max(el: Element) -> int | None:
    # Indexers differ in the case of the attribute.
    said = _int(next((v for k, v in el.attrib.items() if k.lower() == "grabmax"), None))
    return said if said is not None and 1 <= said <= 1_000_000 else None


def _size(value: str | None) -> int | None:
    size = _int(value)
    return size if size is not None and 0 <= size <= _MAX_SIZE else None


def _unreadable(exc: Exception) -> NewznabIndexerError:
    return NewznabIndexerError(f"unreadable response ({type(exc).__name__})")


def _parse_xml(body: bytes) -> Element:
    try:
        root: Element = SafeET.fromstring(body)
        return root
    except (ParseError, DefusedXmlException, ValueError) as exc:
        raise _unreadable(exc) from None


def why_no_answer(failure: SafeHTTPError) -> str:
    """Why a request got no HTTP answer at all."""
    why = failure.body_snippet
    if "Timeout" in why or "deadline" in why:
        return "timed out"
    if "SSRF" not in why:
        return "no connection"
    # The guard refuses a name it cannot find as it refuses a blocked address.
    try:
        socket.getaddrinfo(urlsplit(f"//{failure.url}").hostname, None)
    except (OSError, ValueError):
        return "name not found"
    return "address refused"


def failure_code(reason: str) -> IndexerFailure:
    """Which kind of failure the reason kept of an indexer tells of."""
    found = re.search(r"HTTP (\d{3}) from", reason)
    status = int(found.group(1)) if found else None
    if "(name not found)" in reason:
        return "name"
    if "(address refused)" in reason:
        return "refused"
    no_answer = ("(timed out)", "(no connection)", "HTTP 0 from")
    if reason == "timeout" or any(words in reason for words in no_answer):
        return "silent"
    if status is not None and status >= 500:
        return "silent"
    if re.search(r"indexer error 10[12]\b", reason):
        return "fault"
    if (
        status in (401, 403)
        or "credentials refused" in reason
        or re.search(r"indexer error 1\d\d\b", reason)
    ):
        return "key"
    if (
        status == 429
        or "rate limited" in reason
        or "request limit reached" in reason
        or re.search(r"indexer error 50[01]\b", reason)
    ):
        return "limited"
    if status == 404:
        return "path"
    return "fault"


def plain_failure(reason: str) -> str:
    """Why an indexer last failed, from the reason kept of it, as the end of a sentence:
    never a class name."""
    found = re.search(r"HTTP (\d{3}) from", reason)
    status = int(found.group(1)) if found else None
    if reason == "timeout" or "(timed out)" in reason:
        return "its site is not answering"
    if "(name not found)" in reason:
        return "its address can’t be found"
    if "(address refused)" in reason:
        return "mediaman may not connect to its address"
    if "(no connection)" in reason:
        return "mediaman can’t connect to its site"
    if "HTTP 0 from" in reason:  # no answer at all has no status
        return "its site did not answer"
    if status is not None and status >= 500:
        return f"its site answers, but has trouble of its own (HTTP {status})"
    if "indexer error 101" in reason:
        return "your account there is suspended or has ended; look on its site"
    if "indexer error 102" in reason:
        return "your account there isn’t allowed to do this; look on its site"
    if (
        status in (401, 403)
        or "credentials refused" in reason
        or re.search(r"indexer error 1\d\d\b", reason)
    ):
        return "it refused the API key"
    if "indexer error 501" in reason:
        return "its download limit is used up"
    if (
        status == 429
        or "rate limited" in reason
        or "request limit reached" in reason
        or "indexer error 500" in reason
    ):
        return "its request limit is used up"
    if status == 404:
        return "nothing is at its address (HTTP 404)"
    if status is not None and status >= 400:
        return f"it refused the request (HTTP {status})"
    if "unreadable response" in reason:
        return "it didn’t answer like an indexer"
    if "redirect" in reason:
        return "it sends mediaman to another site, which is refused"
    if problem := re.search(r"indexer error \w+: (.+)", reason):
        return f"it reports: {problem.group(1)}"
    # A message of this module's own, under its class name.
    if own := re.fullmatch(r"Newznab\w*Error: (.+)", reason):
        return own.group(1)
    if re.search(r"\b\w*(?:Error|Exception|Timeout)\b", reason):
        return "it didn’t answer properly"
    return reason


def _origin(url: str) -> tuple[str, int | None]:
    """The host and effective port of *url*, or an empty host when it has none."""
    try:
        parts = urlsplit(url)
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return "", None
    return (parts.hostname or "").lower(), port


#: Second levels that countries hand out to everyone (``co.uk``, ``com.au``): a domain
#: directly under one of them is the narrowest that belongs to a single owner.
_SHARED_SECOND_LEVELS = frozenset(
    {"ac", "co", "com", "edu", "go", "gov", "ltd", "mil", "ne", "net", "nom", "or", "org", "plc"}
)


def _redirect_domain(host: str) -> str | None:
    """The domain anywhere under which a redirect from *host* may go: its parent, or the
    host itself where the parent is shared by strangers. None for an address or a bare
    name, which only the same host may receive."""
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2:
        return None
    parent = labels[1:]
    shared = len(parent) == 2 and len(parent[1]) == 2 and parent[0] in _SHARED_SECOND_LEVELS
    return host if len(parent) < 2 or shared else ".".join(parent)


def _may_redirect_to(target: str, own: str) -> bool:
    target, own = target.rstrip("."), own.rstrip(".")
    if not target or not own:
        return False
    if target == own:
        return True
    domain = _redirect_domain(own)
    return domain is not None and (target == domain or target.endswith("." + domain))


class _IndexerHTTPClient(SafeHTTPClient):
    """Strict egress for a request, except to an inside indexer's own host and port.

    A self-hosted indexer sits on the LAN, so a link it serves on its own host must
    work; a link or redirect to any other host stays under strict egress. An indexer whose
    address was public gets no exemption, wherever its name leads later. While it is not
    known which it is, each request to its own host tries to tell, and the first answer is
    kept and given to *note_inside*. The exemption holds only for a request that started on
    the indexer's own host: a redirect from another host to it stays strict. A redirect is
    followed only to the indexer's own host or a host under its parent domain.
    """

    def __init__(
        self,
        base_url: str,
        *,
        inside_address: bool | None,
        note_inside: Callable[[bool], None] | None,
    ) -> None:
        super().__init__(base_url)
        self._own = _origin(base_url)
        self._own_url = base_url
        self._inside = inside_address
        self._note_inside = note_inside
        self._chain = threading.local()

    def _request(self, method: str, path_or_url: str, **kwargs: Any) -> requests.Response:
        self._chain.own = (
            bool(self._own[0])
            and _origin(self._resolve_url(path_or_url)) == self._own
            and self._is_inside()
        )
        self._chain.hops = 0
        try:
            return super()._request(method, path_or_url, **kwargs)
        finally:
            self._chain.own = False

    def _is_inside(self) -> bool:
        if self._inside is None:
            inside = leads_inside(self._own_url)
            # Of searches sent at once, the first to tell settles it.
            if inside is not None and self._inside is None:
                self._inside = inside
                if self._note_inside is not None:
                    self._note_inside(inside)
        return bool(self._inside)

    def _send(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        hop = getattr(self._chain, "hops", 0)
        self._chain.hops = hop + 1
        if hop:
            host = _origin(url)[0]
            if not _may_redirect_to(host, self._own[0]):
                raise NewznabRedirectRefusedError(host)
            # The link carries the api key: only the host is logged.
            logger.info("indexer redirects to %s", host)
        if kwargs.get("strict_egress") and self._chain.own and _origin(url) == self._own:
            kwargs["strict_egress"] = False
        return super()._send(method, url, **kwargs)


def _http_timeout(seconds: float | None) -> tuple[float, float] | None:
    """The client's ``(connect, read)`` timeout for a deadline of *seconds*."""
    return None if seconds is None else (min(seconds, _CONNECT_TIMEOUT_S), seconds)


class NewznabClient:
    def __init__(
        self,
        config: NewznabConfig,
        *,
        http: SafeHTTPClient | None = None,
        note_inside: Callable[[bool], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """*note_inside* is told, once, whether an address not known yet is an inside one."""
        self._config = config
        self._http = http or _IndexerHTTPClient(
            config.base_url.rstrip("/"),
            inside_address=config.inside_address,
            note_inside=note_inside,
        )
        self._clock = clock
        self._caps: NewznabCaps | None = None
        #: When to ask for the capabilities again; None while they are good.
        self._caps_again: float | None = None
        self._caps_lock = threading.Lock()

    def _caps_due(self) -> bool:
        return self._caps_again is not None and self._clock() >= self._caps_again

    def caps(self, *, timeout: float | None = None) -> NewznabCaps:
        if self._caps is None or self._caps_due():
            # A search sends its queries at once: one of them asks, and the rest wait for it.
            if not self._caps_lock.acquire(timeout=-1 if timeout is None else timeout):
                raise NewznabIndexerError(
                    f"{self._config.name}: no answer from the indexer (timed out)", 0
                )
            try:
                if self._caps is None or self._caps_due():
                    caps = self._ask_caps(self._caps, timeout)
                    poor = caps.tv_search.isdisjoint(_TV_ID_ORDER) or caps.movie_search.isdisjoint(
                        _MOVIE_ID_ORDER
                    )
                    self._caps = caps
                    self._caps_again = self._clock() + _POOR_CAPS_KEPT_S if poor else None
            finally:
                self._caps_lock.release()
        return self._caps

    def _ask_caps(self, known: NewznabCaps | None, timeout: float | None) -> NewznabCaps:
        """The capabilities the indexer gives now, or *known* when it gives none."""
        if known is None:
            return self._read_caps(timeout)
        try:
            return self._read_caps(_CAPS_AGAIN_TIMEOUT_S)
        except (NewznabError, SafeHTTPRateLimited):
            return known

    def _read_caps(self, timeout: float | None) -> NewznabCaps:
        answer = self._get_answer({"t": "caps"}, timeout, max_bytes=_XML_MAX_BYTES)
        root = _parse_xml(answer)
        self._raise_if_error(root)
        return _parse_caps(root)

    def search(
        self,
        kind: SearchKind,
        *,
        ids: dict[str, int | str] | None = None,
        season: int | None = None,
        episode: int | str | None = None,
        query: str | None = None,
        categories: list[int] | None = None,
        offset: int = 0,
        limit: int = 100,
        timeout: float | None = None,
    ) -> NewznabPage:
        """Search the indexer. An episode of a show posted by date is asked for by the year, as
        *season*, and the day ("12/01"), as *episode*. *timeout* is the longest to wait on each
        HTTP call (the read timeout, which a server dripping bytes can outlast)."""
        caps = self.caps(timeout=timeout)
        ids = {k: v for k, v in (ids or {}).items() if v not in (None, "", 0)}
        movie = kind is SearchKind.MOVIE
        mode = caps.movie_search if movie else caps.tv_search
        params: dict[str, str] = {}

        usable = next(
            (k for k in (_MOVIE_ID_ORDER if movie else _TV_ID_ORDER) if k in ids and k in mode),
            None,
        )
        if usable is not None:
            params["t"] = "movie" if movie else "tvsearch"
            value = str(ids[usable])
            params[usable] = value[2:] if usable == "imdbid" and value.startswith("tt") else value
        elif query and "q" in mode:
            params["t"] = "movie" if movie else "tvsearch"
            params["q"] = query
        elif query:
            params["t"] = "search"
            params["q"] = query
            if isinstance(episode, str):
                params["q"] += f" {season} {episode.replace('/', ' ')}"
            elif episode is None and (season or 0) >= 1900:
                # The year of a show posted by date.
                params["q"] += f" {season}"
            elif not movie and season is not None:
                params["q"] += f" S{season:02d}" + (
                    f"E{episode:02d}" if episode is not None else ""
                )
        else:
            raise NewznabUnsupportedSearchError(
                f"{self._config.name}: no usable id and no query for this search"
            )

        if params["t"] == "tvsearch" and season is not None and "season" in mode:
            params["season"] = "00" if season == 0 else str(season)
            if episode is not None and "ep" in mode:
                params["ep"] = str(episode)

        page = self._items(params, kind, categories, offset, limit, timeout)
        page.by_id = usable is not None
        return page

    def rss(
        self, categories: list[int] | None = None, *, limit: int = 100, offset: int = 0
    ) -> list[NewznabItem]:
        items = self._items(
            {"t": "search"}, SearchKind.TV, categories, offset, limit, _RSS_TIMEOUT_S
        )
        epoch = datetime.min.replace(tzinfo=UTC)
        return sorted(items, key=lambda i: i.pubdate or epoch, reverse=True)

    def fetch_nzb(self, url: str) -> bytes:
        body = self._get(
            url,
            max_bytes=_NZB_MAX_BYTES,
            follow_redirects=True,
            timeout=_http_timeout(NZB_READ_TIMEOUT_S),
            total_timeout=NZB_TIMEOUT_S,
        ).content
        head = body[:_NZB_SNIFF_BYTES]
        if b"<nzb" in head.lower():
            return body
        if b"<error" in head.lower() and len(body) <= _XML_MAX_BYTES:
            self._raise_if_error(_parse_xml(body))
        raise NewznabNotNzbError(f"{self._config.name}: download was not an NZB")

    def _items(
        self,
        params: dict[str, str],
        kind: SearchKind,
        categories: list[int] | None,
        offset: int,
        limit: int,
        timeout: float | None = None,
    ) -> NewznabPage:
        if categories is None:
            categories = list(
                {
                    SearchKind.TV: _TV_CATEGORIES,
                    SearchKind.ANIME: _ANIME_CATEGORIES,
                    SearchKind.MOVIE: _MOVIE_CATEGORIES,
                }[kind]
            )
        params = {
            **params,
            "cat": ",".join(str(c) for c in categories),
            "offset": str(offset),
            "limit": str(limit),
            "extended": "1",
        }
        page, received, total = self._parse_items(self._get_answer(params, timeout))
        # Some indexers send fewer than were asked for and say how many there are in all.
        read = offset + received
        if received and (received >= limit or (total or 0) > read):
            page.next_offset = read
        page.hollow = not received and (total or 0) > read
        return page

    def _parse_items(self, body: bytes) -> tuple[NewznabPage, int, int | None]:
        """The posts of an answer, each freed once it is read: at most ``_MAX_ITEMS``, and of
        a longer answer than ``_XML_MAX_BYTES`` those that are whole within it. With them, how
        many the answer held there, the ones not kept too, and how many it says there are."""
        items = NewznabPage()
        received, total = 0, None
        try:
            parse = SafeET.iterparse(io.BytesIO(body[:_XML_MAX_BYTES]), events=("start", "end"))
            _, root = next(parse)
            self._raise_if_error(root)
            depth = 1
            for event, el in parse:
                depth += 1 if event == "start" else -1
                if depth > _MAX_DEPTH:
                    raise NewznabIndexerError("unreadable response (nested too deep)")
                if event == "start" and el.tag == f"{_NS_NEWZNAB}response":
                    total = _int(el.get("total"))
                if event == "start" and el.tag.lower() == f"{_NS_NEWZNAB}apilimits".lower():
                    items.grab_max = _stated_grab_max(el)
                if event == "end" and el.tag == "item":
                    received += 1
                    if len(items) < _MAX_ITEMS:
                        items.append(self._parse_item(el))
                    el.clear()
        except (ParseError, DefusedXmlException, ValueError) as exc:
            # Cut at the limit, an answer ends part way through its document.
            cut = isinstance(exc, ParseError) and len(body) > _XML_MAX_BYTES
            # Nor does what follows the last post kept cost the ones kept.
            if not (items and (cut or len(items) == _MAX_ITEMS)):
                raise _unreadable(exc) from None
            logger.warning(
                "indexer %s: answer cut at the size limit, %d posts read",
                self._config.name,
                len(items),
            )
        return items, received, total

    def _get_answer(
        self, params: dict[str, str], timeout: float | None, *, max_bytes: int | None = None
    ) -> bytes:
        return self._get(
            self._config.api_path,
            params={**params, "apikey": self._config.api_key},
            max_bytes=max_bytes,
            timeout=_http_timeout(timeout),
            total_timeout=timeout,
        ).content

    def _get(self, path_or_url: str, **kwargs: Any) -> requests.Response:
        """One attempt, so a 429 or a timeout surfaces at once; an HTTP error that carries
        Newznab error XML raises the typed error, any other is an indexer error. A 429 is
        left as ``SafeHTTPRateLimited``. No request reaches this machine or its network, bar
        one to an inside indexer's own host."""
        key = [self._config.api_key] if self._config.api_key else []
        try:
            return self._http.get(
                path_or_url, retry=False, redact=key, strict_egress=True, **kwargs
            )
        except SafeHTTPRateLimited:
            raise
        except SafeHTTPError as exc:
            failure = exc
        # Raised outside the handler, so the failed request is not left in __context__.
        root = None
        with contextlib.suppress(NewznabIndexerError):
            root = _parse_xml(failure.body_snippet.encode())
        if root is not None:
            self._raise_if_error(root)
        message = f"{self._config.name}: {failure.status_words} from the indexer"
        if failure.status_code == 0:
            message += f" ({why_no_answer(failure)})"
        raise NewznabIndexerError(message, failure.status_code)

    def _raise_if_error(self, root: Element) -> None:
        if root.tag != "error":
            return
        code = _int(root.get("code"))
        desc = root.get("description") or ""
        if self._config.api_key:
            desc = desc.replace(self._config.api_key, "***")
        message = f"{self._config.name}: indexer error {code}: {desc}"
        # 101 and 102 are of the account, which a new key does not mend.
        if code is not None and 100 <= code <= 199 and code not in (101, 102):
            raise NewznabCredentialsError(message)
        if code == 500 or "request limit reached" in desc.lower():
            raise NewznabRateLimitedError(message, code)
        raise NewznabIndexerError(message, code)

    def _parse_item(self, el: Element) -> NewznabItem:
        attrs: dict[str, list[str]] = {}
        for a in el.iter(f"{_NS_NEWZNAB}attr"):
            name, value = a.get("name"), a.get("value")
            if name and value is not None:
                attrs.setdefault(name, []).append(value)

        def first(name: str) -> str | None:
            return attrs[name][0] if name in attrs else None

        enclosure = el.find("enclosure")
        length = enclosure.get("length") if enclosure is not None else None
        size = _size(length) or _size(first("size"))
        return NewznabItem(
            title=el.findtext("title") or "",
            guid=el.findtext("guid") or "",
            link=el.findtext("link")
            or (enclosure.get("url") if enclosure is not None else "")
            or "",
            size=size,
            pubdate=_pubdate(el.findtext("pubDate")),
            indexer_id=self._config.id,
            categories=tuple(
                c for c in (_int(v) for v in attrs.get("category", [])) if c is not None
            ),
            grabs=_int(first("grabs")),
            tvdbid=_int(first("tvdbid")),
            imdbid=first("imdbid"),
            tmdbid=_int(first("tmdbid")),
            tvmazeid=_int(first("tvmazeid")),
        )


def _pubdate(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
        # A date at either end of the calendar has no UTC form.
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_caps(root: Element) -> NewznabCaps:
    def mode(tag: str) -> frozenset[str]:
        el = root.find(f"searching/{tag}")
        if el is None or el.get("available") != "yes":
            return frozenset()
        return frozenset(
            p.strip() for p in (el.get("supportedParams") or "").split(",") if p.strip()
        )

    def category(el: Element) -> NewznabCategory | None:
        cid = _int(el.get("id"))
        if cid is None:
            return None
        subs = tuple(s for s in (category(c) for c in el.findall("subcat")) if s is not None)
        return NewznabCategory(cid, el.get("name") or "", subs)

    cats = tuple(c for c in (category(e) for e in root.findall("categories/category")) if c)
    return NewznabCaps(mode("search"), mode("tv-search"), mode("movie-search"), cats)


__all__ = [
    "NewznabCaps",
    "NewznabCategory",
    "NewznabClient",
    "NewznabConfig",
    "NewznabCredentialsError",
    "NewznabError",
    "NewznabIndexerError",
    "NewznabItem",
    "NewznabNotNzbError",
    "NewznabRateLimitedError",
    "NewznabRedirectRefusedError",
    "NewznabUnsupportedSearchError",
    "SearchKind",
]
