"""NZBGet download client over JSON-RPC.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Copyright (c) Team
Sonarr, GPL-3.0: the queue and history reading of
``Download/Clients/Nzbget/Nzbget.cs`` (paused and queued detection, the par,
unpack, move, script and delete status rules, the ``drone`` parameter that maps
a job back to its request) and the append and remove calls of
``NzbgetProxy.cs``. Deliberate differences: a failure is never softened to a
warning by a later check, a failed post-processing script is a warning of ours and
not the release's failure, a job deleted by hand is reported as deleted rather than
dropped, and only NZBGet 16 and newer is supported.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

import requests
from urllib3.exceptions import NewConnectionError

from mediaman.platform.http import SafeHTTPClient, SafeHTTPError

from ..indexers.newznab import why_no_answer
from .base import (
    ClientCategory,
    DownloadAddressError,
    DownloadClientError,
    DownloadJob,
    DownloadLoginError,
    DownloadNoAnswerError,
    DownloadNoMatchError,
    DownloadRefusedError,
    JobStatus,
    category_folder,
)

#: Largest reply read.
_MAX_BYTES = 16 * 1024 * 1024
#: Largest history reply read: NZBGet cannot page its history, so a long one comes whole.
_MAX_HISTORY_BYTES = 64 * 1024 * 1024

#: The fields of a history entry that are read; the rest are dropped as the reply is parsed.
_HISTORY_FIELDS = frozenset(
    {
        "NZBID",
        "ID",
        "Name",
        "Category",
        "FileSizeLo",
        "FileSizeHi",
        "DestDir",
        "FinalDir",
        "Parameters",
        "ParStatus",
        "UnpackStatus",
        "MoveStatus",
        "ScriptStatus",
        "DeleteStatus",
        "MarkStatus",
        "SuccessArticles",
        "FailedArticles",
        "HistoryTime",
    }
)

#: The types of file a video of a release comes as.
_VIDEOS = frozenset({".avi", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".ts", ".wmv"})

#: The oldest NZBGet whose ``append`` takes the post-processing parameters.
_MIN_MAJOR_VERSION = 16

#: NZBGet's own default for ``KeepHistory``, used when the setting is absent.
_DEFAULT_KEEP_HISTORY_DAYS = "7"

_OK = ("SUCCESS", "NONE")
_DELETE_FAILED = ("HEALTH", "SCAN", "BAD")
#: NZBGet turned the job away as one it has or had already, which says nothing against it.
_DELETE_DUPLICATE = ("DUPE", "COPY", "GOOD")

#: What NZBGet logs as a news server cannot be connected to or refuses the login. The lines hold
#: the server's name and more, so they are matched and never shown.
_SERVER_FAILS = {
    "ERROR": re.compile(r"Authorization .*failed|Connection to .* failed|requested authorization"),
    "WARNING": re.compile(r"Blocking .* for \d+ sec"),
    # What a server answers when asked for an article, where NZBGet is set to list its details:
    # a login, an account or too many connections refused, not an article it lacks (41x to 43x).
    "DETAIL": re.compile(r"failed, could not (?:fetch article|join group): (?:400|48\d|499|50\d)"),
}
#: How many of the log's latest entries are read. A server that fails is tried again every few
#: seconds and says so each time.
_LOG_ENTRIES = 200
#: What a job's own log says of a file NZBGet renamed after the download, by version: 25.4 and
#: 26.3 give whole paths, later ones the bare names. 21.1 only renames files back to their own
#: names, by their par2 or archive.
_RENAMED = (
    re.compile(r"(?P<old>.+) renamed to (?P<new>.+)"),
    re.compile(r"Renam(?:ed|ing)(?: completed file)? (?P<old>.+) to (?P<new>.+)"),
)
#: What it says when it looked and left the names as they were.
_NOT_RENAMED = re.compile(
    r"Filename .+ is not excessively obfuscated|No files needed renaming|Skipping Post-unpack"
    r"|No qualifying media file"
)
#: How many entries of a job's log are read.
_JOB_LOG_ENTRIES = 2000


#: What it says as it pauses all downloading by itself: under its DiskSpace, or unable to write.
_PAUSED_FOR_ROOM = re.compile(
    r"(?:Low disk space on .*|Could not write to disk)\. Pausing download"
)
#: The health, in thousandths, under which it gives a download up that has no repair files it
#: knows of, though it then gives 1000 as the critical one.
_CRITICAL_UNKNOWN = 850

_CATEGORY_LINE = re.compile(r"Category(\d+)\.")
#: Has NZBGet, from 24.6 on, give what it unpacks the name of the download where its own is
#: scrambled: each video of a pack the same name, one written over the other.
RENAME_OPTION = "RenameAfterUnpack"
#: What NZBGet reads as no; anything else is a yes to it.
_NO = frozenset({"no", "false", "0", "off", "disable", "disabled"})
#: The calls whose reply is NZBGet's settings, passwords and all.
_SETTINGS_CALLS = ("config", "loadconfig")


class NzbgetSettings(NamedTuple):
    """What is read of NZBGet's settings; the rest, its passwords with it, is let go."""

    history_days: int
    categories: tuple[ClientCategory, ...]
    #: The login is one NZBGet hides its passwords from, which may not change its settings.
    restricted: bool
    #: It renames what it unpacks (``RENAME_OPTION``).
    renames: bool = False
    #: A news server is entered to download from.
    news: bool = True


