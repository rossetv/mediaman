from __future__ import annotations

import base64
import json
import socket
import time

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from mediaman.domain.engine.clients.base import (
    DownloadAddressError,
    DownloadClientError,
    DownloadJob,
    DownloadLoginError,
    DownloadNoAnswerError,
    DownloadNoMatchError,
    DownloadRefusedError,
    JobStatus,
)
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig, has_news_server
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.http.client import _core as http_core


class FakeNzbget:
    """Answers JSON-RPC by method name and records each call."""

    def __init__(self, fake_http, fake_response):
        self.results: dict[str, object] = {}
        self.calls: list[tuple[str, list, dict]] = []
        self._resp = fake_response

        def handler(method, url, **kwargs):
            body = kwargs["json"] if kwargs.get("json") is not None else json.loads(kwargs["data"])
            self.calls.append((body["method"], body["params"], kwargs))
            return self._resp(json_data={"result": self.results[body["method"]]})

        fake_http.handler(handler)

    def params(self, method):
        return next(p for m, p, _ in self.calls if m == method)


@pytest.fixture
def rpc(fake_http, fake_response):
    return FakeNzbget(fake_http, fake_response)


@pytest.fixture
def client():
    return NzbgetClient(NzbgetConfig("http://nzbget.example.invalid:6789", "user", "pw"))


def hist(**over):
    base = {
        "NZBID": 7,
        "Name": "Show.S01E01",
        "Category": "tv",
        "FileSizeLo": 1000,
        "FileSizeHi": 0,
        "ParStatus": "SUCCESS",
        "UnpackStatus": "SUCCESS",
        "MoveStatus": "SUCCESS",
        "ScriptStatus": "NONE",
        "DeleteStatus": "NONE",
        "MarkStatus": "NONE",
        "DestDir": "/dl/intermediate/Show",
        "FinalDir": "",
        "Parameters": [],
    }
    return base | over


def one_history(client, rpc, **over):
    rpc.results["history"] = [hist(**over)]
    return client.history()[0]


class TestAdd:
    def test_sends_base64_nzb_with_category_priority_and_tracking_parameter(self, client, rpc):
        rpc.results["version"] = "21.1"
        rpc.results["append"] = 42
        job_id = client.add_nzb(b"<nzb/>", "My Show", "tv", 50, "abc123")
        assert job_id == "42"
        p = rpc.params("append")
        assert p[0] == "My Show.nzb"
        assert base64.b64decode(p[1]) == b"<nzb/>"
        assert p[2:4] == ["tv", 50]
        assert p[8] == "force"
        assert p[9] == [["drone", "abc123"]]

    def test_the_body_sent_is_the_whole_call_as_json_in_utf_8(self, client, rpc):
        rpc.results["append"] = 42
        nzb = b"<nzb>" + bytes(range(256)) * 40 + b"</nzb>"
        client.add_nzb(nzb, 'Show "Ü" \\ Part', "tv", 50, "abc123")
        _, params, sent = rpc.calls[-1]
        assert (
            sent["data"]
            == json.dumps({"method": "append", "params": params}, ensure_ascii=False).encode()
        )
        assert sent["headers"]["Content-Type"] == "application/json"

    @pytest.mark.parametrize("result", [0, -1, True, "7", None])
    def test_a_non_positive_or_non_integer_result_is_a_refusal(self, client, rpc, result):
        rpc.results["append"] = result
        with pytest.raises(DownloadRefusedError):
            client.add_nzb(b"x", "n", "tv", 0, "t")


def test_the_password_is_not_in_the_config_repr():
    assert "hunter2" not in repr(NzbgetConfig("http://nzbget.example.invalid", "user", "hunter2"))


