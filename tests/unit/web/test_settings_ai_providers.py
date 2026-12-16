"""Settings for the AI of either provider: the Anthropic key, the provider chosen, each
job's model and effort, the Anthropic key test, and what the settings page is given."""

from __future__ import annotations

from functools import partial
from time import monotonic

import anthropic
import httpx2
import pytest

from mediaman.app_factory import create_app
from mediaman.db import set_connection
from mediaman.services.ai import claude
from mediaman.services.ai.models import ANTHROPIC, OPENAI
from mediaman.services.ai.usage import Usage, log_usage
from mediaman.services.rate_limit.instances import SETTINGS_TEST_LIMITER, SETTINGS_WRITE_LIMITER
from mediaman.web.routes.settings import router, testers
from mediaman.web.routes.settings.testers import TEST_CACHE
from tests.helpers.factories import insert_settings

KEY = "sk-ant-fake-key-1234"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    SETTINGS_WRITE_LIMITER.reset()
    SETTINGS_TEST_LIMITER.reset()
    TEST_CACHE.clear()
    monkeypatch.setattr(claude, "_refused_key", None)
    yield
    TEST_CACHE.clear()


@pytest.fixture
def client(app_factory, authed_client, conn, templates_stub):
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    return authed_client(app, conn, with_reauth=True)


