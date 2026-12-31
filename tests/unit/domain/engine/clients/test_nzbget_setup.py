from __future__ import annotations

import json
import re
import shutil
import traceback

import pytest
import requests

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.clients.nzbget_setup import (
    Needs,
    SetupNotDone,
    add_for,
    incoming_dest,
    known_names,
    make_incoming,
    pause_again,
    set_right,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import places, store
from mediaman.platform.db import init_db, set_connection

NOW = "2026-01-01T12:00:00+00:00"
SECRETS = ("news-stand-in", "control-stand-in", "token-stand-in", "start-stand-in")

#: An option in every kind of line NZBGet may hold, and a last line with no line break.
CONFIG = (
    b"# NZBGet settings\n"
    b"MainDir=/srv/nzbget\n"
    b"DestDir=${MainDir}/completed\n"
    b"\n"
    b"# news server\n"
    b"Server1.Host=news.example.invalid\n"
    b"Server1.Username=reader\n"
    b"Server1.Password=news-stand-in\n"
    b"ControlUsername=nzbget\n"
    b"ControlPassword=control-stand-in\n"
    b"Category1.Name=Films\n"
    b"Category1.DestDir=/srv/filmy/films\n"
    b"Notify.py:Token=token-stand-in\n"
    b"# the end"
)

WANTED = {"mm-tv": "/srv/médias/tv/.mediaman-incoming/mm-tv"}

ADDED = (
    "\n# saved by mediaman=\n"
    "Category2.Name=mm-tv\n"
    "Category2.DestDir=/srv/médias/tv/.mediaman-incoming/mm-tv\n"
).encode()


def _trimmed_options(data: bytes, trim: bytes) -> list[tuple[bytes, bytes]]:
    options = []
    for line in data.split(b"\n"):
        line = line.rstrip(trim)
        if not line.strip(b" ") or line.startswith(b"#"):
            continue
        name, eq, value = line.partition(b"=")
        if name and eq:
            options.append((name, value))
    return options


def _code_points(raw: bytes):
    """NZBGet's reading of UTF-8 for a reply: the first byte of each character and what it
    makes of it and the bytes it takes with it, whether or not they are UTF-8."""
    i = 0
    while i < len(raw):
        lead = cp = raw[i]
        more = 0
        if cp > 0x80 and i + 1 < len(raw) and raw[i + 1] & 0xC0 == 0x80:
            more = 1 if cp >> 5 == 0x6 else 2 if cp >> 4 == 0xE else 3 if cp >> 3 == 0x1E else 0
        if more:
            if i + more >= len(raw):
                return  # cut off at the end of the value
            cp &= 0x3F >> more
            for byte in raw[i + 1 : i + 1 + more]:
                cp = (cp << 6) | (byte & 0x3F)
        i += 1 + more
        yield lead, cp


def _json_string(raw: bytes) -> bytes:
    short = {0x22: b'\\"', 0x5C: b"\\\\", 0x2F: b"\\/", 0x09: b"\\t", 0x0D: b"\\r"}
    out = bytearray()
    for lead, cp in _code_points(raw):
        if lead in short:
            out += short[lead]
        elif lead < 0x20 or lead > 0x80:
            out += b"\\u%04x" % (cp if cp <= 0xFFFF else ord("."))
        else:
            out.append(lead)
    return bytes(out)


def _decode(text: bytes) -> bytes:
    """NZBGet's reading of a request's string: a ``\\u`` escape becomes one byte."""
    short = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}

    def one(match: re.Match[bytes]) -> bytes:
        if match[1]:
            return bytes([int(match[1], 16) & 0xFF])
        return short.get(match[2], match[2])

    return re.sub(rb"\\u([0-9a-fA-F]{4})|\\(.)", one, text)