class TestAddNoAnswer:
    def _fail_with(self, client, fake_http, exc=None, response=None):
        def handler(method, url, **kwargs):
            if exc is not None:
                raise exc
            return response

        fake_http.handler(handler)
        with pytest.raises(DownloadClientError) as raised:
            client.add_nzb(b"x", "n", "tv", 0, "t")
        return raised.value

    @pytest.mark.parametrize(
        "exc",
        [
            requests.ReadTimeout("slow"),
            requests.ConnectionError("reset by peer"),
            requests.exceptions.ChunkedEncodingError("cut off"),
        ],
        ids=["read-timeout", "dropped-connection", "chunked-encoding"],
    )
    def test_a_failure_after_sending_may_have_been_added(self, client, fake_http, exc):
        assert isinstance(self._fail_with(client, fake_http, exc), DownloadNoAnswerError)

    def test_a_body_cut_off_while_reading_may_have_been_added(
        self, client, fake_http, fake_response
    ):
        def broken(chunk_size=65536):
            raise requests.exceptions.ChunkedEncodingError("cut off")
            yield b""  # pragma: no cover

        resp = fake_response(status=200)
        resp.iter_content = broken
        err = self._fail_with(client, fake_http, response=resp)
        assert isinstance(err, DownloadNoAnswerError)

    @pytest.mark.parametrize("status", [500, 502, 504])
    def test_a_server_or_proxy_error_may_have_been_added(
        self, client, fake_http, fake_response, status
    ):
        err = self._fail_with(client, fake_http, response=fake_response(status=status))
        assert isinstance(err, DownloadNoAnswerError)

    def test_a_refused_connection_was_never_sent(self, client, fake_http):
        refused = requests.ConnectionError(
            MaxRetryError(None, "/jsonrpc", reason=NewConnectionError(None, "refused"))
        )
        err = self._fail_with(client, fake_http, refused)
        assert not isinstance(err, DownloadNoAnswerError)

    def test_a_connect_timeout_was_never_sent(self, client, fake_http):
        err = self._fail_with(client, fake_http, requests.ConnectTimeout("no route"))
        assert not isinstance(err, DownloadNoAnswerError)

    @pytest.mark.parametrize("body", ["<html>proxy page</html>", "", "[1, 2]", "42"])
    def test_a_200_reply_that_is_not_a_json_object_may_have_been_added(
        self, client, fake_http, fake_response, body
    ):
        err = self._fail_with(client, fake_http, response=fake_response(text=body))
        assert isinstance(err, DownloadNoAnswerError)

    def test_an_error_object_in_a_well_formed_reply_is_a_plain_error(
        self, client, fake_http, fake_response
    ):
        reply = fake_response(json_data={"error": {"message": "denied"}})
        err = self._fail_with(client, fake_http, response=reply)
        assert not isinstance(err, DownloadNoAnswerError)

    @pytest.mark.parametrize("status", [401, 403])
    def test_a_refused_login_was_never_added(self, client, fake_http, fake_response, status):
        err = self._fail_with(client, fake_http, response=fake_response(status=status))
        assert not isinstance(err, DownloadNoAnswerError)

    def test_an_egress_refusal_was_never_sent(self, client, fake_http, monkeypatch):
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda *a, **k: (False, None, None)
        )
        err = self._fail_with(client, fake_http, requests.ReadTimeout("not reached"))
        assert not isinstance(err, DownloadNoAnswerError)


class TestQueue:
    def group(self, **over):
        return {
            "NZBID": 3,
            "NZBName": "Show.S01E02",
            "Category": "tv",
            "FileSizeLo": 0,
            "FileSizeHi": 1,
            "RemainingSizeLo": 0,
            "RemainingSizeHi": 1,
            "PausedSizeLo": 0,
            "PausedSizeHi": 0,
            "ActiveDownloads": 2,
            "Parameters": [{"Name": "drone", "Value": "tid9"}],
        } | over

    def test_active_group_reports_sizes_over_32_bits_and_tracking_id(self, client, rpc):
        rpc.results["status"] = {"DownloadPaused": False}
        rpc.results["listgroups"] = [self.group(RemainingSizeHi=0, RemainingSizeLo=2**31)]
        (job,) = client.queue()
        assert job.status is JobStatus.DOWNLOADING
        assert job.total_bytes == 2**32
        assert job.remaining_bytes == 2**31
        assert job.progress == 0.5
        assert job.tracking_id == "tid9"
        assert job.client_id == "3"
        assert not job.in_history

    def test_paused_bytes_are_not_counted_as_remaining(self, client, rpc):
        rpc.results["status"] = {"DownloadPaused": False}
        rpc.results["listgroups"] = [
            self.group(FileSizeHi=0, FileSizeLo=100, RemainingSizeHi=0, RemainingSizeLo=100)
            | {"PausedSizeLo": 40}
        ]
        (job,) = client.queue()
        assert job.status is JobStatus.DOWNLOADING
        assert job.remaining_bytes == 60

    def test_group_without_active_downloads_is_queued(self, client, rpc):
        rpc.results["status"] = {"DownloadPaused": False}
        rpc.results["listgroups"] = [self.group(ActiveDownloads=0)]
        assert client.queue()[0].status is JobStatus.QUEUED

    def test_a_fully_paused_group_is_paused(self, client, rpc):
        rpc.results["listgroups"] = [self.group(PausedSizeHi=1)]
        rpc.results["status"] = {"DownloadPaused": False}
        (job,) = client.queue()
        assert job.status is JobStatus.PAUSED and not job.client_paused

    @pytest.mark.parametrize(("files", "left"), [(2, 0), (3, 2**32)])
    def test_a_group_with_only_spare_repair_files_paused_has_nothing_left_to_fetch(
        self, client, rpc, files, left
    ):
        rpc.results["listgroups"] = [
            self.group(PausedSizeHi=1, RemainingFileCount=files, RemainingParCount=2)
        ]
        rpc.results["status"] = {"DownloadPaused": False}
        (job,) = client.queue()
        assert (job.status, job.remaining_bytes) == (JobStatus.PAUSED, left)

    @pytest.mark.parametrize(
        ("health", "critical", "status"),
        [
            (849, 1000, JobStatus.FAILED),
            # With no repair files known, NZBGet gives a download up only below 850.
            (990, 1000, JobStatus.PAUSED),
            (899, 900, JobStatus.FAILED),
            (900, 900, JobStatus.PAUSED),
        ],
    )
    def test_a_paused_group_with_too_much_missing_has_failed(
        self, client, rpc, health, critical, status
    ):
        rpc.results["status"] = {"DownloadPaused": False}
        paused = self.group(PausedSizeHi=1, Health=health, CriticalHealth=critical)
        rpc.results["listgroups"] = [paused, self.group(Health=1, CriticalHealth=900)]
        assert [j.status for j in client.queue()] == [status, JobStatus.DOWNLOADING]

    def test_a_global_pause_keeps_each_groups_own_status_and_marks_the_client_paused(
        self, client, rpc
    ):
        rpc.results["listgroups"] = [self.group()]
        rpc.results["status"] = {"DownloadPaused": True}
        (job,) = client.queue()
        assert job.status is JobStatus.DOWNLOADING and job.client_paused

    def test_job_added_elsewhere_has_no_tracking_id(self, client, rpc):
        rpc.results["status"] = {"DownloadPaused": False}
        rpc.results["listgroups"] = [self.group(Parameters=[])]
        assert client.queue()[0].tracking_id is None


