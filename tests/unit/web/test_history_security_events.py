"""Tests for the security-event surface in the history API.

Covers:
- ``GET /api/history?action=security`` returns every ``sec:*`` row.
- A row's ``is_security`` flag is True for ``sec:*`` actions and the
  badge / label do not get clobbered by the media-action defaults.
"""

from __future__ import annotations

from mediaman.shared.audit import security_event
from mediaman.web.routes.history import router as history_router
from tests.helpers.factories import insert_admin_user, insert_audit_log


def _add_media_audit(conn, action: str = "scanned") -> None:
    insert_audit_log(conn, media_item_id="m1", action=action)


class TestSecurityFilter:
    def test_security_filter_returns_only_sec_events(self, app_factory, authed_client, conn):
        app = app_factory(history_router, conn=conn)
        client = authed_client(app, conn)

        # Mix of media + security events.
        _add_media_audit(conn, action="scanned")
        _add_media_audit(conn, action="deleted")
        security_event(conn, event="login.success", actor="admin", ip="127.0.0.1")
        security_event(conn, event="settings.write", actor="admin", ip="127.0.0.1")

        resp = client.get("/api/history?action=security")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        for item in body["items"]:
            assert item["action"].startswith("sec:")
            assert item["is_security"] is True

    def test_the_sign_ins_and_people_filters_hold_what_guards_an_account(
        self, app_factory, authed_client, conn
    ):
        app = app_factory(history_router, conn=conn)
        client = authed_client(app, conn)
        sign_ins = {
            "login.code_failed",
            "login.second_step",
            "reauth.passkey",
            "passkey.added",
            "passkey.removed",
            "two_step.on",
            "two_step.off",
            "codes.made",
            "mcp.window_opened",
            "mcp.connected",
            "mcp.refused",
        }
        for event in sign_ins | {"user.sign_in_reset"}:
            security_event(conn, event=event, actor="admin")

        def listed(group: str) -> dict[str, str]:
            items = client.get(f"/api/history?action={group}").json()["items"]
            return {i["action"].removeprefix("sec:"): i["line_title"] for i in items}

        assert set(listed("sign_ins")) == sign_ins
        assert listed("sign_ins")["login.second_step"] == "Password accepted, second step asked"
        assert set(listed("people")) == {"user.sign_in_reset"}
        # each has words of its own, not its code name
        assert not [e for e, words in (listed("sign_ins") | listed("people")).items() if e in words]

    def test_an_event_about_a_person_names_their_page_until_they_are_deleted(
        self, app_factory, authed_client, conn
    ):
        app = app_factory(history_router, conn=conn)
        client = authed_client(app, conn)
        insert_admin_user(conn, username="bob", role="viewer")
        bob = conn.execute("SELECT id FROM admin_users WHERE username = 'bob'").fetchone()[0]
        for event in ("user.asking", "user.signed_out", "user.deleted"):
            security_event(conn, event=event, actor="admin", detail={"target_username": "bob"})

        items = client.get("/api/history?action=people").json()["items"]

        assert {i["action"].removeprefix("sec:user."): i["person"] for i in items} == {
            "asking": bob,
            "signed_out": bob,
            "deleted": None,
        }

    def test_what_the_server_s_command_did_is_no_account_s_and_names_whom_it_was_for(
        self, app_factory, authed_client, conn
    ):
        app = app_factory(history_router, conn=conn)
        client = authed_client(app, conn)
        security_event(
            conn, event="user.sign_in_reset", actor="cli", detail={"target_username": "bob"}
        )
        security_event(conn, event="settings.write", actor="cli", detail={"keys": ["base_url"]})

        items = client.get("/api/history").json()["items"]

        assert [i["who"]["kind"] for i in items] == ["system", "system"]
        assert items[1]["summary"] == "bob"
        for item in items:
            who = next(f for f in item["fields"] if f["key"] == "who")
            assert who["value"] == "The command line"

    def test_default_history_includes_security_rows(self, app_factory, authed_client, conn):
        """The unfiltered /api/history must surface security rows too —
        an operator paging through history shouldn't have to know about
        the synthetic filter to see what happened."""
        app = app_factory(history_router, conn=conn)
        client = authed_client(app, conn)

        security_event(conn, event="login.success", actor="admin")
        _add_media_audit(conn, action="scanned")

        resp = client.get("/api/history")
        assert resp.status_code == 200
        actions = [item["action"] for item in resp.json()["items"]]
        assert "sec:login.success" in actions
        assert "scanned" in actions