class StandInNzbget:
    """NZBGet 16 and newer as far as its settings file goes: ``saveconfig`` rewrites the file
    in place and drops every option it is not sent, and the settings take effect at
    ``reload``."""

    def __init__(self, fake_http, fake_response, data: bytes = CONFIG):
        self.file = data
        self.login = "control"
        self.version = "26.3"
        #: Options NZBGet has a value of its own for while its file has none.
        self.defaults: dict[bytes, bytes] = {}
        #: Options given on its command line, which count over the file at every start.
        self.start_options: dict[bytes, bytes] = {}
        #: Flags of ``status`` set after a restart, by a scheduled task, a bad setting or a
        #: person, and how many reads of the status come first.
        self.pauses_on_start: tuple[str, ...] = ()
        self.pause_after_reads = 0
        self._reads_to_pause: int | None = None
        self._after: dict[str, object] = {}
        self.status = {
            "DownloadPaused": False,
            "PostPaused": False,
            "ScanPaused": False,
            "PostJobCount": 0,
        }
        self.started = nzbget_setup.time.monotonic() - 3600
        self.queue: list[dict] = []
        self.resumes_in = 0
        #: The name and the category of each job it was given.
        self.appended: list[tuple[str, str]] = []
        #: The folders tested, and why NZBGet cannot make a file in one.
        self.tested: list[str] = []
        self.why_not = lambda _folder: ""
        self.read_only = False
        #: What the disk makes of each file written.
        self.damage = lambda data: data
        self.reply_lost = False
        #: Calls refused after a reload before NZBGet is back; None: it never is.
        self.down_for: int | None = 0
        self.methods: list[str] = []
        self._down = 0
        self._running = self._start()
        self._response = fake_response
        fake_http.handler(self._handle)

    def _start(self):
        options = dict(self.defaults)
        own = {name.lower(): name for name in options}
        for name, value in _trimmed_options(self.file, b"\r"):
            options[own.get(name.lower(), name)] = value
        return list((options | self.start_options).items())

    def errors(self) -> list[bytes]:
        """The lines it cannot read, over which it pauses everything at each start."""
        lines = [x for x in self.file.split(b"\n") if x.strip(b" ") and not x.startswith(b"#")]
        return [x for x in lines if not re.match(rb"([\w.]+|[^=]*:[^=]*)=", x)]

    def after(self, method, change):
        """Run *change* once, right after the first *method* call has been answered."""
        self._after[method] = change

    def _access(self, method):
        if self.login == "add":
            return method in ("version", "append")
        return not (self.login == "restricted" and method == "saveconfig")

    def _handle(self, _verb, url, **kwargs):
        response = self._answer(url, **kwargs)
        if change := self._after.pop(self.methods[-1], None):
            change()
        return response

    def _answer(self, url, **kwargs):
        if kwargs.get("json") is not None:
            body = json.dumps(kwargs["json"]).encode()  # as requests writes it
        else:
            body = kwargs["data"]
        method = json.loads(body)["method"]
        self.methods.append(method)
        if self._down:
            self._down -= 1
            raise requests.ConnectionError("restarting")
        if self.login == "wrong":
            return self._response(status=401)
        if not self._access(method):
            denied = {"name": "JSONRPCError", "code": 401, "message": "Access denied"}
            return self._response(json_data={"error": denied})
        if method == "version":
            return self._reply(json.dumps(self.version).encode())
        if method == "resumedownload":
            self.status["DownloadPaused"] = False
            return self._reply(b"true")
        if method == "append":
            texts = re.findall(rb'"((?:\\.|[^"\\])*)"', body.split(b'"params"', 1)[1])
            self.appended.append(
                (
                    _decode(texts[0]).decode(errors="replace"),
                    _decode(texts[2]).decode(errors="replace"),
                )
            )
            return self._reply(b"7")
        if method == "testdiskspeed":
            path = re.search(rb'"params": *\[ *"((?:\\.|[^"\\])*)"', body)[1]
            self.tested.append(_decode(path).decode(errors="replace"))
            why = self.why_not(self.tested[-1])
            if not why:
                return self._reply(b'{"SizeMB": 9, "DurationMS": 1000}')
            said = f"Failed to create test file: {why}"
            return self._response(json_data={"error": {"code": 2, "message": said}})
        if method == "pausedownload":
            self.status["DownloadPaused"] = True
            return self._reply(b"true")
        if method == "scheduleresume":
            self.resumes_in = json.loads(body)["params"][0]
            return self._reply(b"true")
        if method == "status":
            if self._reads_to_pause is not None:
                if not self._reads_to_pause:
                    self.status |= dict.fromkeys(self.pauses_on_start, True)
                self._reads_to_pause -= 1
            up = int(nzbget_setup.time.monotonic() - self.started)
            return self._reply(json.dumps(self.status | {"UpTimeSec": up}).encode())
        if method == "listgroups":
            return self._reply(json.dumps(self.queue).encode())
        if method == "loadconfig":
            return self._reply(self._config(_trimmed_options(self.file, b"\n\r \t")))
        if method == "config":
            return self._reply(self._config(self._running))
        if method == "saveconfig":
            saved = self._save(body)
            if self.reply_lost:
                raise requests.ReadTimeout("no answer")
            return self._reply(b"true" if saved else b"false")
        assert method == "reload", method
        self.restart()
        return self._reply(b"true")

    def restart(self) -> None:
        self.started = nzbget_setup.time.monotonic()
        self._running = self._start()
        self.status = dict.fromkeys(self.status, 0)
        if self.errors():
            self.status |= dict.fromkeys(("DownloadPaused", "PostPaused", "ScanPaused"), True)
        self._reads_to_pause = self.pause_after_reads
        self._down = 10**6 if self.down_for is None else self.down_for

    def _reply(self, result: bytes):
        return self._response(content=b'{"version": "1.1", "result": ' + result + b"}")

    def _config(self, options) -> bytes:
        hidden = self.login == "restricted"
        items = []
        for name, value in options:
            if hidden and re.search(rb"username|password|:|controlport", name, re.IGNORECASE):
                value = b"***"
            items.append(
                b'{"Name": "%s", "Value": "%s"}' % (_json_string(name), _json_string(value))
            )
        return b"[" + b", ".join(items) + b"]"

    def _save(self, body: bytes) -> bool:
        if self.read_only:
            return False
        strings = re.findall(rb'"((?:\\.|[^"\\])*)"', body.split(b'"params"', 1)[1])
        # The parser takes the fields by position: a key, the name, a key, the value.
        sent = [
            [_decode(strings[i + 1]), _decode(strings[i + 3])] for i in range(0, len(strings), 4)
        ]
        written = set()
        out = bytearray()
        for line in re.findall(rb"[^\n]*\n|[^\n]+$", self.file):
            if b"=" not in line or line.startswith(b"#"):
                out += line
                continue
            name, _, _ = line.rstrip().partition(b"=")
            for i, (option, value) in enumerate(sent):
                if name and option.lower() == name.lower():
                    out += option + b"=" + value + b"\n"
                    written.add(i)
                    break
        for i, (option, value) in enumerate(sent):
            if i not in written:
                out += option + b"=" + value + b"\n"
        self.file = self.damage(bytes(out))
        return True


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return 1_700_000_000.5 + self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    connection = init_db(str(tmp_path_factory.mktemp("setup") / "mediaman.db"))
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def meta(database):
    database.execute("DELETE FROM engine_meta")
    database.commit()
    set_connection(database)
    return database


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(nzbget_setup, "time", fake)
    monkeypatch.setattr(nzbget_setup, "_unsettled", None)
    return fake


@pytest.fixture
def nzbget(fake_http, fake_response):
    return StandInNzbget(fake_http, fake_response)


@pytest.fixture
def client():
    return NzbgetClient(NzbgetConfig("http://nzbget.example.invalid:6789", "nzbget", "pw"))


#: Values of the settings file, none of which may be told.
VALUES = (*SECRETS, "news.example.invalid", "reader", "Films", "/srv/nzbget", "/srv/filmy")


def add_categories(client, wanted) -> list[str]:
    return list(set_right(client, wanted).missing)


def stop_renaming(client) -> bool:
    return set_right(client, {}).renaming


def _renames(nzbget) -> None:
    """NZBGet renames by itself, as one whose file does not say so does."""
    nzbget.defaults = {b"RenameAfterUnpack": b"yes"}
    nzbget._running = nzbget._start()


def refusal(client, wanted=WANTED) -> SetupNotDone:
    return refused(lambda: add_categories(client, wanted))


def refused(change) -> SetupNotDone:
    with pytest.raises(SetupNotDone) as caught:
        change()
    told = "".join(traceback.format_exception(caught.value))
    told = told.replace(__file__, "")
    # The traceback quotes this file's own lines, so only the message and its causes count.
    assert not [value for value in VALUES if value in str(caught.value)], told
    assert caught.value.__context__ is None or caught.value.__suppress_context__
    return caught.value