class TestHistory:
    def test_clean_item_completes_with_final_dir_preferred(self, client, rpc):
        job = one_history(
            client,
            rpc,
            FinalDir="/dl/completed/Show",
            Parameters=[{"Name": "drone", "Value": "tid"}],
        )
        assert job.status is JobStatus.COMPLETED
        assert job.output_path == "/dl/completed/Show"
        assert job.tracking_id == "tid"
        assert job.in_history

    @pytest.mark.parametrize(
        ("final", "files"),
        [("/dl/completed/Show", "/dl/completed/Show"), ("", "/dl/intermediate/Show.#7")],
        ids=["moved", "no final dir"],
    )
    def test_the_jobs_own_folder_is_told_apart_from_where_the_files_are(
        self, client, rpc, final, files
    ):
        job = one_history(client, rpc, DestDir="/dl/intermediate/Show.#7", FinalDir=final)
        assert (job.output_path, job.dest_dir) == (files, "/dl/intermediate/Show.#7")

    def test_dest_dir_used_when_no_final_dir(self, client, rpc):
        assert one_history(client, rpc).output_path == "/dl/intermediate/Show"

    @pytest.mark.parametrize("field", ["ParStatus", "UnpackStatus"])
    def test_failed_par_or_unpack_fails_the_job(self, client, rpc, field):
        job = one_history(client, rpc, **{field: "FAILURE"})
        assert job.status is JobStatus.FAILED

    @pytest.mark.parametrize(
        ("over", "deletes"),
        [
            ({"ParStatus": "FAILURE"}, True),
            ({"UnpackStatus": "FAILURE"}, True),
            ({"UnpackStatus": "PASSWORD"}, True),
            ({"DeleteStatus": "HEALTH"}, True),
            ({}, False),
            ({"DeleteStatus": ""}, False),
            ({"MarkStatus": "BAD"}, False),
            ({"ParStatus": "MANUAL"}, False),
            ({"UnpackStatus": "SPACE"}, False),
        ],
    )
    def test_a_job_says_whether_nzbget_deletes_its_files_with_its_entry(
        self, client, rpc, over, deletes
    ):
        assert one_history(client, rpc, **over).removal_deletes_files is deletes

    @pytest.mark.parametrize(("status", "unpacked"), [("SUCCESS", True), ("NONE", False)])
    def test_a_job_says_whether_nzbget_unpacked_it(self, client, rpc, status, unpacked):
        assert one_history(client, rpc, UnpackStatus=status).unpacked is unpacked

    def test_a_failed_post_processing_script_is_a_warning(self, client, rpc):
        job = one_history(client, rpc, ScriptStatus="FAILURE")
        assert job.status is JobStatus.WARNING

    def test_a_failed_script_does_not_excuse_a_failed_par(self, client, rpc):
        job = one_history(client, rpc, ParStatus="FAILURE", ScriptStatus="FAILURE")
        assert job.status is JobStatus.FAILED

    def test_unpack_space_is_a_warning(self, client, rpc):
        job = one_history(client, rpc, UnpackStatus="SPACE")
        assert job.status is JobStatus.WARNING
        assert "disk full" in job.message

    def test_failed_par_is_not_softened_by_a_move_warning(self, client, rpc):
        job = one_history(client, rpc, ParStatus="FAILURE", MoveStatus="FAILURE")
        assert job.status is JobStatus.FAILED

    def test_space_does_not_excuse_a_failed_par(self, client, rpc):
        job = one_history(client, rpc, ParStatus="FAILURE", UnpackStatus="SPACE")
        assert job.status is JobStatus.FAILED

    @pytest.mark.parametrize("delete_status", ["NONE", "", "MANUAL"])
    def test_marked_bad_fails_the_job_whatever_the_delete_status(self, client, rpc, delete_status):
        job = one_history(client, rpc, MarkStatus="BAD", DeleteStatus=delete_status)
        assert job.status is JobStatus.FAILED
        assert "marked bad" in job.message

    def test_move_failure_is_a_warning(self, client, rpc):
        job = one_history(client, rpc, MoveStatus="FAILURE")
        assert job.status is JobStatus.WARNING

    @pytest.mark.parametrize(
        ("said", "status", "message"),
        [
            # A lack of articles alone: no part of the job failed, and NZBGet moves it nowhere.
            ({"Status": "FAILURE/HEALTH"}, JobStatus.FAILED, "health FAILURE"),
            ({"Status": "WARNING/HEALTH"}, JobStatus.FAILED, "health FAILURE"),
            (
                {"Status": "FAILURE/HEALTH", "ScriptStatus": "FAILURE"},
                JobStatus.FAILED,
                "health FAILURE; script FAILURE",
            ),
            (
                {"Status": "FAILURE/HEALTH", "DeleteStatus": "HEALTH"},
                JobStatus.FAILED,
                "deleted HEALTH",
            ),
            # What a part of it says of the disk is no fault of the release.
            (
                {"Status": "FAILURE/MOVE", "MoveStatus": "FAILURE"},
                JobStatus.WARNING,
                "move FAILURE",
            ),
            ({"Status": "SUCCESS/HEALTH"}, JobStatus.COMPLETED, ""),
            ({"Status": "SUCCESS/GOOD"}, JobStatus.COMPLETED, ""),
            ({}, JobStatus.COMPLETED, ""),
        ],
    )
    def test_nzbgets_own_word_on_the_whole_job_counts_where_no_part_of_it_failed(
        self, client, rpc, said, status, message
    ):
        parts = {"ParStatus": "NONE", "UnpackStatus": "NONE", "MoveStatus": "NONE"}
        job = one_history(client, rpc, **{**parts, **said})
        assert (job.status, job.message) == (status, message)

    def test_a_history_past_the_cap_of_other_replies_is_still_read(self, client, rpc):
        stats = [{"ServerID": i, "SuccessArticles": 1000, "FailedArticles": 0} for i in range(40)]
        entry = hist(ServerStats=stats, ScriptStatuses=[{"Name": "x.py", "Status": "SUCCESS"}])
        count = 17 * 1024 * 1024 // len(json.dumps(entry)) + 1
        rpc.results["history"] = [entry | {"NZBID": i} for i in range(count)]
        jobs = client.history()
        assert len(jobs) == count
        assert jobs[-1].client_id == str(count - 1)
        assert jobs[0].status is JobStatus.COMPLETED

    @pytest.mark.parametrize("status", ["HEALTH", "SCAN", "BAD"])
    def test_delete_reasons_fail_the_job(self, client, rpc, status):
        assert one_history(client, rpc, DeleteStatus=status).status is JobStatus.FAILED

    @pytest.mark.parametrize("status", ["DUPE", "COPY", "GOOD"])
    def test_a_job_nzbget_skips_as_a_duplicate_is_told_as_one(self, client, rpc, status):
        job = one_history(client, rpc, DeleteStatus=status)
        assert job.status is JobStatus.WARNING
        assert job.duplicate

    def test_the_articles_a_job_got_and_failed_are_counted_in_the_queue_and_the_history(
        self, client, rpc
    ):
        counts = {"SuccessArticles": 3, "FailedArticles": 40}
        assert one_history(client, rpc, **counts).articles_failed == 40
        rpc.results |= {"status": {}, "listgroups": [{"NZBID": 1, **counts}]}
        (job,) = client.queue()
        assert (job.articles_got, job.articles_failed) == (3, 40)

    def test_other_delete_status_is_a_warning_and_blank_is_fine(self, client, rpc):
        assert one_history(client, rpc, DeleteStatus="WHATEVER").status is JobStatus.WARNING
        assert one_history(client, rpc, DeleteStatus="").status is JobStatus.COMPLETED

    def test_a_manual_delete_is_reported_as_deleted_unless_marked_bad(self, client, rpc):
        rpc.results["history"] = [
            hist(NZBID=1, DeleteStatus="MANUAL"),
            hist(NZBID=2, DeleteStatus="MANUAL", MarkStatus="BAD"),
        ]
        jobs = client.history()
        assert [(j.client_id, j.status) for j in jobs] == [
            ("1", JobStatus.DELETED),
            ("2", JobStatus.FAILED),
        ]


