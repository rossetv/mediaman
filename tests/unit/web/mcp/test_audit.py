from __future__ import annotations

from mediaman.web.mcp.audit import mcp_audit, mcp_play_event
from mediaman.web.mcp.caller import McpCaller

CALLER = McpCaller(
    user_id=1, username="alice", role="admin", connection_id=1, client_name="Claude on iPhone"
)


def test_an_audit_row_is_under_the_users_name_and_marked_via_claude(conn):
    mcp_audit(conn, CALLER, "kept", "item-1", "kept forever")
    conn.commit()

    row = conn.execute("SELECT action, actor, detail FROM audit_log").fetchone()
    assert row["actor"] == "alice"
    assert row["detail"] == "via Claude (Claude on iPhone): kept forever"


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