def test_the_file_differs_by_the_new_lines_only_and_nzbget_restarts_with_them(client, nzbget):
    assert add_categories(client, WANTED) == ["mm-tv"]

    assert nzbget.file == CONFIG + ADDED
    assert nzbget.methods.count("reload") == 1
    assert [(c.name, c.dest_dir) for c in client.categories()][1] == ("mm-tv", WANTED["mm-tv"])


def test_a_category_already_there_writes_nothing_and_restarts_nothing(client, nzbget):
    assert add_categories(client, {"Films": "/elsewhere"}) == []

    assert nzbget.file == CONFIG
    assert not {"saveconfig", "reload"} & set(nzbget.methods)


def test_several_categories_are_added_at_once(client, nzbget):
    wanted = {"mm-tv": "/srv/tv", "mm-movies": "/srv/films", "mm-anime": "/srv/anime"}

    assert add_categories(client, wanted) == list(wanted)

    assert [c.name for c in client.categories()] == ["Films", *wanted]


def test_a_new_category_takes_the_first_number_no_line_uses(client, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.DestDir=/srv/half\n"
    nzbget._running = nzbget._start()

    add_categories(client, {"mm-tv": "/srv/tv"})

    assert b"Category3.Name=mm-tv\n" in nzbget.file


@pytest.mark.parametrize(
    "line", ["Category4.Name=mm-tv", "Category4.Name=other", "Category9.Unpack=no"]
)
def test_nothing_is_added_while_a_category_line_stands_after_a_gap(client, nzbget, line):
    nzbget.file = data = CONFIG + f"\n{line}\n".encode()
    nzbget._running = nzbget._start()

    error = refusal(client)

    assert error.code == "nzbget_refused" and "number 2" in str(error)
    assert nzbget.file == data


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda n: n.queue.append({"NZBID": 1}), "nzbget_busy"),
        (lambda n: n.status.update(PostJobCount=1), "nzbget_busy"),
        (lambda n: n.queue.append({"NZBID": 1, "Status": "UNPACKING"}), "nzbget_busy"),
        (lambda n: n.status.update(PostPaused=True), "nzbget_paused"),
        (lambda n: n.status.update(ScanPaused=True), "nzbget_paused"),
        (lambda n: setattr(n, "login", "restricted"), "nzbget_login"),
        (lambda n: setattr(n, "login", "add"), "nzbget_login"),
        (lambda n: setattr(n, "login", "wrong"), "nzbget_login"),
    ],
    ids=[
        "queue",
        "post job",
        "unpacking",
        "post paused",
        "scan paused",
        "restricted",
        "add",
        "wrong",
    ],
)
def test_nothing_is_written_when_nzbget_must_not_be_restarted_or_changed(
    client, nzbget, change, code
):
    change(nzbget)

    assert refusal(client).code == code
    assert nzbget.file == CONFIG
    assert not {"saveconfig", "reload"} & set(nzbget.methods)


@pytest.mark.parametrize(
    "line",
    [
        b"server1.password=another",
        b"Server2.Name=caf\x92s server",
        b"Server2.Password=euro\x80",
        b"Server2.Password=p\xe4ss",
        "Server2.Password=pässword".encode(),
        "Server2.Password=hasło".encode(),
        # A Latin-1 "é" before "°": NZBGet makes one character of them and the letter after.
        b"Server2.Password=caf\xe9\xb0x",
        # Two bytes that it reads as a plain "A".
        b"Server2.Password=\xc1\x81",
        "Feed1.Name=films \U0001f3ac".encode(),
        b"Server2.Notes=ends-with-a-space ",
    ],
    ids=[
        "written twice",
        "cp1252",
        "a lone 0x80",
        "Latin-1",
        "é",
        "beyond U+00FF",
        "joined bytes",
        "read as ASCII",
        "beyond U+FFFF",
        "space",
    ],
)
def test_nothing_is_written_when_saving_would_alter_a_setting(client, nzbget, line):
    nzbget.file = data = CONFIG + b"\n" + line + b"\n"
    nzbget._running = nzbget._start()

    assert refusal(client).code == "nzbget_refused"
    assert nzbget.file == data
    assert "saveconfig" not in nzbget.methods


def test_a_category_differing_only_in_capitals_is_the_same_one(client, nzbget):
    assert add_categories(client, {"films": "/srv/films"}) == []

    assert nzbget.file == CONFIG
    assert not {"saveconfig", "reload"} & set(nzbget.methods)


OURS = b"DestDir=${MainDir}/tv/.mediaman-incoming/mm-tv\n"


@pytest.mark.parametrize("side", ["both", "file", "running"])
def test_a_folder_of_ours_is_written_anew_and_one_of_a_persons_is_left(client, nzbget, side):
    right = (
        CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/data/tv/.mediaman-incoming/mm-tv\n"
    )
    wrong = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2." + OURS
    _holds(nzbget, right if side == "file" else wrong)
    nzbget.file = right if side == "running" else wrong
    wanted = {"mm-tv": "/data/tv/.mediaman-incoming/mm-tv", "Films": "/data/films"}

    assert set_right(client, wanted, move=True) == Needs((), ("mm-tv",), False)

    assert nzbget.file.count(b"DestDir=/data/tv/.mediaman-incoming/mm-tv\n") == 1
    assert b"Category1.DestDir=/srv/filmy/films\n" in nzbget.file
    assert nzbget.methods.count("saveconfig") == (side != "running")
    assert nzbget.methods.count("reload") == 1


def test_a_folder_of_ours_is_the_same_with_nzbgets_own_word_for_its_main_folder(client, nzbget):
    _holds(nzbget, data := CONFIG + b"\nCategory2.Name=mm-tv\nCategory2." + OURS)
    wanted = {"mm-tv": "/srv/nzbget/tv/.mediaman-incoming/mm-tv/"}

    assert not any(set_right(client, wanted, move=True))
    assert nzbget.file == data


@pytest.mark.parametrize(
    "wanted",
    [
        {"tv\nControlPassword": "/srv/tv"},
        {"tv": "/srv/tv\r"},
        {"tv": "/srv/${MainDir}"},
        {"tv ": "/srv/tv"},
        {"a/b": "/srv/tv"},
        {".hidden": "/srv/tv"},
        {"tv": ""},
    ],
)
def test_a_name_or_folder_nzbget_could_not_hold_is_refused_before_any_call(client, nzbget, wanted):
    assert refusal(client, wanted).code == "nzbget_refused"
    assert nzbget.methods == []


