"""The emailed download link, its page's state and the status poll, by the download engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.downloads.notifications import remember_tvdb_id
from mediaman.domain.engine import current, news_server
from mediaman.domain.engine.api import EngineError, EpisodeRef, Release, TitleKey, TitleStatus
from mediaman.domain.media_actions import requests as media_requests
from mediaman.platform.crypto import generate_download_token, validate_poll_token
from mediaman.platform.db import get_db
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.download import confirm, reset_download_caches
from mediaman.web.routes.download import status as status_routes
from mediaman.web.routes.download.confirm import router as confirm_router
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.download.test_status_api import _authed_client
from tests.unit.web.test_download_token_page import _app_with_real_templates

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    reset_download_caches()
    _DOWNLOAD_LIMITER_POST.reset()
    monkeypatch.setattr(current, "_published", [None])
    monkeypatch.setattr(status_routes, "library_title", lambda *a: "movie-1")


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def _film() -> Release:
    return Release(
        key=FILM,
        guid="f1",
        indexer_id=1,
        indexer="Indexer A",
        name="Paper.Lanterns.2024.1080p.WEB-DL-f1",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )


def _token(
    secret_key: str, media_type: str = "movie", tmdb_id: int = FILM.tmdb_id, title: str = ""
) -> str:
    return generate_download_token(
        email="viewer@example.com",
        action="download",
        title=title or ("Paper Lanterns" if media_type == "movie" else "Salt Road"),
        media_type=media_type,
        tmdb_id=tmdb_id,
        recommendation_id=None,
        secret_key=secret_key,
    )


def _post(app_factory, conn, token: str):
    return TestClient(app_factory(submit_router, conn=conn)).post(f"/download/{token}")


def _status(engine: FakeEngine, key: TitleKey) -> TitleStatus | None:
    found = engine.states([key]).get(key)
    return found.status if found else None


# --- the emailed link -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["off"])
def test_with_downloads_off_the_link_says_so_and_stays_usable(
    app_factory, conn, secret_key, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    token = _token(secret_key)
    for _ in range(2):
        resp = _post(app_factory, conn, token)
        assert (resp.status_code, resp.json()["error"]) == (503, current.DOWNLOADS_OFF)


def test_while_the_engine_starts_the_link_says_so_and_stays_usable(
    app_factory, conn, secret_key, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    token = _token(secret_key)
    resp = _post(app_factory, conn, token)
    assert resp.status_code == 503
    assert resp.json()["error"] == current.STARTING
    monkeypatch.setattr(current, "_published", [FakeEngine(now=NOW)])
    assert _post(app_factory, conn, token).status_code != 409


def test_the_link_asks_the_engine_for_the_film_and_notes_the_mail(
    app_factory, conn, secret_key, fake
):
    resp = _post(app_factory, conn, _token(secret_key))
    assert resp.status_code == 200
    assert resp.json()["poll_token"]
    assert _status(fake, FILM) is TitleStatus.QUEUED
    row = conn.execute("SELECT service, tmdb_id FROM download_notifications").fetchone()
    assert tuple(row) == ("radarr", FILM.tmdb_id)


def test_the_link_for_a_film_on_its_way_says_so_and_mails_when_it_lands(
    app_factory, conn, secret_key, fake
):
    fake.add_title(FILM)
    resp = _post(app_factory, conn, _token(secret_key))
    assert resp.status_code == 409
    assert (resp.json()["download_state"], resp.json()["notify_by_email"]) == ("queued", True)


def test_the_link_for_an_evicted_film_wants_it_again(app_factory, conn, secret_key, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    assert _post(app_factory, conn, _token(secret_key)).status_code == 200
    assert _status(fake, FILM) is TitleStatus.QUEUED


def test_the_link_for_a_show_adds_it_with_its_tvdb_id(app_factory, conn, secret_key, fake):
    assert _post(app_factory, conn, _token(secret_key, "tv", SHOW.tmdb_id)).status_code == 200
    row = conn.execute("SELECT service, tvdb_id FROM download_notifications").fetchone()
    assert tuple(row) == ("sonarr", 9701)


def test_the_link_for_a_title_the_engine_cannot_look_up_is_released(
    app_factory, conn, secret_key, fake
):
    token = _token(secret_key, tmdb_id=999)
    assert _post(app_factory, conn, token).status_code == 404
    assert _post(app_factory, conn, token).status_code == 404


def test_a_film_already_mailed_about_is_not_mailed_about_again(app_factory, conn, secret_key, fake):
    fake.add_title(FILM)
    conn.execute(
        "INSERT INTO download_notifications (email, title, media_type, tmdb_id, service,"
        " notified, created_at) VALUES ('viewer@example.com', 'Paper Lanterns', 'movie', ?,"
        " 'radarr', 1, ?)",
        (FILM.tmdb_id, datetime.now(UTC).isoformat()),
    )
    conn.commit()
    resp = _post(app_factory, conn, _token(secret_key))
    assert resp.json()["notify_by_email"] is False
    assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 1


def test_the_link_for_a_film_already_in_the_library_is_spent(app_factory, conn, secret_key, fake):
    fake.add_title(FILM)
    fake.offer(_film())
    fake.finish(fake.grab(_film()))
    token = _token(secret_key)
    first = _post(app_factory, conn, token)
    assert (first.status_code, first.json()["download_state"]) == (409, "in_library")
    assert "already been used" in _post(app_factory, conn, token).json()["error"]


def test_the_link_for_a_show_nothing_of_which_is_wanted_wants_all_of_it(
    app_factory, conn, secret_key, fake
):
    fake.add_title(SHOW, frozenset({1}))
    fake.set_wanted(SHOW, False)
    assert _post(app_factory, conn, _token(secret_key, "tv", SHOW.tmdb_id)).status_code == 200
    assert [s.wanted for s in fake.states([SHOW])[SHOW].seasons] == [True, True]


def test_the_link_for_a_show_an_admin_deleted_is_refused_and_given_back_and_owes_no_mail(
    app_factory, conn, secret_key, fake
):
    fake.add_title(SHOW)
    fake.forget_files(SHOW)
    for season in (1, 2):
        audit_id = log_audit(conn, "601", "deleted", "Deleted a season", actor="boss")
        record_deleted_media(
            conn,
            audit_id,
            media_type="tv_season",
            tmdb_id=SHOW.tmdb_id,
            tvdb_id=9701,
            season_number=season,
            title="Salt Road",
        )
    conn.commit()
    token = _token(secret_key, "tv", SHOW.tmdb_id)
    for _ in range(2):
        resp = _post(app_factory, conn, token)
        assert resp.status_code == 403
        assert "deleted by an admin" in resp.json()["error"]
    assert _status(fake, SHOW) is TitleStatus.NOT_WANTED
    assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 0


#: TMDB lists Salt Road a second time, with the same TVDB id.
TWIN = TitleKey("tv", 602)


def _twin_known(fake, conn, where: str) -> None:
    fake.know_show(TWIN.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    if where == "nowhere":
        return
    if where == "library":
        row = insert_media_item(conn, media_type="season")
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tvdb_id = 9701 WHERE id = ?", (TWIN.tmdb_id, row)
        )
    else:
        remember_tvdb_id(conn, tmdb_id=TWIN.tmdb_id, tvdb_id=9701)
    conn.commit()


@pytest.mark.parametrize("where", ["library", "asked"])
def test_the_link_for_a_shows_other_listing_means_the_one_that_is_there(
    app_factory, conn, secret_key, fake, where
):
    _twin_known(fake, conn, where)
    fake.add_title(SHOW)
    token = _token(secret_key, "tv", TWIN.tmdb_id)
    page = TestClient(_app_with_real_templates(app_factory, conn)).get(f"/download/{token}").text
    assert '"download_state": "queued"' in page and '"tmdb_id": 601' in page

    resp = _post(app_factory, conn, token)

    assert (resp.status_code, resp.json()["download_state"]) == (409, "queued")
    assert validate_poll_token(resp.json()["poll_token"], secret_key)["tmdb"] == SHOW.tmdb_id
    assert _status(fake, TWIN) is None
    mails = conn.execute("SELECT tmdb_id FROM download_notifications WHERE email != ''")
    assert [r[0] for r in mails] == [SHOW.tmdb_id]


def test_a_listing_only_tmdb_can_tell_is_the_one_held_is_followed_and_found_as_that_one(
    app_factory, conn, secret_key, fake
):
    _twin_known(fake, conn, "nowhere")
    fake.add_title(SHOW)
    token = _token(secret_key, "tv", TWIN.tmdb_id)

    resp = _post(app_factory, conn, token)

    assert (resp.status_code, resp.json()["download_state"]) == (409, "queued")
    assert resp.json()["tmdb_id"] == SHOW.tmdb_id
    assert validate_poll_token(resp.json()["poll_token"], secret_key)["tmdb"] == SHOW.tmdb_id
    assert _status(fake, TWIN) is None
    mails = conn.execute("SELECT tmdb_id FROM download_notifications WHERE email != ''")
    assert [r[0] for r in mails] == [SHOW.tmdb_id]
    page = TestClient(_app_with_real_templates(app_factory, conn)).get(f"/download/{token}").text
    assert '"download_state": "queued"' in page and '"tmdb_id": 601' in page


@pytest.mark.parametrize("where", ["library", "asked", "nowhere"])
def test_the_link_for_a_part_with_the_shows_tvdb_id_gets_the_part(
    app_factory, conn, secret_key, fake, where
):
    _twin_known(fake, conn, where)
    part = "Salt Road: The Crossing"
    fake.know_show(TWIN.tmdb_id, part, tvdb_id=9701, seasons={1: [PAST]})
    fake.add_title(SHOW)
    token = _token(secret_key, "tv", TWIN.tmdb_id, title=part)
    page = TestClient(_app_with_real_templates(app_factory, conn)).get(f"/download/{token}").text
    assert '"download_state": ""' in page and '"tmdb_id": 602' in page

    resp = _post(app_factory, conn, token)

    assert (resp.status_code, resp.json()["tmdb_id"]) == (200, TWIN.tmdb_id)
    assert _status(fake, TWIN) is TitleStatus.QUEUED


def test_an_ask_made_while_the_show_held_is_being_read_is_kept_under_its_id(
    app_factory, conn, secret_key, fake, monkeypatch
):
    _twin_known(fake, conn, "nowhere")
    fake.add_title(SHOW)
    monkeypatch.setattr(media_requests, "_reading", [("tv", SHOW.tmdb_id)])

    _post(app_factory, conn, _token(secret_key, "tv", TWIN.tmdb_id))

    kept = conn.execute("SELECT tmdb_id FROM download_notifications WHERE unread_ask = 'null'")
    assert [r[0] for r in kept] == [SHOW.tmdb_id]


def test_the_link_for_a_shows_other_listing_wants_the_rest_of_the_one_held_in_part(
    app_factory, conn, secret_key, fake
):
    _twin_known(fake, conn, "library")
    fake.add_title(SHOW, frozenset({1}))

    resp = _post(app_factory, conn, _token(secret_key, "tv", TWIN.tmdb_id))

    assert (resp.status_code, resp.json()["tmdb_id"]) == (200, SHOW.tmdb_id)
    assert [s.wanted for s in fake.states([SHOW])[SHOW].seasons] == [True, True]
    assert _status(fake, TWIN) is None


def test_the_link_for_a_show_nobody_holds_adds_the_listing_it_names(
    app_factory, conn, secret_key, fake
):
    _twin_known(fake, conn, "library")

    assert _post(app_factory, conn, _token(secret_key, "tv", TWIN.tmdb_id)).status_code == 200

    assert _status(fake, TWIN) is not None and _status(fake, SHOW) is None


def test_a_used_link_whose_state_cannot_be_read_says_so(
    app_factory, conn, secret_key, templates_stub, fake, monkeypatch
):
    token = _token(secret_key)
    _post(app_factory, conn, token)
    monkeypatch.setattr(current, "_published", [None])
    app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
    item = TestClient(app).get(f"/download/{token}").json()["item"]
    assert (item["download_state"], item["state_unread"]) == ("used", True)


# --- the page's state -----------------------------------------------------------------------


def test_the_page_reads_a_film_on_its_way_from_the_engine(fake):
    fake.add_title(FILM)
    state, title = confirm.read_download_state(
        "movie", tmdb_id=FILM.tmdb_id, season_number=None, tvdb_id=None
    )
    assert state == "queued"
    assert title is not None and title.name == "Paper Lanterns"


def test_the_page_of_a_link_for_a_film_on_its_way_says_so(
    app_factory, conn, secret_key, templates_stub, fake
):
    fake.add_title(FILM)
    app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
    ctx = TestClient(app).get(f"/download/{_token(secret_key)}").json()
    assert ctx["item"]["download_state"] == "queued"


def test_the_page_reads_a_show_with_nothing_wanted_as_tracked(fake):
    fake.add_title(SHOW, frozenset({1}))
    fake.set_wanted(SHOW, False)
    state, _title = confirm.read_download_state(
        "tv", tmdb_id=SHOW.tmdb_id, season_number=None, tvdb_id=None
    )
    assert state == "tracked"


def test_the_page_reads_a_season_by_its_tvdb_id(fake):
    fake.add_title(SHOW, frozenset({2}))
    state, _title = confirm.read_download_state("tv", tmdb_id=4242, season_number=2, tvdb_id=9701)
    assert state == "queued"


@pytest.mark.parametrize(("held", "state"), [(None, "queued"), ("movie-1", "in_library")])
def test_the_page_says_a_finished_film_is_in_the_library_only_once_the_library_holds_it(
    app_factory, conn, secret_key, templates_stub, fake, monkeypatch, held, state
):
    monkeypatch.setattr(confirm, "library_title", lambda *a: held)
    fake.add_title(FILM)
    fake.offer(_film())
    fake.finish(fake.grab(_film()))
    app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
    item = TestClient(app).get(f"/download/{_token(secret_key)}").json()["item"]
    assert item["download_state"] == state


def _held_film_not_listed(fake, monkeypatch, tmp_path) -> None:
    """The engine holds the film's file and the library does not list it."""
    monkeypatch.setattr(confirm, "library_title", lambda *a: None)
    monkeypatch.setattr(status_routes, "library_title", lambda *a: None)
    fake._roots["movie"] = str(tmp_path / "films")
    fake.add_title(FILM)
    fake.offer(_film())
    fake.finish(fake.grab(_film()))


