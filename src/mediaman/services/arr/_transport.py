"""Raw HTTP transport layer and shared retry helper for *arr clients.

Owns the construction of the ``SafeHTTPClient`` plus the four
authenticated verbs (``_get`` / ``_put`` / ``_post`` / ``_delete``)
and the optimistic-concurrency ``_unmonitor_with_retry`` loop
shared by ``unmonitor_season`` and ``unmonitor_movie``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic, sleep
from typing import Any, cast

import requests

from mediaman.services.arr import _library_hold
from mediaman.services.infra import SafeHTTPClient, SafeHTTPError

logger = logging.getLogger(__name__)

#: Split timeout: 5 s to establish a TCP connection, 30 s to read the body.
#: Radarr/Sonarr responses are usually under 1 s on the LAN; the 30 s read
#: budget covers the rare case of a large library dump (tens of thousands of
#: items) on a slow NAS.
_ARR_TIMEOUT_SECONDS: tuple[float, float] = (5.0, 30.0)

#: For a read that only helps: one try, and not for long.
_QUICK_TIMEOUT_SECONDS: tuple[float, float] = (2.0, 5.0)

#: Maximum response body size for arr GET requests (e.g. ``get_movies()`` /
#: ``get_series()``). The default 8 MiB cap is too small for a large library —
#: a Radarr library of ~30 000 entries at ~300 bytes/item alone exceeds 8 MiB.
#: 64 MiB is sized for a library of tens of thousands of items (the same
#: upper bound the 30 s read-timeout docstring refers to) while still rejecting
#: pathologically large responses that could pin worker memory.
_ARR_MAX_RESPONSE_BYTES = 64 * 1024 * 1024


_RETRY_PAUSE_SECONDS = 0.5

_READ_AGAIN_AFTER = (0.5, 1.0)
_READ_AGAIN_ON = (0, 429, 502, 503, 504)

#: When every Radarr and Sonarr call made here must have ended by; None for no such time.
_deadline: ContextVar[float | None] = ContextVar("arr_deadline", default=None)


@contextmanager
def _due(deadline: float) -> Iterator[None]:
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


#: How long a page waits for Radarr and Sonarr in all before it answers without them.
PAGE_SECONDS = 4.0


@contextmanager
def answer_within(seconds: float | None = None) -> Iterator[None]:
    """*seconds*, by default ``PAGE_SECONDS``, for every Radarr and Sonarr call made here inside,
    for somebody who waits for them: one begun later gets no answer, and none is tried again
    past it. A thread started inside keeps the usual times unless it is given this context.

    Also a decorator, timing each call of the function from its start.
    """
    deadline = monotonic() + (PAGE_SECONDS if seconds is None else seconds)
    outer = _deadline.get()
    with _due(deadline if outer is None else min(outer, deadline)):
        yield


def _time_left() -> float:
    deadline = _deadline.get()
    return math.inf if deadline is None else deadline - monotonic()


def time_left() -> float | None:
    """The seconds left of the time set by ``answer_within``, or None where none is set."""
    deadline = _deadline.get()
    return None if deadline is None else max(0.0, deadline - monotonic())


class _TimedHttp:
    """An HTTP client whose calls end by the time that is set; one begun after it gets no answer."""

    def __init__(self, base: Any) -> None:
        self._base = base

    # Any: the base client's own keyword arguments and response, passed through.
    def _call(self, verb: str, path: str, **kwargs: Any) -> Any:
        left = _time_left()
        if left <= 0:
            raise SafeHTTPError(0, "no time left", path)
        connect, read = kwargs.pop("timeout", None) or _ARR_TIMEOUT_SECONDS
        kwargs["timeout"] = (min(connect, left), min(read, left))
        return getattr(self._base, verb)(path, **kwargs, retry=False)

    def get(self, path: str, *, retry: bool = True, **kwargs: Any) -> Any:
        for pause in _READ_AGAIN_AFTER if retry else ():
            try:
                return self._call("get", path, **kwargs)
            except SafeHTTPError as exc:
                if exc.status_code not in _READ_AGAIN_ON or _time_left() <= pause:
                    raise
            sleep(pause)
        return self._call("get", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self._call("put", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self._call("post", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self._call("delete", path, **kwargs)


def _may_succeed_again(exc: Exception) -> bool:
    """Whether a failed call is worth repeating: a transport failure or a 5xx answer."""
    if isinstance(exc, SafeHTTPError):
        return exc.status_code == 0 or exc.status_code >= 500
    return True


class ArrError(Exception):
    pass


class ArrConfigError(ArrError):
    """Raised when the *arr instance cannot be reached or is misconfigured (no root folder, no quality profile)."""


class ArrKindMismatch(ArrError):
    """Raised when a series-shaped operation is invoked on a Radarr client (or vice versa).

    For example, calling ``delete_episode_files``
    on a client built with ``RADARR_SPEC``
    (``kind="movie"``) raises this exception.
    """


class ArrUpstreamError(ArrError):
    """Raised when Radarr/Sonarr returned a malformed or unexpected response.

    Distinct from ``ArrConfigError`` (which means the upstream is misconfigured)
    and from ``SafeHTTPError`` (which means transport-layer failure). Use this
    when the response was successfully received but doesn't match the API
    contract — null JSON, missing required fields, unexpected schema.
    """


class SearchUnanswered(ArrError):
    """A search command got no answer, and whether it runs could not be read back."""


class SeasonsNotListed(ArrError):
    """Seasons asked for that Sonarr's lookup does not list (yet), so none can be added."""

    def __init__(self, seasons: list[int]) -> None:
        self.seasons = sorted(seasons)
        names = [str(n) for n in self.seasons]
        if len(names) == 1:
            text = f"Season {names[0]} isn't in Sonarr's listing."
        else:
            text = f"Seasons {', '.join(names[:-1])} and {names[-1]} aren't in Sonarr's listing."
        super().__init__(text)