class TestRoom:
    def test_the_room_to_spare_is_that_of_the_fuller_disk_beyond_what_nzbget_keeps(
        self, client, rpc
    ):
        sizes = {"FreeDiskSpaceHi": 1, "FreeInterDiskSpaceLo": 300 * 1024**2}
        rpc.results["status"] = sizes | {"TotalDiskSpaceHi": 9, "TotalInterDiskSpaceHi": 9}
        rpc.results["config"] = [{"Name": "DiskSpace", "Value": "250"}]
        assert client.spare_room() == 50 * 1024**2

    def test_a_disk_nzbget_cannot_read_is_not_a_full_one(self, client, rpc):
        rpc.results["status"] = {"FreeDiskSpaceLo": 0, "TotalDiskSpaceLo": 0}
        rpc.results["config"] = [{"Name": "DiskSpace", "Value": "250"}]
        assert client.spare_room() is None

    @pytest.mark.parametrize(
        ("text", "at", "itself"),
        [
            ("Low disk space on /dl/inter. Pausing download", 100, True),
            ("Could not write to disk. Pausing download", 100, True),
            ("Low disk space on /dl/inter. Pausing download", 98, False),
            ("Pausing download before post-processing", 100, False),
        ],
    )
    def test_nzbget_paused_itself_if_its_log_says_so_since_then(
        self, client, rpc, text, at, itself
    ):
        rpc.results["log"] = [{"Kind": "WARNING", "Time": at, "Text": text}]
        rpc.results["status"] = {}
        assert client.paused_for_room(99.5) is itself

    @pytest.mark.parametrize("ago", [60, 600])
    def test_a_time_is_looked_for_in_nzbgets_log_by_its_own_clock(self, client, rpc, ago):
        slow = int(time.time()) - 3600
        rpc.results["status"] = {"ServerTime": slow}
        rpc.results["log"] = [
            {"Kind": "ERROR", "Time": slow - ago, "Text": text}
            for text in ("Could not write to disk. Pausing download", "Connection to x failed")
        ]
        since = time.time() - 300
        assert client.paused_for_room(since) is client.news_server_fails(since) is (ago < 300)


