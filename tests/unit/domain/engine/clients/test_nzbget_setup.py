from __future__ import annotations

import json
import re
import traceback

import pytest
import requests

from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.clients.nzbget_setup import (
    CategoriesNotAdded,
    add_categories,
    incoming_dest,
)

SECRETS = ("pässword-not-real", "control-stand-in", "token-stand-in")

#: An option in every kind of line NZBGet may hold, and a last line with no line break.
CONFIG = (
    "# NZBGet settings\n"
    "MainDir=/srv/nzbget\n"
    "DestDir=${MainDir}/completed\n"
    "\n"
    "# news server\n"
    "Server1.Host=news.example.invalid\n"
    "Server1.Username=reader\n"
    "Server1.Password=pässword-not-real\n"
    "ControlUsername=nzbget\n"
    "ControlPassword=control-stand-in\n"
    "Category1.Name=Films\n"
    "Category1.DestDir=/srv/médias/films\n"
    "Notify.py:Token=token-stand-in\n"
    "# the end"
).encode()

WANTED = {"mm-tv": "/srv/médias/tv/.mediaman-incoming/mm-tv"}

ADDED = (
    "# saved by mediaman=\n"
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
    """NZBGet's reading of UTF-8 for a reply: bytes that are not UTF-8 come out as something."""
    i = 0
    while i < len(raw):
        cp = raw[i]
        more = (1 if cp >> 5 == 0x6 else 2 if cp >> 4 == 0xE else 3 if cp >> 3 == 0x1E else 0) * (
            cp > 0x80 and i + 1 < len(raw) and raw[i + 1] & 0xC0 == 0x80
        )
        if more:
            cp &= 0x3F >> more
            for byte in raw[i + 1 : i + 1 + more]:
                cp = (cp << 6) | (byte & 0x3F)
        i += 1 + more
        yield cp


def _json_string(raw: bytes) -> bytes:
    out = bytearray()
    for cp in _code_points(raw):
        if cp in (0x22, 0x5C, 0x2F):
            out += b"\\" + bytes([cp])
        elif cp < 0x20 or cp > 0x80:
            out += b"\\u%04x" % (cp if cp <= 0xFFFF else ord("."))
        else:
            out.append(cp)
    return bytes(out)


def _xml_string(raw: bytes) -> bytes:
    out = bytearray()
    for cp in _code_points(raw):
        if cp in (0x26, 0x3C, 0x3E, 0x22, 0x27):
            out += b"&#%d;" % cp
        elif cp < 0x20 or cp > 0x80:
            out += b"&#x%06x;" % cp
        else:
            out.append(cp)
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
        self.status = {
            "DownloadPaused": False,
            "PostPaused": False,
            "ScanPaused": False,
            "PostJobCount": 0,
        }
        self.queue: list[dict] = []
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
        return _trimmed_options(self.file, b"\r")

    def _access(self, method):
        if self.login == "add":
            return method in ("version", "append")
        return not (self.login == "restricted" and method == "saveconfig")

    def _handle(self, _verb, url, **kwargs):
        if kwargs.get("json") is not None:
            body = json.dumps(kwargs["json"]).encode()  # as requests writes it
        else:
            body = kwargs["data"]
        xml = url.endswith("/xmlrpc")
        method = "loadconfig" if xml else json.loads(body)["method"]
        self.methods.append(f"xml:{method}" if xml else method)
        if self._down:
            self._down -= 1
            raise requests.ConnectionError("restarting")
        if self.login == "wrong":
            return self._response(status=401)
        if not self._access(method):
            denied = {"name": "JSONRPCError", "code": 401, "message": "Access denied"}
            return self._response(json_data={"error": denied})
        if xml:
            return self._response(
                content=self._config(_trimmed_options(self.file, b"\n\r \t"), True)
            )
        if method == "status":
            return self._reply(json.dumps(self.status).encode())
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
        self._running = self._start()
        self.status = dict.fromkeys(self.status, 0)
        self._down = 10**6 if self.down_for is None else self.down_for
        return self._reply(b"true")

    def _reply(self, result: bytes):
        return self._response(content=b'{"version": "1.1", "result": ' + result + b"}")

    def _config(self, options, xml=False) -> bytes:
        hidden = self.login == "restricted"
        items = []
        for name, value in options:
            if hidden and re.search(rb"username|password|:|controlport", name, re.IGNORECASE):
                value = b"***"
            if xml:
                items.append(
                    b"<member><name>Name</name><value><string>%s</string></value></member>"
                    b"<member><name>Value</name><value><string>%s</string></value></member>"
                    % (_xml_string(name), _xml_string(value))
                )
            else:
                items.append(
                    b'{"Name": "%s", "Value": "%s"}' % (_json_string(name), _json_string(value))
                )
        return b"".join(items) if xml else b"[" + b", ".join(items) + b"]"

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

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(nzbget_setup, "time", fake)
    return fake


@pytest.fixture
def nzbget(fake_http, fake_response):
    return StandInNzbget(fake_http, fake_response)


@pytest.fixture
def client():
    return NzbgetClient(NzbgetConfig("http://nzbget.example.invalid:6789", "nzbget", "pw"))


def refusal(client, wanted=WANTED) -> CategoriesNotAdded:
    with pytest.raises(CategoriesNotAdded) as caught:
        add_categories(client, wanted)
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


def test_a_new_category_takes_the_first_number_no_line_uses(client, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.DestDir=/srv/half\nCategory4.Name=unread\n"

    add_categories(client, {"mm-tv": "/srv/tv", "unread": "/srv/unread"})

    assert b"Category3.Name=mm-tv\n" in nzbget.file
    # NZBGet stopped reading before number 4 until number 3 was filled.
    assert b"Category5.Name=unread\n" in nzbget.file


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda n: n.queue.append({"NZBID": 1}), "nzbget_busy"),
        (lambda n: n.status.update(PostJobCount=1), "nzbget_busy"),
        (lambda n: n.status.update(DownloadPaused=True), "nzbget_paused"),
        (lambda n: n.status.update(PostPaused=True), "nzbget_paused"),
        (lambda n: n.status.update(ScanPaused=True), "nzbget_paused"),
        (lambda n: setattr(n, "login", "restricted"), "nzbget_login"),
        (lambda n: setattr(n, "login", "add"), "nzbget_login"),
        (lambda n: setattr(n, "login", "wrong"), "nzbget_login"),
    ],
    ids=[
        "queue",
        "unpacking",
        "paused",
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
        "Feed1.Name=films \U0001f3ac".encode(),
        b"Server2.Password=ends-with-a-space ",
    ],
    ids=["written twice", "not UTF-8", "a lone 0x80", "beyond U+FFFF", "trailing space"],
)
def test_nothing_is_written_when_saving_would_alter_a_setting(client, nzbget, line):
    nzbget.file = data = CONFIG + b"\n" + line + b"\n"
    nzbget._running = nzbget._start()

    assert refusal(client).code == "nzbget_refused"
    assert nzbget.file == data
    assert "saveconfig" not in nzbget.methods


