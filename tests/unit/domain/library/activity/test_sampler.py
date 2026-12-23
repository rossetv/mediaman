"""Activity's readings: each source read from a fake, turned into rates and shares, and each
failure kept to its own source."""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from mediaman.domain.library.activity import live_payload
from mediaman.domain.library.activity import sampler as sampler_module
from mediaman.domain.library.activity.sampler import DOCKER_EARLY, RETRY_AFTER, SIZE_EVERY, Sampler
from mediaman.domain.library.activity.sources import (
    DockerProxy,
    DockerUnavailable,
    SelfReading,
    app_of,
    read_self,
)
from mediaman.web.repository.settings import write_settings
from tests.helpers.factories import insert_media_item
from tests.unit.domain.library.activity.fakes import (
    DOCKER,
    NZB,
    NZBGET_ID,
    PLEX,
    PLEX_ID,
    Stack,
    configure,
)

GB = 2**30
MB = 2**20


class Own:
    """mediaman's own counters, stepped by the test."""

    def __init__(self) -> None:
        self.cpu = 10.0
        self.rx = 0.0
        self.tx = 0.0

    def __call__(self) -> SelfReading:
        return SelfReading(cpu_seconds=self.cpu, mem=144 * MB, rx=self.rx, tx=self.tx)


@pytest.fixture
def stack(fake_http, fake_response):
    s = Stack(fake_response)
    fake_http.handler(s)
    yield s
    s.released.set()


@pytest.fixture
def own():
    return Own()


@pytest.fixture
def sampler(own):
    # Healthy fakes answer at once, so a long budget costs nothing and a busy machine passes.
    return Sampler(read_own=own, cores=lambda: 10, budget=5.0, playing=frozenset)


def server(conn, secret_key, **size: str) -> None:
    write_settings(
        conn, body_dict=size, allowed_keys=list(size), secret_key=secret_key, now="2026-11-28"
    )


def test_a_reading_has_the_host_from_plex_and_each_app_by_its_own_source(
    conn, secret_key, stack, sampler, own
):
    configure(conn, secret_key)
    sampler.read(conn, secret_key, now=1000.0)
    own.cpu += 2.0  # two CPU seconds in two seconds, of ten cores: 10%
    own.rx += 4_000_000
    own.tx += 2_000_000
    stack.cpu[NZBGET_ID] += 3_000
    stack.system += 100_000
    r = sampler.read(conn, secret_key, now=1002.0)

    p = r.point
    assert r.sources == {"plex": "ok", "nzbget": "ok", "docker": "ok"}
    # The host and Plex as Plex gives them: shares of the server, whatever mediaman runs on.
    assert (p["cpu"], p["mem_pct"], p["plex_mem_pct"]) == (79.5, 50.0, 10.0)
    assert (r.cores, r.mem_total) == (10, 64 * GB)  # the server's size, from Docker
    apps = p["apps"]
    assert apps["plex"] == [17.5, None]  # from Plex itself, not its container
    assert apps["mediaman"][0] == pytest.approx(10.0)
    assert apps["nzbget"] == [pytest.approx(3.0), 600 * MB]  # page cache left out
    assert "" not in apps  # a container of no known app is everything else
    # Down: NZBGet's speed and mediaman's own; up: what Plex streams and mediaman sends.
    assert p["down"] == pytest.approx(200_000_000 + 2_000_000)
    assert p["up"] == pytest.approx((4000 + 12000) * 1000 / 8 + 1_000_000)


def test_who_is_watching_says_the_episode_the_device_and_how_it_plays(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False, nzbget=False)
    theo, rosa = sampler.read(conn, secret_key, now=1000.0).sessions
    assert (theo.user, theo.device, theo.kind, theo.title) == (
        "theo",
        "iPhone",
        "phone",
        "Brass Sparrow · S1 E3",
    )
    assert (theo.transcode, theo.local, theo.rate) == (True, False, 500_000)
    assert (rosa.kind, rosa.title, rosa.transcode, rosa.local) == (
        "tv",
        "Kestrel Point",
        False,
        True,
    )


def test_nzbget_is_asked_for_its_speed_alone(conn, secret_key, stack, sampler, fake_http):
    configure(conn, secret_key, docker=False, plex=False)
    methods = []

    def noting(method, url, **kwargs):
        methods.append(kwargs["json"]["method"])
        return stack(method, url, **kwargs)

    fake_http.handler(noting)

    assert sampler.read(conn, secret_key, now=1000.0).point["dl"] == 200_000_000
    assert methods == ["status"]