def _is_command(entry: Mapping[str, Any], command: Mapping[str, Any]) -> bool:
    body = entry.get("body") or {}
    return entry.get("name") == command["name"] and all(
        body.get(key) == value for key, value in command.items() if key != "name"
    )


def _is_under_way(entry: Mapping[str, Any]) -> bool:
    return entry.get("status") in ("queued", "started")


class _TransportMixin:
    """Authenticated HTTP verbs + the shared ``_unmonitor_with_retry``.

    Mixed into ``ArrClient``.  Not
    intended for direct instantiation.

    ``last_error`` is ``None`` when the last call succeeded and is
    set to the exception string on failure.  UI layers read it to
    surface fetch failures without silently rendering stale data.
    """

    def __init__(self, url: str, api_key: str):
        self._url = url.rstrip("/")
        self._headers = {"X-Api-Key": api_key}
        self._session = requests.Session()
        self._http = SafeHTTPClient(
            self._url,
            session=self._session,
            default_timeout=_ARR_TIMEOUT_SECONDS,
            default_max_bytes=_ARR_MAX_RESPONSE_BYTES,
        )
        #: Set to the error string of the last failed call; ``None`` on success.
        self.last_error: str | None = None

    @property
    def _http(self) -> SafeHTTPClient:
        base: SafeHTTPClient = self._untimed_http
        return base if _deadline.get() is None else cast(SafeHTTPClient, _TimedHttp(base))

    @_http.setter
    def _http(self, http: SafeHTTPClient) -> None:
        self._untimed_http = http

    @contextmanager
    def within(self, seconds: float) -> Iterator[None]:
        """*seconds* for all that is asked here together, as ``answer_within``; a change of a
        Sonarr series keeps to a short time of its own."""
        with answer_within(seconds):
            yield

    # Any: raw resp.json() of an arbitrary *arr endpoint; callers cast() to the right _types TypedDict.
    def _get(self, path: str, *, quick: bool = False) -> dict[Any, Any] | list[Any]:
        """Perform an authenticated GET, *quick* with one short try.  Sets ``last_error`` on failure.

        Raises ``ArrUpstreamError`` if the response body is null (empty
        or explicitly null JSON).
        """
        try:
            resp = self._http.get(
                path,
                headers=self._headers,
                retry=not quick,
                timeout=_QUICK_TIMEOUT_SECONDS if quick else None,
            )
            self.last_error = None
            result: dict[Any, Any] | list[Any] = resp.json()
            if result is None:
                raise ArrUpstreamError(f"Arr returned null for {path}")
            return result
        except (SafeHTTPError, requests.RequestException, ValueError) as exc:
            # preserve-and-rethrow — record the failure string so the UI can
            # surface "last_error" without losing the exception type.
            self.last_error = str(exc)
            raise

    # Any: entries of an arbitrary *arr list endpoint; callers cast() to the right _types TypedDict.
    def _get_list(self, path: str, *, quick: bool = False) -> list[dict[str, Any]]:
        """GET a list of objects, raising ``ArrUpstreamError`` for anything else.

        Read as "holds nothing", a wrong answer would add, delete or close what is there.
        """
        return self._object_list(self._get(path, quick=quick), path)

    def _get_page(self, path: str, *, quick: bool = False) -> tuple[list[dict[str, Any]], int]:
        """GET one page of a paged endpoint as ``(records, totalRecords)``; raises like ``_get_list``."""
        data = self._get(path, quick=quick)
        total = data.get("totalRecords") if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(total, int):
            raise ArrUpstreamError(f"Arr returned no page of records for {path}")
        return self._object_list(data.get("records"), path), total

    @staticmethod
    def _object_list(data: object, path: str) -> list[dict[str, Any]]:
        if not isinstance(data, list) or not all(isinstance(entry, dict) for entry in data):
            raise ArrUpstreamError(f"Arr did not return a list of objects for {path}")
        return data

    def _put(self, path: str, data: Mapping[str, Any]) -> None:
        """Perform an authenticated PUT.  Sets ``last_error`` on failure."""
        try:
            self._http.put(path, headers=self._headers, json=data)
            self.last_error = None
        except (SafeHTTPError, requests.RequestException, ValueError) as exc:
            # preserve-and-rethrow — see _get.
            self.last_error = str(exc)
            raise
        finally:
            # Even one that failed may have been carried out.
            _library_hold.forget(self._url)

    # Any: raw resp.json() of an arbitrary *arr endpoint; callers cast() to the right _types TypedDict.
    def _post(self, path: str, data: Mapping[str, Any]) -> dict[Any, Any] | list[Any]:
        """Perform an authenticated POST.  Sets ``last_error`` on failure.

        Raises ``ArrUpstreamError`` if the response body is null (empty
        or explicitly null JSON) — every add-flow caller reads a field off
        the POST result (e.g. ``new_series.get("id")``), so a ``None`` body
        must fail closed here rather than surface as a bare ``AttributeError``.
        """
        try:
            resp = self._http.post(path, headers=self._headers, json=data)
            self.last_error = None
            result: dict[Any, Any] | list[Any] = resp.json()
            if result is None:
                raise ArrUpstreamError(f"Arr returned null for {path}")
            return result
        except (SafeHTTPError, requests.RequestException, ValueError) as exc:
            # preserve-and-rethrow — see _get.
            self.last_error = str(exc)
            raise
        finally:
            _library_hold.forget(self._url)

    def _start_search(self, command: Mapping[str, Any]) -> None:
        """Post a search command; one that got no answer has started if the *arr lists it.

        Raises ``SearchUnanswered`` when the list does not tell either.
        """
        # The list keeps what was done before, so the ids tell which came of this post.
        before: list[dict[str, Any]] | None
        try:
            before = self._get_list("/api/v3/command", quick=True)
        except (SafeHTTPError, requests.RequestException, ValueError, ArrError):
            before = None
        try:
            self._post("/api/v3/command", command)
        except (SafeHTTPError, requests.RequestException, ValueError, ArrUpstreamError) as exc:
            if isinstance(exc, SafeHTTPError) and 0 < exc.status_code < 500:
                raise
            unanswered = SearchUnanswered(f"{command['name']} got no answer")
            try:
                listed = self._get_list("/api/v3/command")
            except (SafeHTTPError, requests.RequestException, ValueError, ArrError) as unread:
                raise unanswered from unread
            same = [e for e in listed if _is_command(e, command)]
            if any(_is_under_way(e) for e in same):
                started = True
            else:
                done = {e.get("id") or 0 for e in same if e.get("status") == "completed"}
                if done and before is None:
                    raise unanswered from exc
                # A post equal to a command under way is answered with that one, its id unchanged.
                joined = {
                    e.get("id")
                    for e in before or ()
                    if _is_command(e, command) and _is_under_way(e)
                }
                last = max((e.get("id") or 0 for e in before or ()), default=0)
                started = any(done_id > last or done_id in joined for done_id in done)
            if not started:
                raise
            logger.info("%s got no answer but was started", command["name"])

    def _delete(self, path: str) -> None:
        """Perform an authenticated DELETE.  Sets ``last_error`` on failure."""
        try:
            self._http.delete(path, headers=self._headers)
            self.last_error = None
        except (SafeHTTPError, requests.RequestException, ValueError) as exc:
            # preserve-and-rethrow — see _get.
            self.last_error = str(exc)
            raise
        finally:
            _library_hold.forget(self._url)

    def _unmonitor_with_retry(
        self,
        *,
        fetch_entity: Callable[[], Mapping[str, Any]],
        put_url: str,
        is_already_unmonitored: Callable[[Mapping[str, Any]], bool],
        apply_unmonitor: Callable[[Mapping[str, Any]], None],
        log_prefix: str,
        log_id: str,
        max_retries: int = 3,
    ) -> None:
        """Read-modify-write to set ``monitored=False``, retrying a failed PUT.

        Used by ``unmonitor_season``, ``remonitor_season`` and ``unmonitor_movie``.

        Each attempt re-reads the entity, applies ``apply_unmonitor``, and
        PUTs the full payload. Only a PUT that may succeed on another try is
        retried (a transport failure or a 5xx answer), after a short pause that
        grows with each attempt; a 4xx answer is the reply and is raised at
        once. The loop does NOT detect write-write races: Sonarr/Radarr expose
        no ETag/version, so a PUT that a sibling later clobbers is
        indistinguishable from success and the loop returns after the first
        successful PUT without re-reading to confirm. The last failure is
        re-raised as it came, once ``max_retries`` PUTs have failed.
        """
        if max_retries < 1:
            raise ValueError("max_retries must be at least 1")
        retried = False
        for attempt in range(1, max_retries + 1):
            entity = fetch_entity()
            if is_already_unmonitored(entity):
                # Desired state achieved: nothing to do, or a prior PUT that
                # looked failed did land, or another writer set it.
                if retried:
                    logger.warning(
                        "%s: %s already unmonitored on re-read after a prior "
                        "transport failure — exiting cleanly",
                        log_prefix,
                        log_id,
                    )
                return
            apply_unmonitor(entity)
            logger.debug(
                "%s: issuing full-payload PUT for %s "
                "(attempt %d) — a concurrent write to this record would "
                "be silently overwritten",
                log_prefix,
                log_id,
                attempt,
            )
            try:
                self._put(put_url, entity)
                return
            except (SafeHTTPError, requests.RequestException) as exc:
                if not _may_succeed_again(exc) or attempt >= max_retries:
                    raise
                logger.warning(
                    "%s: PUT failed for %s (attempt %d/%d) — re-reading and retrying",
                    log_prefix,
                    log_id,
                    attempt,
                    max_retries,
                )
                retried = True
                sleep(_RETRY_PAUSE_SECONDS * attempt)