class TestIsFree:
    @pytest.mark.parametrize(
        ("status", "free"),
        [
            ({}, True),
            ({"DownloadPaused": True}, False),
            ({"QuotaReached": True}, False),
            ({"PostJobCount": 1}, False),
            ({"NewsServers": [{"Active": True, "QuotaReached": True}]}, False),
            (
                {"NewsServers": [{"Active": True, "QuotaReached": q} for q in (True, False)]},
                True,
            ),
            ({"NewsServers": [{"Active": False, "QuotaReached": False}]}, False),
            ({"NewsServers": []}, True),
        ],
    )
    def test_nzbget_is_free_to_download_unless_it_says_what_keeps_it(
        self, client, rpc, status, free
    ):
        rpc.results |= {"status": status, "log": []}
        assert client.is_free(0) is free

    def test_nzbget_is_not_free_while_its_news_server_fails(self, client, rpc):
        said = {"Kind": "ERROR", "Time": 5, "Text": "Connection to news.example.invalid failed"}
        rpc.results |= {"status": {}, "log": [said]}
        assert client.is_free(0) is False


def test_an_empty_queue_still_says_whether_nzbget_is_paused(client, rpc):
    for paused in (True, False):
        rpc.results |= {"status": {"DownloadPaused": paused}, "listgroups": []}
        assert client.queue() == [] and client.queue_paused is paused


class TestPropagationDelay:
    def test_it_is_given_in_seconds(self, client, rpc):
        rpc.results["config"] = [{"Name": "PropagationDelay", "Value": "45"}]
        assert client.propagation_delay() == 45 * 60

    @pytest.mark.parametrize("config", [[], [{"Name": "PropagationDelay", "Value": "soon"}]])
    def test_one_that_cannot_be_read_is_not_taken_for_none(self, client, rpc, config):
        rpc.results["config"] = config
        with pytest.raises(DownloadClientError):
            client.propagation_delay()


