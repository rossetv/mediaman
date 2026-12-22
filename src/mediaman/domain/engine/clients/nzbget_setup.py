"""Add categories to NZBGet's settings file without losing anything in it.

NZBGet's ``saveconfig`` rewrites the whole file from the list it is given: an option left out
is gone, news servers and passwords with it. So what goes back is the whole of ``loadconfig``
plus the new lines. Adding a category is only a convenience: whenever anything might change on
the way, nothing is written and the owner is left to add it by hand.

The list holds every password NZBGet has: it is kept in memory only, and no value of a setting
is put in a message or a log line.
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
#: How often ``status`` is read, a second apart, for a pause a restart brought: NZBGet replays
#: its scheduled tasks only once it has loaded its queue.
_PAUSE_LOOKS = 4
#: Before this version NZBGet can misread two escaped characters in a row: a value holding
#: ``""`` loses every option after it.
_MIN_VERSION = (25, 4)
_PAUSES = ("DownloadPaused", "PostPaused", "ScanPaused")
#: Written as a comment ahead of the new lines: NZBGet appends them straight after the file's
#: last line, and would lose the first in a comment that ends without a line break.
_COMMENT: Option = ("# saved by mediaman", "")
_CATEGORY_LINE = re.compile(r"category(\d+)\.", re.IGNORECASE)
#: NZBGet sends bytes that are not UTF-8 as characters of their own, mostly U+0080 to U+00FF,
#: and would write them back as other bytes. A Latin-1 "ä" arrives exactly as a UTF-8 one does,
#: so every character in that range is refused.
_MAY_CHANGE = re.compile(r"[\x80-\xff\ud800-\udfff]")
#: What a new name or folder may not hold: control characters, what NZBGet cannot send back,
#: and the ``${`` it expands.
_UNWRITABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\U00010000-\U0010ffff]|\$\{")
#: A character beyond U+FFFF in an XML-RPC reply.
_BEYOND_BMP = re.compile(rb"&#x(?!00)[0-9a-f]{6};")
_XML_LOADCONFIG = (
    b'<?xml version="1.0"?><methodCall><methodName>loadconfig</methodName></methodCall>'
)


class CategoriesNotAdded(Exception):
    """Why the categories were not added, or what is left to do. The message says it in plain
    words; *code* is one of

    nothing written:
    ``nzbget_old``: NZBGet is older than 25.4, or its version cannot be read;
    ``nzbget_login``: this login may not change the settings;
    ``nzbget_busy``: something is downloading or being unpacked;
    ``nzbget_paused``: NZBGet is paused, and a restart would end the pause;
    ``nzbget_unloaded``: a user name or password was saved that NZBGet has not loaded;
    ``nzbget_refused``: the file cannot be saved back unchanged, or NZBGet did not save it;

    ``nzbget_changed``: someone else saved the settings meanwhile; theirs are left as they are;
    ``nzbget_unsure``: the settings may be damaged and could not be put back;

    the categories are saved:
    ``nzbget_restart``: NZBGet was not restarted, being busy, and needs it;
    ``nzbget_not_back``: NZBGet has not come back with them from its restart;
    ``nzbget_left_paused``: they are there, and NZBGet stayed paused after the restart.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _refused(message: str) -> CategoriesNotAdded:
    return CategoriesNotAdded("nzbget_refused", message)


def _login() -> CategoriesNotAdded:
    return CategoriesNotAdded(
        "nzbget_login", "This NZBGet login may not change NZBGet's settings. Add it by hand."
    )


def _changed(message: str) -> CategoriesNotAdded:
    return CategoriesNotAdded("nzbget_changed", message)


def incoming_dest(folder: str, category: str, mappings: Iterable[tuple[str, str]]) -> str:
    """The folder for *category* inside the library *folder*, as NZBGet names it. *mappings*
    are the (NZBGet's, mediaman's) path prefixes."""
    local = f"{folder.rstrip('/')}/{INCOMING}/{category}"
    return PathMapper((ours, theirs) for theirs, ours in mappings).map(local)


