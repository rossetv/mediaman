"""The suite-wide autouse fixtures hold up when what they reset cannot be imported."""

from __future__ import annotations

import contextlib
import importlib
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.platform.http import dns_pinning
from tests import conftest


def test_the_scanner_cache_reset_still_yields_when_the_scanner_cannot_be_imported(monkeypatch):
    monkeypatch.setitem(sys.modules, "mediaman.domain.library.scanner.runner", None)
    fixture = conftest._clear_scanner_runner_caches.__wrapped__()

    # Without a yield every test would error with "did not yield a value".
    next(fixture)
    with pytest.raises(StopIteration):
        next(fixture)


@pytest.mark.parametrize("host", ["192.0.2.1", "api.example.com"])
@pytest.mark.parametrize("how", ["connect", "connect_ex"])
def test_a_connection_out_is_refused_and_noted_even_when_swallowed(_no_network, how, host):
    with socket.socket() as client, contextlib.suppress(OSError):
        client.settimeout(0.1)
        getattr(client, how)((host, 443))
    assert _no_network == [(host, 443)]
    _no_network.clear()


def test_a_refused_connection_names_its_thread_and_the_test_that_started_it(_no_network):
    def reach() -> None:
        with socket.socket() as client, contextlib.suppress(OSError):
            client.connect(("192.0.2.1", 443))

    thread = threading.Thread(target=reach, name="left-over")
    thread.start()
    thread.join()

    said = repr(_no_network)
    _no_network.clear()
    assert "'left-over' started at " in said and "test_a_refused_connection_names" in said


@pytest.mark.parametrize(
    ("how", "args"), [("sendto", (b"x",)), ("sendto", (b"x", 0)), ("sendmsg", ([b"x"], [], 0))]
)
def test_a_datagram_out_is_refused_and_noted(_no_network, how, args):
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client,
        contextlib.suppress(OSError),
    ):
        getattr(client, how)(*args, ("192.0.2.1", 9))
    assert _no_network == [("192.0.2.1", 9)]
    _no_network.clear()


def test_undoing_every_patch_leaves_the_guard_and_the_fake_dns(_no_network, monkeypatch):
    monkeypatch.undo()
    with socket.socket() as client, contextlib.suppress(OSError):
        client.settimeout(0.1)
        client.connect(("192.0.2.1", 443))
    assert _no_network == [("192.0.2.1", 443)]
    _no_network.clear()
    assert socket.getaddrinfo("api.example.com", 443)[0][4] == ("93.184.216.34", 0)


@pytest.fixture(scope="module")
def module_wide():
    with socket.socket() as client, contextlib.suppress(OSError):
        client.settimeout(0.1)
        client.connect(("192.0.2.1", 443))
    return conftest._tried_network.copy(), socket.getaddrinfo("api.example.com", 443)


def test_a_fixture_of_a_wider_scope_is_guarded_too(module_wide, _no_network):
    tried, found = module_wide
    _no_network.clear()
    assert tried == [("192.0.2.1", 443)]
    assert found[0][4] == ("93.184.216.34", 0)


def test_what_was_tried_fails_whoever_is_checked_next(_no_network):
    _no_network.append(("192.0.2.1", 443))
    with pytest.raises(pytest.fail.Exception):
        conftest._fail_if_tried()
    assert _no_network == []


def test_what_a_thread_adds_during_the_check_is_not_lost(_no_network, monkeypatch):
    class Meanwhile(list):
        late = ["late"]

        def _thread_adds(self):
            while self.late:
                self.append(self.late.pop())

        def copy(self):
            copied = list(self)
            self._thread_adds()
            return copied

        def pop(self, *args):
            popped = super().pop(*args)
            self._thread_adds()
            return popped

    tried = Meanwhile(["early"])
    monkeypatch.setattr(conftest, "_tried_network", tried)
    with pytest.raises(pytest.fail.Exception) as failed:
        conftest._fail_if_tried()
    assert "early" in str(failed.value)
    assert "late" in str(failed.value) or tried == ["late"]


def test_a_resolver_one_test_left_behind_is_gone_before_the_next(monkeypatch):
    def rogue(*_args, **_kwargs):
        return []

    # Set through monkeypatch, so that a failure here leaves nothing behind either.
    monkeypatch.setattr(dns_pinning, "_ORIG_GETADDRINFO", rogue)
    monkeypatch.setattr(socket, "getaddrinfo", rogue)
    conftest.pytest_runtest_setup(None)
    assert socket.getaddrinfo is dns_pinning._patched_getaddrinfo
    assert socket.getaddrinfo("api.example.com", 443)[0][4] == ("93.184.216.34", 0)


