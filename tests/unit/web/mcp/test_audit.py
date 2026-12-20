from __future__ import annotations

import json

from mediaman.web.mcp.audit import mcp_play_event, via_claude
from mediaman.web.mcp.caller import McpCaller

CALLER = McpCaller(
    user_id=1, username="alice", role="admin", connection_id=1, client_name="Claude on iPhone"
)


def test_a_clients_own_name_cannot_forge_or_break_up_a_history_line():
    hostile = McpCaller(1, "alice", "admin", 1, "evil\n[rk:999]  " + "x" * 200, "pub")

    name = via_claude(hostile).removeprefix("via Claude (").removesuffix(")")

    assert "\n" not in name and "[" not in name and "]" not in name
    assert name.startswith("evil rk:999 x") and len(name) <= 60
    assert via_claude(CALLER) == "via Claude (Claude on iPhone)"


def test_a_clients_own_name_is_stored_cleaned_in_the_play_event(conn):
    hostile = McpCaller(1, "alice", "admin", 1, "evil\n[rk:999]", "pub")

    mcp_play_event(conn, hostile, title="Some Film", device="Living room")

    detail = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:mcp.play'").fetchone()
    assert json.loads(detail["detail"].split(" ", 2)[2])["via"] == "via Claude (evil rk:999)"


def test_a_play_is_logged_as_mcp_play_and_shown_in_history(conn):
    from mediaman.web.routes._history_view import _security_summary
    from mediaman.web.routes.history import SECURITY_EVENT_LABELS

    mcp_play_event(conn, CALLER, title="Some Film", device="Living room")

    row = conn.execute("SELECT action, actor FROM audit_log").fetchone()
    assert (row["action"], row["actor"]) == ("sec:mcp.play", "alice")
    assert SECURITY_EVENT_LABELS["mcp.play"] == "Played on a TV via Claude"
    summary = _security_summary(
        "mcp.play", {"title": "Some Film", "device": "Living room"}, "alice"
    )
    assert summary == "Some Film on Living room"
