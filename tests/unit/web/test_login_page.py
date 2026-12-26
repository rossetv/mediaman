"""The sign-in page: what the server tells it to draw, and login.js run under node against a fake DOM."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from tests.helpers.factories import insert_settings
from tests.helpers.node_batch import run_harness

_WEB = Path(mediaman.web.__file__).parent
HARNESS = Path(__file__).parent / "js" / "login_harness.js"
_SIGNED_OUT = "Signed out. See you soon."


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(_WEB / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    create_user(conn, "admin", "correct horse battery 1", enforce_policy=False)
    return TestClient(app)


def _run(scenario: str, **opts) -> dict:
    return run_harness(HARNESS, scenario, json.dumps(opts))


def _message(html: str) -> str:
    """The class of the line that says why a sign-in was refused, the offline one aside."""
    found = re.findall(r'<div class="(login-msg[^"]*)" id="login-refused" role="alert">', html)
    assert len(found) == 1, found
    return found[0]


def test_the_page_says_signed_out_only_after_a_log_out(client):
    after = client.get("/login?out=1").text
    assert _SIGNED_OUT in after and "is-out" in after
    # the live region comes empty, for login.js to fill once it is up
    region = re.search(r'<span class="sub-out" role="status"[^>]*>(.*?)</span>', after, re.S)[1]
    assert _SIGNED_OUT not in region
    for plain in (client.get("/login").text, client.get("/login?out=0").text):
        assert _SIGNED_OUT not in plain and "is-out" not in plain


def test_the_page_says_a_session_was_dropped_for_safety_only_when_it_was(client):
    line = "You were signed out for safety. Please sign in again."
    assert line in client.get("/login?out=safety").text
    for plain in (client.get("/login").text, client.get("/login?out=1").text):
        assert line not in plain


def test_a_rate_limited_sign_in_is_drawn_as_a_wait_and_not_as_a_wrong_password(client):
    for name in ("a", "b", "c", "d", "e"):
        wrong = client.post("/login", data={"username": name, "password": "wrong"})
    limited = client.post("/login", data={"username": "admin", "password": "wrong"})

    assert limited.status_code == 429
    assert _message(limited.text) == "login-msg is-wait"
    assert "is-bad" not in limited.text
    # a wrong password marks the field and is not a wait
    assert _message(wrong.text) == "login-msg"
    assert '<div class="login-box is-bad">' in wrong.text


def test_the_page_runs_login_js_at_its_end_and_not_deferred(client):
    html = client.get("/login").text
    tag = re.search(r'<script src="/static/js/login\.js[^"]*"[^>]*>', html)
    assert tag and "defer" not in tag[0] and "async" not in tag[0]
    assert html.index(tag[0]) > html.index('id="login-down"')


def test_a_stale_arrival_flag_is_removed_as_the_page_loads():
    out = _run("load", stored={"mm.arrive": '{"t":1,"sky":[]}', "other": "kept"})
    assert out["stored"] == {"other": "kept"}


def test_signing_in_leaves_watch_the_time_and_where_each_light_was():
    out = _run("submit")
    assert out["sent"] == {"posted": True, "busy": True}
    assert out["flag"]["sky"] == ["matrix(1.02, 0, 0, 1.02, 12, 8)", "none"]
    assert isinstance(out["flag"]["t"], int) and out["flag"]["t"] > 0


@pytest.mark.parametrize(
    ("href", "flag"),
    [
        ("https://mm.test/login?next=%2F%3Fq%3Dx", True),
        ("https://mm.test/login?next=%2Fsettings", False),
    ],
)
def test_only_a_sign_in_that_lands_on_watch_leaves_the_flag(href, flag):
    out = _run("submit", href=href)
    assert out["sent"]["posted"] is True
    assert (out["flag"] is not None) is flag


_FADE = re.compile(r"@view-transition\s*\{\s*navigation:\s*auto;?\s*\}")


@pytest.mark.parametrize(
    ("href", "fades"),
    [
        ("https://mm.test/login", True),
        ("https://mm.test/login?next=%2Fsettings", False),
    ],
)
def test_only_a_sign_in_that_lands_on_watch_fades_the_page_out(href, fades):
    sheets = _run("submit", href=href)["sheets"]
    assert [bool(_FADE.fullmatch(s.strip())) for s in sheets] == ([True] if fades else [])


def test_only_a_page_that_refused_a_sign_in_takes_the_fade_from_the_page_that_sent_it(client):
    # The page that posted opted in to fade away; one that is not opted in too would abort it
    # with an error in the console, and cut in. Asked for in the head, before the first paint.
    fade_in = re.compile(r'<script src="/static/js/fade-in\.js[^"]*"></script>')
    refused = client.post("/login", data={"username": "admin", "password": "wrong"}).text
    tag = fade_in.search(refused)
    assert tag and refused.index(tag[0]) < refused.index("</head>")
    for plain in ("/login", "/login?out=1", "/login?out=safety"):
        assert not fade_in.search(client.get(plain).text)


@pytest.mark.parametrize("opts", [{"refused": "Invalid username or password."}, {}, {"out": True}])
def test_the_page_stays_opted_out_of_the_fade_until_a_sign_in_is_sent(opts):
    # Opted in as it stands, the move off it by any link would abort with an error in the console.
    assert _run("load", **opts)["sheets"] == []


def test_a_page_that_refused_a_sign_in_fades_out_on_the_next_one():
    sheets = _run("submit", refused="Invalid username or password.")["sheets"]
    assert [bool(_FADE.fullmatch(s.strip())) for s in sheets] == [True]


def test_a_sign_in_that_is_not_sent_does_not_fade_the_page_out():
    assert _run("empty", username="")["sheets"] == []
    assert _run("submit", offline=True)["sheets"] == []


def test_offline_the_form_does_not_post_and_says_so_in_place_of_the_refusal():
    out = _run("submit", offline=True, refused="Invalid username or password.")
    # not sent, so the password stays and the submit guard never marks the form busy
    assert out["sent"] == {"posted": False, "busy": False}
    assert out["flag"] is None
    assert out["down"] is False and out["refusedShown"] is False and out["bad"] is False
    # one line before and one after: the card stays where it is
    assert out["room"] == {"on": True, "dc": "0px", "df": "0px"}


def test_an_empty_field_is_said_and_given_the_focus_and_nothing_is_posted():
    out = _run("empty", username="rosa", password="")
    assert (out["sent"], out["line"], out["focused"], out["flag"]) == (
        {"posted": False, "busy": False},
        True,
        "password",
        False,
    )
    out = _run("empty", username="", password="secret")
    assert (out["sent"]["posted"], out["line"], out["focused"]) == (False, True, "username")


def test_a_filled_form_is_posted_as_before():
    out = _run("empty")
    assert (out["sent"]["posted"], out["line"]) == (True, False)


def test_a_refusal_makes_room_for_its_line_from_where_the_page_was():
    out = _run("load", refused="Invalid username or password.")
    # without the line the card sat 25px lower and the form 50px nearer the card's top
    assert out["room"] == {"on": True, "dc": "25px", "df": "-50px"}
    assert _run("load")["room"]["on"] is False


def test_the_signed_out_mark_leaves_the_address_and_the_rest_stays():
    out = _run("load", href="https://mm.test/login?out=1&next=%2Fkeep#here")
    assert out["replaced"] == ["/login?next=%2Fkeep#here"]
    assert _run("load", href="https://mm.test/login?next=%2F")["replaced"] == []


def test_the_signed_out_line_is_put_in_its_live_region_once_the_page_is_up():
    assert _run("load", out=True)["out"] == ["", _SIGNED_OUT]


def test_offline_tapped_again_the_line_is_said_again_and_the_password_has_the_focus():
    out = _run("offlineTwice", offline=True)
    assert out["again"] is True and out["sameBeforeFrame"] is True
    assert out["focused"] == "password"


def test_a_sign_in_unanswered_after_a_while_says_it_is_opening_the_library():
    out = _run("hold")
    assert out["atOnce"] == {"hold": False, "said": ""}
    assert out["late"] == {"hold": True, "said": "Opening your library\u2026"}
    # a post no longer under way says nothing more
    assert _run("hold", released=True)["late"] == {"hold": False, "said": ""}


_REFUSED = "Invalid username or password."
_NONE = {"invalid": None, "describedby": None}
_REFUSAL = {"invalid": "true", "describedby": "login-refused"}


def test_a_refusal_ties_its_line_to_both_fields_and_marks_them_invalid():
    both = _run("load", refused=_REFUSED)["aria"]
    assert both == {"username": _REFUSAL, "password": _REFUSAL}
    assert _run("load")["aria"] == {"username": _NONE, "password": _NONE}


def test_the_empty_line_replaces_the_refusal_on_the_field_that_is_empty():
    out = _run("empty", refused=_REFUSED, username="rosa", password="")
    assert out["aria"] == {
        "username": _NONE,
        "password": {"invalid": "true", "describedby": "login-empty"},
    }
    out = _run("empty", refused=_REFUSED, username="", password="secret")
    assert out["aria"]["username"] == {"invalid": "true", "describedby": "login-empty"}
    assert out["aria"]["password"] == _NONE


def test_a_post_that_cannot_go_leaves_no_field_marked_from_the_refusal():
    out = _run("submit", offline=True, refused=_REFUSED)
    assert out["aria"] == {"username": _NONE, "password": _NONE}


def test_typing_in_the_password_clears_its_invalid_mark_and_keeps_the_line_it_is_tied_to():
    out = _run("typing", refused=_REFUSED)["aria"]
    assert out["password"] == {"invalid": None, "describedby": "login-refused"}


def test_the_server_ties_a_wrong_password_to_the_fields_and_a_first_visit_not_at_all(client):
    wrong = client.post("/login", data={"username": "admin", "password": "wrong"}).text
    for field in ("username", "password"):
        tag = re.search(rf'<input[^>]*id="{field}"[^>]*>', wrong, re.S)[0]
        assert 'aria-invalid="true"' in tag and 'aria-describedby="login-refused"' in tag
    assert 'id="login-refused" role="alert"' in wrong
    fresh = client.get("/login").text
    assert "aria-invalid" not in fresh and "login-refused" not in fresh


def test_a_rate_limited_sign_in_marks_no_field_invalid(client):
    for name in ("a", "b", "c", "d", "e"):
        client.post("/login", data={"username": name, "password": "wrong"})
    limited = client.post("/login", data={"username": "admin", "password": "wrong"}).text
    assert "aria-invalid" not in limited


def test_typing_in_the_username_clears_its_invalid_mark_and_leaves_the_password_marked():
    out = _run("typing", refused=_REFUSED, field="username")["aria"]
    assert out["username"] == {"invalid": None, "describedby": "login-refused"}
    assert out["password"] == _REFUSAL


def test_the_passkey_is_drawn_only_at_the_address_passkeys_are_made_for(client, conn):
    assert 'id="signin-pk"' not in client.get("/login").text
    insert_settings(conn, base_url="https://testserver")

    here = client.get("/login").text
    # hidden until the script finds the browser can use one
    assert re.search(r'<div class="login-form" data-passkey hidden>', here)
    assert 'id="signin-pk"' in here and 'autocomplete="username webauthn"' in here
    assert "autofocus" not in here
    elsewhere = client.get("/login", headers={"host": "192.0.2.7"}).text
    assert 'id="signin-pk"' not in elsewhere


def test_while_passwords_are_blocked_the_page_says_a_passkey_still_works(client, conn):
    insert_settings(conn, base_url="https://testserver")
    for name in ("a", "b", "c", "d", "e"):
        client.post("/login", data={"username": name, "password": "wrong"})

    blocked = client.post("/login", data={"username": "admin", "password": "wrong"}).text

    assert re.search(r"Too many wrong passwords\. Try again in \d+ minutes?\.", blocked)
    assert "A passkey still works." in blocked and 'id="signin-pk"' in blocked
    assert "autofocus" not in blocked


def test_a_second_step_left_too_long_is_said(client):
    assert "That took too long." in client.get("/login?again=1").text
    assert "That took too long." not in client.get("/login").text