def test_uvloop_which_the_guard_cannot_see_is_not_used():
    with pytest.raises(ImportError):
        importlib.import_module("uvloop")


def test_a_connection_to_this_machine_is_allowed(_no_network):
    with socket.socket() as server, socket.socket() as client:
        server.bind(("127.0.0.1", 0))
        server.listen()
        client.connect(server.getsockname())
    assert _no_network == []


class _Hooks:
    def __init__(self) -> None:
        self.deselected: list[int] = []

    def pytest_deselected(self, items):
        self.deselected += items


class _Config:
    def __init__(self) -> None:
        self.hook = _Hooks()


class _Item:
    def __init__(self, path: str, engine: str | None = None) -> None:
        self.path = Path(conftest.__file__).parent / path
        if engine:
            self.callspec = SimpleNamespace(params={"browser": engine})


@pytest.mark.parametrize("n", [1, 3, 7, 12])
def test_the_shards_together_run_each_selected_test_once_neighbours_together(n):
    selected = [_Item("e2e/test_new.py") for _ in range(10)]
    shards = []
    for k in range(1, n + 1):
        items, config = list(selected), _Config()
        conftest._Shard(k, n).pytest_collection_modifyitems(config, items)
        assert {*items, *config.hook.deselected} == {*selected}
        shards.append(items)

    assert [test for shard in shards for test in shard] == selected
    assert max(map(len, shards)) - min(map(len, shards)) <= 1


def test_the_shards_are_even_by_what_the_tests_took(monkeypatch):
    took = {"e2e/watch/test_a.py": {"chromium": 30, "webkit": 60}, "nzbget/test_b.py": {"none": 30}}
    monkeypatch.setattr(conftest, "_SECONDS", took)
    slow = [_Item("e2e/watch/test_a.py", "webkit") for _ in range(2)]
    quick = [_Item("e2e/watch/test_a.py", "chromium") for _ in range(6)]
    alone = [_Item("nzbget/test_b.py")]
    kept = []
    for k in range(1, 5):
        items = [*quick, *slow, *alone]
        conftest._Shard(k, 4).pytest_collection_modifyitems(_Config(), items)
        kept.append(items)
    assert kept == [quick, slow[:1], slow[1:], alone]


@pytest.mark.parametrize(
    "weights", [[100, 1, 1, 1], [1, 1, 1, 100], [1, 100, 100, 1, 1], [9, 9, 9, 9, 0]]
)
def test_no_shard_is_empty_where_there_are_tests_enough(weights):
    assert set(conftest._cut(weights, 4)) == {0, 1, 2, 3}


def test_the_files_whose_seconds_are_known_are_there():
    tests = Path(conftest.__file__).parent
    assert [name for name in conftest._SECONDS if not (tests / name).is_file()] == []


@pytest.mark.parametrize("n", [1, 3, 7])
def test_the_file_shards_together_read_each_file_once(tmp_path, n):
    files = [tmp_path / "unit" / f"test_{i}.py" for i in range(5)]
    files += [tmp_path / "unit" / "web" / f"test_{i}.py" for i in range(5)]
    for i, path in enumerate(files):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#" * i)

    read = []
    for k in range(1, n + 1):
        shard = conftest._FileShard(k, n, tmp_path)
        read += [path for path in files if shard.pytest_ignore_collect(path) is None]
    assert sorted(read) == sorted(files)


def test_the_file_shards_are_even_by_size():
    sizes = {Path(f"test_{i}.py"): size for i, size in enumerate([90, 50, 40, 30, 30, 30])}
    shards = conftest._file_shards(sizes, 3)
    assert [sum(sizes[path] for path in shard) for shard in shards] == [90, 80, 100]


def test_the_files_known_as_slow_are_there():
    tests = Path(conftest.__file__).parent
    assert [name for name in conftest._SLOW_FILES if not (tests / name).is_file()] == []


def test_a_file_of_no_slice_is_read_in_each(tmp_path):
    for folder in ("e2e", "nzbget", "unit"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "test_a.py").write_text("#")
    for k in (1, 2):
        shard = conftest._FileShard(k, 2, tmp_path)
        for path in ("e2e/test_a.py", "nzbget/test_a.py", "unit/conftest.py", "unit"):
            assert shard.pytest_ignore_collect(tmp_path / path) is None


@pytest.mark.parametrize("value", ["0/3", "4/3", "3", "a/b", "-1/3"])
def test_a_shard_outside_its_count_is_refused(value):
    with pytest.raises(pytest.UsageError):
        conftest._parse_shard(value)
