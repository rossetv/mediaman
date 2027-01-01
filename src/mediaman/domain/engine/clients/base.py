"""What the engine needs from a download client, and the jobs it reads back."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol


class DownloadClientError(Exception):
    """The client could not be reached, answered badly, or refused a request."""


class DownloadNoAnswerError(DownloadClientError):
    """The request may have reached the client but no usable answer came back (a read
    timeout, a dropped connection, a proxy's 502 or 504). An add may have succeeded: check
    the queue for the tracking id before trying again. Only a failure known to come before
    anything was sent (a refused or timed-out connect, an egress refusal, a rejected login)
    is a plain DownloadClientError."""


class DownloadSlowError(DownloadClientError):
    """The client was not waited for any longer; it may still do what it was asked."""


class DownloadLoginError(DownloadClientError):
    """The client turned the login away: its name or password, or, with *add_only*, what a
    login that may only add downloads is allowed to do."""

    def __init__(self, message: str, *, add_only: bool = False) -> None:
        super().__init__(message)
        self.add_only = add_only


class DownloadAddressError(DownloadClientError):
    """Nothing was sent: there is no host of that name (*what* is ``name``), or it is one that
    may not be connected to (``refused``)."""

    def __init__(self, message: str, what: Literal["name", "refused"]) -> None:
        super().__init__(message)
        self.what = what


class DownloadNoMatchError(DownloadClientError):
    """The client ran the call but it matched nothing to act on."""


class DownloadRefusedError(DownloadClientError):
    """The client was reachable but would not take the download."""


class JobStatus(StrEnum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    WARNING = "warning"
    FAILED = "failed"
    #: Deleted by hand in the client: the only proof that a person took the download away.
    DELETED = "deleted"


#: How a job's message says that articles of it are gone and it was not repaired.
LACKS_ARTICLES = "health FAILURE"


@dataclass(frozen=True)
class DownloadJob:
    """One download as the client reports it, in its queue or its history."""

    client_id: str
    #: The id given at add time, read back so a job maps to the request that made it.
    #: None for a job someone else added.
    tracking_id: str | None
    name: str
    status: JobStatus
    category: str
    total_bytes: int
    remaining_bytes: int
    in_history: bool
    #: Where the client left the files, as the client sees the path. History only.
    output_path: str | None = None
    #: The folder of the job's own that the client deletes with its history entry, where
    #: ``removal_deletes_files``; ``output_path`` may be another. History only.
    dest_dir: str | None = None
    #: Why a job failed or warned. Empty when it did not.
    message: str = ""
    #: The whole client is paused, so the job does not move whatever its own status says.
    #: Queue only.
    client_paused: bool = False
    #: Downloaded, and being checked, repaired or unpacked. Queue only.
    finishing: bool = False
    #: Which part of that it is at, and how far in percent; "" and None where not known. Queue only.
    step: str = ""
    step_percent: int | None = None
    #: Removing the job makes the client delete the folder it wrote the job into, files and
    #: all. History only.
    removal_deletes_files: bool = False
    #: The client unpacked the job's archives. False too where it is not known. History only.
    unpacked: bool = False
    #: Not one of the job's articles was downloaded. False too where it is not known.
    nothing_downloaded: bool = False
    #: The client turned the job away as one it has or had already. History only.
    duplicate: bool = False
    #: When the client was done with it, by the client's clock; 0 where it is not known. History only.
    ended_at: int = 0
    #: How many of the job's articles were downloaded so far, and how many could not be.
    articles_got: int = 0
    articles_failed: int = 0

    @property
    def only_repair_left(self) -> bool:
        """Whether all of a queued job is here but the repair files it had no need of, and the
        client has not begun to unpack it: for a moment in any download."""
        return self.status is JobStatus.PAUSED and not (self.remaining_bytes or self.finishing)

    @property
    def progress(self) -> float:
        """Fraction done, 0.0 to 1.0."""
        if self.total_bytes <= 0:
            return 1.0 if self.in_history else 0.0
        done = self.total_bytes - self.remaining_bytes
        return min(max(done / self.total_bytes, 0.0), 1.0)


@dataclass(frozen=True)
class ClientCategory:
    name: str
    #: The client's output folder for the category, as the client sees it.
    dest_dir: str


def same_category(one: str, other: str) -> bool:
    """Whether two names are of one category: the client does not mind capital letters in them."""
    return one.lower() == other.lower()


def category_folder(categories: Iterable[ClientCategory], name: str) -> str | None:
    """The client's folder for the category *name*, as it sees it; None where it has none."""
    return next((c.dest_dir for c in categories if same_category(c.name, name)), None)


class DownloadClient(Protocol):
    #: Whether the whole client was paused as ``queue`` last read it, which no job of an empty queue
    #: can say.
    queue_paused: bool

    def add_nzb(
        self, content: bytes, name: str, category: str, priority: int, tracking_id: str
    ) -> str:
        """Hand an NZB to the client; return its job id. Raises DownloadRefusedError.

        Raises DownloadNoAnswerError for any failure that is not known to have come before
        anything was sent; the caller must never blindly retry an add, but look for
        *tracking_id* in the queue and history first. A plain DownloadClientError means
        nothing was sent: the connection was refused or timed out, egress was refused, or
        the login was rejected.
        """
        ...

    def queue(self) -> list[DownloadJob]: ...

    def history(self) -> list[DownloadJob]: ...

    def remove(self, job: DownloadJob) -> None:
        """Delete the job from the client's queue or history.

        The client deletes the job's files only where the job's ``removal_deletes_files``
        says so; otherwise files on disk are the caller's to remove.
        """
        ...

    def discard(self, job: DownloadJob) -> None:
        """Delete a finished job with its files, where they are in the client's folder for downloads
        on their way and ``remove`` would leave them there. Only for a folder that is surely the
        job's own."""
        ...

    def resume(self, job: DownloadJob) -> None:
        """Let a paused job download again. Raises DownloadClientError when the client cannot be
        reached or does not run the call, and for a job already in its history."""
        ...

    def started_at(self) -> int:
        """When the client itself last started, by its own clock; 0 where it does not say. Raises
        DownloadClientError."""
        ...

    def finish_again(self, job: DownloadJob) -> None:
        """Unpack and move a job of the history once more, as one that had no room for it.
        Raises DownloadClientError when the client cannot be reached or does not do it."""
        ...

    def version(self) -> str: ...

    def downloads_paused(self) -> bool:
        """Whether the whole client is paused, so nothing downloads whatever each job's own
        status says. Raises DownloadClientError when the client cannot be reached."""
        ...

    def resume_all(self) -> None:
        """End the pause of the whole client. Raises DownloadClientError."""
        ...

    def spare_room(self) -> int | None:
        """The bytes free on the fuller of the client's own disks beyond what it keeps free, below
        which it pauses itself; None when it does not say. Raises DownloadClientError."""
        ...

    def paused_for_room(self, since: float) -> bool:
        """Whether the client says it paused itself, for want of room or as it could not write,
        since *since* (a time stamp). Raises DownloadClientError."""
        ...

    def categories(self) -> list[ClientCategory]: ...

    def keep_history_days(self) -> int: ...

    def inter_dir(self) -> str:
        """Where the client writes a download until it has finished, as the client sees
        it; empty when it writes straight into the category's folder, so that a folder
        there may still be being written."""
        ...

    def inter_disk(self) -> tuple[int, int] | None:
        """The size of the disk ``inter_dir`` is on and what is free there, as the client reads
        them; None when it does not say. Raises DownloadClientError when it cannot be reached."""
        ...

    def news_server_fails(self, since: float) -> bool:
        """Whether the client has failed to connect to a news server, or was refused by one,
        since *since* (a time stamp), and is neither paused nor over its quota. Raises
        DownloadClientError."""
        ...

    def is_free(self, since: float) -> bool:
        """Whether the client could download now for all it says: it is not paused or over a quota,
        does not work on what it downloaded, has a news server switched on, and none failed since
        *since* (a time stamp). Raises DownloadClientError."""
        ...

    def propagation_delay(self) -> float:
        """For how many seconds after it was posted the client holds a download back. Raises
        DownloadClientError where it cannot be told."""
        ...

    def renamed_alike(self, job: DownloadJob) -> int | None:
        """How many videos of the finished *job* the client itself renamed to one and the same
        name, each over the one before; 0 when it did not, None when its log of the job says
        nothing of names. Raises DownloadClientError."""
        ...