#: The sample server a new NZBGet comes with, which downloads nothing.
_SAMPLE_NEWS_SERVER = "my.newsserver.com"
_NEWS_HOST_LINE = re.compile(r"Server(\d+)\.Host")


def has_news_server(config: Mapping[str, str]) -> bool:
    """Whether NZBGet's settings *config* have a news server switched on that is its own.
    Settings that list none at all say nothing either way, and NZBGet's always list one."""
    listed = [
        (m[1], host) for name, host in config.items() if (m := _NEWS_HOST_LINE.fullmatch(name))
    ]
    return not listed or any(
        host.strip().lower() not in ("", _SAMPLE_NEWS_SERVER)
        and config.get(f"Server{number}.Active", "yes").lower() not in _NO
        for number, host in listed
    )


def renames(config: Mapping[str, str]) -> bool:
    """Whether NZBGet's settings *config* have it rename what it unpacks. One that does not
    know the option does not."""
    return config.get(RENAME_OPTION, "no").lower() not in _NO


@dataclass(frozen=True)
class NzbgetConfig:
    url: str
    username: str
    password: str = field(repr=False)


def _nothing_sent(exc: SafeHTTPError) -> bool:
    """True only for a failure known to come before the request was sent: our own egress
    refusal, a login the server turned away, or a connect that was refused or timed out.
    Any other failure may have come after NZBGet took the request."""
    if exc.status_code in (401, 403):
        return True
    if exc.status_code == 0 and exc.body_snippet == "refused by SSRF guard":
        return True
    seen: list[BaseException] = []
    pending: list[BaseException] = [exc]
    while pending:
        e = pending.pop()
        if e in seen:
            continue
        seen.append(e)
        pending += [x for x in (e.__cause__, e.__context__, getattr(e, "reason", None)) if x]
        pending += [a for a in e.args if isinstance(a, BaseException)]
    return any(isinstance(e, requests.ConnectTimeout | NewConnectionError) for e in seen)


def _int64(high: object, low: object) -> int:
    hi = high if isinstance(high, int) else 0
    lo = low if isinstance(low, int) else 0
    return (hi << 32) | lo


def _count(value: object) -> int:
    return value if isinstance(value, int) else 0


def _by_its_clock(status: Mapping[str, object], at: float) -> float:
    """The time *at* of our clock by NZBGet's own, which its log goes by."""
    now = _count(status.get("ServerTime"))
    return at + now - time.time() if now else at