def test_a_settings_file_nzbget_may_not_write_is_left_as_it_is(client, nzbget):
    nzbget.read_only = True

    assert refusal(client).code == "nzbget_refused"
    assert nzbget.file == CONFIG
    assert "reload" not in nzbget.methods


def _damaged_once(nzbget, damage):
    """The first write only comes out as *damage* makes it."""
    writes = []

    def first(data):
        writes.append(data)
        return data if len(writes) > 1 else damage(data)

    nzbget.damage = first


@pytest.mark.parametrize(
    "cut",
    [
        b"Category2.DestDir=/srv/m\xc3",
        b"Category2.DestDir=/sr",
        b"\nCategory2.Name=mm-tv\n",
        b"\nCategory2.Name=mm-tv\nCategory2.De",
        b"saved by mediaman=\nCateg",
        b"saved by med",
        b"\nControlPassword=control-stand-in\n",
        b"\nControlPassword=control-st",
    ],
    ids=[
        "inside a letter",
        "inside a value",
        "between two options",
        "inside a name",
        "inside the first new name",
        "inside the comment",
        "between two old options",
        "inside an old value",
    ],
)
def test_a_save_cut_short_is_put_back_with_no_trace_and_no_restart(client, nzbget, cut):
    _damaged_once(nzbget, lambda data: data[: data.index(cut) + len(cut)])

    error = refusal(client)

    assert error.code == "nzbget_refused" and "put back" in str(error)
    assert _trimmed_options(nzbget.file, b"\n") == _trimmed_options(CONFIG, b"\n")
    assert "reload" not in nzbget.methods
    assert nzbget.errors() == []

    assert add_categories(client, WANTED) == ["mm-tv"]


def test_a_cut_that_cannot_be_mended_is_mended_by_the_next_press_that_can(client, nzbget):
    room = len(CONFIG) + len(b"\n# saved by mediaman=\nCateg")
    nzbget.damage = lambda data: data[:room]

    for _press in range(2):
        assert refusal(client).code == "nzbget_unsure"
    assert "reload" not in nzbget.methods

    nzbget.damage = lambda data: data
    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.errors() == []


def test_a_cut_not_seen_for_nzbgets_silence_is_put_back_before_any_restart(client, nzbget):
    _holds(nzbget, CONFIG.replace(b"\nDestDir=", b"\nRenameAfterUnpack=yes\nDestDir="))
    _damaged_once(nzbget, lambda data: data[: data.index(b"ControlUsername")])
    nzbget.after("saveconfig", lambda: setattr(nzbget, "_down", 10**6))
    assert refused(lambda: stop_renaming(client)).code == "nzbget_unsure"
    nzbget.defaults = {b"RenameAfterUnpack": b"yes"}
    nzbget._down = 0

    assert stop_renaming(client) is True

    assert set(_trimmed_options(CONFIG, b"\n")) < set(_trimmed_options(nzbget.file, b"\n"))


def _press_and_lose_sight(client, nzbget, monkeypatch, damage=lambda data: data) -> None:
    """A press after whose save NZBGet does not answer, and a restart of mediaman."""
    _damaged_once(nzbget, damage)
    nzbget.after("saveconfig", lambda: setattr(nzbget, "_down", 10**6))
    assert refusal(client).code == "nzbget_unsure"
    nzbget._down = 0
    monkeypatch.setattr(nzbget_setup, "_unsettled", None)


@pytest.mark.parametrize(
    "cut",
    [b"\nCategory2.Na", b"\nControlPassword=control-stand-in\n"],
    ids=["inside a name", "between two options"],
)
def test_after_a_restart_of_mediaman_a_cut_file_is_neither_written_nor_loaded(
    client, nzbget, monkeypatch, cut
):
    _press_and_lose_sight(client, nzbget, monkeypatch, lambda x: x[: x.index(cut) + len(cut)])
    left = nzbget.file

    for change in (lambda: add_categories(client, WANTED), lambda: stop_renaming(client)):
        error = refused(change)
        assert error.code == "nzbget_unsure"
        assert "restart NZBGet" in str(error) and "puts them back" not in str(error)

    assert nzbget.file == left
    assert nzbget.methods.count("saveconfig") == 1
    assert "reload" not in nzbget.methods


def test_after_a_restart_of_mediaman_and_one_of_nzbget_a_press_works_again(
    client, nzbget, clock, monkeypatch
):
    _press_and_lose_sight(client, nzbget, monkeypatch)
    nzbget.file = CONFIG
    clock.sleep(60)
    nzbget.restart()

    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.file == CONFIG + ADDED


def test_a_note_made_while_the_clock_was_ahead_is_cleared_by_nzbgets_next_restart(
    client, nzbget, clock, monkeypatch, meta
):
    _press_and_lose_sight(client, nzbget, monkeypatch)
    nzbget.file = CONFIG
    meta.execute("UPDATE engine_meta SET value = ?", (str(int(clock.time()) + 10**7),))
    meta.commit()
    assert refusal(client).code == "nzbget_unsure"
    clock.sleep(60)
    nzbget.restart()

    assert add_categories(client, WANTED) == ["mm-tv"]


def test_nothing_is_saved_when_that_cannot_be_noted_first(client, nzbget, meta):
    meta.execute("PRAGMA query_only = ON")
    try:
        assert refusal(client).code == "nzbget_refused"
    finally:
        meta.execute("PRAGMA query_only = OFF")
    assert "saveconfig" not in nzbget.methods


def test_a_change_made_leaves_nothing_to_hold_up_the_next(client, nzbget):
    add_categories(client, {"mm-tv": "/srv/tv"})
    _renames(nzbget)

    assert stop_renaming(client) is True


def test_settings_someone_mended_after_a_cut_are_left_as_theirs(client, nzbget):
    nzbget.after("saveconfig", lambda: setattr(nzbget, "_down", 10**6))
    assert refusal(client).code == "nzbget_unsure"
    nzbget._down = 0
    _holds(nzbget, theirs := CONFIG.replace(b"news.example", b"other.example"))

    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.file == theirs + ADDED