def test_the_page_of_a_held_film_that_cannot_play_says_why_and_offers_no_get(
    app_factory, conn, secret_key, fake, monkeypatch, tmp_path
):
    _held_film_not_listed(fake, monkeypatch, tmp_path)
    app = _app_with_real_templates(app_factory, conn)

    page = TestClient(app).get(f"/download/{_token(secret_key)}").text

    assert '<span class="share-pill__in">Plex isn’t set up</span>' in page
    assert "It’s here, but Plex isn’t set up yet" in page
    assert "data-dl" not in page
    assert "On its way" not in page


def test_get_pressed_for_a_held_film_that_cannot_play_says_why(
    app_factory, conn, secret_key, fake, monkeypatch, tmp_path
):
    _held_film_not_listed(fake, monkeypatch, tmp_path)

    resp = _post(app_factory, conn, _token(secret_key))

    assert resp.status_code == 409
    assert "Plex isn’t set up" in resp.json()["unplayable"]["note"]


@pytest.mark.parametrize(
    ("there", "badge"),
    [(False, "File can’t be found"), (True, None)],
    ids=["file gone", "file there"],
)
def test_the_poll_says_a_held_film_cannot_play_only_where_that_is_so(
    db_path, secret_key, fake, monkeypatch, tmp_path, there, badge
):
    client = _authed_client(db_path, secret_key)
    insert_settings(get_db(), plex_url="http://plex.example:32400", plex_token="token")
    _held_film_not_listed(fake, monkeypatch, tmp_path)
    if there:
        for file in fake.files_of(FILM):
            Path(file.path).parent.mkdir(parents=True)
            Path(file.path).write_bytes(b"film")

    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()

    assert (data["state"], data.get("unplayable", {}).get("badge")) == ("almost_ready", badge)


