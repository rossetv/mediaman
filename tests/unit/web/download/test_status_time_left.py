"""The time left a title's sheet shows of a running download is NZBGet's, as the downloads strip
says it; Radarr's or Sonarr's own figure stands only where NZBGet does not hold the download."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

from mediaman.core.format import time_left
from mediaman.services.downloads.download_format import eta_minutes
from mediaman.services.infra import ConfigDecryptError
from mediaman.web.routes.download.status import _radarr_status, _sonarr_status

_PATH = "mediaman.web.routes.download.status"
_REMAIN_MB = 600
_RATE = 1024 * 1024  # 10 minutes of 600 MB at 1 MB/s
_NZBGET_SAYS = time_left(eta_minutes(_REMAIN_MB, _RATE))


def _radarr_queue(download_id: str = "abc") -> list[dict]:
    return [
        {
            "movie": {"tmdbId": 42, "title": "Dune"},
            "size": 1000,
            "sizeleft": 500,
            "status": "downloading",
            "trackedDownloadState": "downloading",
            "trackedDownloadStatus": "ok",
            "timeleft": "05:00:00",
            "downloadId": download_id,
        }
    ]


def _sonarr_queue() -> list[dict]:
    return [
        {
            "series": {"id": 7, "title": "Alone", "tmdbId": 42},
            "episode": {"seasonNumber": 1, "episodeNumber": 1},
            "size": 1000,
            "sizeleft": 500,
            "status": "downloading",
            "trackedDownloadState": "downloading",
            "trackedDownloadStatus": "ok",
            "timeleft": "05:00:00",
            "downloadId": "ABC",
        }
    ]


def _nzbget(nzb_id_param: str = "abc") -> MagicMock:
    client = MagicMock()
    client.get_status.return_value = {"DownloadRate": _RATE}
    client.get_queue.return_value = [
        {
            "NZBID": 1,
            "NZBName": "Dune.2021.1080p",
            "Status": "DOWNLOADING",
            "FileSizeMB": 1000,
            "RemainingSizeMB": _REMAIN_MB,
            "Parameters": [{"Name": "drone", "Value": nzb_id_param}],
        }
    ]
    return client


def _radarr(queue: list[dict]) -> MagicMock:
    client = MagicMock()
    client.get_movie_by_tmdb.return_value = {"id": 1, "title": "Dune"}
    client.get_queue.return_value = queue
    return client


def _sonarr(queue: list[dict]) -> MagicMock:
    client = MagicMock()
    client.get_queue.return_value = queue
    return client


def test_radarr_sheet_shows_nzbget_time_left(conn, secret_key):
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(_radarr_queue())),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=_nzbget()),
    ):
        item = _radarr_status(conn, secret_key, 42)
    assert item["eta"] == _NZBGET_SAYS != time_left(300)
    assert item["minutes_left"] == 10


def test_radarr_sheet_falls_back_to_radarr_when_nzbget_lacks_it(conn, secret_key):
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(_radarr_queue("other"))),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=_nzbget("abc")),
    ):
        item = _radarr_status(conn, secret_key, 42)
    assert item["eta"] == time_left(300)


def test_radarr_sheet_falls_back_when_nzbget_is_not_set_up(conn, secret_key):
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(_radarr_queue())),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=None),
    ):
        item = _radarr_status(conn, secret_key, 42)
    assert item["eta"] == time_left(300)


def test_sonarr_sheet_shows_nzbget_time_left(conn, secret_key):
    with (
        patch(f"{_PATH}.build_sonarr_from_db", return_value=_sonarr(_sonarr_queue())),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=_nzbget()),
    ):
        item = _sonarr_status(conn, secret_key, 42)
    assert item["eta"] == _NZBGET_SAYS
    assert item["minutes_left"] == 10


def _status_with(client_or_exc, conn, secret_key):
    nzb = patch(f"{_PATH}.build_nzbget_from_db")
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(_radarr_queue())),
        nzb as build,
    ):
        if isinstance(client_or_exc, BaseException):
            build.side_effect = client_or_exc
        else:
            build.return_value = client_or_exc
        return _radarr_status(conn, secret_key, 42), build


def test_an_unreadable_nzbget_leaves_radarrs_time_left(conn, secret_key):
    broken = _nzbget()
    broken.get_queue.side_effect = requests.ConnectionError("down")
    item, _ = _status_with(broken, conn, secret_key)
    assert item["eta"] == time_left(300)


def test_an_unreadable_nzbget_password_leaves_radarrs_time_left(conn, secret_key):
    item, _ = _status_with(
        ConfigDecryptError("nzbget_password", ValueError("bad")), conn, secret_key
    )
    assert item["eta"] == time_left(300)


def test_nzbget_is_asked_with_a_short_timeout(conn, secret_key):
    _, build = _status_with(_nzbget(), conn, secret_key)
    assert build.call_args.kwargs["timeout"] == (2, 3)


def test_a_download_is_found_by_nzbgets_own_id(conn, secret_key):
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(_radarr_queue("1"))),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=_nzbget("unrelated")),
    ):
        item = _radarr_status(conn, secret_key, 42)
    assert item["eta"] == _NZBGET_SAYS


def test_a_queued_item_has_no_time_left(conn, secret_key):
    waiting = _nzbget()
    waiting.get_queue.return_value[0]["Status"] = "QUEUED"
    queue = _radarr_queue()
    queue[0]["status"] = "queued"
    queue[0]["trackedDownloadState"] = "queued"
    with (
        patch(f"{_PATH}.build_radarr_from_db", return_value=_radarr(queue)),
        patch(f"{_PATH}.build_nzbget_from_db", return_value=waiting),
    ):
        item = _radarr_status(conn, secret_key, 42)
    assert item["minutes_left"] is None
    assert item["eta"] == ""
