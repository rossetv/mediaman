"""Calls the swap of an unplayable file leans on: manual import, space, tags, refused terms."""

from __future__ import annotations

import logging

import pytest

from mediaman.domain.acquisition.base import ArrClient, ArrKindMismatch
from mediaman.domain.acquisition.spec import RADARR_SPEC, SONARR_SPEC

DV = ["DV", "DoVi", "Dolby Vision", "DolbyVision"]


@pytest.fixture
def radarr():
    return ArrClient(RADARR_SPEC, "http://radarr:7878", "k")


@pytest.fixture
def sonarr():
    return ArrClient(SONARR_SPEC, "http://sonarr:8989", "k")


def _calls(fake_http, method):
    return [c for c in fake_http.calls if c[0] == method]


def test_manual_import_runs_the_command_with_the_files_and_mode(radarr, fake_http, fake_response):
    fake_http.queue("POST", fake_response(json_data={"id": 7, "status": "queued"}))
    out = radarr.run_manual_import([{"path": "/d/a.mkv", "movieId": 3}])
    assert out["id"] == 7
    body = _calls(fake_http, "POST")[0][2]["json"]
    assert body == {
        "name": "ManualImport",
        "files": [{"path": "/d/a.mkv", "movieId": 3}],
        "importMode": "move",
    }


def test_candidates_are_listed_by_download_id_and_need_exactly_one_source(
    sonarr, fake_http, fake_response
):
    fake_http.queue("GET", fake_response(json_data=[{"path": "/d/a.mkv"}]))
    assert sonarr.manual_import_candidates(download_id="AB 1") == [{"path": "/d/a.mkv"}]
    assert "downloadId=AB+1" in _calls(fake_http, "GET")[0][1]
    with pytest.raises(ValueError):
        sonarr.manual_import_candidates()
    with pytest.raises(ValueError):
        sonarr.manual_import_candidates(download_id="x", folder="/y")


def test_get_command_reads_its_status(radarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data={"id": 7, "status": "completed"}))
    assert radarr.get_command(7)["status"] == "completed"
    assert _calls(fake_http, "GET")[0][1].endswith("/api/v3/command/7")


def test_free_space_is_that_of_the_deepest_mount_above_the_path(radarr, fake_http, fake_response):
    fake_http.queue(
        "GET",
        fake_response(
            json_data=[
                {"path": "/", "freeSpace": 5},
                {"path": "/media", "freeSpace": 100},
                {"path": "/media2", "freeSpace": 9},
            ]
        ),
    )
    assert radarr.free_space_at("/media/movies/X") == 100


def test_free_space_is_none_when_no_disk_holds_the_path(radarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data=[{"path": "/media", "freeSpace": 100}]))
    assert radarr.free_space_at("/other/x") is None


def test_an_existing_tag_is_found_without_a_post_and_a_new_one_is_made(
    radarr, fake_http, fake_response
):
    fake_http.queue("GET", fake_response(json_data=[{"id": 4, "label": "swapped"}]))
    assert radarr.find_or_create_tag("Swapped") == 4
    assert _calls(fake_http, "POST") == []
    fake_http.queue("GET", fake_response(json_data=[]))
    fake_http.queue("POST", fake_response(json_data={"id": 9, "label": "swapped"}))
    assert radarr.find_or_create_tag("Swapped") == 9
    assert _calls(fake_http, "POST")[0][2]["json"] == {"label": "swapped"}


def test_tagging_a_movie_puts_it_back_whole_with_the_tag_added(radarr, fake_http, fake_response):
    movie = {"id": 1, "title": "T", "monitored": True, "tags": [2], "path": "/m"}
    fake_http.queue("GET", fake_response(json_data=dict(movie)))
    fake_http.queue("PUT", fake_response(status=202, content=b""))
    radarr.add_movie_tag(1, 5)
    assert _calls(fake_http, "PUT")[0][2]["json"] == {**movie, "tags": [2, 5]}


def test_tagging_a_series_already_tagged_puts_nothing(sonarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data={"id": 1, "tags": [5]}))
    sonarr.add_series_tag(1, 5)
    assert _calls(fake_http, "PUT") == []


def test_tagging_a_series_without_tags_adds_them(sonarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data={"id": 1, "monitored": True}))
    fake_http.queue("PUT", fake_response(status=202, content=b""))
    sonarr.add_series_tag(1, 5)
    assert _calls(fake_http, "PUT")[0][2]["json"] == {"id": 1, "monitored": True, "tags": [5]}


def test_tagging_a_movie_whose_tags_are_null_adds_the_tag(radarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data={"id": 1, "tags": None}))
    fake_http.queue("PUT", fake_response(status=202, content=b""))
    radarr.add_movie_tag(1, 5)
    assert _calls(fake_http, "PUT")[0][2]["json"] == {"id": 1, "tags": [5]}