def test_a_source_that_does_not_answer_leaves_the_others_and_is_left_alone_a_while(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key)
    stack.down.add("nzbget")
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources == {"plex": "ok", "nzbget": "down", "docker": "ok"}
    assert r.point["dl"] is None and r.point["cpu"] == 79.5

    stack.down.clear()
    asked = len([u for u in stack.calls if u.startswith(NZB)])
    assert sampler.read(conn, secret_key, now=1000.0 + RETRY_AFTER - 1).sources["nzbget"] == "down"
    assert len([u for u in stack.calls if u.startswith(NZB)]) == asked
    assert sampler.read(conn, secret_key, now=1000.0 + RETRY_AFTER + 1).sources["nzbget"] == "ok"


def test_plex_down_leaves_the_host_unknown_and_docker_stands_in_for_plex(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key)
    stack.down.add("plex")
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources["plex"] == "down"
    assert r.point["cpu"] is None and r.point["mem_pct"] is None
    assert r.point["apps"]["plex"][1] == 600 * MB  # its container's memory


def _resources(*rows: str) -> str:
    return (
        "<MediaContainer>"
        + "".join(f"<StatisticsResources {r}/>" for r in rows)
        + "</MediaContainer>"
    )


FULL = 'at="100" hostCpuUtilization="10.0" hostMemoryUtilization="20.0" processCpuUtilization="1.0" processMemoryUtilization="2.0"'
NO_PLEX_CPU = 'at="106" hostCpuUtilization="79.5" hostMemoryUtilization="50.0" processMemoryUtilization="10.0"'


def test_when_plexs_newest_figures_lack_one_the_newest_full_row_is_read(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False)
    stack.resources = _resources(NO_PLEX_CPU, FULL)
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources["plex"] == "ok"
    assert r.point["cpu"] == 10.0
    assert r.point["apps"]["plex"][0] == 1.0


def test_a_figure_plex_never_gives_is_unknown_and_plex_and_who_watches_stay(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False)
    stack.resources = _resources(NO_PLEX_CPU, NO_PLEX_CPU.replace('at="106"', 'at="100"'))
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources["plex"] == "ok"
    assert len(r.sessions) == 2
    assert (r.point["cpu"], r.point["plex_mem_pct"]) == (79.5, 10.0)
    assert r.point["apps"]["plex"][0] is None
    assert not sampler._resting_now("plex", 1001.0)


def test_when_plex_leaves_out_its_own_cpu_its_container_stands_in(conn, secret_key, stack, sampler):
    configure(conn, secret_key)
    stack.resources = _resources(NO_PLEX_CPU)
    sampler.read(conn, secret_key, now=1000.0)
    stack.cpu[PLEX_ID] += 20_000
    stack.system += 100_000
    r = sampler.read(conn, secret_key, now=1002.0)
    assert r.point["apps"]["plex"][0] == pytest.approx(20.0)


def test_without_a_docker_proxy_set_nothing_is_asked_of_docker(conn, secret_key, stack, sampler):
    configure(conn, secret_key, docker=False)
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources["docker"] == "off"
    assert not [u for u in stack.calls if u.startswith(DOCKER)]
    assert set(r.point["apps"]) == {"plex", "mediaman"}


def test_tabs_asking_at_once_share_one_reading(conn, secret_key, stack, sampler):
    configure(conn, secret_key)
    first = sampler.read(conn, secret_key, now=1000.0)
    calls = len(stack.calls)
    assert sampler.read(conn, secret_key, now=1001.0) is first
    assert len(stack.calls) == calls
    assert len(sampler.live) == 1


def test_the_proxy_is_asked_only_for_container_ids(stack):
    proxy = DockerProxy(DOCKER)
    assert len(proxy.containers()) == 4  # "../../info" is no container id
    with pytest.raises(DockerUnavailable):
        proxy.stats("../../info", "")
    assert not [u for u in stack.calls if "info" in u]


def test_a_docker_proxy_that_does_not_answer_is_unavailable(stack):
    stack.down.add("docker")
    with pytest.raises(DockerUnavailable):
        DockerProxy(DOCKER).containers()