def test_nzbget_silent_after_the_save_is_written_to_no_more(client, nzbget):
    nzbget.after("saveconfig", lambda: setattr(nzbget, "_down", 10**6))

    assert refusal(client).code == "nzbget_unsure"
    assert nzbget.methods.count("saveconfig") == 1
    assert "reload" not in nzbget.methods


def test_nzbget_slow_to_answer_after_the_save_is_read_again(client, nzbget):
    nzbget.after("saveconfig", lambda: setattr(nzbget, "_down", 3))

    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.file == CONFIG + ADDED


def test_an_unreadable_file_after_the_save_is_put_back(client, nzbget):
    writes = []

    def damage(data):
        writes.append(data)
        return data if len(writes) > 1 else b"# nothing but a comment\n"

    nzbget.damage = damage

    assert refusal(client).code == "nzbget_refused"
    assert _trimmed_options(nzbget.file, b"\n") == _trimmed_options(CONFIG, b"\n")


def _edit(nzbget, old: bytes, new: bytes):
    def change():
        nzbget.file = nzbget.file.replace(old, new)

    return change


def test_a_save_from_nzbgets_own_page_before_ours_is_not_overwritten(client, nzbget):
    nzbget.after("config", _edit(nzbget, b"news.example", b"other.example"))

    assert refusal(client).code == "nzbget_changed"
    assert nzbget.file == CONFIG.replace(b"news.example", b"other.example")
    assert "saveconfig" not in nzbget.methods


def test_a_save_from_nzbgets_own_page_after_ours_is_left_as_it_is(client, nzbget):
    nzbget.after("saveconfig", _edit(nzbget, b"news.example", b"other.example"))

    assert refusal(client).code == "nzbget_changed"
    assert nzbget.file == (CONFIG + ADDED).replace(b"news.example", b"other.example")
    assert nzbget.methods.count("saveconfig") == 1
    assert "reload" not in nzbget.methods


def test_a_download_arriving_before_the_save_leaves_the_file(client, nzbget):
    nzbget.after("config", lambda: nzbget.queue.append({"NZBID": 1}))

    assert refusal(client).code == "nzbget_busy"
    assert nzbget.file == CONFIG


@pytest.mark.parametrize(
    "arrives",
    [lambda n: n.queue.append({"NZBID": 1}), lambda n: n.status.update(PostPaused=True)],
    ids=["a download", "a pause"],
)
def test_nzbget_is_not_restarted_over_what_arrived_after_the_save(client, nzbget, arrives):
    nzbget.after("saveconfig", lambda: arrives(nzbget))

    assert refusal(client).code == "nzbget_restart"
    assert nzbget.file == CONFIG + ADDED
    assert "reload" not in nzbget.methods


def test_a_category_nzbget_has_not_loaded_is_loaded_by_a_restart(client, nzbget):
    nzbget.file = CONFIG + ADDED

    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.file == CONFIG + ADDED
    assert nzbget.methods.count("reload") == 1
    assert "saveconfig" not in nzbget.methods


def test_a_category_not_loaded_waits_while_nzbget_downloads(client, nzbget):
    nzbget.file = CONFIG + ADDED
    nzbget.queue.append({"NZBID": 1})

    assert refusal(client).code == "nzbget_busy"
    assert "reload" not in nzbget.methods


@pytest.mark.parametrize("name", ["Password", "Username"])
def test_a_login_saved_but_not_loaded_is_not_saved_over(client, nzbget, name):
    nzbget.file = data = CONFIG.replace(
        f"Server1.{name}=".encode(), f"Server1.{name}=changed-".encode()
    )

    assert refusal(client).code == "nzbget_unloaded"
    assert nzbget.file == data
    assert "saveconfig" not in nzbget.methods


@pytest.mark.parametrize("name", [b"ControlUsername", b"ControlPassword"])
def test_a_login_from_nzbgets_start_options_is_named_and_not_written(client, nzbget, name):
    nzbget.start_options = {name: b"start-stand-in"}
    nzbget._running = nzbget._start()

    assert refusal(client).code == "nzbget_start_options"
    assert nzbget.file == CONFIG
    assert not {"saveconfig", "reload"} & set(nzbget.methods)


def test_a_password_not_loaded_is_told_before_a_login_from_the_start_options(client, nzbget):
    nzbget.start_options = {b"ControlPassword": b"start-stand-in"}
    nzbget._running = nzbget._start()
    nzbget.file = CONFIG.replace(b"Server1.Password=", b"Server1.Password=changed-")

    assert refusal(client).code == "nzbget_unloaded"


@pytest.mark.parametrize(
    "version", ["25.3", "21.1", "16.4", "25.4-testing-20250101", "testing", ""]
)
def test_nzbget_older_than_25_4_or_of_unknown_version_is_refused(client, nzbget, version):
    nzbget.version = version

    assert refusal(client).code == "nzbget_old"
    assert nzbget.file == CONFIG
    assert not {"loadconfig", "saveconfig", "reload"} & set(nzbget.methods)


@pytest.mark.parametrize("version", ["25.4", "25.5-testing-20250101"])
def test_nzbget_25_4_and_later_is_new_enough(client, nzbget, version):
    nzbget.version = version

    assert add_categories(client, WANTED) == ["mm-tv"]


def test_a_pause_of_the_downloading_is_there_again_after_the_restart(client, nzbget):
    nzbget.queue.append({"NZBID": 1, "Status": "QUEUED"})
    nzbget.status |= {"DownloadPaused": True, "ServerTime": 5000, "ResumeTime": 5600}

    assert add_categories(client, WANTED) == ["mm-tv"]

    assert nzbget.methods.count("reload") == 1
    assert nzbget.status["DownloadPaused"]
    assert 0 < nzbget.resumes_in <= 600


def test_a_pause_that_was_to_end_meanwhile_is_not_set_again(client, nzbget):
    nzbget.status |= {"DownloadPaused": True, "ServerTime": 5000, "ResumeTime": 5003}
    nzbget.after("reload", lambda: setattr(nzbget, "_down", 20))  # four seconds of it

    assert add_categories(client, WANTED) == ["mm-tv"]

    assert not nzbget.status["DownloadPaused"]