def _slim_history_entry(obj: dict[str, object]) -> dict[str, object]:
    """Keep only the read fields of a history entry, so its server stats and script
    statuses are let go as soon as they are parsed. Any other object is kept whole."""
    if "NZBID" in obj and "ParStatus" in obj:
        return {k: v for k, v in obj.items() if k in _HISTORY_FIELDS}
    return obj


def _tracking_id(item: dict[str, object]) -> str | None:
    params = item.get("Parameters")
    if isinstance(params, list):
        for p in params:
            if isinstance(p, dict) and p.get("Name") == "drone":
                return str(p.get("Value"))
    return None


# A group's ``Status`` once it is downloaded and NZBGet is still working on it.
_FINISHING = frozenset(
    {
        "PP_QUEUED",
        "LOADING_PARS",
        "VERIFYING_SOURCES",
        "REPAIRING",
        "VERIFYING_REPAIRED",
        "RENAMING",
        "UNPACKING",
        "MOVING",
        "POST_UNPACK_RENAMING",
        "POST_DOWNLOAD_RENAMING",
        "EXECUTING_SCRIPT",
        "PP_FINISHED",
        # Its own scripts run first.
        "QS_QUEUED",
        "QS_EXECUTING",
    }
)


def _past_repair(group: Mapping[str, object]) -> bool:
    """Whether too much of a download is missing to repair it, which NZBGet pauses it for where its
    HealthCheck says so: it does not say why one is paused."""
    health, critical = group.get("Health"), _count(group.get("CriticalHealth"))
    return isinstance(health, int) and health < (
        _CRITICAL_UNKNOWN if critical >= 1000 else critical
    )


