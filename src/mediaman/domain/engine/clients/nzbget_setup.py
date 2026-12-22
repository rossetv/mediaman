"""Add categories to NZBGet's settings file without losing anything in it.

NZBGet's ``saveconfig`` rewrites the whole file from the list it is given: an option left out
is gone, news servers and passwords with it. So what goes back is the whole of ``loadconfig``
plus the new lines, nothing is written unless it can go back unchanged, and what was written
is read back. The list holds every password NZBGet has: it is kept in memory only, and
neither it nor an error carrying a reply is ever logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
from collections.abc import Iterable, Mapping

from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.platform.http import SafeHTTPError

from .base import DownloadClientError, DownloadRefusedError
from .nzbget import NzbgetClient
from .path_mapping import PathMapper

logger = logging.getLogger(__name__)

#: One option of the settings file: its name and value.
Option = tuple[str, str]

_LOCK = threading.Lock()
#: How long a restarted NZBGet is given to list the new categories.
_COME_BACK_SECONDS = 30
#: Written as a comment ahead of the new lines: NZBGet appends them straight after the file's
#: last line, and would lose the first in a comment that ends without a line break.
_COMMENT: Option = ("# saved by mediaman", "")
_CATEGORY_LINE = re.compile(r"category(\d+)\.", re.IGNORECASE)
#: What NZBGet makes of bytes that are not UTF-8, and would write back as something else.
_NOT_UTF8 = re.compile(r"[\x80-\x9f\ud800-\udfff]")
#: What a new name or folder may not hold: control characters, what NZBGet cannot send back,
#: and the ``${`` it expands.
_UNWRITABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\U00010000-\U0010ffff]|\$\{")
#: A character beyond U+FFFF in an XML-RPC reply.
_BEYOND_BMP = re.compile(rb"&#x(?!00)[0-9a-f]{6};")
_XML_LOADCONFIG = (
    b'<?xml version="1.0"?><methodCall><methodName>loadconfig</methodName></methodCall>'
)


class CategoriesNotAdded(Exception):
    """Why the categories were not added: *code* is ``nzbget_busy``, ``nzbget_paused``,
    ``nzbget_login``, ``nzbget_refused`` or ``nzbget_not_back``; the message says it in
    plain words."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _refused(message: str) -> CategoriesNotAdded:
    return CategoriesNotAdded("nzbget_refused", message)


def _login() -> CategoriesNotAdded:
    return CategoriesNotAdded(
        "nzbget_login", "This NZBGet login may not change NZBGet's settings. Add it by hand."
    )


def incoming_dest(folder: str, category: str, mappings: Iterable[tuple[str, str]]) -> str:
    """The folder for *category* inside the library *folder*, as NZBGet names it. *mappings*
    are the (NZBGet's, mediaman's) path prefixes."""
    local = f"{folder.rstrip('/')}/{INCOMING}/{category}"
    return PathMapper((ours, theirs) for theirs, ours in mappings).map(local)


def add_categories(client: NzbgetClient, wanted: Mapping[str, str]) -> list[str]:
    """Add each category of *wanted* (name to output folder as NZBGet names it) that NZBGet
    lacks, restart NZBGet and wait until it lists them. Returns the names added.

    Raises CategoriesNotAdded. The settings file is then as it was, except for
    ``nzbget_not_back``, where the categories are saved, and where the message says that it
    could not be put back.
    """
    for name, folder in wanted.items():
        _check_writable(name, folder)
    with _LOCK:
        try:
            _check_idle(client)
            before = _load(client)
            _check_goes_back_unchanged(client, before)
        except DownloadClientError as exc:
            if _login_refused(exc):
                raise _login() from None
            raise _refused(
                "mediaman could not read NZBGet's settings, so nothing was changed."
            ) from None
        added, lines = _new_lines(before, wanted)
        if added:
            _write(client, before, before + lines)
            _restart(client, added)
            logger.info("added categories to NZBGet: %s", ", ".join(added))
    return added