def test_a_pause_is_set_again_by_a_mediaman_stopped_during_the_restart(client, nzbget):
    nzbget.status["DownloadPaused"] = True
    nzbget.after("reload", lambda: setattr(nzbget, "_down", 10**6))
    assert refusal(client).code == "nzbget_not_back"
    nzbget._down = 0
    assert not nzbget.status["DownloadPaused"]

    pause_again(client, "")
    assert nzbget.status["DownloadPaused"]

    nzbget.status["DownloadPaused"] = False  # a person resumes it
    pause_again(client, "")
    assert not nzbget.status["DownloadPaused"]


def test_the_pause_of_one_nzbget_is_never_set_on_another(client, nzbget):
    nzbget.status["DownloadPaused"] = True
    nzbget.after("reload", lambda: setattr(nzbget, "_down", 10**6))
    refused(lambda: set_right(client, WANTED, whose="1 http://one.example.invalid"))
    nzbget._down = 0

    pause_again(client, "2 http://two.example.invalid")

    assert not nzbget.status["DownloadPaused"]


@pytest.mark.parametrize(
    "flags", [("DownloadPaused",), ("DownloadPaused", "PostPaused", "ScanPaused")]
)
def test_a_pause_found_after_the_restart_is_told_and_never_ended(client, nzbget, clock, flags):
    nzbget.pauses_on_start = flags

    assert refusal(client).code == "nzbget_left_paused"
    assert nzbget.status["DownloadPaused"]
    assert not [m for m in nzbget.methods if m.startswith("resume")]
    assert clock.now < 1005.0


def test_a_pause_that_comes_once_the_queue_has_loaded_is_still_seen(client, nzbget):
    nzbget.pauses_on_start = ("DownloadPaused",)
    nzbget.pause_after_reads = 15

    assert refusal(client).code == "nzbget_left_paused"


def test_nzbget_is_watched_for_twenty_seconds_and_no_longer(client, nzbget, clock):
    assert add_categories(client, WANTED) == ["mm-tv"]
    assert clock.now == 1020.0


def test_a_write_whose_answer_was_lost_counts_when_the_file_holds_it(client, nzbget):
    nzbget.reply_lost = True

    assert add_categories(client, WANTED) == ["mm-tv"]
    assert nzbget.file == CONFIG + ADDED


def test_nzbget_is_waited_for_while_it_restarts(client, nzbget):
    nzbget.down_for = 5

    assert add_categories(client, WANTED) == ["mm-tv"]


def test_nzbget_not_back_within_thirty_seconds_is_said_with_the_file_saved(client, nzbget, clock):
    nzbget.down_for = None

    assert refusal(client).code == "nzbget_not_back"
    assert nzbget.file == CONFIG + ADDED
    assert clock.now == 1030.0


# --- the renaming after unpacking ---


def test_both_are_set_in_one_save_and_one_restart(client, nzbget):
    _renames(nzbget)

    assert set_right(client, WANTED) == Needs(("mm-tv",), (), True)

    assert (nzbget.methods.count("saveconfig"), nzbget.methods.count("reload")) == (1, 1)
    assert nzbget.file == CONFIG + ADDED.replace(
        b"mediaman=\n", b"mediaman=\nRenameAfterUnpack=no\n"
    )


RENAMING = CONFIG.replace(b"\nDestDir=", b"\nrenameafterunpack=Yes\nDestDir=")
SAVED = b"\n# saved by mediaman=\n"


def _holds(nzbget, data: bytes) -> None:
    nzbget.file = data
    nzbget._running = nzbget._start()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (RENAMING, RENAMING.replace(b"unpack=Yes", b"unpack=no") + SAVED),
        # As in a file from before NZBGet had the option.
        (CONFIG, CONFIG + SAVED + b"RenameAfterUnpack=no\n"),
    ],
    ids=["in the file", "not in the file"],
)
def test_the_renaming_is_switched_off_and_nothing_else_changes(client, nzbget, before, after):
    _renames(nzbget)
    _holds(nzbget, before)

    assert stop_renaming(client) is True

    assert nzbget.file == after
    assert nzbget.methods.count("reload") == 1


@pytest.mark.parametrize("line", [b"RenameAfterUnpack=off", b"Unpack=yes"], ids=["off", "unknown"])
def test_nothing_is_done_where_nzbget_does_not_rename(client, nzbget, line):
    _holds(nzbget, data := CONFIG + b"\n" + line + b"\n")

    assert stop_renaming(client) is False

    assert nzbget.file == data
    assert not {"saveconfig", "reload"} & set(nzbget.methods)


def test_a_renaming_switched_off_and_not_loaded_needs_the_restart_alone(client, nzbget):
    _renames(nzbget)
    nzbget.file = data = CONFIG + b"\nRenameAfterUnpack=no\n"

    assert stop_renaming(client) is True

    assert nzbget.file == data
    assert nzbget.methods.count("reload") == 1


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda n: n.queue.append({"NZBID": 1}), "nzbget_busy"),
        (lambda n: n.status.update(PostPaused=True), "nzbget_paused"),
        (lambda n: setattr(n, "login", "restricted"), "nzbget_login"),
        (lambda n: setattr(n, "version", "25.3"), "nzbget_old"),
        (lambda n: _holds(n, CONFIG + "\nServer2.Password=hasło\n".encode()), "nzbget_refused"),
        (lambda n: setattr(n, "read_only", True), "nzbget_refused"),
    ],
    ids=["queue", "paused", "restricted", "old", "accented", "read only"],
)
def test_the_renaming_is_left_on_wherever_a_category_would_not_be_added(
    client, nzbget, change, code
):
    _renames(nzbget)
    change(nzbget)
    data = nzbget.file

    assert refused(lambda: stop_renaming(client)).code == code
    assert nzbget.file == data
    assert "reload" not in nzbget.methods


def test_a_restart_that_leaves_the_renaming_on_is_not_taken_as_done(client, nzbget):
    _renames(nzbget)
    running = nzbget._running
    nzbget._start = lambda: running

    assert refused(lambda: stop_renaming(client)).code == "nzbget_not_back"
    assert b"RenameAfterUnpack=no\n" in nzbget.file


# --- a last line of spaces alone, with no line break ---

CHANGES = [lambda client: add_categories(client, {"mm-tv": "/srv/tv"}), stop_renaming]


@pytest.mark.parametrize("change", CHANGES, ids=["add", "stop renaming"])
def test_the_new_lines_stay_apart_from_a_last_line_of_spaces(client, nzbget, change):
    _renames(nzbget)
    _holds(nzbget, CONFIG + b"\n   ")

    assert change(client)

    assert nzbget.file.startswith(CONFIG + b"\n   " + SAVED)
    assert nzbget.errors() == []


