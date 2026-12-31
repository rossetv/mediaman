"""The Plex libraries on the setup page and Finish setting up: what there is, and which are on.

Plex's token stays here; the page is told names, folders and counts. ``adopt_run`` is imported
where it is used: it loads the engine, which an app with the engine switched off does not load
at its start.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import TYPE_CHECKING, Annotated, Any

import requests
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.library.metadata.build import plex_connector
from mediaman.domain.library.plex_link.bounded import PLEX_LIBRARIES, TookTooLong
from mediaman.domain.setup import plex_server
from mediaman.domain.setup.progress import read_progress
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.web.cookies import read_session_token
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes import setup_import
from mediaman.web.routes.settings.testers import keep_answer, plex_failure, settings_mark
from mediaman.web.routes.setup_plex import _reauth_required

if TYPE_CHECKING:
    from mediaman.domain.library.metadata._plex_types import PlexLibrarySection

logger = logging.getLogger(__name__)

router = APIRouter()

#: How long one request waits for Plex, all it asks of it together.
_PLEX_SECONDS = 15.0

#: What a person is told for each refusal of their choice.
_REFUSALS = {
    "none": "Turn on at least one.",
    "no_folder": "Enter the folder, starting with /, or turn this library off.",
    "not_a_folder": "mediaman can’t see this folder.",
    "other_kind": "This folder is already set up for another kind of library.",
    "overlap": "This folder is inside another library’s folder, or holds it.",
    "bad_choice": "Plex no longer has this library as it was. Look again.",
    "disk_silent": "This folder’s disk doesn’t answer.",
}
_OTHER_SERVER = (
    "Plex is another server than before. Saving again chooses its libraries anew: the ticks,"
    " folders and cleanup limits of the old one are forgotten."
)
#: The kinds each type of Plex library may be.
_SUITS = {"movie": ("movie",), "show": ("tv", "anime")}


class _Library(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(min_length=1, max_length=64)]
    kind: Annotated[str, Field(max_length=16)]
    folder: Annotated[str, Field(max_length=4096)]


class _Libraries(BaseModel):
    model_config = ConfigDict(extra="forbid")
    libraries: Annotated[list[_Library], Field(max_length=128)]


def _busy() -> Response:
    return respond_err(
        "busy", status=409, message="mediaman is bringing titles in. Wait for it to finish."
    )


def _refused(code: str, library: str | None) -> Response:
    extra: dict[str, Any] = {} if library is None else {"at": library}
    return respond_err(code, message=_REFUSALS[code], **extra)


def _read_plex(
    conn: sqlite3.Connection, secret_key: str, *, counts: bool
) -> tuple[str, str, list[PlexLibrarySection]] | Response:
    """The Plex server's id, name and libraries, or the answer that says why not. Whether it is
    the server the kept libraries are of is noted, and so is why Plex could not be read."""
    mark = settings_mark(conn, "plex", secret_key)
    try:
        connect = plex_connector(conn, secret_key)
        if connect is None:
            return respond_err("no_plex", status=409, message="Connect Plex first.")

        def ask() -> tuple[str, str, list[PlexLibrarySection]]:
            plex = connect()
            name = str(getattr(plex.server, "friendlyName", "") or "")
            return plex_server.server_of(plex), name, plex.get_libraries(counts=counts)

        server_id, name, sections = PLEX_LIBRARIES.within(_PLEX_SECONDS, ask)
    # rationale: Plex's client raises many types, and their text can hold the token.
    except Exception as exc:
        logger.warning("setup_libraries.plex_unread error=%s", type(exc).__name__)
        failure = _why(exc)
        if failure is not None:
            keep_answer(conn, "plex", failure, mark=mark)
        return _unread(refused=failure is not None and failure["error"] == "auth_failed")
    plex_server.is_known_server(conn, server_id)
    return server_id, name, sections


def _why(exc: Exception) -> dict[str, Any] | None:
    """What *exc* says of Plex, as a test of it answers; None where Plex is not at fault."""
    failure = plex_failure(requests.Timeout() if isinstance(exc, TookTooLong) else exc)
    return None if failure is None else json.loads(bytes(failure.body))


def _unread(*, refused: bool = False) -> Response:
    if refused:
        return respond_err("plex_refused", status=502, message="Plex refused the token.")
    return respond_err(
        "plex_unread",
        status=502,
        message="Plex could not be read. Check that it is running, then try again.",
    )


@router.get("/api/setup/libraries", dependencies=[Depends(get_current_admin)])
def list_libraries(request: Request, counts: bool = False) -> Response:
    """Each film and show library Plex lists. *counts* asks Plex once more for each library.

    ``other_server`` says these are another server's than what is saved, which stays as it is
    until the person saves. Reading them shows that Plex works, so it is kept as a test of it.
    """
    from mediaman.domain.setup import adopt_run

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    mark = settings_mark(conn, "plex", secret_key)
    read = _read_plex(conn, secret_key, counts=counts)
    if isinstance(read, Response):
        return read
    _, server, sections = read
    other = plex_server.is_another(conn)
    answer = {"other_server": True} if other else {}
    libraries = adopt_run.library_choices(conn, sections, kept=not other)
    on = [{k: lib[k] for k in ("name", "on", "seen")} for lib in libraries if lib["on"]]
    keep_answer(conn, "plex", {"ok": True, "name": server, "libraries": on}, mark=mark)
    return respond_ok({"server": server, "libraries": libraries, **answer})


@router.post("/api/setup/libraries")
def save_libraries(
    request: Request,
    body: _Libraries,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Keep the libraries that are on, with each one's folder and kind, all or none.

    Where Plex is another server than what is saved, the first press is refused and says what
    saving forgets; the next does it.

    Until setup ends, Plex is then read so that titles it holds are known; ``scan`` is that
    job's id for the page to poll, or null where none was started. ``said`` is what there is to
    know of the folders chosen, in sentences.
    """
    from mediaman.domain.engine import quality_files
    from mediaman.domain.setup import adopt_run

    conn = get_db()
    if not has_recent_reauth(conn, session_token, admin):
        return _reauth_required()
    if setup_import.bringing_in():
        return _busy()
    ip = get_client_ip(request)
    # Until setup ends, what Plex holds may not be read yet: its counts say it meanwhile.
    first = not read_progress(conn)["finished"]
    read = _read_plex(conn, request.app.state.config.secret_key, counts=first)
    if isinstance(read, Response):
        return read
    server_id, server, sections = read
    other = plex_server.is_another(conn)
    if not server_id and (other or plex_server.knows_server(conn)):
        return _unread()
    if other and plex_server.tell_once(conn, server_id):
        return respond_err("other_server", status=409, message=_OTHER_SERVER)
    types = {str(section["id"]): section["type"] for section in sections}
    for library in body.libraries:
        suits = _SUITS.get(types.get(library.id, ""))
        if suits is None:
            return _refused("bad_choice", library.id)
        if library.kind not in suits:
            return _refused("other_kind", library.id)
    choices = [
        {"plex_library": library.id, "kind": library.kind, "folder": library.folder}
        for library in body.libraries
    ]
    # Plex may have taken long, so an import may have started since it was looked for.
    with setup_import.held_off() as free:
        if not free:
            return _busy()
        ticked = set(adopt_run.chosen_libraries(conn))
        try:
            adopt_run.save_libraries(
                conn, choices, actor=admin, ip=ip, another_server=server_id if other else ""
            )
        except adopt_run.Refused as exc:
            return _refused(exc.code, exc.library)
    if other:
        setup_import.forget_readings()
    # Where Plex has each library, so that what it lists is known in the folders just chosen.
    adopt_run.remember_locations(conn, sections)
    folders = setup_import.library_folders(conn).values()
    setup_import.mark_roots(conn, folders)
    quality_files.libraries_added(conn, set(adopt_run.chosen_libraries(conn)) - ticked)
    scan = None
    if first and adopt_run.needs_scan(conn):
        scan, _ = setup_import.start_scan(request.app, admin, session_token)
    return respond_ok(
        {
            "server": server,
            "libraries": adopt_run.library_choices(conn, sections),
            "scan": scan,
            "said": setup_import.said_of_folders(conn, folders),
        }
    )