def test_a_failed_tag_put_reads_again_and_never_logs_an_unmonitor(
    radarr, fake_http, fake_response, caplog
):
    fake_http.queue("GET", fake_response(json_data={"id": 1, "tags": []}))
    fake_http.queue("PUT", fake_response(status=500, json_data={"message": "busy"}))
    fake_http.queue("GET", fake_response(json_data={"id": 1, "tags": [5]}))
    with caplog.at_level(logging.DEBUG):
        radarr.add_movie_tag(1, 5)
    assert len(_calls(fake_http, "PUT")) == 1
    assert len(_calls(fake_http, "GET")) == 2
    assert "unmonitor" not in caplog.text.lower()


def test_radarr_release_profile_is_made_for_the_tag_when_there_is_none(
    radarr, fake_http, fake_response
):
    other = {"id": 1, "name": "x", "enabled": True, "required": [], "ignored": ["x"], "tags": [8]}
    fake_http.queue("GET", fake_response(json_data=[other]))
    fake_http.queue("POST", fake_response(json_data={"id": 2}))
    radarr.refuse_terms_for_movie_tag(5, DV)
    assert _calls(fake_http, "GET")[0][1].endswith("/api/v3/releaseprofile")
    post = _calls(fake_http, "POST")[0]
    assert post[1].endswith("/api/v3/releaseprofile")
    body = post[2]["json"]
    assert body["tags"] == [5] and body["ignored"] == DV and body["required"] == []
    assert body["enabled"] is True and body["indexerId"] == 0 and body["name"]


def test_radarr_release_profile_run_twice_changes_nothing_and_adds_only_missing_terms(
    radarr, fake_http, fake_response
):
    full = {
        "id": 2,
        "name": "n",
        "enabled": True,
        "required": [],
        "ignored": list(DV),
        "indexerId": 0,
        "tags": [5],
    }
    fake_http.queue("GET", fake_response(json_data=[dict(full)]))
    radarr.refuse_terms_for_movie_tag(5, DV)
    assert _calls(fake_http, "PUT") == [] and _calls(fake_http, "POST") == []
    fake_http.queue("GET", fake_response(json_data=[{**full, "ignored": ["dv"]}]))
    fake_http.queue("PUT", fake_response(status=202, content=b""))
    radarr.refuse_terms_for_movie_tag(5, DV)
    put = _calls(fake_http, "PUT")[0]
    assert put[1].endswith("/api/v3/releaseprofile/2")
    assert put[2]["json"] == {**full, "ignored": ["dv", "DoVi", "Dolby Vision", "DolbyVision"]}


def test_terms_an_earlier_build_wrote_are_taken_out_and_a_persons_own_are_kept(
    radarr, fake_http, fake_response
):
    profile = {"id": 2, "ignored": ["DV", "x264", "dolby vision"], "tags": [5], "required": []}
    fake_http.queue("GET", fake_response(json_data=[profile]))
    fake_http.queue("PUT", fake_response(status=202, content=b""))

    radarr.refuse_terms_for_movie_tag(5, ["/dv/i"], retired=["DV", "DoVi", "Dolby Vision"])

    assert _calls(fake_http, "PUT")[0][2]["json"]["ignored"] == ["x264", "/dv/i"]


def test_sonarr_terms_kept_as_one_string_are_added_to_as_terms(sonarr, fake_http, fake_response):
    profile = {"id": 3, "enabled": True, "required": "", "ignored": "DV, DoVi", "tags": [5]}
    fake_http.queue("GET", fake_response(json_data=[profile]))
    fake_http.queue("PUT", fake_response(status=202, content=b""))
    sonarr.refuse_terms_for_series_tag(5, DV)
    ignored = _calls(fake_http, "PUT")[0][2]["json"]["ignored"]
    assert ignored.split(",") == DV


def test_sonarr_release_profile_is_made_then_left_alone(sonarr, fake_http, fake_response):
    fake_http.queue("GET", fake_response(json_data=[]))
    fake_http.queue("POST", fake_response(json_data={"id": 1}))
    sonarr.refuse_terms_for_series_tag(5, DV)
    body = _calls(fake_http, "POST")[0][2]["json"]
    assert body["ignored"] == DV and body["tags"] == [5] and body["enabled"] is True
    fake_http.queue(
        "GET", fake_response(json_data=[{"id": 1, "ignored": DV, "tags": [5], "required": []}])
    )
    sonarr.refuse_terms_for_series_tag(5, DV)
    assert len(_calls(fake_http, "POST")) == 1 and _calls(fake_http, "PUT") == []


def test_each_kind_refuses_the_other_kinds_calls(radarr, sonarr):
    with pytest.raises(ArrKindMismatch):
        sonarr.add_movie_tag(1, 1)
    with pytest.raises(ArrKindMismatch):
        radarr.add_series_tag(1, 1)