@pytest.mark.parametrize("change", CHANGES, ids=["add", "stop renaming"])
def test_a_comment_of_ours_joined_to_such_a_line_is_taken_out(client, nzbget, change):
    _renames(nzbget)
    ours = b"RenameAfterUnpack=no\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget.file = CONFIG + b"\n   # saved by mediaman=\n" + ours

    assert change(client)

    assert nzbget.errors() == []
    assert ours in nzbget.file


def test_no_value_of_a_setting_is_logged(client, nzbget, caplog):
    caplog.set_level("DEBUG")

    add_categories(client, WANTED)

    logged = "".join(
        record.getMessage() for record in caplog.records if record.name.startswith("mediaman")
    )
    assert "got 1 categories" in logged
    assert not [value for value in (*VALUES, "mm-tv", "/srv/médias") if value in logged]


DEEP = ".mediaman-incoming/mm-movies"


@pytest.fixture
def client_id(database):
    """One saved NZBGet, no library yet and no name told."""
    database.executescript(
        "DELETE FROM engine_remote_path_mappings; DELETE FROM engine_root_folders;"
        "DELETE FROM engine_download_clients;"
    )
    return config_store.add_client(
        database, "k" * 64, kind="nzbget", name="NZBGet", url="http://nzbget.example.invalid"
    )


@pytest.mark.parametrize(
    ("told", "named"),
    [
        ([], "/media/tv"),
        ([("/downloads", "/media"), ("/shows", "/media/tv/")], "/shows"),
        ([("/elsewhere", "/media/television")], None),
        ([("/data/films", "/media/films")], "/data/tv"),
        ([(f"/data/films/{DEEP}", f"/media/films/{DEEP}")], "/data/tv"),
        # Not the very folder it is in, and one whose NZBGet name was told to be something else.
        ([("/data/usb/films", "/media/usb/films")], None),
        ([("/data/films", "/media/films"), ("/data/tv", "/other")], None),
        # The newest word counts, and takes the older one's place for what follows as well.
        ([("/dat/tv", "/media/tv"), ("/data/tv", "/media/tv")], "/data/tv"),
        ([("/dat/films", "/media/films"), ("/data/films", "/media/films")], "/data/tv"),
        (
            [(f"/dat/films/{DEEP}", f"/media/films/{DEEP}"), ("/data/films", "/media/films")],
            "/data/tv",
        ),
        # A later word on one path of NZBGet's takes the earlier one's place.
        ([("/data/tv", "/old/tv"), ("/data/tv/", "/media/tv")], "/data/tv"),
    ],
)
def test_a_category_folder_is_named_as_nzbget_sees_it_or_not_at_all(
    database, client_id, told, named
):
    store.add_root_folder(database, "tv", "/media/tv", now="2026-01-01T12:00:00+00:00")
    for remote, local in told:
        config_store.add_path_mapping(database, client_id, remote, local)

    names = known_names(database, client_id).pairs

    dest = incoming_dest("/media/tv", "mm-tv", names)
    assert dest == (None if named is None else f"{named}/.mediaman-incoming/mm-tv")


def test_two_incoming_folders_in_one_library_each_keep_their_name(database, client_id):
    for name in ("mm-tv", "mm-anime"):
        config_store.add_path_mapping(
            database, client_id, f"/dl/{name}", f"/media/tv/.mediaman-incoming/{name}"
        )

    mapper = PathMapper(known_names(database, client_id).pairs)

    for name in ("mm-tv", "mm-anime"):
        assert mapper.map(f"/dl/{name}/x") == f"/media/tv/.mediaman-incoming/{name}/x"


def test_of_two_words_saved_long_ago_on_one_path_the_first_counts(database, client_id):
    with database:
        database.executemany(
            "INSERT INTO engine_remote_path_mappings (client_id, remote_prefix, local_prefix)"
            " VALUES (?, '/data/tv', ?)",
            [(client_id, "/media/tv"), (client_id, "/old/tv")],
        )

    assert known_names(database, client_id).pairs == [("/data/tv", "/media/tv")]


def test_two_names_of_one_folder_both_find_what_nzbget_has_there(database, client_id):
    config_store.add_path_mapping(database, client_id, "/downloads", "/media/dl")
    config_store.add_path_mapping(database, client_id, "/data/dl", "/media/dl")

    names = known_names(database, client_id).pairs

    for theirs in ("/downloads", "/data/dl"):
        assert PathMapper(names).map(f"{theirs}/x") == "/media/dl/x"
    dest = incoming_dest("/media/dl", "mm-tv", names)
    assert dest == "/data/dl/.mediaman-incoming/mm-tv"  # and the newest is the one written


def test_a_job_keeps_the_accents_of_its_name_and_its_category(client, nzbget):
    client.add_nzb(b"<nzb/>", "Un.Été.2019.1080p-GRP", "Séries", 0, "t1")

    assert nzbget.appended == [("Un.Été.2019.1080p-GRP.nzb", "Séries")]


def test_a_folder_that_is_there_already_keeps_its_group_and_mode(database, tmp_path, monkeypatch):
    here = tmp_path / ".mediaman-incoming" / "mm-tv"
    made = nzbget_setup.Path.mkdir

    def by_another(folder, *args, **how):
        made(folder, exist_ok=True)
        folder.chmod(0o711)
        return made(folder, *args, **how)

    monkeypatch.setattr(nzbget_setup.Path, "mkdir", by_another)

    assert make_incoming(database, str(here)) == (True, True)

    assert here.stat().st_mode & 0o777 == 0o711


def test_a_folder_that_cannot_have_the_group_above_it_is_left_for_nzbget_to_make(
    database, tmp_path, monkeypatch
):
    def refuse(*_args):
        raise PermissionError

    monkeypatch.setattr(nzbget_setup.os, "chown", refuse)

    assert make_incoming(database, f"{tmp_path}/.mediaman-incoming/mm-tv") == (True, False)

    assert list(tmp_path.iterdir()) == []