class TestNewsServerFails:
    SINCE = 1_000_000.0

    def ask(self, client, rpc, kind, text, *, time=1_000_060, status=None):
        rpc.results["status"] = status or {"DownloadPaused": False, "QuotaReached": False}
        rpc.results["log"] = [
            {"ID": 1, "Kind": "INFO", "Time": 1_000_050, "Text": "Collection added to queue"},
            {"ID": 2, "Kind": kind, "Time": time, "Text": text},
        ]
        return client.news_server_fails(self.SINCE)

    @pytest.mark.parametrize(
        ("kind", "text"),
        [
            ("ERROR", "Authorization for News (news.example) failed: 481 account ended"),
            ("ERROR", "Connection to News (news.example) failed: 502 no access"),
            (
                "ERROR",
                "Could not connect to news.example: server requested authorization but"
                " username/password are not set in settings",
            ),
            ("WARNING", "Blocking News (news.example) for 10 sec"),
        ],
    )
    def test_a_server_that_refuses_since_then_fails(self, client, rpc, kind, text):
        assert self.ask(client, rpc, kind, text)
        assert not self.ask(client, rpc, kind, text, time=999_999)

    @pytest.mark.parametrize(
        ("answer", "fails"), [("502 account ended", True), ("430 no such article", False)]
    )
    def test_what_a_server_answers_for_an_article_tells_a_refusal_from_a_missing_one(
        self, client, rpc, answer, fails
    ):
        text = f"Article a.rar @ News (news.example) failed, could not fetch article: {answer}"
        assert self.ask(client, rpc, "DETAIL", text) is fails

    def test_another_error_is_not_the_news_servers(self, client, rpc):
        assert not self.ask(client, rpc, "ERROR", "Could not create file /dl/x: No space left")

    @pytest.mark.parametrize("why", ["DownloadPaused", "QuotaReached"])
    def test_a_client_that_may_not_download_is_not_kept_from_it_by_its_server(
        self, client, rpc, why
    ):
        text = "Authorization for News (news.example) failed: 481 account ended"
        assert not self.ask(client, rpc, "ERROR", text, status={why: True})


class TestRenamedAlike:
    def told(self, client, rpc, *lines):
        rpc.results["loadlog"] = [{"Kind": "INFO", "Text": line} for line in lines]
        return client.renamed_alike(
            DownloadJob("5", None, "n", JobStatus.COMPLETED, "", 1, 0, True)
        )

    @pytest.mark.parametrize(
        "said",
        # As 25.4 and 26.3 write it, and as later ones do.
        ["/dl/x/{0} renamed to /dl/x/{1}", "Renamed {0} to {1}"],
    )
    def test_videos_given_one_name_are_counted(self, client, rpc, said):
        lines = [said.format(f"a{n}f9.mkv", "Road to X.S01.mkv") for n in range(10)]
        srt = [said.format(f"a{n}f9.srt", "Road to X.S01.srt") for n in range(12)]
        assert self.told(client, rpc, "Unpacking x", *lines, *srt, lines[0]) == 10
        assert rpc.params("loadlog")[0] == 5

    @pytest.mark.parametrize(
        "line",
        [
            "/dl/x/a1f9.mkv renamed to /dl/x/Film.mkv",
            "Renaming a1f9.mkv to Film.mkv",
            "Filename Film.mkv is not excessively obfuscated, no renaming needed.",
        ],
    )
    def test_one_video_named_after_its_nzb_lost_nothing(self, client, rpc, line):
        assert self.told(client, rpc, "Unpacking Film", line) == 0

    def test_a_log_with_no_word_of_names_tells_nothing(self, client, rpc):
        assert self.told(client, rpc, "Unpacking Film", "Unpack for Film successful") is None


class TestRemove:
    def job(self, in_history):
        return DownloadJob("5", None, "n", JobStatus.QUEUED, "tv", 1, 1, in_history)

    def test_queued_job_is_final_deleted_with_the_four_argument_form(self, client, rpc):
        rpc.results["editqueue"] = True
        client.remove(self.job(False))
        assert rpc.params("editqueue") == ["GroupFinalDelete", 0, "", [5]]

    def test_history_job_is_final_deleted_with_the_four_argument_form(self, client, rpc):
        rpc.results["editqueue"] = True
        client.remove(self.job(True))
        assert rpc.params("editqueue") == ["HistoryFinalDelete", 0, "", [5]]

    def test_remove_takes_no_delete_files_option(self, client, rpc):
        rpc.results["editqueue"] = True
        with pytest.raises(TypeError):
            client.remove(self.job(True), delete_files=True)  # type: ignore[call-arg]

    def test_client_saying_no_is_an_error(self, client, rpc):
        rpc.results["editqueue"] = False
        with pytest.raises(DownloadClientError):
            client.remove(self.job(True))


class TestDiscard:
    JOB = DownloadJob("5", None, "n", JobStatus.FAILED, "tv", 1, 0, True)

    def test_the_files_go_as_the_job_is_taken_back_and_then_the_job(self, client, rpc):
        rpc.results |= {"editqueue": True, "status": {}, "listgroups": [{"NZBID": 5}]}
        client.discard(self.JOB)
        asked = [params for method, params, _ in rpc.calls if method == "editqueue"]
        assert asked == [["HistoryRedownload", 0, "", [5]], ["GroupFinalDelete", 0, "", [5]]]

    def test_a_job_nzbget_did_not_take_back_is_not_said_to_be_gone(self, client, rpc):
        rpc.results |= {"editqueue": True, "status": {}, "listgroups": [{"NZBID": 6}]}
        with pytest.raises(DownloadClientError):
            client.discard(self.JOB)