# --- the status poll ------------------------------------------------------------------------


def test_the_poll_shows_the_engine_download_with_its_progress(db_path, secret_key, fake):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.offer(_film())
    fake.progress(fake.grab(_film()), 1_000, bytes_per_second=100)
    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()
    assert (data["state"], data["progress"], data["title"]) == ("downloading", 75, "Paper Lanterns")


def test_the_poll_shows_a_season_the_engine_holds_as_ready(db_path, secret_key, fake):
    client = _authed_client(db_path, secret_key)
    fake.add_title(SHOW, frozenset({1}))
    release = Release(
        key=SHOW,
        guid="s1",
        indexer_id=1,
        indexer="Indexer A",
        name="Salt.Road.S01E01.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, 1),),
    )
    fake.offer(release)
    fake.finish(fake.grab(release))
    data = client.get(f"/api/download/status?service=sonarr&tmdb_id={SHOW.tmdb_id}").json()
    assert data["state"] == "ready"


@pytest.mark.parametrize(
    ("outcome", "server_down", "told"),
    [("client_busy", True, "news_server"), ("unnamed_packs", False, "unnamed_packs")],
)
def test_the_poll_says_what_became_of_the_last_search_as_the_downloads_list_does(
    db_path, secret_key, fake, outcome, server_down, told
):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.searched(FILM, outcome=outcome)
    if server_down:
        news_server.stalled(get_db(), now=NOW.isoformat())
    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()
    assert (data["state"], data["looking"], data["told"]) == ("searching", False, told)