def add_categories(client: NzbgetClient, wanted: Mapping[str, str]) -> list[str]:
    """Add each category of *wanted* (name to output folder as NZBGet names it) that NZBGet's
    settings file lacks, restart NZBGet and wait until it lists them. A category that is in the
    file and not loaded needs the restart alone. Returns the names NZBGet did not list before.

    Raises CategoriesNotAdded, whose code tells whether anything was written.
    """
    for name, folder in wanted.items():
        _check_writable(name, folder)
    with _LOCK:
        try:
            _check_version(client)
            _check_idle(client)
            before = _load(client)
            running = _options(client, "config")
            added, lines = _new_lines(before, wanted)
            listed = {name for name, _ in _categories(running)[0].values()}
            unloaded = [name for name in wanted if name not in added and name not in listed]
            if not added and not unloaded:
                return []
            if any(value == "***" for _, value in before):
                raise _login()
            if added:
                _check_goes_back_unchanged(client, before, running)
                _write(client, before, before + lines)
        except DownloadClientError as exc:
            if _login_refused(exc):
                raise _login() from None
            raise _refused(
                "mediaman could not read NZBGet's settings, so nothing was changed."
            ) from None
        _restart(client, added + unloaded)
    if added:
        logger.info("added %d categories to NZBGet", len(added))
    return added + unloaded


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


def _check_version(client: NzbgetClient) -> None:
    version = re.match(r"(\d+)\.(\d+)", client.version())
    if not version or (int(version[1]), int(version[2])) < _MIN_VERSION:
        raise CategoriesNotAdded(
            "nzbget_old",
            "NZBGet older than 25.4 can lose settings when another program saves them. Add the "
            "category by hand.",
        )


def _status(client: NzbgetClient) -> dict[str, object]:
    status = client._call("status")
    if not isinstance(status, dict):
        raise DownloadClientError("NZBGet reply for 'status' is not an object")
    return status


def _check_idle(client: NzbgetClient) -> None:
    """A restart breaks off what is running, and starts again what someone had paused."""
    status = _status(client)
    if any(status.get(k) for k in _PAUSES):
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
    # With an object hook the reply is decoded strictly: a byte NZBGet passes on raw fails
    # rather than being guessed at.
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