class TestResume:
    def job(self, in_history=False):
        return DownloadJob("5", None, "n", JobStatus.DOWNLOADING, "tv", 1, 1, in_history)

    def test_resume_releases_the_group_by_its_id(self, client, rpc):
        rpc.results["editqueue"] = True
        client.resume(self.job())
        assert rpc.params("editqueue") == ["GroupResume", 0, "", [5]]

    def test_client_saying_no_is_an_error_not_a_silent_success(self, client, rpc):
        rpc.results["editqueue"] = False
        with pytest.raises(DownloadNoMatchError):
            client.resume(self.job())

    def test_a_job_in_the_history_is_refused_without_a_call(self, client, rpc):
        with pytest.raises(DownloadClientError):
            client.resume(self.job(in_history=True))
        assert rpc.calls == []


class TestConfigAndTest:
    def test_categories_read_from_config_with_default_dest_dir(self, client, rpc):
        rpc.results["config"] = [
            {"Name": "MainDir", "Value": "/dl"},
            {"Name": "DestDir", "Value": "${MainDir}/completed"},
            {"Name": "AppendCategoryDir", "Value": "yes"},
            {"Name": "Category1.Name", "Value": "tv"},
            {"Name": "Category2.Name", "Value": "movies"},
            {"Name": "Category2.DestDir", "Value": "/films"},
        ]
        cats = client.categories()
        assert [(c.name, c.dest_dir) for c in cats] == [
            ("tv", "/dl/completed/tv"),
            ("movies", "/films"),
        ]

    def test_keep_history_days_and_version(self, client, rpc):
        rpc.results["config"] = [{"Name": "KeepHistory", "Value": "30"}]
        rpc.results["version"] = "21.1"
        assert client.keep_history_days() == 30
        assert client.version() == "21.1"

    @pytest.mark.parametrize("paused", [True, False])
    def test_a_whole_client_pause_is_read_from_its_status(self, client, rpc, paused):
        rpc.results["status"] = {"DownloadPaused": paused}
        assert client.downloads_paused() is paused

    def test_a_status_that_is_not_an_object_is_a_client_error(self, client, rpc):
        rpc.results["status"] = None
        with pytest.raises(DownloadClientError):
            client.downloads_paused()

    def test_inter_dir_is_read_from_the_config_and_blank_when_unset(self, client, rpc):
        rpc.results["config"] = [
            {"Name": "InterDir", "Value": "${MainDir}/inter"},
            {"Name": "MainDir", "Value": "/dl"},
        ]
        assert client.inter_dir() == "/dl/inter"
        rpc.results["config"] = [{"Name": "InterDir", "Value": "  "}]
        assert client.inter_dir() == ""

    def test_keep_history_defaults_to_seven_days_when_the_setting_is_missing(self, client, rpc):
        rpc.results["config"] = [{"Name": "MainDir", "Value": "/dl"}]
        assert client.keep_history_days() == 7

    def test_error_object_in_reply_is_a_client_error(self, client, fake_http, fake_response):
        fake_http.default(fake_response(json_data={"error": {"message": "denied"}}))
        with pytest.raises(DownloadClientError):
            client.version()


def test_categories_end_at_the_first_number_with_no_line_as_nzbget_reads_them(client, rpc):
    rpc.results["config"] = [
        {"Name": "Category1.DestDir", "Value": "/unnamed"},
        {"Name": "Category2.Name", "Value": "tv"},
        {"Name": "Category4.Name", "Value": "never-read"},
    ]
    assert [c.name for c in client.categories()] == ["tv"]


@pytest.mark.parametrize(
    ("values", "restricted"), [(["secret-value", "30"], False), (["***", "30"], True)]
)
def test_the_settings_read_keeps_no_value_but_tells_a_restricted_login(
    client, rpc, values, restricted
):
    rpc.results["config"] = [
        {"Name": "ControlPassword", "Value": values[0]},
        {"Name": "KeepHistory", "Value": values[1]},
    ]
    settings = client.settings()
    assert (settings.history_days, settings.restricted) == (30, restricted)
    assert "secret-value" not in repr(settings)


@pytest.mark.parametrize(
    ("value", "renames"),
    [("yes", True), ("On", True), ("no", False), ("OFF", False), (None, False)],
)
def test_the_renaming_after_unpacking_is_read_as_nzbget_reads_it(client, rpc, value, renames):
    options = [] if value is None else [{"Name": "RenameAfterUnpack", "Value": value}]
    rpc.results["config"] = options
    assert client.settings().renames is renames