def _check_writable(name: str, folder: str) -> None:
    for text in (name, folder):
        # NZBGet trims the end of a line as it reads it back.
        if not text or text != text.strip() or _UNWRITABLE.search(text):
            break
    else:
        # The name is a folder's too, inside the library's hidden incoming folder.
        if not name.startswith(".") and "/" not in name and "\\" not in name:
            return
    raise _refused(
        "mediaman cannot write that category name or folder into NZBGet's settings. Add it by hand."
    )


def _check_idle(client: NzbgetClient) -> None:
    """A restart breaks off what is running, and starts again what someone had paused."""
    status = client._call("status")
    if not isinstance(status, dict):
        raise DownloadClientError("NZBGet reply for 'status' is not an object")
    if any(status.get(k) for k in ("DownloadPaused", "PostPaused", "ScanPaused")):
        raise CategoriesNotAdded(
            "nzbget_paused",
            "NZBGet is paused, and adding a category restarts it, which ends the pause. "
            "Resume it first, or add the category by hand.",
        )
    if client._call_list("listgroups") or status.get("PostJobCount"):
        raise CategoriesNotAdded(
            "nzbget_busy", "NZBGet is downloading. Add it when that is done, or by hand."
        )


def _options(client: NzbgetClient, method: str) -> list[Option]:
    # With an object hook the reply is decoded strictly: a byte that is not UTF-8 fails
    # rather than being guessed at, and so written back changed.
    options = []
    for item in client._call_list(method, object_hook=dict):
        name, value = item.get("Name"), item.get("Value")
        if not isinstance(name, str) or not isinstance(value, str):
            raise DownloadClientError(f"NZBGet reply for '{method}' is not a list of options")
        options.append((name, value))
    if not options:
        raise DownloadClientError(f"NZBGet reply for '{method}' holds no option")
    return options


def _load(client: NzbgetClient) -> list[Option]:
    """The settings file as it is, ``${MainDir}`` and the like unexpanded."""
    return _options(client, "loadconfig")


def _check_goes_back_unchanged(client: NzbgetClient, options: list[Option]) -> None:
    """Refuse whatever saving the list back would alter."""
    if any(value == "***" for _, value in options):
        raise _login()
    # NZBGet matches names without their case, writes the first value to every line of that
    # name and appends the option once more.
    names = [name.lower() for name, _ in options]
    if len(set(names)) != len(names):
        raise _refused(
            "NZBGet's settings file has a setting written twice. Remove one of the two, or "
            "add the category by hand."
        )
    if any(_NOT_UTF8.search(name + value) for name, value in options):
        raise _refused(
            "NZBGet's settings file holds text that is not UTF-8, which saving would change. "
            "Add the category by hand."
        )
    # loadconfig trims the end of each value; the running settings still have it.
    if any(value != value.rstrip() for _, value in _options(client, "config")):
        raise _refused(
            "A setting in NZBGet ends with a space, which saving would drop. Remove the space, "
            "or add the category by hand."
        )
    if _holds_beyond_bmp(client):
        raise _refused(
            "NZBGet's settings file holds characters, such as emoji, that saving would lose. "
            "Add the category by hand."
        )


def _holds_beyond_bmp(client: NzbgetClient) -> bool:
    """In JSON, which the list is read and sent in, NZBGet writes "." for a character beyond
    U+FFFF. Its XML-RPC reply keeps them, so they are looked for there."""
    try:
        reply = client._http.post(
            "/xmlrpc",
            data=_XML_LOADCONFIG,
            headers={"Content-Type": "text/xml"},
            auth=client._auth,
        ).content
    except SafeHTTPError as exc:
        raise DownloadClientError("NZBGet XML-RPC call 'loadconfig' failed") from exc
    if b"<name>Name</name>" not in reply:
        raise DownloadClientError("NZBGet XML-RPC reply for 'loadconfig' holds no option")
    return _BEYOND_BMP.search(reply) is not None


