"""Spec-driven unified client for *arr-family APIs (Sonarr + Radarr).

``ArrClient`` is built from a thin chain of mixins so each concern
lives in its own module:

* ``_TransportMixin`` — raw HTTP
  helpers (GET/PUT/POST/DELETE) and the shared
  ``_unmonitor_with_retry`` loop.
* ``_LookupsMixin`` — lookup-by-id
  helpers and the ``is_reachable`` probe.
* ``_AddFlowMixin`` — root folder /
  quality profile pickers cached on the instance.
* ``_SonarrMixin`` —
  ``kind="series"`` operations.
* ``_RadarrMixin`` —
  ``kind="movie"`` operations.

Each kind-specific method asserts the client kind via
``ArrClient._require_series`` / ``ArrClient._require_movie`` so
calling a Sonarr method on a Radarr client (or vice versa) raises
``ArrKindMismatch`` rather than silently issuing the wrong URL shape.

All outbound calls route through ``SafeHTTPClient`` for SSRF
re-validation, size capping, redirect refusal, and retry/backoff on
transient errors (429/502/503/504 on GETs; see ``SafeHTTPClient``).

``last_error`` is ``None`` when the last call succeeded and is set
to the exception string on failure so UI layers can display a banner
instead of silently showing a stale queue.

Callers import ``_ARR_TIMEOUT_SECONDS`` and the exception classes from
this module path.  Each name is re-exported below.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast
from urllib.parse import urlencode

import requests

from mediaman.domain.acquisition._add import _AddFlowMixin
from mediaman.domain.acquisition._lookups import _LookupsMixin
from mediaman.domain.acquisition._radarr_methods import _RadarrMixin
from mediaman.domain.acquisition._sonarr_methods import _SonarrMixin
from mediaman.domain.acquisition._transport import (
    _ARR_TIMEOUT_SECONDS,
    ArrConfigError,
    ArrError,
    ArrKindMismatch,
    ArrUpstreamError,
    SearchUnanswered,
    SeasonsNotListed,
    _TransportMixin,
)
from mediaman.domain.acquisition._types import ArrQueueItem
from mediaman.domain.acquisition.spec import ArrSpec
from mediaman.platform.http import SafeHTTPError

logger = logging.getLogger(__name__)

# The first version of each that honours ``skipRedownload``, by the client's kind.
_SKIPS_REDOWNLOAD_FROM = {"series": (4,), "movie": (4, 7, 2)}
#: Tries a tag write gets before its failure is raised.
_TAG_TRIES = 3
#: An interactive search waits on the slowest indexer, which the service gives a minute.
_RELEASE_SEARCH_TIMEOUT: tuple[float, float] = (5.0, 90.0)

__all__ = [
    "_ARR_TIMEOUT_SECONDS",
    "ArrClient",
    "ArrConfigError",
    "ArrError",
    "ArrKindMismatch",
    "ArrUpstreamError",
    "SearchUnanswered",
    "SeasonsNotListed",
]


class ArrClient(
    _TransportMixin,
    _LookupsMixin,
    _AddFlowMixin,
    _SonarrMixin,
    _RadarrMixin,
):
    """Spec-driven unified client for Sonarr and Radarr v3 APIs.

    Pass a ``ArrSpec`` (typically
    ``SONARR_SPEC`` or
    ``RADARR_SPEC``) as the first
    argument.  The spec determines which service this client speaks to.

    All methods from both Sonarr and Radarr are present on this class.
    Methods that are specific to one service kind raise
    ``ArrKindMismatch`` when called on the wrong variant, e.g.
    calling ``delete_episode_files`` on a Radarr client.
    """

    def __init__(self, spec: ArrSpec, url: str, api_key: str):
        super().__init__(url, api_key)
        #: The spec that controls this client's service-specific behaviour.
        self.spec = spec
        self._searches_when_removed: bool | None = None

    def _require_series(self, method: str) -> None:
        if self.spec.kind != "series":
            raise ArrKindMismatch(
                f"{method} is only available on series (Sonarr) clients; "
                f"this client has kind={self.spec.kind!r}"
            )

    def _require_movie(self, method: str) -> None:
        if self.spec.kind != "movie":
            raise ArrKindMismatch(
                f"{method} is only available on movie (Radarr) clients; "
                f"this client has kind={self.spec.kind!r}"
            )

    def get_queue(self, *, quick: bool = False) -> list[ArrQueueItem]:
        """Return the current download queue, each page *quick* with one short try.

        Paginates through all pages — otherwise long queues get silently
        truncated at the default page size, orphaning every NZB whose
        queue record sits past the first page.  The query string differs
        between Sonarr (``includeSeries`` + ``includeEpisode``) and
        Radarr (``includeMovie``).
        """
        out: list[ArrQueueItem] = []
        page = 1
        page_size = 500
        max_pages = 20
        if self.spec.kind == "series":
            extra = "&includeSeries=true&includeEpisode=true"
        else:
            extra = "&includeMovie=true"
        for _ in range(max_pages):  # hard cap to prevent runaway paging
            records, total = self._get_page(
                f"/api/v3/queue?page={page}&pageSize={page_size}{extra}", quick=quick
            )
            if not records:
                break
            out.extend(cast(list[ArrQueueItem], records))
            if page * page_size >= total:
                break
            page += 1
        else:
            # Exited via the page-count cap, not the totalRecords condition —
            # the queue is being silently truncated. Warn so the orphaned
            # records (every NZB past the cap) are at least observable.
            logger.warning(
                "%s.get_queue: hit the %d-page cap (%d records) — queue may be "
                "truncated; records beyond this point are not being processed",
                self.spec.kind,
                max_pages,
                len(out),
            )
        return out

    def get_calendar(self, start: str, end: str) -> list[dict[str, Any]]:
        """What the service expects out from *start* to *end* (ISO dates), of what it monitors:
        Radarr's films, Sonarr's episodes each with its series."""
        extra = "&includeSeries=true" if self.spec.kind == "series" else ""
        return self._get_list(f"/api/v3/calendar?start={start}&end={end}&unmonitored=false{extra}")

    def remove_from_queue(self, queue_id: int) -> bool:
        """Remove a queue record and its download from the download client, and blocklist its
        release so it is not grabbed again; no search is started, the caller starts its own.
        A record already gone is no failure. Whether this call removed it."""
        try:
            self._delete(
                f"/api/v3/queue/{queue_id}?removeFromClient=true&blocklist=true&skipRedownload=true"
            )
        except SafeHTTPError as exc:
            if exc.status_code != 404:
                raise
            return False
        return True

    def searches_when_removed(self) -> bool:
        """Whether the service searches again by itself for what ``remove_from_queue`` removes:
        Sonarr before 4 and Radarr before 4.7.2 ignore ``skipRedownload`` and do, with their
        "Redownload failed" on. False when that cannot be read; once read, kept by this client: a
        new client reads it again."""
        if self._searches_when_removed is None:
            try:
                status = self._get("/api/v3/system/status", quick=True)
                said = status.get("version") if isinstance(status, dict) else None
                version = tuple(int(n) for n in str(said).split("."))
                older = version < _SKIPS_REDOWNLOAD_FROM[self.spec.kind]
                config = self._get("/api/v3/config/downloadclient", quick=True) if older else {}
            except (SafeHTTPError, requests.RequestException, ArrError, ValueError):
                logger.warning("Could not read whether %s searches again by itself", self.spec.kind)
                return False
            redownloads = isinstance(config, dict) and config.get("autoRedownloadFailed") is True
            self._searches_when_removed = older and redownloads
        return self._searches_when_removed

    def send_command(self, command: Mapping[str, Any]) -> None:
        """Post a command, such as a search, for Radarr or Sonarr to run in the background."""
        self._post("/api/v3/command", command)

    def find_releases(self, **ids: int) -> list[dict[str, Any]]:
        """The releases the indexers have for an ``episodeId``, a ``seriesId`` with its
        ``seasonNumber``, or a ``movieId``, as Sonarr or Radarr judge them.

        The service asks every indexer while the call waits, so it is given longer than a
        read; it is asked once.
        """
        path = "/api/v3/release?" + "&".join(f"{name}={int(value)}" for name, value in ids.items())
        try:
            resp = self._http.get(
                path, headers=self._headers, retry=False, timeout=_RELEASE_SEARCH_TIMEOUT
            )
            self.last_error = None
            data = resp.json()
        except (SafeHTTPError, requests.RequestException, ValueError) as exc:
            self.last_error = str(exc)
            raise
        return self._object_list(data, "/api/v3/release")

    def grab_release(self, guid: str, indexer_id: int) -> None:
        """Have the service download a release ``find_releases`` gave, by its guid."""
        self._post("/api/v3/release", {"guid": guid, "indexerId": indexer_id})

    def get_command(self, command_id: int) -> dict[str, Any]:
        """The state of a command ``send_command`` or a manual import started, by its id: its
        ``status`` is queued, started, completed, failed, aborted or cancelled."""
        data = self._get(f"/api/v3/command/{int(command_id)}")
        if not isinstance(data, dict):
            raise ArrUpstreamError(f"Arr returned no command for id {command_id}")
        return data

    def get_commands(self) -> list[dict[str, Any]]:
        """The commands the service has queued, running, or ended in the last few minutes,
        each with its ``name``, ``status`` and the ``body`` it was sent with."""
        return self._get_list("/api/v3/command")

    def get_disk_space(self) -> list[dict[str, Any]]:
        """Each disk the service knows, with its ``path``, ``freeSpace`` and ``totalSpace`` in bytes."""
        return self._get_list("/api/v3/diskspace")

    def free_space_at(self, path: str) -> int | None:
        """Bytes free on the disk holding *path*, the deepest mount the service lists above it;
        None when it lists none of them."""
        best: tuple[int, int] | None = None
        for disk in self.get_disk_space():
            mount = str(disk.get("path") or "").rstrip("/")
            free = disk.get("freeSpace")
            if not isinstance(free, int) or not (path == mount or path.startswith(mount + "/")):
                continue
            if best is None or len(mount) > best[0]:
                best = (len(mount), free)
        return best[1] if best else None

    def manual_import_candidates(
        self, *, download_id: str | None = None, folder: str | None = None
    ) -> list[dict[str, Any]]:
        """The files the service would import from a finished download (``download_id``) or a
        ``folder``, each with what it matched and why it ``rejections`` them; the items are what
        ``run_manual_import`` takes once the caller has settled the match."""
        if (download_id is None) == (folder is None):
            raise ValueError("give a download_id or a folder, not both and not neither")
        query = urlencode({"downloadId": download_id} if download_id else {"folder": folder})
        return self._get_list(f"/api/v3/manualimport?{query}")

    def run_manual_import(
        self, files: Sequence[Mapping[str, Any]], *, import_mode: str = "move"
    ) -> dict[str, Any]:
        """Import *files* by hand, which skips the "not an upgrade" rejection an automatic import
        makes. Runs in the background: the command that came back, for ``get_command``."""
        data = self._post(
            "/api/v3/command",
            {"name": "ManualImport", "files": list(files), "importMode": import_mode},
        )
        if not isinstance(data, dict):
            raise ArrUpstreamError("Arr returned no command for the manual import")
        return data

    def find_or_create_tag(self, label: str) -> int:
        """The id of the tag called *label*, made when there is none. The service keeps labels
        in lower case."""
        wanted = label.strip().lower()
        if not wanted:
            raise ValueError("a tag needs a label")
        for tag in self._get_list("/api/v3/tag"):
            if str(tag.get("label", "")).lower() == wanted and isinstance(tag.get("id"), int):
                return int(tag["id"])
        made = self._post("/api/v3/tag", {"label": wanted})
        tag_id = made.get("id") if isinstance(made, dict) else None
        if not isinstance(tag_id, int):
            raise ArrUpstreamError(f"Arr made no tag for {wanted!r}")
        return tag_id

    def _add_tag(
        self, *, read: Callable[[], Mapping[str, Any]], put_url: str, tag_id: int, what: str
    ) -> None:
        """Put the record *read* gives back whole with *tag_id* added; one it has is no change.
        A put that fails is tried again from a fresh read, up to ``_TAG_TRIES`` times."""
        for attempt in range(1, _TAG_TRIES + 1):
            record = dict(read())
            tags = record.get("tags") or []
            if tag_id in tags:
                return
            record["tags"] = [*tags, tag_id]
            try:
                self._put(put_url, record)
                return
            except (SafeHTTPError, requests.RequestException, ValueError):
                if attempt == _TAG_TRIES:
                    raise
                logger.warning(
                    "Tagging %s with tag %d failed (try %d of %d); reading it again",
                    what,
                    tag_id,
                    attempt,
                    _TAG_TRIES,
                )

    def _refuse_terms_for_tag(
        self, tag_id: int, terms: Sequence[str], retired: Sequence[str] = ()
    ) -> None:
        """Have a release profile of the tag's own refuse releases named with any of *terms*,
        and no longer with *retired*, terms an earlier build put there; run again it changes
        only what is missing or retired. Older builds keep the terms as one comma-separated
        string, which is kept as a string."""
        gone = {t.lower() for t in retired}
        for profile in self._get_list("/api/v3/releaseprofile"):
            if profile.get("tags") != [tag_id]:
                continue
            raw = profile.get("ignored") or []
            had = [t.strip() for t in raw.split(",")] if isinstance(raw, str) else list(raw)
            had = [t for t in had if t]
            have = [t for t in had if t.lower() not in gone]
            seen = {t.lower() for t in have}
            missing = [t for t in terms if t.lower() not in seen]
            if missing or have != had:
                merged = [*have, *missing]
                profile["ignored"] = ",".join(merged) if isinstance(raw, str) else merged
                self._put(f"/api/v3/releaseprofile/{profile['id']}", profile)
            return
        self._post(
            "/api/v3/releaseprofile",
            {
                "name": f"mediaman refused terms (tag {tag_id})",
                "enabled": True,
                "required": [],
                "ignored": list(terms),
                "indexerId": 0,
                "tags": [tag_id],
            },
        )