@pytest.fixture
def anthropic_answers(monkeypatch):
    """Make the Anthropic SDK in the key test reach a fake API that answers *status*; returns
    the paths it was asked for."""
    asked: list[str] = []
    answer = {"status": 200}

    def handler(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        if answer["status"] == 200:
            return httpx2.Response(200, json={"data": [], "has_more": False})
        return httpx2.Response(answer["status"], json={"type": "error", "error": {}})

    real = anthropic.Anthropic
    monkeypatch.setattr(
        testers.anthropic,
        "Anthropic",
        partial(real, http_client=httpx2.Client(transport=httpx2.MockTransport(handler))),
    )
    return answer, asked


def _stored(conn, key):
    return conn.execute("SELECT value, encrypted FROM settings WHERE key = ?", (key,)).fetchone()


def test_the_anthropic_key_is_stored_encrypted_and_read_back_masked(client, conn):
    assert client.put("/api/settings", json={"anthropic_api_key": KEY}).status_code == 200
    row = _stored(conn, "anthropic_api_key")
    assert row["encrypted"] == 1 and KEY not in row["value"]
    assert client.get("/api/settings").json()["anthropic_api_key"] == "****"


@pytest.mark.parametrize(
    ("field", "value", "status"),
    [
        ("anthropic_model", "claude-opus-5-5", 200),
        ("anthropic_model", "gpt-6.2-sol", 422),
        ("anthropic_search_model", "claude-haiku-5-5", 200),
        ("anthropic_search_model", "claude-evil", 422),
        ("ai_picks_effort", "high", 200),
        ("ai_search_effort", "extreme", 422),
        ("ai_search_effort", "none", 200),
        ("anthropic_picks_effort", "xhigh", 200),
        # No Claude model answers with no thinking at all.
        ("anthropic_search_effort", "none", 422),
    ],
)
def test_a_model_or_effort_is_taken_only_from_what_is_offered(client, conn, field, value, status):
    assert client.put("/api/settings", json={field: value}).status_code == status
    row = _stored(conn, field)
    assert (row["value"] if row else None) == (value if status == 200 else None)


def test_a_replaced_model_saved_earlier_reads_back_as_its_successor(client, conn):
    insert_settings(conn, openai_model="gpt-6.2-astra")
    assert client.get("/api/settings").json()["openai_model"] == "gpt-6.3-astra"


def test_switching_to_a_provider_with_no_key_is_refused_and_nothing_is_saved(client, conn):
    resp = client.put("/api/settings", json={"ai_provider": "anthropic", "ai_picks_effort": "high"})
    assert resp.status_code == 422
    assert resp.json()["error"] == "ai_key_missing"
    assert resp.json()["detail"][0]["loc"] == ["body", "ai_provider"]
    assert _stored(conn, "ai_provider") is None and _stored(conn, "ai_picks_effort") is None


def test_switching_with_the_key_sent_alongside_or_saved_before_is_saved(client, conn):
    sent = {"ai_provider": "anthropic", "anthropic_api_key": KEY}
    assert client.put("/api/settings", json=sent).status_code == 200
    assert _stored(conn, "ai_provider")["value"] == "anthropic"
    insert_settings(conn, openai_api_key="sk-openai-saved")
    assert client.put("/api/settings", json={"ai_provider": "openai"}).status_code == 200
    assert _stored(conn, "ai_provider")["value"] == "openai"


def test_switching_back_to_openai_with_no_openai_key_is_refused(client, conn):
    insert_settings(conn, ai_provider="anthropic", anthropic_api_key=KEY)
    assert client.put("/api/settings", json={"ai_provider": "openai"}).status_code == 422


def test_a_switch_that_clears_the_new_providers_key_is_refused(client, conn):
    insert_settings(conn, anthropic_api_key=KEY)
    sent = {"ai_provider": "anthropic", "anthropic_api_key": "__CLEAR__"}
    assert client.put("/api/settings", json=sent).status_code == 422


def test_sending_the_provider_already_chosen_needs_no_key(client, conn):
    assert client.put("/api/settings", json={"ai_provider": "openai"}).status_code == 200


def test_switching_provider_needs_a_recent_password(app_factory, authed_client, conn):
    insert_settings(conn, anthropic_api_key=KEY)
    client = authed_client(app_factory(router, conn=conn), conn, with_reauth=False)
    resp = client.put("/api/settings", json={"ai_provider": "anthropic"})
    assert resp.status_code == 403 and resp.json()["reauth_required"] is True


def test_a_good_anthropic_key_passes_its_test_and_ends_its_refusal(
    client, conn, anthropic_answers, monkeypatch
):
    insert_settings(conn, anthropic_api_key=KEY)
    monkeypatch.setattr(claude, "_refused_key", claude._digest(KEY))
    monkeypatch.setattr(claude, "_refused_at", monotonic())
    _, asked = anthropic_answers
    assert client.post("/api/settings/test/anthropic").json()["ok"] is True
    assert asked == ["/v1/models"]
    assert claude.key_refused(conn) is False


@pytest.mark.parametrize(("status", "error"), [(401, "auth_failed"), (500, "other: HTTP 500")])
def test_a_key_anthropic_turns_down_fails_its_test_and_says_why(
    client, conn, anthropic_answers, status, error
):
    insert_settings(conn, anthropic_api_key=KEY)
    anthropic_answers[0]["status"] = status
    body = client.post("/api/settings/test/anthropic").json()
    assert body["ok"] is False and body["error"] == error


def test_a_typed_anthropic_key_is_tested_without_saving_it(client, conn, anthropic_answers):
    resp = client.post("/api/settings/test/anthropic", json={"anthropic_api_key": KEY})
    assert resp.json()["ok"] is True
    assert _stored(conn, "anthropic_api_key") is None


def test_no_anthropic_key_fails_the_test_without_asking_anthropic(client, anthropic_answers):
    assert client.post("/api/settings/test/anthropic").json()["ok"] is False
    assert anthropic_answers[1] == []


def test_a_refused_anthropic_key_is_not_hidden_by_a_pass_kept_from_before(
    client, conn, anthropic_answers, monkeypatch
):
    insert_settings(conn, anthropic_api_key=KEY)
    TEST_CACHE["anthropic"] = (monotonic() + 100, {"ok": True}, 200)
    monkeypatch.setattr(claude, "_refused_key", claude._digest(KEY))
    monkeypatch.setattr(claude, "_refused_at", monotonic())
    client.post("/api/settings/test/anthropic?auto=1")
    assert anthropic_answers[1] == ["/v1/models"]


def test_the_settings_page_is_given_each_providers_refusal_the_choice_and_this_months_use(
    client, conn, monkeypatch
):
    insert_settings(conn, ai_provider="anthropic", anthropic_api_key=KEY)
    monkeypatch.setattr(claude, "_refused_key", claude._digest(KEY))
    monkeypatch.setattr(claude, "_refused_at", monotonic())
    log_usage("picks", "anthropic", "claude-opus-5-5", 1.0, Usage(input=1_000_000), conn)

    page = client.get("/settings?pane=1").json()
    assert page["settings"]["ai_provider"] == "anthropic"
    assert page["ai_key_refused"] == {"openai": False, "anthropic": True}
    assert page["ai_key_state"] == "refused"
    assert page["ai_provider_name"] == "Claude"
    assert page["ai_usage"]["anthropic"]["calls"] == 1
    assert page["ai_usage"]["anthropic"]["cost_usd"] == pytest.approx(4.0)
    # The admin signed in, so is active, but has played nothing: picks are made for no one yet.
    assert (page["ai_people"], page["ai_active_people"], page["ai_picks_people"]) == (1, 1, 0)


def test_with_nothing_chosen_the_settings_page_says_openai(client):
    assert client.get("/settings?pane=1").json()["settings"]["ai_provider"] == "openai"


def test_every_template_can_list_the_models_of_each_provider(conn):
    set_connection(conn)
    env = create_app().state.templates.env
    listed = env.from_string(
        "{% for p in ['openai', 'anthropic'] %}{{ ai_models[p].defaults.picks.model }} "
        "{{ ai_models[p].models | length }} {% endfor %}"
    ).render()
    assert listed.split() == [
        "gpt-6.2-sol",
        str(len(OPENAI)),
        "claude-sonnet-5-5",
        str(len(ANTHROPIC)),
    ]