def test_the_poll_while_the_engine_starts_is_unknown(db_path, secret_key, monkeypatch):
    client = _authed_client(db_path, secret_key)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()
    assert data["state"] == "unknown"


@pytest.mark.parametrize(
    ("noticed", "shown"),
    [
        (False, ("needs_attention", "Needs attention", None)),
        (True, ("almost_ready", "Waiting for space", "waiting")),
    ],
)
def test_the_poll_tells_a_film_held_for_room_as_the_downloads_list_does(
    db_path, secret_key, fake, noticed, shown
):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.offer(_film())
    fake.hold(fake.grab(_film()), "no_room: 4000 bytes needed, 0 free")
    if noticed:
        conn = get_db()
        conn.execute(
            "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key)"
            " VALUES ('/library/movies', 'limit', 'Paper Lanterns', 'movie:501')"
        )
        conn.commit()

    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()

    assert (data["state"], data["state_label"], data.get("space")) == shown
    assert data["held_for_room"] is True


def test_the_poll_says_how_much_of_a_held_film_came(db_path, secret_key, fake):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.offer(_film())
    ref = fake.grab(_film())
    fake.progress(ref, 1_000)
    fake.hold(ref, "The download is password protected")

    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()

    assert (data["state"], data["progress"]) == ("needs_attention", 75)


def test_the_poll_does_not_say_searching_while_the_list_cannot_be_built(
    db_path, secret_key, fake, monkeypatch
):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.offer(_film())
    fake.progress(fake.grab(_film()), 1_000)

    def fail() -> None:
        raise EngineError("down")

    monkeypatch.setattr(fake, "queue", fail)

    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()

    assert data["state"] == "unknown"