def _check_goes_back_unchanged(
    client: NzbgetClient, options: list[Option], running: list[Option]
) -> None:
    """Refuse whatever saving the list back would alter."""
    # NZBGet matches names without their case, writes the first value to every line of that
    # name and appends the option once more.
    names = [name.lower() for name, _ in options]
    if len(set(names)) != len(names):
        raise _refused(
            "NZBGet's settings file has a setting written twice. Remove one of the two, or "
            "add the category by hand."
        )
    if any(_MAY_CHANGE.search(name + value) for name, value in options):
        raise _refused(
            "NZBGet's settings hold accented or special letters, such as é, which saving could "
            "change. Add the category by hand."
        )
    # loadconfig trims the end of each value; the running settings still have it.
    if any(value != value.rstrip() for _, value in running):
        raise _refused(
            "A setting in NZBGet ends with a space, which saving would drop. Remove the space, "
            "or add the category by hand."
        )
    loaded = {name.lower(): value for name, value in running}
    if any(
        ("password" in name.lower() or "username" in name.lower())
        and loaded.get(name.lower()) != value
        for name, value in options
    ):
        raise CategoriesNotAdded(
            "nzbget_unloaded",
            "NZBGet has saved settings it has not loaded yet. Restart NZBGet, then try again, "
            "or add the category by hand.",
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


def _categories(options: list[Option]) -> tuple[dict[str, tuple[str, int]], int]:
    """The categories NZBGet reads from *options*, by name in lower case, each with its name and
    number; and the first number with no line, where it stops reading."""
    values = {name.lower(): value for name, value in options}
    used = {int(m[1]) for name, _ in options if (m := _CATEGORY_LINE.match(name))}
    found: dict[str, tuple[str, int]] = {}
    n = 1
    while n in used:
        if name := values.get(f"category{n}.name"):
            found.setdefault(name.lower(), (name, n))
        n += 1
    return found, n


def _new_lines(options: list[Option], wanted: Mapping[str, str]) -> tuple[list[str], list[Option]]:
    """The names of *wanted* that the file lacks, and the lines that add them."""
    values = {name.lower(): value for name, value in options}
    used = {int(m[1]) for name, _ in options if (m := _CATEGORY_LINE.match(name))}
    there, gap = _categories(options)
    unread = {values.get(f"category{m}.name", "").lower(): m for m in used if m > gap}

    added: list[str] = []
    lines: list[Option] = []
    n = gap
    for name, folder in wanted.items():
        if other := there.get(name.lower()):
            if other[0] == name:
                continue
            # NZBGet takes the first category of a name whatever its case.
            raise _refused(
                f"NZBGet's Category{other[1]} has the name mediaman wants, written with other "
                "capitals. Change one of the two."
            )
        if name.lower() in unread:
            raise _refused(
                f"NZBGet has no category number {gap}, so it does not read "
                f"Category{unread[name.lower()]}, which has the name mediaman wants. Number "
                "them without a gap, or add it by hand."
            )
        while n in used:
            n += 1
        used.add(n)
        there[name.lower()] = (name, n)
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
    """Save *sent* and read it back; put *before* back if the save left the file damaged."""
    # A save from NZBGet's own page, or a download, may have arrived since the file was read.
    _check_idle(client)
    if _load(client) != before:
        raise _changed(
            "NZBGet's settings were saved by someone else just now, so nothing was changed. "
            "Try again."
        )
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
    if after is not None and not _cut_short(after, sent):
        raise _changed(
            "NZBGet's settings were changed by someone else while the category was added, so "
            "they were left as they are. Check them in NZBGet."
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
    raise CategoriesNotAdded(
        "nzbget_unsure",
        "NZBGet may not have saved its settings properly. Open its Settings and check them "
        "before you restart it.",
    )


def _read_back(client: NzbgetClient) -> list[Option] | None:
    try:
        return _load(client)
    except DownloadClientError:
        return None


def _cut_short(found: list[Option], sent: list[Option]) -> bool:
    """Whether *found* is *sent* broken off part way: its first options, the last of them
    perhaps with only the start of its value."""
    if not 0 < len(found) <= len(sent):
        return False
    last = len(found) - 1
    name, value = found[last]
    return found[:last] == sent[:last] and name == sent[last][0] and sent[last][1].startswith(value)


def _restart(client: NzbgetClient, names: list[str]) -> None:
    """NZBGet reads its settings only when it starts; ``reload`` starts it over."""
    try:
        _check_idle(client)
    except (CategoriesNotAdded, DownloadClientError):
        raise CategoriesNotAdded(
            "nzbget_restart",
            "The categories are saved, but NZBGet was not restarted just now. Restart it when "
            "nothing is downloading.",
        ) from None
    # A lost answer may be NZBGet already going down: only what it lists afterwards tells.
    with contextlib.suppress(DownloadClientError):
        client._call("reload")
    deadline = time.monotonic() + _COME_BACK_SECONDS
    while True:
        with contextlib.suppress(DownloadClientError):
            listed = {name for name, _ in _categories(_options(client, "config"))[0].values()}
            if listed.issuperset(names):
                break
        if time.monotonic() >= deadline:
            raise CategoriesNotAdded(
                "nzbget_not_back",
                "The categories are saved, but NZBGet has not come back with them. Restart "
                "NZBGet, then check again.",
            )
        time.sleep(1)
    _check_not_left_paused(client)


def _pauses(client: NzbgetClient) -> set[str]:
    seen: set[str] = set()
    for _ in range(_PAUSE_LOOKS):
        time.sleep(1)
        with contextlib.suppress(DownloadClientError):
            status = _status(client)
            seen.update(flag for flag in _PAUSES if status.get(flag))
    return seen


def _check_not_left_paused(client: NzbgetClient) -> None:
    """NZBGet was not paused before the restart. A scheduled task it replays may have paused the
    downloads, which is undone once. A pause of everything is errors in its settings: that is
    for the owner to look at."""
    paused = _pauses(client)
    if paused == {"DownloadPaused"}:
        with contextlib.suppress(DownloadClientError):
            client._call("resumedownload")
        paused = _pauses(client)
    if paused:
        raise CategoriesNotAdded(
            "nzbget_left_paused",
            "The categories are added, but NZBGet is paused since its restart. Resume it in "
            "NZBGet; its settings may hold an error.",
        )


def _login_refused(exc: DownloadClientError) -> bool:
    """Whether NZBGet turned the login away: the password, or what this login may do."""
    cause = exc.__cause__
    if isinstance(cause, SafeHTTPError) and cause.status_code in (401, 403):
        return True
    return "Access denied" in str(exc)