def _new_lines(options: list[Option], wanted: Mapping[str, str]) -> tuple[list[str], list[Option]]:
    """The names of *wanted* that NZBGet lacks, and the lines that add them."""
    values = {name.lower(): value for name, value in options}
    used = {int(m[1]) for name, _ in options if (m := _CATEGORY_LINE.match(name))}
    # NZBGet reads categories from 1 up to the first number that has no line.
    there: dict[str, str] = {}
    n = 1
    while n in used:
        if name := values.get(f"category{n}.name"):
            there.setdefault(name.lower(), name)
        n += 1

    added: list[str] = []
    lines: list[Option] = []
    for name, folder in wanted.items():
        other = there.get(name.lower())
        if other == name:
            continue
        if other is not None:
            # NZBGet takes the first category of a name whatever its case.
            raise _refused(
                f"NZBGet already has a category '{other}', which differs from '{name}' only "
                "in capitals. Change one of the two."
            )
        while n in used:
            n += 1
        used.add(n)
        there[name.lower()] = name
        added.append(name)
        lines += [(f"Category{n}.Name", name), (f"Category{n}.DestDir", folder)]
    return added, lines


def _save(client: NzbgetClient, options: list[Option]) -> None:
    """Raises DownloadClientError unless NZBGet says it wrote the file."""
    entries = [{"Name": name, "Value": value} for name, value in [_COMMENT, *options]]
    # NZBGet keeps one byte of a "\u00e9", so text goes as UTF-8, and it reads the two
    # fields of an entry by position: Name, then Value.
    body = json.dumps({"method": "saveconfig", "params": [entries]}, ensure_ascii=False)
    if client._call("saveconfig", body=body.encode()) is not True:
        raise DownloadRefusedError("NZBGet did not run saveconfig")


def _write(client: NzbgetClient, before: list[Option], sent: list[Option]) -> None:
    """Save *sent* and read it back; put *before* back if the file holds anything else."""
    failure: DownloadClientError | None = None
    try:
        _save(client, sent)
    except DownloadClientError as exc:
        failure = exc
    after = _read_back(client)
    if after == sent:  # written, whether or not the answer arrived
        return
    if after == before:
        if failure is not None and _login_refused(failure):
            raise _login()
        raise _refused(
            "NZBGet did not save the change, so nothing was changed. Check that NZBGet may "
            "write its settings file."
        )
    # NZBGet is not restarted: it goes on with the settings it has in memory.
    with contextlib.suppress(DownloadClientError):
        _save(client, before)
    if _read_back(client) == before:
        raise _refused(
            "NZBGet did not save the settings as they were sent, so they were put back as they "
            "were."
        )
    logger.error("NZBGet's settings could not be put back after a failed save")
    raise _refused(
        "NZBGet may not have saved its settings properly. Open its Settings and check them "
        "before you restart it."
    )


def _read_back(client: NzbgetClient) -> list[Option] | None:
    try:
        return _load(client)
    except DownloadClientError:
        return None


def _restart(client: NzbgetClient, added: list[str]) -> None:
    """NZBGet reads its settings only when it starts; ``reload`` starts it over."""
    # A lost answer may be NZBGet already going down: only what it lists afterwards tells.
    with contextlib.suppress(DownloadClientError):
        client._call("reload")
    deadline = time.monotonic() + _COME_BACK_SECONDS
    while True:
        with contextlib.suppress(DownloadClientError):
            listed = {
                value
                for name, value in _options(client, "config")
                if _CATEGORY_LINE.match(name) and name.lower().endswith(".name")
            }
            if listed.issuperset(added):
                return
        if time.monotonic() >= deadline:
            raise CategoriesNotAdded(
                "nzbget_not_back",
                "The categories are saved, but NZBGet has not come back with them. Restart "
                "NZBGet, then check again.",
            )
        time.sleep(1)


def _login_refused(exc: DownloadClientError) -> bool:
    """Whether NZBGet turned the login away: the password, or what this login may do."""
    cause = exc.__cause__
    if isinstance(cause, SafeHTTPError) and cause.status_code in (401, 403):
        return True
    return "Access denied" in str(exc)