@pytest.mark.parametrize("status", [401, 403])
def test_a_login_turned_away_is_told_from_a_client_that_does_not_answer(
    client, fake_http, fake_response, status
):
    fake_http.default(fake_response(status=status))
    with pytest.raises(DownloadLoginError) as refused:
        client.downloads_paused()
    assert not refused.value.add_only


def test_a_call_an_add_only_login_may_not_make_says_so(client, fake_http, fake_response):
    fake_http.default(fake_response(json_data={"error": {"message": "Access denied"}}))
    with pytest.raises(DownloadLoginError) as refused:
        client.downloads_paused()
    assert refused.value.add_only


@pytest.mark.parametrize(("found", "what"), [(False, "name"), (True, "refused")])
def test_an_address_nothing_may_be_sent_to_says_which_way(client, monkeypatch, found, what):
    def refuse(*_args, **_kwargs):
        raise SafeHTTPError(0, "refused by SSRF guard", "nzbget.example.invalid/jsonrpc")

    def look_up(*_args, **_kwargs):
        if not found:
            raise OSError("no such name")
        return []

    monkeypatch.setattr(client._http, "post", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    with pytest.raises(DownloadAddressError) as refused:
        client.version()
    assert refused.value.what == what


@pytest.mark.parametrize("method", ["keep_history_days", "version"])
def test_an_error_reply_to_a_read_of_the_settings_is_not_quoted(
    client, fake_http, fake_response, method
):
    fake_http.default(fake_response(status=400, text="ControlPassword=secret-value"))
    with pytest.raises(DownloadClientError) as failed:
        getattr(client, method)()
    assert ("secret-value" in str(failed.value)) is (method == "version")


def test_when_nzbget_started_and_ended_a_job_are_told_by_its_own_clock(client, rpc):
    rpc.results["status"] = {"ServerTime": 5000, "UpTimeSec": 60}
    rpc.results["history"] = [hist(HistoryTime=4900)]
    assert client.started_at() == 4940
    assert client.history()[0].ended_at == 4900
    # Half an answer would make it look started just now.
    rpc.results["status"] = {"ServerTime": 5000}
    assert client.started_at() == 0


@pytest.mark.parametrize(
    ("status", "step"),
    [
        ("DOWNLOADING", ""),
        ("QUEUED", ""),
        ("PAUSED", ""),
        ("SOMETHING_NEW", ""),
        ("PP_QUEUED", "queued"),
        ("QS_QUEUED", "queued"),
        ("QS_EXECUTING", "queued"),
        ("RENAMING", "checking"),
        ("POST_DOWNLOAD_RENAMING", "checking"),
        ("LOADING_PARS", "checking"),
        ("VERIFYING_SOURCES", "checking"),
        ("VERIFYING_REPAIRED", "checking"),
        ("REPAIRING", "repairing"),
        ("UNPACKING", "unpacking"),
        ("MOVING", "finishing"),
        ("POST_UNPACK_RENAMING", "finishing"),
        ("EXECUTING_SCRIPT", "finishing"),
        ("PP_FINISHED", "finishing"),
    ],
)
def test_a_group_nzbget_still_works_on_after_downloading_says_so_and_at_which_step(
    client, rpc, status, step
):
    rpc.results["status"] = {"DownloadPaused": False}
    rpc.results["listgroups"] = [TestQueue().group(Status=status, RemainingSizeHi=0)]

    (job,) = client.queue()

    assert (job.finishing, job.step) == (bool(step), step)


@pytest.mark.parametrize(
    ("status", "per_thousand", "percent"),
    [
        ("UNPACKING", 473, 47),
        ("REPAIRING", 1000, 100),
        ("VERIFYING_SOURCES", 0, None),
        ("UNPACKING", None, None),
        ("MOVING", 500, None),
    ],
)
def test_how_far_a_step_is_is_told_only_where_nzbget_can_tell(
    client, rpc, status, per_thousand, percent
):
    group = TestQueue().group(Status=status, RemainingSizeHi=0)
    if per_thousand is not None:
        group["PostStageProgress"] = per_thousand
    rpc.results |= {"status": {}, "listgroups": [group]}

    assert client.queue()[0].step_percent == percent


@pytest.mark.parametrize(
    ("lines", "has_one"),
    [
        ({}, True),
        ({"Server1.Host": ""}, False),
        # The sample a new NZBGet comes with downloads nothing.
        ({"Server1.Host": "my.newsserver.com"}, False),
        ({"Server1.Host": "news.example.invalid", "Server1.Active": "no"}, False),
        ({"Server1.Host": "my.newsserver.com", "Server2.Host": "news.example.invalid"}, True),
        ({"Server1.Host": "news.example.invalid", "Server1.Active": "yes"}, True),
    ],
)
def test_only_a_news_server_that_is_on_and_is_not_the_sample_counts(lines, has_one):
    assert has_news_server(lines) is has_one
