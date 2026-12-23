"""Tests for the read-only Sonarr and Radarr reader."""

from __future__ import annotations

import io
import json
import time
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

from mediaman.domain.engine.migrate import arr_read
from mediaman.domain.engine.migrate.arr_read import (
    ArrReader,
    ArrReadError,
    MovieFilesByMovie,
    movie_file_ids,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.http.client import (
    _core as http_core,  # rationale: the client reads its transport and SSRF guard from here
)

KEY = "k3y-for-tests-only-0000"
BASE = "http://sonarr.test:8989"


class FakeResponse:
    def __init__(self, status: int = 200, body=None, raw: bytes | None = None, headers=None):
        self.status = status
        if raw is None:
            raw = b"not json" if body is None else json.dumps(body).encode()
        self.raw = raw
        self.headers = headers or {}

    def build(self) -> requests.Response:
        resp = requests.Response()
        resp.status_code = self.status
        resp.headers.update(self.headers)
        resp.raw = io.BytesIO(self.raw)
        return resp


class FakeSession:
    """Stands in for the network under the outbound client: answers each request from a queue
    per URL, keeping every method, URL, query and header it was sent."""

    def __init__(self, answers: dict[str, list], monkeypatch):
        self.answers = answers
        self.calls: list[tuple[str, object]] = []
        self.methods: list[str] = []
        self.headers: list[dict] = []
        self.timeouts: list[tuple[float, float]] = []
        monkeypatch.setattr(http_core, "_dispatch", self.dispatch)
        monkeypatch.setattr(
            http_core, "resolve_safe_outbound_url", lambda url, **_: (True, None, None)
        )

    def dispatch(self, caller, method, url, *, params=None, headers=None, timeout=None, **_):
        parts = urlsplit(url)
        bare = f"{parts.scheme}://{parts.netloc}{parts.path}"
        query = parse_qsl(parts.query) or params
        self.calls.append((bare, query))
        self.methods.append(method)
        self.headers.append(dict(headers or {}))
        self.timeouts.append(timeout)
        answer = self.answers[bare].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer.build()


@pytest.fixture
def fake(monkeypatch):
    def build(answers, **kwargs):
        session = FakeSession(answers, monkeypatch)
        kwargs.setdefault("sleep", lambda _s: None)
        return ArrReader("Sonarr", BASE + "/", KEY, **kwargs), session

    return build


class TestArrReader:
    def test_reads_json_with_a_get_and_the_key_in_a_header_only(self, fake):
        reader, session = fake({f"{BASE}/api/v3/series": [FakeResponse(body=[{"id": 1}])]})

        assert reader.series() == [{"id": 1}]
        assert session.methods == ["GET"]
        assert session.headers[0]["X-Api-Key"] == KEY
        assert all(KEY not in url for url, _ in session.calls)

    def test_a_server_error_is_tried_again_then_read(self, fake):
        pauses: list[float] = []
        reader, _ = fake(
            {
                f"{BASE}/api/v3/rootfolder": [
                    FakeResponse(503),
                    FakeResponse(502),
                    FakeResponse(body=[]),
                ]
            },
            sleep=pauses.append,
        )

        assert reader.root_folders() == []
        assert len(pauses) == 2

    def test_gives_up_on_a_server_that_keeps_failing_without_naming_the_key(self, fake):
        url = f"{BASE}/api/v3/rootfolder"
        reader, session = fake({url: [FakeResponse(500)] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.root_folders()

        assert "HTTP 500" in str(caught.value)
        assert KEY not in str(caught.value) and BASE not in str(caught.value)
        assert len(session.calls) == 4

    def test_a_refused_key_stops_at_once(self, fake):
        url = f"{BASE}/api/v3/series"
        reader, session = fake({url: [FakeResponse(401)]})

        with pytest.raises(ArrReadError, match="refused the API key"):
            reader.series()

        assert len(session.calls) == 1

    def test_a_dropped_connection_is_retried_and_its_message_is_not_passed_on(self, fake):
        url = f"{BASE}/api/v3/series"
        error = requests.ConnectionError(f"cannot reach {url}?apikey={KEY}")
        reader, session = fake({url: [error] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.series()

        assert KEY not in str(caught.value) and "sonarr.test" not in str(caught.value)
        assert len(session.calls) == 4

    def test_the_address_is_checked_again_before_each_request_and_a_changed_one_gets_no_key(
        self, fake, monkeypatch
    ):
        url = f"{BASE}/api/v3/series"
        reader, session = fake({url: [FakeResponse(body=[]), FakeResponse(body=[])]})
        answers = iter([(True, None, None), (False, None, None)])
        monkeypatch.setattr(http_core, "resolve_safe_outbound_url", lambda u, **_: next(answers))

        assert reader.series() == []
        with pytest.raises(ArrReadError):
            reader.series()

        assert len(session.calls) == 1

    @pytest.mark.parametrize(
        ("declared", "refused"), [(64 * 1024 * 1024, False), (64 * 1024 * 1024 + 1, True)]
    )
    def test_an_answer_over_64_mib_is_refused_and_not_tried_again(self, fake, declared, refused):
        url = f"{BASE}/api/v3/movie"
        answer = FakeResponse(body=[], headers={"Content-Length": str(declared)})
        reader, session = fake({url: [answer]})

        if refused:
            with pytest.raises(ArrReadError, match="too large"):
                reader.movies()
        else:
            assert reader.movies() == []
        assert len(session.calls) == 1

    def test_a_trickling_answer_is_cut_off_at_the_request_s_deadline(self, fake, monkeypatch):
        monkeypatch.setattr(arr_read, "_DEADLINE_SECONDS", 0.05)
        url = f"{BASE}/api/v3/series"

        class Trickle(io.BytesIO):
            def read1(self, size=-1):
                time.sleep(0.02)
                return super().read1(1)

        class Slow(FakeResponse):
            def build(self):
                resp = super().build()
                resp.raw = Trickle(b"[" + b" " * 50 + b"]")
                return resp

        reader, session = fake({url: [Slow(body=[])] * 4})

        with pytest.raises(ArrReadError, match="did not answer in time"):
            reader.series()

        assert len(session.calls) == 1

    def test_a_deadline_the_client_reports_is_a_timeout_not_a_refused_address(self, fake):
        reader, session = fake({})

        def late(*_a, **_k):
            raise SafeHTTPError(status_code=0, body_snippet="total deadline passed", url=BASE)

        reader._http.get = late

        with pytest.raises(ArrReadError) as caught:
            reader.series()

        assert str(caught.value) == "Sonarr did not answer in time"
        assert session.calls == []

    def test_the_tries_of_one_request_share_one_deadline(self, fake, monkeypatch):
        url = f"{BASE}/api/v3/series"
        clock = {"now": 1000.0}
        monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
        monkeypatch.setattr(arr_read, "_DEADLINE_SECONDS", 150.0)
        reader, session = fake(
            {url: [requests.ConnectionError("down")] * 4},
            sleep=lambda _s: clock.__setitem__("now", clock["now"] + 100),
        )

        with pytest.raises(ArrReadError, match="did not answer in time"):
            reader.series()

        # the first try may wait its longest, the second the 50 s left, the third none: it is not made
        assert [t[1] for t in session.timeouts] == [120.0, 50.0]

    def test_a_stop_asked_between_attempts_ends_the_read_before_the_next_request(self, fake):
        url = f"{BASE}/api/v3/series"

        class Stop(Exception):
            pass

        asked = {"stop": False}

        def pause(_seconds):
            asked["stop"] = True

        def check():
            if asked["stop"]:
                raise Stop

        reader, session = fake({url: [FakeResponse(503)] * 4}, sleep=pause, check=check)

        with pytest.raises(Stop):
            reader.series()

        assert len(session.calls) == 1

    def test_the_blocklist_is_read_page_by_page_until_a_short_page_whatever_the_total(
        self, fake, monkeypatch
    ):
        monkeypatch.setattr(arr_read, "_PAGE_SIZE", 2)
        url = f"{BASE}/api/v3/blocklist"
        pages = [
            FakeResponse(body={"records": [{"id": 1}, {"id": 2}]}),
            FakeResponse(body={"totalRecords": 0, "records": [{"id": 3}, {"id": 4}]}),
            FakeResponse(body={"records": [{"id": 5}]}),
        ]
        reader, session = fake({url: pages})

        assert len(reader.blocklist()) == 5
        assert [p["page"] for _, p in session.calls] == [1, 2, 3]

    def test_each_blocklist_page_is_cut_down_before_the_next_is_asked_for(self, fake, monkeypatch):
        monkeypatch.setattr(arr_read, "_PAGE_SIZE", 1)
        url = f"{BASE}/api/v3/blocklist"
        pages = [
            {"sourceTitle": f"Example.Show.S01E0{n}-GRP", "seriesId": 1, "huge": "x" * 1000}
            for n in (1, 2)
        ]
        answers = [FakeResponse(body={"records": [p]}) for p in pages]
        reader, session = fake({url: [*answers, FakeResponse(body={"records": []})]})
        seen: list[dict] = []
        real = arr_read.slim_blocklist_entry

        def slim(raw):
            seen.append({"page_asked": len(session.calls)})
            return real(raw)

        monkeypatch.setattr(arr_read, "slim_blocklist_entry", slim)

        entries = reader.blocklist()

        assert [s["page_asked"] for s in seen] == [1, 2]
        assert all("huge" not in e for e in entries)
        assert [e["sourceTitle"] for e in entries] == [p["sourceTitle"] for p in pages]

    def test_a_build_without_a_blocklist_gives_an_empty_one_and_a_note(self, fake):
        reader, _ = fake({f"{BASE}/api/v3/blocklist": [FakeResponse(404)]})

        assert reader.blocklist() == []
        assert len(reader.notes) == 1 and "404" in reader.notes[0]

    def test_an_unreachable_app_is_said_plainly_with_no_endpoint_or_exception_name(self, fake):
        url = f"{BASE}/api/v3/blocklist"
        reader, _ = fake({url: [requests.ConnectionError("refused")] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.blocklist()

        assert str(caught.value) == "Sonarr could not be reached (connection failed) after 4 tries"

    def test_a_server_that_keeps_failing_is_said_plainly_with_no_endpoint(self, fake):
        reader, _ = fake({f"{BASE}/api/v3/rootfolder": [FakeResponse(500)] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.root_folders()

        assert str(caught.value) == (
            "Sonarr could not be reached (it answered with an error, HTTP 500) after 4 tries"
        )

    @pytest.mark.parametrize(
        "answer",
        [
            FakeResponse(404),
            FakeResponse(418),
            FakeResponse(302),
            FakeResponse(raw=b"<html>"),
            FakeResponse(body={"not": "a list"}),
            FakeResponse(body=[], headers={"Content-Length": str(70 * 1024 * 1024)}),
        ],
    )
    def test_a_refused_read_names_the_app_and_never_the_endpoint(self, fake, answer):
        reader, _ = fake({f"{BASE}/api/v3/series": [answer]})

        with pytest.raises(ArrReadError) as caught:
            reader.series()

        assert str(caught.value).startswith("Sonarr ")
        assert "series" not in str(caught.value)

    def test_a_missing_path_other_than_the_blocklist_still_stops_the_read(self, fake):
        reader, _ = fake({f"{BASE}/api/v3/series": [FakeResponse(404)]})

        with pytest.raises(ArrReadError, match="404"):
            reader.series()

    def test_a_server_that_ignores_the_page_stops_the_paging_with_a_note(self, fake, monkeypatch):
        monkeypatch.setattr(arr_read, "_PAGE_SIZE", 2)
        url = f"{BASE}/api/v3/blocklist"
        same = {"records": [{"sourceTitle": "A"}, {"sourceTitle": "B"}]}
        reader, session = fake({url: [FakeResponse(body=same), FakeResponse(body=same)]})

        assert [r["sourceTitle"] for r in reader.blocklist()] == ["A", "B"]
        assert len(session.calls) == 2
        assert len(reader.notes) == 1 and "first page again" in reader.notes[0]

    def test_a_redirect_is_refused_and_never_followed_with_the_key(self, fake):
        url = f"{BASE}/api/v3/series"
        reader, session = fake(
            {url: [FakeResponse(301, headers={"Location": "http://elsewhere.test/"})]}
        )

        with pytest.raises(ArrReadError, match="redirected"):
            reader.series()

        assert len(session.calls) == 1

    def test_an_empty_blocklist_is_one_request(self, fake):
        url = f"{BASE}/api/v3/blocklist"
        reader, session = fake({url: [FakeResponse(body={"totalRecords": 0, "records": []})]})

        assert reader.blocklist() == []
        assert len(session.calls) == 1

    def test_movie_files_are_asked_for_by_id_in_batches(self, fake):
        url = f"{BASE}/api/v3/moviefile"
        reader, session = fake(
            {url: [FakeResponse(body=[{"id": 1}]), FakeResponse(body=[{"id": 101}])]}
        )

        files = reader.movie_files(list(range(1, 102)))

        assert [f["id"] for f in files] == [1, 101]
        assert [len(p) for _, p in session.calls] == [100, 1]

    def test_an_address_without_a_scheme_is_refused(self):
        with pytest.raises(ArrReadError, match="http"):
            ArrReader("Radarr", "radarr.test:7878", KEY)

    def test_movie_file_ids_come_from_either_field_and_skip_movies_without_one(self):
        movies = [{"movieFileId": 4}, {"movieFile": {"id": 5}}, {"movieFileId": 0}, {}]

        assert list(movie_file_ids(movies)) == [4, 5]


def test_movie_files_are_read_a_page_of_movies_at_a_time_in_the_order_asked():
    class Radarr:
        def __init__(self):
            self.asked = []

        def movie_files(self, file_ids):
            self.asked.append(list(file_ids))
            return [{"id": i, "movieId": i - 1000} for i in file_ids]

    movies = [{"id": n, "movieFileId": n + 1000} for n in range(1, 251)] + [{"id": 999}]
    radarr = Radarr()
    files = MovieFilesByMovie(radarr, movies)

    got = [files.get(m["id"]) for m in movies]

    assert [len(page) for page in radarr.asked] == [100, 100, 50]
    assert [f["id"] for f in got[:250]] == list(range(1001, 1251)) and got[250] is None
