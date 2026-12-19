"""A TV's browser opening the site's front door is sent to /tv; nothing else is."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_must_change_password
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import init_db, set_connection
from mediaman.web import register_security_middleware
from mediaman.web.cookies import HOST_SESSION_COOKIE

SAMSUNG = (
    "Mozilla/5.0 (SMART-TV; Linux; Tizen 9.0) AppleWebKit/537.36 (KHTML, like Gecko) "
    "SamsungBrowser/8.0 Chrome/120.0.6099.5 TV Safari/537.36"
)
LG = (
    "Mozilla/5.0 (Linux; NetCast; U) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/87.0.3945.79 Safari/537.36 SmartTV/10.0 Colt/2.0"
)
LG_WEBOS = (
    "Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/94.0.4606.128 Safari/537.36 WebAppManager"
)
DESKTOP = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
SONY = (
    "Opera/9.80 (Linux mips; U; InettvBrowser/2.2 (00014A;SonyDTV115;0002;0100) "
    "KDL-40EX720; CC/DEU; en) Presto/2.10.250 Version/11.60"
)
PHILIPS = "Mozilla/5.0 (X11; Linux i686) AppleWebKit/534.24 (KHTML, like Gecko) NETTV/4.0.2"
PANASONIC = "HbbTV/1.1.1 (;Panasonic;VIERA 2013;1.0;;) Mozilla/5.0 Viera/3.0"
PANASONIC_VIERA = "Mozilla/5.0 (X11; Linux armv7l) AppleWebKit/537.36 Viera/4.0 Chrome/79.0"
HISENSE = (
    "Mozilla/5.0 (Linux; Android 9; Hisense 4K TV) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/80.0.3987.162 Safari/537.36"
)
FIRE_TV = (
    "Mozilla/5.0 (Linux; Android 9; AFTMM Build/PS7233; wv) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/88.0.4324.152 Mobile Safari/537.36"
)
ANDROID_TV = (
    "Mozilla/5.0 (Linux; Android 11; Android TV Build/RTT2) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/100.0.4896.127 Safari/537.36"
)
TIZEN_WATCH = (
    "Mozilla/5.0 (Linux; Tizen 5.5; SAMSUNG SM-R800) AppleWebKit/537.36 "
    "(KHTML, like Gecko) SamsungBrowser/2.2 Chrome/56.0.2924.0 Mobile Safari/537.36"
)
TIZEN_PHONE = (
    "Mozilla/5.0 (Linux; Tizen 2.4; SAMSUNG SM-Z130H) AppleWebKit/537.3 "
    "(KHTML, like Gecko) SamsungBrowser/1.0 Mobile Safari/537.3"
)
HISENSE_PHONE = (
    "Mozilla/5.0 (Linux; Android 10; Hisense Infinity H50) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"
)
HISENSE_PHONE_MIXED_CASE = HISENSE_PHONE.replace("Hisense", "HISENSE").replace("Mobile", "MOBILE")
HISENSE_VIDAA = (
    "Mozilla/5.0 (Linux; Hisense; VIDAA 5.0) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/94.0.4606.128 Safari/537.36"
)
HISENSE_NON_ANDROID_TV = (
    "HbbTV/1.4.1 (+DRM;Hisense;HE55A7;V0.01;;) Mozilla/5.0 (Linux; U) AppleWebKit/537.36"
)
HISENSE_MOBILE_TV = (
    "Mozilla/5.0 (Linux; Android 10; Hisense Smart TV) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/100.0.4896.127 Mobile Safari/537.36"
)
HISENSE_TABLET = (
    "Mozilla/5.0 (Linux; Android 12; Hisense Pad HS10) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
FIREFOX_ANDROID_TV = "Mozilla/5.0 (Android 11; TV; rv:128.0) Gecko/128.0 Firefox/128.0"
FIREFOX_ANDROID_PHONE = "Mozilla/5.0 (Android 14; Mobile; rv:128.0) Gecko/128.0 Firefox/128.0"
FIREFOX_ANDROID_TABLET = "Mozilla/5.0 (Android 14; Tablet; rv:128.0) Gecko/128.0 Firefox/128.0"
SAMSUNG_TV_MOBILE = SAMSUNG.replace("Safari/537.36", "Mobile Safari/537.36")
ANDROID_PHONE = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
ANDROID_PHONE_AFT = ANDROID_PHONE.replace("Pixel 8", "SM-A515F; crAFT")


@pytest.fixture
def client(db_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    conn = init_db(str(db_path))
    set_connection(conn)
    app = FastAPI()
    register_security_middleware(app)

    @app.get("/")
    @app.get("/login")
    @app.post("/login")
    @app.get("/watch/play/{key}")
    @app.get("/tv")
    def _page():
        return {"ok": True}

    c = TestClient(app)
    c.conn = conn
    return c


@pytest.mark.parametrize(
    "agent",
    [
        SAMSUNG,
        LG,
        LG_WEBOS,
        SONY,
        PHILIPS,
        PANASONIC,
        PANASONIC_VIERA,
        HISENSE,
        FIRE_TV,
        ANDROID_TV,
        SAMSUNG_TV_MOBILE,
        HISENSE_VIDAA,
        HISENSE_NON_ANDROID_TV,
        HISENSE_MOBILE_TV,
        FIREFOX_ANDROID_TV,
    ],
)
@pytest.mark.parametrize("path", ["/", "/login", "/login?out=1"])
def test_a_tv_at_the_front_door_goes_to_tv(client, agent, path):
    resp = client.get(path, headers={"User-Agent": agent}, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/tv"


@pytest.mark.parametrize(
    "agent",
    [
        DESKTOP,
        IPHONE,
        "",
        TIZEN_WATCH,
        TIZEN_PHONE,
        ANDROID_PHONE,
        ANDROID_PHONE_AFT,
        HISENSE_PHONE,
        HISENSE_PHONE_MIXED_CASE,
        HISENSE_TABLET,
        FIREFOX_ANDROID_PHONE,
        FIREFOX_ANDROID_TABLET,
    ],
)
def test_other_browsers_stay_on_the_site(client, agent):
    assert client.get("/", headers={"User-Agent": agent}, follow_redirects=False).status_code == 200


def test_an_address_opened_on_purpose_stays(client):
    headers = {"User-Agent": SAMSUNG}
    assert client.get("/watch/play/12", headers=headers, follow_redirects=False).status_code == 200
    assert client.get("/tv", headers=headers, follow_redirects=False).status_code == 200
    assert client.post("/login", headers=headers, follow_redirects=False).status_code == 200


def test_a_tv_signed_in_as_a_flagged_admin_goes_to_tv_not_the_password_form(client):
    create_user(client.conn, "alice", "correct-password-99", enforce_policy=False)
    set_must_change_password(client.conn, "alice", True)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(client.conn, "alice"))
    resp = client.get("/", headers={"User-Agent": LG}, follow_redirects=False)
    assert resp.headers["location"] == "/tv"