class NzbgetClient:
    def __init__(self, config: NzbgetConfig) -> None:
        self._http = SafeHTTPClient(config.url.rstrip("/"))
        self._auth = (config.username, config.password)
        self.queue_paused = False

    def call(
        self,
        method: str,
        params: list[object] | None = None,
        *,
        body: bytes | None = None,
        max_bytes: int = _MAX_BYTES,
        object_hook: Callable[[dict[str, object]], object] | None = None,
    ) -> object:
        """Call *method*, sending *body* as the request when given (already JSON) and
        otherwise *method* with *params*; *object_hook* is given each object of the reply
        as it is parsed."""
        try:
            if body is None:
                resp = self._http.post(
                    "/jsonrpc",
                    json={"method": method, "params": params or []},
                    auth=self._auth,
                    max_bytes=max_bytes,
                )
            else:
                resp = self._http.post(
                    "/jsonrpc",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    auth=self._auth,
                    max_bytes=max_bytes,
                )
        except SafeHTTPError as exc:
            # An error's text quotes the reply, which for the settings could hold passwords.
            said = exc.status_words if method in _SETTINGS_CALLS else exc
            failed = f"NZBGet call '{method}' failed: {said}"
            if exc.status_code in (401, 403):
                raise DownloadLoginError(failed) from exc
            if exc.status_code == 0 and exc.body_snippet == "refused by SSRF guard":
                what: Literal["name", "refused"] = (
                    "name" if why_no_answer(exc) == "name not found" else "refused"
                )
                raise DownloadAddressError(failed, what) from exc
            if _nothing_sent(exc):
                raise DownloadClientError(failed) from exc
            raise DownloadNoAnswerError(
                f"NZBGet call '{method}' may not have completed: {said}"
            ) from exc
        # The request has gone out: a reply we cannot read says nothing of what NZBGet did.
        try:
            if object_hook is None:
                data = resp.json()
            else:
                data = json.loads(resp.content, object_hook=object_hook)
        except ValueError as exc:
            raise DownloadNoAnswerError(
                f"NZBGet reply for '{method}' is not JSON, so the call may have completed"
            ) from exc
        if not isinstance(data, dict):
            raise DownloadNoAnswerError(
                f"NZBGet reply for '{method}' is not a JSON object, so the call may have completed"
            )
        if data.get("error"):
            said = f"NZBGet error for '{method}': {data['error']}"
            if "Access denied" in str(data["error"]):
                raise DownloadLoginError(said, add_only=True)
            raise DownloadClientError(said)
        return data.get("result")

    def call_list(
        self,
        method: str,
        params: list[object] | None = None,
        *,
        max_bytes: int = _MAX_BYTES,
        object_hook: Callable[[dict[str, object]], object] | None = None,
    ) -> list[dict[str, object]]:
        result = self.call(method, params, max_bytes=max_bytes, object_hook=object_hook)
        if not isinstance(result, list) or not all(isinstance(r, dict) for r in result):
            raise DownloadClientError(f"NZBGet reply for '{method}' is not a list of objects")
        return result

    def add_nzb(
        self, content: bytes, name: str, category: str, priority: int, tracking_id: str
    ) -> str:
        """Append the NZB. Never retry this blindly: DownloadNoAnswerError means it may have
        been added, so look for *tracking_id* in the queue and history first."""
        filename = name if name.lower().endswith(".nzb") else f"{name}.nzb"
        rest = [
            category,
            priority,
            False,  # AddToTop
            False,  # AddPaused
            "",  # DupeKey
            0,  # DupeScore
            "force",  # DupeMode: never judged a duplicate, which "all" is of the same content
            [["drone", tracking_id]],
        ]
        # The body is laid out as json.dumps would lay out {"method": "append", "params":
        # [filename, <base64>, *rest]}, with the base64 bytes joined in as they are rather
        # than copied through a str: an NZB can run to tens of megabytes. Base64 needs no
        # escaping in a JSON string.
        body = b"".join(
            (
                b'{"method": "append", "params": [',
                # As UTF-8: NZBGet keeps one byte of a "\u00e9".
                json.dumps(filename, ensure_ascii=False).encode(),
                b', "',
                base64.b64encode(content),
                b'", ',
                json.dumps(rest, ensure_ascii=False)[1:].encode(),
                b"}",
            )
        )
        result = self.call("append", body=body)
        if not isinstance(result, int) or isinstance(result, bool) or result <= 0:
            raise DownloadRefusedError("NZBGet refused the NZB")
        return str(result)

    def queue(self) -> list[DownloadJob]:
        status = self.call("status")
        globally_paused = isinstance(status, dict) and bool(status.get("DownloadPaused"))
        self.queue_paused = globally_paused
        jobs = []
        for g in self.call_list("listgroups"):
            total = _int64(g.get("FileSizeHi"), g.get("FileSizeLo"))
            remaining = _int64(g.get("RemainingSizeHi"), g.get("RemainingSizeLo"))
            paused = _int64(g.get("PausedSizeHi"), g.get("PausedSizeLo"))
            if remaining == paused and remaining != 0:
                job_status = JobStatus.PAUSED
                pars = _count(g.get("RemainingParCount"))
                if pars and pars == _count(g.get("RemainingFileCount")):
                    remaining = 0  # repair files it had no need of: the rest is all here
                elif _past_repair(g):
                    job_status = JobStatus.FAILED
            else:
                remaining -= paused
                idle = not g.get("ActiveDownloads") and remaining != 0
                job_status = JobStatus.QUEUED if idle else JobStatus.DOWNLOADING
            jobs.append(
                DownloadJob(
                    client_id=str(g.get("NZBID")),
                    tracking_id=_tracking_id(g),
                    name=str(g.get("NZBName", "")),
                    status=job_status,
                    category=str(g.get("Category", "")),
                    total_bytes=total,
                    remaining_bytes=remaining,
                    in_history=False,
                    client_paused=globally_paused,
                    finishing=g.get("Status") in _FINISHING,
                    message="deleted HEALTH" if job_status is JobStatus.FAILED else "",
                    nothing_downloaded=g.get("SuccessArticles") == 0,
                    articles_got=_count(g.get("SuccessArticles")),
                    articles_failed=_count(g.get("FailedArticles")),
                )
            )
        return jobs

    def history(self) -> list[DownloadJob]:
        jobs = []
        for h in self.call_list(
            "history", max_bytes=_MAX_HISTORY_BYTES, object_hook=_slim_history_entry
        ):
            delete_status = str(h.get("DeleteStatus") or "")
            if delete_status == "MANUAL" and h.get("MarkStatus") != "BAD":
                status, message, our_fault = JobStatus.DELETED, "deleted by hand", False
            else:
                status, message, our_fault = self._history_status(h, delete_status)
            jobs.append(
                DownloadJob(
                    client_id=str(h.get("NZBID", h.get("ID"))),
                    tracking_id=_tracking_id(h),
                    name=str(h.get("Name", "")),
                    status=status,
                    category=str(h.get("Category", "")),
                    total_bytes=_int64(h.get("FileSizeHi"), h.get("FileSizeLo")),
                    remaining_bytes=0,
                    in_history=True,
                    output_path=str(h.get("FinalDir") or h.get("DestDir") or "") or None,
                    dest_dir=str(h.get("DestDir") or "") or None,
                    message=message,
                    our_fault=our_fault,
                    duplicate=status is JobStatus.WARNING and delete_status in _DELETE_DUPLICATE,
                    unpacked=h.get("UnpackStatus") == "SUCCESS",
                    nothing_downloaded=h.get("SuccessArticles") == 0,
                    articles_got=_count(h.get("SuccessArticles")),
                    articles_failed=_count(h.get("FailedArticles")),
                    ended_at=_count(h.get("HistoryTime")),
                    # NZBGet's own rule for deleting DestDir with a history entry
                    # (HistoryCoordinator::HistoryDelete); any other entry goes alone.
                    removal_deletes_files=delete_status not in ("", "NONE")
                    or h.get("ParStatus") == "FAILURE"
                    or h.get("UnpackStatus") in ("FAILURE", "PASSWORD"),
                )
            )
        return jobs

    @staticmethod
    def _history_status(h: dict[str, object], delete_status: str) -> tuple[JobStatus, str, bool]:
        failed: list[str] = []
        warned: list[str] = []
        ours: list[str] = []

        def bad(field: str) -> bool:
            return h.get(field) not in _OK

        if h.get("MarkStatus") == "BAD":
            failed.append("marked bad")
        if bad("ParStatus"):
            failed.append(f"par {h.get('ParStatus')}")
        if h.get("UnpackStatus") == "SPACE":
            ours.append("disk full")
            warned.append("disk full")
        elif bad("UnpackStatus"):
            failed.append(f"unpack {h.get('UnpackStatus')}")
        if bad("MoveStatus"):
            warned.append(f"move {h.get('MoveStatus')}")
        if bad("ScriptStatus"):
            # A post-processing script is ours to fix: blaming the release would blocklist
            # one good release after another.
            ours.append(f"script {h.get('ScriptStatus')}")
            warned.append(f"script {h.get('ScriptStatus')}")
        if delete_status and delete_status not in _OK and delete_status != "MANUAL":
            (failed if delete_status in _DELETE_FAILED else warned).append(
                f"deleted {delete_status}"
            )
            if delete_status in _DELETE_DUPLICATE:
                ours.append(f"deleted {delete_status}")
        if failed:
            return JobStatus.FAILED, "; ".join(failed + warned), False
        if warned:
            return JobStatus.WARNING, "; ".join(warned), warned == ours
        return JobStatus.COMPLETED, "", False

    def remove(self, job: DownloadJob) -> None:
        """Delete the job from the queue or history. With a history entry NZBGet deletes the
        job's folder only when the job was deleted or its par-check or unpack failed (the
        job's ``removal_deletes_files``); a finished job's files are the caller's to remove."""
        command = "HistoryFinalDelete" if job.in_history else "GroupFinalDelete"
        if self.call("editqueue", [command, 0, "", [int(job.client_id)]]) is not True:
            raise DownloadNoMatchError(f"NZBGet did not run {command}")

    def resume(self, job: DownloadJob) -> None:
        self._edit_group(job, "GroupResume")

    def finish_again(self, job: DownloadJob) -> None:
        if self.call("editqueue", ["HistoryProcess", 0, "", [int(job.client_id)]]) is not True:
            raise DownloadNoMatchError("NZBGet did not run HistoryProcess")

    def _edit_group(self, job: DownloadJob, command: str) -> None:
        if job.in_history:
            raise DownloadClientError(f"NZBGet cannot {command} a job already in its history")
        if self.call("editqueue", [command, 0, "", [int(job.client_id)]]) is not True:
            raise DownloadNoMatchError(f"NZBGet did not run {command}")

    def version(self) -> str:
        result = self.call("version")
        if not isinstance(result, str):
            raise DownloadClientError("NZBGet reply for 'version' is not a string")
        return result

    def status(self) -> dict[str, object]:
        status = self.call("status")
        if not isinstance(status, dict):
            raise DownloadClientError("NZBGet reply for 'status' is not an object")
        return status

    def reply(self, method: str) -> bytes:
        """The reply to *method* byte for byte, for what decoding it would hide."""
        try:
            return self._http.post(
                "/jsonrpc", json={"method": method, "params": []}, auth=self._auth
            ).content
        except SafeHTTPError as exc:
            raise DownloadClientError(f"NZBGet call '{method}' failed") from exc

    def started_at(self) -> int:
        now, up = map(self.status().get, ("ServerTime", "UpTimeSec"))
        return now - up if isinstance(now, int) and isinstance(up, int) else 0

    def pauses(self) -> tuple[bool, bool]:
        """Whether all downloading is paused, and whether post-processing is."""
        status = self.status()
        return bool(status.get("DownloadPaused")), bool(status.get("PostPaused"))

    def downloads_paused(self) -> bool:
        return self.pauses()[0]

    def resume_all(self) -> None:
        """End the pause of all downloading, and any time it was to end by itself."""
        self.call("resumedownload")

    def _config(self) -> dict[str, str]:
        return {
            str(item["Name"]): str(item.get("Value", ""))
            for item in self.call_list("config")
            if "Name" in item
        }

    def settings(self) -> NzbgetSettings:
        """All that ``NzbgetSettings`` holds, from one read."""
        config = self._config()
        return NzbgetSettings(
            self._keep_history_days(config),
            tuple(self._categories(config)),
            "***" in config.values(),
            renames(config),
            has_news_server(config),
        )

    def categories(self) -> list[ClientCategory]:
        return self._categories(self._config())

    @staticmethod
    def _categories(config: dict[str, str]) -> list[ClientCategory]:
        # NZBGet reads categories up to the first number with no line at all, and takes one
        # without a name for no category.
        numbers = {int(m[1]) for name in config if (m := _CATEGORY_LINE.match(name))}
        found = []
        i = 0
        while (i := i + 1) in numbers:
            name = config.get(f"Category{i}.Name")
            if not name:
                continue
            dest = config.get(f"Category{i}.DestDir", "")
            if not dest.strip():
                dest = config.get("DestDir", "").replace("${MainDir}", config.get("MainDir", ""))
                if config.get("AppendCategoryDir", "yes") == "yes":
                    dest = f"{dest.rstrip('/')}/{name}"
            found.append(ClientCategory(name, dest))
        return found

    def inter_dir(self) -> str:
        config = self._config()
        return config.get("InterDir", "").replace("${MainDir}", config.get("MainDir", "")).strip()

    def inter_disk(self) -> tuple[int, int] | None:
        """NZBGet says so from 24.3 on."""
        status = self.call("status")
        if not isinstance(status, dict) or "TotalInterDiskSpaceLo" not in status:
            return None
        total = _int64(status.get("TotalInterDiskSpaceHi"), status["TotalInterDiskSpaceLo"])
        free = _int64(status.get("FreeInterDiskSpaceHi"), status.get("FreeInterDiskSpaceLo"))
        return (total, free) if total > 0 else None

    def spare_room(self) -> int | None:
        status, frees = self.status(), []
        for disk in ("", "Inter"):
            free, total = (
                _int64(
                    status.get(f"{what}{disk}DiskSpaceHi"), status.get(f"{what}{disk}DiskSpaceLo")
                )
                for what in ("Free", "Total")
            )
            # A disk it cannot read has no size; one too old to give sizes gives none at all.
            if free or total:
                frees.append(free)
        try:
            keeps = int(self._config().get("DiskSpace", "0"))
        except ValueError as exc:
            raise DownloadClientError("NZBGet DiskSpace is not a number") from exc
        return min(frees) - keeps * 1024**2 if frees else None

    def paused_for_room(self, since: float) -> bool:
        since = _by_its_clock(self.status(), since)
        return any(
            _count(entry.get("Time")) >= int(since)
            and _PAUSED_FOR_ROOM.fullmatch(str(entry.get("Text"))) is not None
            for entry in self.call_list("log", [0, _LOG_ENTRIES])
        )

    def is_free(self, since: float) -> bool:
        status = self.status()
        if status.get("DownloadPaused") or status.get("QuotaReached") or status.get("PostJobCount"):
            return False
        listed = status.get("NewsServers")
        # None of them switched on is as much as all of them over their quota.
        if (
            isinstance(listed, list)
            and listed
            and all(server.get("QuotaReached") for server in listed if server.get("Active"))
        ):
            return False
        return not self.news_server_fails(since)

    def propagation_delay(self) -> float:
        try:
            return int(self._config()["PropagationDelay"]) * 60.0
        except (KeyError, ValueError) as exc:
            raise DownloadClientError("NZBGet PropagationDelay is not a number") from exc

    def news_server_fails(self, since: float) -> bool:
        status = self.status()
        if status.get("DownloadPaused") or status.get("QuotaReached"):
            return False
        since = _by_its_clock(status, since)
        return any(
            _count(entry.get("Time")) >= since
            and (said := _SERVER_FAILS.get(str(entry.get("Kind")))) is not None
            and said.search(str(entry.get("Text"))) is not None
            for entry in self.call_list("log", [0, _LOG_ENTRIES])
        )

    def renamed_alike(self, job: DownloadJob) -> int | None:
        if not job.client_id.isdecimal():
            return None  # found on disk
        given: dict[str, set[str]] = {}
        looked = False
        for entry in self.call_list("loadlog", [int(job.client_id), 0, _JOB_LOG_ENTRIES]):
            text = str(entry.get("Text"))
            renamed = next((m for told in _RENAMED if (m := told.fullmatch(text))), None)
            looked = looked or renamed is not None or _NOT_RENAMED.match(text) is not None
            if renamed and os.path.splitext(renamed["new"])[1].lower() in _VIDEOS:
                given.setdefault(renamed["new"], set()).add(renamed["old"])
        most = max(map(len, given.values()), default=0)
        return most if most > 1 else 0 if looked else None

    def keep_history_days(self) -> int:
        return self._keep_history_days(self._config())

    @staticmethod
    def _keep_history_days(config: dict[str, str]) -> int:
        try:
            return int(config.get("KeepHistory", _DEFAULT_KEEP_HISTORY_DAYS))
        except ValueError as exc:
            raise DownloadClientError("NZBGet KeepHistory is not a number") from exc

    def test(self, category: str | None = None) -> None:
        """Raise when the client cannot be used: too old, keeping no history (finished jobs
        would vanish before they are imported), or lacking *category* when one is given."""
        version = self.version()
        try:
            major = int(version.split("-")[0].split(".")[0])
        except ValueError as exc:
            raise DownloadClientError(f"NZBGet version '{version}' is not readable") from exc
        if major < _MIN_MAJOR_VERSION:
            raise DownloadClientError(f"NZBGet {version} is too old, need {_MIN_MAJOR_VERSION}+")
        config = self._config()
        if (
            category
            and category.strip()
            and category_folder(self._categories(config), category) is None
        ):
            raise DownloadClientError(
                f"NZBGet has no category '{category}'; create it in NZBGet first"
            )
        if self._keep_history_days(config) == 0:
            raise DownloadClientError(
                "NZBGet KeepHistory is 0, so finished downloads vanish before they can be imported"
            )
