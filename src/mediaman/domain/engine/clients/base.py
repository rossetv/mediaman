"""What the engine needs from a download client, and the jobs it reads back."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class DownloadClientError(Exception):
    """The client could not be reached, answered badly, or refused a request."""


class DownloadRefusedError(DownloadClientError):
    """The client was reachable but would not take the download."""


class JobStatus(StrEnum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    WARNING = "warning"
    FAILED = "failed"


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
    #: Why a job failed or warned. Empty when it did not.
    message: str = ""
    #: A warning caused by our side (a full disk), not by the release, so the release
    #: must not be blamed or blocklisted for it.
    our_fault: bool = False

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


class DownloadClient(Protocol):
    def add_nzb(
        self, content: bytes, name: str, category: str, priority: int, tracking_id: str
    ) -> str:
        """Hand an NZB to the client; return its job id. Raises DownloadRefusedError."""
        ...

    def queue(self) -> list[DownloadJob]: ...

    def history(self) -> list[DownloadJob]: ...

    def remove(self, job: DownloadJob, delete_files: bool) -> None: ...

    def version(self) -> str: ...

    def categories(self) -> list[ClientCategory]: ...

    def keep_history_days(self) -> int: ...

    def test(self) -> None:
        """Raise DownloadClientError when the client cannot be used."""
        ...