def test_a_wider_name_told_later_leaves_a_narrower_one_as_it_is(database, client_id):
    config_store.add_path_mapping(database, client_id, "/data/tv", "/disk2/tv")
    config_store.add_path_mapping(database, client_id, "/data", "/media")

    mapper = PathMapper(known_names(database, client_id).pairs)

    assert mapper.map("/data/tv/x.mkv") == "/disk2/tv/x.mkv"
    assert mapper.map("/data/films/x.mkv") == "/media/films/x.mkv"


def test_a_library_further_down_is_not_named_after_a_told_one(database, client_id):
    store.add_root_folder(database, "movie", "/x/usb/films", now="2026-01-01T12:00:00+00:00")
    config_store.add_path_mapping(database, client_id, "/data/tv", "/x/tv")

    names = known_names(database, client_id).pairs

    assert incoming_dest("/x/usb/films", "mm-movies", names) is None


def test_a_library_that_is_a_link_to_another_disk_is_not_named_after_its_neighbour(
    database, client_id, tmp_path
):
    (tmp_path / "disk2" / "tv").mkdir(parents=True)
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "tv").symlink_to(tmp_path / "disk2" / "tv")
    store.add_root_folder(
        database, "tv", str(tmp_path / "media/tv"), now="2026-01-01T12:00:00+00:00"
    )
    config_store.add_path_mapping(database, client_id, "/data/films", f"{tmp_path}/media/films")

    names = known_names(database, client_id).pairs

    assert incoming_dest(f"{tmp_path}/media/tv", "mm-tv", names) is None


@pytest.fixture
def shelf(tmp_path, monkeypatch, nzbget):
    """A database with NZBGet saved and a disk "Garage" with a folder for films and one for TV."""
    monkeypatch.setattr("shutil.disk_usage", lambda _path: shutil._ntuple_diskusage(1, 0, 10**12))
    conn = init_db(str(tmp_path / "shelf.db"))
    set_connection(conn)
    config_store.add_client(
        conn, "0123456789abcdef" * 4, kind="nzbget", name="NZBGet",
        url="http://nzbget.example.invalid:6789", username="nzbget", password="pw",
    )  # fmt: skip
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, shared, state, added_at) VALUES (?, ?, 1, ?, ?)",
        ("Garage", str(tmp_path), "adding", NOW),
    ).lastrowid
    for kind, folder in (("movie", "films"), ("tv", "tv")):
        (tmp_path / folder).mkdir()
        root = store.add_root_folder(conn, kind, str(tmp_path / folder), NOW)
        conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))
    conn.commit()
    yield conn, lambda: places.disk(conn, disk).roots
    conn.close()


def _held(nzbget) -> dict[str, str]:
    """NZBGet's categories as it runs, each with its folder."""
    values = {name.decode(): value.decode() for name, value in nzbget._running}
    return {
        value: values[name.replace(".Name", ".DestDir")]
        for name, value in values.items()
        if re.fullmatch(r"Category\d+\.Name", name)
    }


def test_a_disks_folders_get_categories_of_their_own_in_one_restart(
    shelf, client, nzbget, tmp_path
):
    conn, roots = shelf

    assert add_for(conn, client, roots()) == "done"

    assert _held(nzbget) == {
        "Films": "/srv/filmy/films",
        "mm-movies-garage": f"{tmp_path}/films/.mediaman-incoming/mm-movies-garage",
        "mm-tv-garage": f"{tmp_path}/tv/.mediaman-incoming/mm-tv-garage",
    }
    assert nzbget.methods.count("saveconfig") == nzbget.methods.count("reload") == 1
    assert [root.category for root in roots()] == ["mm-movies-garage", "mm-tv-garage"]
    nzbget.methods.clear()
    assert add_for(conn, client, roots()) == "done"
    assert "saveconfig" not in nzbget.methods


def test_a_category_that_is_there_is_left_and_the_new_one_is_numbered(
    shelf, client, nzbget, tmp_path
):
    conn, roots = shelf
    nzbget.file += b"\nCategory2.Name=MM-Movies-Garage\nCategory2.DestDir=/srv/mine\n"
    nzbget._running = nzbget._start()

    add_for(conn, client, roots())

    assert _held(nzbget)["MM-Movies-Garage"] == "/srv/mine"
    assert _held(nzbget)["mm-movies-garage-2"].endswith(
        "/films/.mediaman-incoming/mm-movies-garage-2"
    )


def test_a_folder_the_kinds_category_leads_to_already_keeps_it(shelf, client, nzbget, tmp_path):
    conn, roots = shelf
    dest = f"{tmp_path}/films/.mediaman-incoming/mm-movies".encode()
    nzbget.file += b"\nCategory2.Name=mm-movies\nCategory2.DestDir=" + dest + b"\n"
    nzbget._running = nzbget._start()

    add_for(conn, client, roots())

    assert [root.category for root in roots()] == [None, "mm-tv-garage"]
    assert "mm-movies-garage" not in _held(nzbget)


def test_nzbget_downloading_is_to_be_tried_again_and_nothing_is_written(shelf, client, nzbget):
    conn, roots = shelf
    nzbget.queue.append({"NZBID": 1, "Status": "DOWNLOADING"})
    before = nzbget.file

    assert add_for(conn, client, roots()) == "busy"
    assert nzbget.file == before and "reload" not in nzbget.methods


@pytest.mark.parametrize("what", ["PostPaused", "ScanPaused"])
def test_nzbget_paused_by_hand_is_told_apart_from_a_busy_one(shelf, client, nzbget, what):
    conn, roots = shelf
    nzbget.status[what] = True
    before = nzbget.file

    with pytest.raises(SetupNotDone) as caught:
        add_for(conn, client, roots())

    assert caught.value.code == "nzbget_paused"
    assert nzbget.file == before


@pytest.mark.parametrize("why", ["not told its name", "does not see it"])
def test_a_disk_nzbget_cannot_find_is_said_and_nothing_is_written(
    shelf, client, nzbget, tmp_path, why
):
    conn, roots = shelf
    if why == "not told its name":
        [client_id] = conn.execute("SELECT id FROM engine_download_clients").fetchone()
        config_store.add_path_mapping(conn, client_id, "/downloads", "/elsewhere")
    else:
        nzbget.why_not = lambda _folder: "No such file or directory"
    before = nzbget.file

    with pytest.raises(SetupNotDone) as caught:
        add_for(conn, client, roots())

    assert caught.value.code == "nzbget_cannot_find"
    assert nzbget.file == before
