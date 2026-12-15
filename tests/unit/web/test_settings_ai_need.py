"""The line by the AI switch in Settings: what the switch still needs from OpenAI."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from time import monotonic
from unittest.mock import MagicMock, patch

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.core.time import now_utc
from mediaman.services.openai import client as openai_client
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.testers import TEST_CACHE
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "settings_ai_need_harness.js"
NEEDS = "Needs an OpenAI key."
REFUSED = "OpenAI refused the key. Check it in the AI card."


@pytest.fixture
def client(app_factory, authed_client, conn, templates_stub, monkeypatch):
    monkeypatch.setattr(openai_client, "_refused_key", None)
    TEST_CACHE.clear()
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    return authed_client(app, conn)


def _line(client) -> tuple[bool, str, list[str]]:
    """Whether the line shows, its words and where its links go, as the page is served."""
    context = client.get("/settings?pane=1").json()
    env = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))
    html = env.get_template("settings/_sec_general.html").render(**context)
    tag = re.search(r'<div [^>]*id="setg-ai-need"[^>]*>', html)
    assert tag, "the line's place is always on the page"
    body = html[tag.end() :].split("</p>")[0]
    words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", body)).strip()
    return "is-open" in tag.group(0), words, re.findall(r'href="([^"]+)"', body)


def test_the_switch_on_with_no_key_says_it_needs_one_and_links_to_the_card(client) -> None:
    assert _line(client) == (True, NEEDS, ["#intg-ai"])


def test_the_switch_off_or_a_saved_key_needs_no_line(client, conn) -> None:
    insert_settings(conn, suggestions_enabled="false")
    assert _line(client)[0] is False
    conn.execute("DELETE FROM settings")
    insert_settings(conn, openai_api_key="sk-test")
    assert _line(client)[0] is False


def test_a_key_openai_refused_is_named_by_the_switch(client, conn, monkeypatch) -> None:
    insert_settings(conn, openai_api_key="sk-test", suggestions_enabled="false")
    monkeypatch.setattr(openai_client, "_refused_key", openai_client._digest("sk-test"))
    monkeypatch.setattr(openai_client, "_refused_at", monotonic())
    assert _line(client) == (True, REFUSED, ["#intg-ai"])


def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_line_follows_the_switch_as_it_is_flipped_and_put_back() -> None:
    out = _run("flip")
    assert out["off"] == {"open": False, "text": NEEDS}
    assert out["on"] == {"open": True, "text": NEEDS}
    assert out["keyed"] == {"open": True, "text": NEEDS}
    assert out["discarded"]["open"] is False


def test_a_saved_key_ends_the_need_and_a_new_key_ends_the_refusal() -> None:
    out = _run("saved")
    assert out["keySaved"]["open"] is False
    assert out["otherSave"] == {"open": True, "text": REFUSED}
    assert out["newKey"]["open"] is False
    assert out["keyCleared"] == {"open": True, "text": NEEDS}


def test_a_passing_check_of_the_saved_key_takes_the_refused_line_away_and_a_failing_one_keeps_it() -> (
    None
):
    out = _run("tested")
    assert out["passed"]["open"] is False
    assert out["failed"] == {"open": True, "text": REFUSED}


def test_a_passing_openai_test_forgets_the_refusal_of_that_key(client, conn, monkeypatch) -> None:
    insert_settings(conn, openai_api_key="sk-validkey1234")
    monkeypatch.setattr(openai_client, "_refused_key", openai_client._digest("sk-validkey1234"))
    monkeypatch.setattr(openai_client, "_refused_at", monotonic())
    answer = MagicMock(status_code=200, headers={}, _content=b"{}", _content_consumed=True)
    with patch("mediaman.services.infra.http.client._core._dispatch", return_value=answer):
        assert client.post("/api/settings/test/openai").json()["ok"] is True
    assert openai_client.key_refused(conn) is False


def test_a_refused_key_is_not_hidden_by_a_passing_test_kept_from_before(
    client, conn, monkeypatch
) -> None:
    insert_settings(conn, openai_api_key="sk-validkey1234")
    TEST_CACHE["openai"] = (monotonic() + 100, {"ok": True}, 200)
    monkeypatch.setattr(openai_client, "_refused_key", openai_client._digest("sk-validkey1234"))
    monkeypatch.setattr(openai_client, "_refused_at", monotonic())
    answer = MagicMock(status_code=200, headers={}, _content=b"{}", _content_consumed=True)
    with patch("mediaman.services.infra.http.client._core._dispatch", return_value=answer) as sent:
        assert client.post("/api/settings/test/openai?auto=1").json()["ok"] is True
    assert sent.call_count == 1


def test_the_line_names_claude_when_claude_is_the_provider(client, conn) -> None:
    insert_settings(conn, ai_provider="anthropic", openai_api_key="sk-test")
    assert _line(client) == (True, "Needs a Claude key.", ["#intg-ai"])


NEAR = "This month’s AI spending is near its limit. See the AI card."
OVER = "This month’s AI spending has reached its limit; new AI work is paused until"


def test_the_budget_line_stays_while_the_switch_is_flipped_and_settings_are_saved() -> None:
    out = _run("budget")
    assert out["nearOff"]["open"] is True and out["nearSaved"]["open"] is True
    assert out["nearSaved"]["text"] == NEAR
    assert out["overOff"]["open"] is True and out["overSaved"]["open"] is True
    assert out["overSaved"]["text"].startswith(OVER) and "1 January" in out["overSaved"]["text"]


def test_a_month_over_the_cap_says_new_ai_work_is_paused_not_that_it_is_near(client, conn) -> None:
    month = now_utc().strftime("%Y-%m")
    insert_settings(conn, openai_api_key="sk-test", ai_monthly_budget="100")
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 1, 90)",
        (month,),
    )
    conn.commit()
    assert _line(client)[1] == NEAR
    conn.execute("UPDATE ai_usage SET cost_usd = 100")
    conn.commit()
    assert _line(client)[1].startswith(OVER)
