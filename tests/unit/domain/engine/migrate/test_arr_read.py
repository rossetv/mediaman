"""Tests for the read-only Sonarr and Radarr reader."""

from __future__ import annotations

import pytest
import requests

from mediaman.domain.engine.migrate import arr_read
from mediaman.domain.engine.migrate.arr_read import (
    ArrReader,
    ArrReadError,
    MovieFilesByMovie,
    movie_file_ids,
)

KEY = "k3y-for-tests-only-0000"
BASE = "http://sonarr.test:8989"


class FakeResponse:
    def __init__(self, status: int = 200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Answers each GET from a queue per URL. It has no other verb, so a write cannot happen."""

    def __init__(self, answers: dict[str, list]):
        self.headers: dict[str, str] = {}
        self.answers = answers
        self.calls: list[tuple[str, object]] = []

    def get(self, url, params=None, timeout=None, allow_redirects=True):
        self.calls.append((url, params))
        self.redirects_followed = allow_redirects
        answer = self.answers[url].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _reader(answers, sleeps=None):
    session = FakeSession(answers)
    pauses = [] if sleeps is None else sleeps
    return ArrReader("Sonarr", BASE + "/", KEY, session=session, sleep=pauses.append), session


class TestArrReader:
    def test_reads_json_with_the_key_in_a_header_only(self):
        reader, session = _reader({f"{BASE}/api/v3/series": [FakeResponse(body=[{"id": 1}])]})

        assert reader.series() == [{"id": 1}]
        assert session.headers["X-Api-Key"] == KEY
        assert all(KEY not in url for url, _ in session.calls)

    def test_a_server_error_is_tried_again_then_read(self):
        reader, _ = _reader(
            {
                f"{BASE}/api/v3/rootfolder": [
                    FakeResponse(503),
                    FakeResponse(502),
                    FakeResponse(body=[]),
                ]
            }
        )
        pauses: list[float] = []
        reader._sleep = pauses.append

        assert reader.root_folders() == []
        assert len(pauses) == 2

    def test_gives_up_on_a_server_that_keeps_failing_without_naming_the_key(self):
        url = f"{BASE}/api/v3/rootfolder"
        reader, session = _reader({url: [FakeResponse(500)] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.root_folders()

        assert "HTTP 500" in str(caught.value)
        assert KEY not in str(caught.value) and BASE not in str(caught.value)
        assert len(session.calls) == 4

    def test_a_refused_key_stops_at_once(self):
        url = f"{BASE}/api/v3/series"
        reader, session = _reader({url: [FakeResponse(401)]})

        with pytest.raises(ArrReadError, match="refused the API key"):
            reader.series()

        assert len(session.calls) == 1

    def test_a_dropped_connection_is_retried_and_its_message_is_not_passed_on(self):
        url = f"{BASE}/api/v3/series"
        error = requests.ConnectionError(f"cannot reach {url}?apikey={KEY}")
        reader, _ = _reader({url: [error] * 4})

        with pytest.raises(ArrReadError) as caught:
            reader.series()

        assert KEY not in str(caught.value) and "sonarr.test" not in str(caught.value)

    def test_the_blocklist_is_read_page_by_page_until_a_short_page_whatever_the_total(
        self, monkeypatch
    ):
        monkeypatch.setattr(arr_read, "_PAGE_SIZE", 2)
        url = f"{BASE}/api/v3/blocklist"
        pages = [
            FakeResponse(body={"records": [{"id": 1}, {"id": 2}]}),
            FakeResponse(body={"totalRecords": 0, "records": [{"id": 3}, {"id": 4}]}),
            FakeResponse(body={"records": [{"id": 5}]}),
        ]
        reader, session = _reader({url: pages})

        assert [r["id"] for r in reader.blocklist()] == [1, 2, 3, 4, 5]
        assert [p["page"] for _, p in session.calls] == [1, 2, 3]

    def test_a_build_without_a_blocklist_gives_an_empty_one_and_a_note(self):
        reader, _ = _reader({f"{BASE}/api/v3/blocklist": [FakeResponse(404)]})

        assert reader.blocklist() == []
        assert len(reader.notes) == 1 and "404" in reader.notes[0]

    def test_a_missing_path_other_than_the_blocklist_still_stops_the_read(self):
        reader, _ = _reader({f"{BASE}/api/v3/series": [FakeResponse(404)]})

        with pytest.raises(ArrReadError, match="404"):
            reader.series()

    def test_a_server_that_ignores_the_page_stops_the_paging_with_a_note(self, monkeypatch):
        monkeypatch.setattr(arr_read, "_PAGE_SIZE", 2)
        url = f"{BASE}/api/v3/blocklist"
        same = {"records": [{"id": 1}, {"id": 2}]}
        reader, session = _reader({url: [FakeResponse(body=same), FakeResponse(body=same)]})

        assert [r["id"] for r in reader.blocklist()] == [1, 2]
        assert len(session.calls) == 2
        assert len(reader.notes) == 1 and "first page again" in reader.notes[0]

    def test_a_redirect_is_refused_and_never_followed_with_the_key(self):
        url = f"{BASE}/api/v3/series"
        reader, session = _reader({url: [FakeResponse(301)]})

        with pytest.raises(ArrReadError, match="redirected"):
            reader.series()

        assert session.redirects_followed is False
        assert len(session.calls) == 1

    def test_an_empty_blocklist_is_one_request(self):
        url = f"{BASE}/api/v3/blocklist"
        reader, session = _reader({url: [FakeResponse(body={"totalRecords": 0, "records": []})]})

        assert reader.blocklist() == []
        assert len(session.calls) == 1

    def test_movie_files_are_asked_for_by_id_in_batches(self):
        url = f"{BASE}/api/v3/moviefile"
        reader, session = _reader(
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