def test_mediaman_reads_its_own_cgroup_and_its_traffic_outside_loopback(tmp_path):
    (tmp_path / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 1\n")
    (tmp_path / "memory.current").write_text("151000000\n")
    net = tmp_path / "dev"
    net.write_text(
        "Inter-|   Receive\n face |bytes ...\n"
        "    lo: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0\n"
        "  eth0: 1200 5 0 0 0 0 0 0 340 4 0 0 0 0 0 0\n"
    )
    own = read_self(tmp_path, net)
    assert (own.cpu_seconds, own.mem, own.rx, own.tx) == (2.5, 151_000_000, 1200, 340)


def _finished_calls(fake_http, stack, base):
    """An Event set once a call to *base* has come back, whatever it gave."""
    finished = threading.Event()

    def handler(method, url, **kwargs):
        try:
            return stack(method, url, **kwargs)
        finally:
            if url.startswith(base):
                finished.set()

    fake_http.handler(handler)
    return finished


def test_a_source_that_hangs_is_down_once_the_budget_is_spent_and_then_left_alone(
    conn, secret_key, stack, own, fake_http, monkeypatch
):
    configure(conn, secret_key)
    sampler = Sampler(read_own=own, cores=lambda: 10, budget=60.0)
    stack.hang.add("nzbget")
    nzb_finished = _finished_calls(fake_http, stack, NZB)
    real_wait = sampler_module.wait
    allowed = []

    def spent_once_the_rest_answered(futures, timeout=None):
        # The reading's own wait, not Docker's inside it: its budget runs out as soon as only
        # one source is still out, so a slow machine cannot make another one late.
        if threading.current_thread() is threading.main_thread():
            allowed.append(timeout)
            give_up = time.monotonic() + 30
            while sum(f.done() for f in futures) < len(futures) - 1 and time.monotonic() < give_up:
                time.sleep(0.005)
            timeout = 0
        return real_wait(futures, timeout)

    with monkeypatch.context() as patched:
        patched.setattr(sampler_module, "wait", spent_once_the_rest_answered)
        r = sampler.read(conn, secret_key, now=1000.0)
    assert len(allowed) == 1 and 0 < allowed[0] <= 60.0
    # Back while NZBGet's call is still held: the reading did not wait for it.
    assert not nzb_finished.is_set()
    assert r.sources == {"plex": "ok", "nzbget": "down", "docker": "ok"}
    asked = len([u for u in stack.calls if u.startswith(NZB)])
    sampler.read(conn, secret_key, now=1000.0 + RETRY_AFTER - 1)
    assert len([u for u in stack.calls if u.startswith(NZB)]) == asked


def test_whoever_asks_while_a_reading_is_taken_gets_the_one_before_at_once(
    conn, db_path, secret_key, stack, own
):
    configure(conn, secret_key)
    sampler = Sampler(read_own=own, cores=lambda: 10, budget=5.0)
    first = sampler.read(conn, secret_key, now=1000.0)
    stack.hang.add("plex")
    asked = len([u for u in stack.calls if u.startswith(PLEX)])
    other = sqlite3.connect(db_path, check_same_thread=False)
    other.row_factory = sqlite3.Row
    taking = threading.Thread(
        target=lambda: sampler.read(other, secret_key, now=1010.0, max_age=1), daemon=True
    )
    taking.start()
    for _ in range(300):
        if len([u for u in stack.calls if u.startswith(PLEX)]) > asked:
            break
        time.sleep(0.01)
    assert sampler.read(conn, secret_key, now=1010.0, max_age=1) is first
    # The other reading is still stuck on Plex, so this answer did not wait for it.
    assert taking.is_alive()
    stack.released.set()
    taking.join(5)


@pytest.mark.parametrize(
    ("source", "reply"),
    [
        ("docker", "[" * 200_000),  # nested too deep for the JSON reader
        ("plex", 404),  # a server without /statistics/resources
        ("plex", "<MediaContainer/>"),  # no resource figures at all
        ("plex", '<!DOCTYPE x [<!ENTITY a "b">]><MediaContainer>&a;</MediaContainer>'),
    ],
)
def test_an_odd_reply_is_that_source_down_and_rested_not_an_error(
    conn, secret_key, stack, sampler, fake_response, source, reply
):
    configure(conn, secret_key)
    stack.odd[source] = (
        fake_response(status=reply) if isinstance(reply, int) else fake_response(text=reply)
    )
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources[source] == "down"
    assert sampler._resting_now(source, 1000.0 + RETRY_AFTER - 1)


def test_the_servers_cores_from_docker_scale_each_apps_share(conn, secret_key, stack, own):
    # mediaman's machine (a VM) has 4 cores; the server Docker runs on has 8.
    sampler = Sampler(read_own=own, cores=lambda: 4, budget=5.0)
    stack.info = {"NCPU": 8, "MemTotal": 16 * GB}
    configure(conn, secret_key, plex=False, nzbget=False)
    sampler.read(conn, secret_key, now=1000.0)
    own.cpu += 2.0  # two seconds in two seconds: all of one core of the VM's four
    stack.cpu[NZBGET_ID] += 3_000
    stack.system += 100_000
    r = sampler.read(conn, secret_key, now=1002.0)
    assert r.point["apps"]["mediaman"][0] == pytest.approx(12.5)  # of the server's eight
    assert r.point["apps"]["nzbget"][0] == pytest.approx(3.0)  # Docker's own share stands
    assert (r.cores, r.mem_total) == (8, 16 * GB)


def test_a_proxy_that_refuses_info_gives_the_size_from_the_containers_figures(
    conn, secret_key, stack, sampler
):
    stack.info = None
    configure(conn, secret_key, plex=False, nzbget=False)
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources["docker"] == "ok"
    # NZBGet's 2 GB cap is its own, not the server's.
    assert (r.cores, r.mem_total) == (10, 32 * GB)


def test_a_containers_unlimited_memory_is_not_taken_for_the_servers(
    conn, secret_key, stack, sampler
):
    stack.info = None
    stack.limits = {}
    stack.host_mem = 9223372036854771712  # what cgroup v1 says for no limit
    configure(conn, secret_key, plex=False, nzbget=False)
    r = sampler.read(conn, secret_key, now=1000.0)
    assert (r.cores, r.mem_total) == (10, None)


def test_info_is_asked_once_in_a_while_not_at_every_reading(conn, secret_key, stack, sampler):
    stack.info = None
    configure(conn, secret_key, plex=False, nzbget=False)
    for at in (1000.0, 1002.0, 1004.0):
        assert sampler.read(conn, secret_key, now=at).cores == 10
    assert len([u for u in stack.calls if u.endswith("/info")]) == 1
    stack.info = {"NCPU": 12, "MemTotal": 48 * GB}
    assert sampler.read(conn, secret_key, now=1000.0 + SIZE_EVERY).cores == 12


def test_the_size_holds_while_docker_misses_a_reading(conn, secret_key, stack, sampler):
    configure(conn, secret_key, plex=False, nzbget=False)
    sampler.read(conn, secret_key, now=1000.0)
    stack.down.add("docker")
    r = sampler.read(conn, secret_key, now=1002.0)
    assert r.sources["docker"] == "down"
    assert (r.cores, r.mem_total) == (10, 64 * GB)


def test_without_docker_the_size_is_unknown_and_an_old_setting_is_not_read(
    conn, secret_key, stack, own
):
    sampler = Sampler(read_own=own, cores=lambda: 4, budget=5.0)
    configure(conn, secret_key, docker=False)
    server(conn, secret_key, server_cores="8", server_memory_gb="16")
    sampler.read(conn, secret_key, now=1000.0)
    own.cpu += 2.0
    r = sampler.read(conn, secret_key, now=1002.0)
    assert (r.cores, r.mem_total) == (None, None)
    assert r.point["apps"]["mediaman"][0] == pytest.approx(25.0)  # of its own four cores


def test_a_container_is_an_apps_by_its_image_or_its_own_name_not_a_part_of_either():
    assert app_of("lscr.io/linuxserver/nzbget:24", ["/downloads"]) == "nzbget"
    assert app_of("plexinc/pms-docker@sha256:ab", ["/media"]) == "plex"
    assert app_of("ghcr.io/x/custom", ["/nzbget"]) == "nzbget"
    assert app_of("onedr0p/exportarr", ["/nzbget-exporter"]) == ""
    assert app_of("kometateam/plex-meta-manager", ["/pmm"]) == ""


def test_the_docker_proxys_address_cannot_move_a_request_off_its_paths(stack):
    DockerProxy(DOCKER + "/?x=#y").containers()
    assert stack.calls[-1] == DOCKER + "/containers/json"


def test_on_cgroup_v1_memory_leaves_out_the_inactive_page_cache(stack, fake_response):
    stats = {
        "cpu_stats": {"cpu_usage": {"total_usage": 1}, "system_cpu_usage": 1},
        "memory_stats": {
            "usage": 700 * MB,
            "stats": {"total_inactive_file": 100 * MB, "cache": 300 * MB},
        },
    }
    stack.odd["docker"] = fake_response(json_data=stats)
    assert DockerProxy(DOCKER).stats(NZBGET_ID, "nzbget").mem == 600 * MB


def test_mediamans_own_memory_leaves_out_the_inactive_page_cache(tmp_path):
    (tmp_path / "memory.current").write_text("151000000\n")
    (tmp_path / "memory.stat").write_text("anon 1\ninactive_file 51000000\n")
    assert read_self(tmp_path, tmp_path / "none").mem == 100_000_000


def test_a_docker_address_that_cannot_be_read_is_docker_down(conn, secret_key, stack, sampler):
    configure(conn, secret_key, docker=False)
    body = {"docker_proxy_url": "http://docker.test:99999"}  # no such port
    write_settings(conn, body_dict=body, allowed_keys=list(body), secret_key=secret_key, now="x")
    r = sampler.read(conn, secret_key, now=1000.0)
    assert r.sources == {"plex": "ok", "nzbget": "ok", "docker": "down"}


def _spend_budget_when_one_is_left(monkeypatch, stack):
    """Freeze the sampler's own clock, and end the wait for the containers the moment every
    one but the held one has answered, by stepping that clock past the reading's deadline.
    No wall time decides it. Returns the timeout each wait was given, by how many it waited on."""
    from concurrent import futures as cf
    from types import SimpleNamespace

    from mediaman.domain.library.activity import sampler as mod

    clock = [1000.0]
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    real_wait = cf.wait
    asked: dict[int, float] = {}

    def wait(fs, timeout=None):
        fs = list(fs)
        asked[len(fs)] = timeout
        if len(fs) != 4:  # the reading's own wait for its three sources
            return real_wait(fs, timeout=timeout)
        for _ in range(500):
            if stack.slow_entered.is_set() and sum(not f.done() for f in fs) == 1:
                clock[0] += 100
                return real_wait(fs, timeout=0)
            real_wait(fs, timeout=0.01)
        raise AssertionError("the containers never came down to the held one")

    monkeypatch.setattr(mod, "wait", wait)
    return asked


def test_a_container_too_slow_to_answer_is_told_once_with_how_many_and_not_as_a_proxy_fault(
    conn, secret_key, fake_http, fake_response, own, caplog, monkeypatch
):
    class OneSlow(Stack):
        def __call__(self, method, url, **kwargs):
            if f"/containers/{NZBGET_ID}/stats" in url:
                import requests

                self.calls.append(url)
                self.slow_entered.set()
                self.released.wait(10)
                raise requests.ConnectionError("cut")
            return super().__call__(method, url, **kwargs)

    stack = OneSlow(fake_response)
    stack.slow_entered = threading.Event()
    fake_http.handler(stack)
    configure(conn, secret_key)
    sampler = Sampler(read_own=own, cores=lambda: 10, budget=5.0)
    asked = _spend_budget_when_one_is_left(monkeypatch, stack)
    # The package logger's own level, not the root's: another test may have left it at INFO.
    with caplog.at_level("DEBUG", logger="mediaman"):
        r = sampler.read(conn, secret_key, now=1000.0)
        stack.released.set()
        for _ in range(500):
            if any("transport error" in rec.getMessage() for rec in caplog.records):
                break
            time.sleep(0.01)
    # The reading waits its whole budget; Docker stops waiting for its containers a little
    # before, so it is back in time to say which were late.
    assert asked[3] == 5.0  # the three sources
    assert DOCKER_EARLY > 0
    assert asked[4] == pytest.approx(5.0 - DOCKER_EARLY)  # the four containers
    assert r.sources["docker"] == "down"
    down = [rec.getMessage() for rec in caplog.records if "source_down" in rec.getMessage()]
    assert len(down) == 1 and "1 of 4 containers" in down[0]
    cut = [rec for rec in caplog.records if "transport error" in rec.getMessage()]
    assert cut and all(rec.levelname == "DEBUG" for rec in cut)


def _own_player(own, playing):
    """*playing*: rating keys, each watched by one person, or (user, key) pairs."""
    plays = frozenset(p if isinstance(p, tuple) else (f"u-{p}", p) for p in playing)
    return Sampler(read_own=own, cores=lambda: 10, budget=5.0, playing=lambda: plays)


def test_a_title_on_mediamans_own_player_is_watched_and_its_bytes_are_not_mediamans(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False)
    insert_media_item(conn, id="own1", title="Heron Lake", plex_rating_key="own1")
    sampler = _own_player(own, {"own1"})
    sampler.read(conn, secret_key, now=1000.0)
    own.rx += 6_000_000  # what mediaman took in from Plex
    own.tx += 4_000_000  # and sent on to the viewer
    r = sampler.read(conn, secret_key, now=1002.0)

    sessions = live_payload(conn, secret_key, r, [])["sessions"]
    assert [(s["title"], s["own"]) for s in sessions] == [
        ("Brass Sparrow · S1 E3", False),
        ("Kestrel Point", False),
        ("Heron Lake", True),
    ]
    # Plex's two sessions stream 2 MB/s; mediaman's own viewer takes the 2 MB/s it sent.
    assert r.point["watch"] == pytest.approx(2_000_000 + 2_000_000)
    assert r.point["up"] == pytest.approx(2_000_000 + 2_000_000)
    # What is left of mediaman's traffic is its own: what came in beyond what went out.
    assert r.point["mm"] == pytest.approx(1_000_000)


def test_with_nothing_on_mediamans_player_all_of_its_traffic_is_its_own(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False)
    sampler = _own_player(own, set())
    sampler.read(conn, secret_key, now=1000.0)
    own.rx += 6_000_000
    own.tx += 4_000_000
    r = sampler.read(conn, secret_key, now=1002.0)

    assert r.point["mm"] == pytest.approx(5_000_000)
    assert r.point["watch"] == pytest.approx(2_000_000)
    assert all(not s["own"] for s in live_payload(conn, secret_key, r, [])["sessions"])


def test_a_title_plex_already_lists_is_not_counted_again_for_mediamans_player(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False)
    insert_media_item(conn, id="900", title="Kestrel Point", plex_rating_key="900")
    r = _own_player(own, {"900"}).read(conn, secret_key, now=1000.0)

    assert [s["title"] for s in live_payload(conn, secret_key, r, [])["sessions"]].count(
        "Kestrel Point"
    ) == 1


def test_an_episode_on_mediamans_player_is_named_by_its_show(conn, secret_key, stack, own):
    configure(conn, secret_key, docker=False, nzbget=False, plex=False)
    insert_media_item(
        conn,
        id="season1",
        title="Season 1",
        media_type="season",
        show_title="Quiet Harbour",
        season_number=1,
        plex_rating_key="season1",
    )
    conn.execute(
        "UPDATE media_items SET episode_keys = ? WHERE id = 'season1'",
        ('[{"key": "ep42", "episode": 2}]',),
    )
    conn.commit()
    r = _own_player(own, {"ep42"}).read(conn, secret_key, now=1000.0)

    assert [s["title"] for s in live_payload(conn, secret_key, r, [])["sessions"]] == [
        "Quiet Harbour"
    ]


def test_a_stream_plex_also_lists_is_still_taken_out_of_mediamans_own_traffic(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False)
    sampler = _own_player(own, {"900"})  # Plex lists 900 too
    sampler.read(conn, secret_key, now=1000.0)
    own.rx += 6_000_000
    own.tx += 4_000_000
    r = sampler.read(conn, secret_key, now=1002.0)

    assert r.point["mm"] == pytest.approx(1_000_000)
    # The viewer is in Plex's own list: what mediaman sends on is not counted again.
    assert r.point["watch"] == pytest.approx(2_000_000)


def test_every_key_on_mediamans_player_is_a_title_even_when_some_are_unknown(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False, plex=False)
    insert_media_item(conn, id="own1", title="Heron Lake", plex_rating_key="own1")
    r = _own_player(own, {"own1", "gone1", "gone2"}).read(conn, secret_key, now=1000.0)

    assert [s["title"] for s in live_payload(conn, secret_key, r, [])["sessions"]] == [
        "Heron Lake",
        "A title",
        "A title",
    ]


def test_two_people_on_one_title_are_two_watching_and_one_person_on_a_show_is_one(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False, plex=False)
    insert_media_item(conn, id="own1", title="Heron Lake", plex_rating_key="own1")
    insert_media_item(conn, id="own2", title="Heron Lake", plex_rating_key="own2")
    sampler = _own_player(own, {("amy", "own1"), ("bob", "own1"), ("cat", "own1"), ("cat", "own2")})
    titles = [
        s["title"]
        for s in live_payload(conn, secret_key, sampler.read(conn, secret_key, now=1000.0), [])[
            "sessions"
        ]
    ]
    assert titles == ["Heron Lake"] * 3


def test_the_names_of_what_plays_are_looked_up_only_when_the_set_changes(
    conn, secret_key, stack, own
):
    configure(conn, secret_key, docker=False, nzbget=False, plex=False)
    insert_media_item(conn, id="own1", title="Heron Lake", plex_rating_key="own1")
    playing = {"own1"}
    sampler = Sampler(
        read_own=own,
        cores=lambda: 10,
        budget=5.0,
        playing=lambda: frozenset((f"u-{k}", k) for k in playing),
    )
    scans: list[str] = []
    conn.set_trace_callback(lambda sql: scans.append(sql) if "json_each" in sql else None)

    sampler.read(conn, secret_key, now=1000.0)
    sampler.read(conn, secret_key, now=1002.0)
    sampler.read(conn, secret_key, now=1004.0)
    assert len(scans) == 1
    playing.add("own2")
    sampler.read(conn, secret_key, now=1006.0)
    assert len(scans) > 1


def test_the_default_player_source_is_what_the_tvs_and_the_web_player_play(
    conn, secret_key, stack, own, monkeypatch
):
    from mediaman.domain.eviction import playing as eviction_playing

    class _Keys:
        def __init__(self, *keys: str) -> None:
            self._keys = frozenset(keys)

        def playing_items(self) -> frozenset[tuple[str, str]]:
            return frozenset(("u", k) for k in self._keys)

    def no_manager():
        raise RuntimeError("nothing has played yet")

    configure(conn, secret_key, docker=False, nzbget=False, plex=False)
    monkeypatch.setattr(eviction_playing, "get_players", lambda: _Keys("tv1"))
    monkeypatch.setattr(eviction_playing, "get_stream_manager", no_manager)
    sampler = Sampler(read_own=own, cores=lambda: 10, budget=5.0)
    assert len(sampler.read(conn, secret_key, now=1000.0).own) == 1

    monkeypatch.setattr(eviction_playing, "get_stream_manager", lambda: _Keys("web1"))
    assert len(sampler.read(conn, secret_key, now=1002.0).own) == 2


def test_a_source_asked_to_try_again_is_asked_at_the_very_next_reading(
    conn, secret_key, stack, own, fake_response
):
    configure(conn, secret_key, docker=False, plex=False)
    stack.odd["nzbget"] = fake_response(status=500)
    sampler = Sampler(read_own=own, cores=lambda: 10, budget=5.0)
    assert sampler.read(conn, secret_key, now=1000.0).sources["nzbget"] == "down"
    del stack.odd["nzbget"]

    sampler.ask_again("nzbget")

    assert sampler.read(conn, secret_key, now=1000.5).sources["nzbget"] == "ok"


def test_one_slow_answer_of_plexs_is_passed_over_and_a_second_is_not(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False, nzbget=False)
    sampler.read(conn, secret_key, now=1000.0)
    stack.down.add("plex")

    first = sampler.read(conn, secret_key, now=1002.0)
    second = sampler.read(conn, secret_key, now=1004.0)

    assert (first.sources["plex"], len(first.sessions), first.point["cpu"]) == ("ok", 2, 79.5)
    assert (second.sources["plex"], second.sessions, second.point["cpu"]) == ("down", [], None)


def test_a_miss_after_an_answer_stands_in_only_while_that_is_recent(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False, nzbget=False)
    sampler.read(conn, secret_key, now=1000.0)
    stack.down.add("plex")

    assert sampler.read(conn, secret_key, now=1600.0).sources["plex"] == "down"


def test_one_slow_answer_of_nzbgets_is_passed_over_and_a_second_is_not(
    conn, secret_key, stack, sampler
):
    configure(conn, secret_key, docker=False, plex=False)
    before = sampler.read(conn, secret_key, now=1000.0)
    stack.down.add("nzbget")

    first = sampler.read(conn, secret_key, now=1002.0)
    second = sampler.read(conn, secret_key, now=1004.0)

    assert (first.sources["nzbget"], first.point["dl"]) == ("ok", before.point["dl"])
    assert (second.sources["nzbget"], second.point["dl"]) == ("down", None)