def test_a_category_differing_only_in_capitals_is_refused(client, nzbget):
    error = refusal(client, {"films": "/srv/films"})

    assert error.code == "nzbget_refused" and "'Films'" in str(error)
    assert nzbget.file == CONFIG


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


def _cut_once(nzbget):
    """The disk fills up during the first write only, losing its last line."""
    writes = []

    def damage(data):
        writes.append(data)
        return data if len(writes) > 1 else data[: data.rindex(b"Category2.DestDir")]

    nzbget.damage = damage


def test_a_save_that_did_not_land_as_sent_is_put_back_without_a_restart(client, nzbget):
    _cut_once(nzbget)

    error = refusal(client)

    assert error.code == "nzbget_refused" and "put back" in str(error)
    assert _trimmed_options(nzbget.file, b"\n") == _trimmed_options(CONFIG, b"\n")
    assert "reload" not in nzbget.methods


def test_settings_that_cannot_be_put_back_are_said_so_and_show_no_password(client, nzbget, caplog):
    nzbget.damage = lambda data: data[: data.index(b"Category1.DestDir")]

    error = refusal(client)

    assert error.code == "nzbget_refused" and "before you restart" in str(error)
    assert "reload" not in nzbget.methods
    told = caplog.text + "".join(traceback.format_exception(error))
    assert not [secret for secret in SECRETS if secret in told]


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


def test_only_the_names_of_the_categories_are_logged(client, nzbget, caplog):
    caplog.set_level("INFO")

    add_categories(client, WANTED)

    assert "mm-tv" in caplog.text
    assert not [secret for secret in SECRETS if secret in caplog.text]


@pytest.mark.parametrize(
    ("mappings", "expected"),
    [
        ([], "/media/tv/.mediaman-incoming/mm-tv"),
        (
            [("/downloads", "/media"), ("/shows", "/media/tv/")],
            "/shows/.mediaman-incoming/mm-tv",
        ),
        ([("D:\\media", "/media")], "D:\\media\\tv\\.mediaman-incoming\\mm-tv"),
        ([("/elsewhere", "/media/television")], "/media/tv/.mediaman-incoming/mm-tv"),
    ],
    ids=["same paths", "longest match", "windows", "no match"],
)
def test_a_category_folder_is_named_as_nzbget_sees_it(mappings, expected):
    assert incoming_dest("/media/tv/", "mm-tv", mappings) == expected
