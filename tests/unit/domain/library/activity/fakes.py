"""A made-up Plex, NZBGet and Docker proxy behind the fake HTTP transport, for Activity's tests."""

from __future__ import annotations

from mediaman.web.repository.settings import write_settings

PLEX = "http://plex.test:32400"
NZB = "http://nzbget.test:6789"
DOCKER = "http://docker.test:2375"
NZBGET_ID = "a" * 64
SPARE_ID = "b" * 64
PLEX_ID = "c" * 64
OTHER_ID = "d" * 64

RESOURCES = """<MediaContainer size="2">
<StatisticsResources at="100" hostCpuUtilization="10.0" processCpuUtilization="1.0"
  hostMemoryUtilization="20.0" processMemoryUtilization="2.0" timespan="6"/>
<StatisticsResources at="106" hostCpuUtilization="79.5" processCpuUtilization="17.5"
  hostMemoryUtilization="50.0" processMemoryUtilization="10.0" timespan="6"/>
</MediaContainer>"""

SESSIONS = """<MediaContainer size="2">
<Video type="episode" title="The Long Night" grandparentTitle="Brass Sparrow" parentIndex="1" index="3"
  ratingKey="801" grandparentRatingKey="800">
  <User title="theo"/><Player title="iPhone" platform="iOS" product="Plex for iOS" local="0"/>
  <Session bandwidth="4000" location="wan"/><TranscodeSession videoDecision="transcode"/>
</Video>
<Video type="movie" title="Kestrel Point" ratingKey="900">
  <User title="rosa"/><Player title="Living room TV" platform="tvOS" local="1"/>
  <Session bandwidth="12000" location="lan"/>
</Video>
</MediaContainer>"""


def nzb_reply(method: str) -> dict[str, object]:
    if method == "status":
        return {"result": {"DownloadRate": 200_000_000}}
    return {
        "result": [
            {
                "NZBName": "Paper.Cranes.over.Dover.2024.1080p.WEB",
                "Status": "QUEUED",
                "FileSizeMB": 9600,
                "RemainingSizeMB": 9600,
            },
            {
                "NZBName": "Iron.Petal.Academy.S01.1080p.WEB-DL",
                "Status": "DOWNLOADING",
                "FileSizeMB": 1000,
                "RemainingSizeMB": 600,
            },
            {
                "NZBName": "The.Long.Coast.S03.1080p",
                "Status": "PP_QUEUED/UNPACKING",
                "FileSizeMB": 2000,
                "RemainingSizeMB": 0,
            },
        ]
    }


class Stack:
    """Answers as the three services would; a name in *down* does not answer, one in *hang*
    waits until the test ends, and one in *odd* answers with what that maps it to."""

    def __init__(self, fake_response) -> None:
        import threading

        self.fake_response = fake_response
        self.down: set[str] = set()
        self.hang: set[str] = set()
        self.odd: dict[str, object] = {}
        self.resources = RESOURCES
        self.released = threading.Event()
        self.calls: list[str] = []
        # Each container's CPU and the host's, in nanoseconds, as Docker counts them ever.
        self.cpu = {NZBGET_ID: 1_000, SPARE_ID: 5_000, PLEX_ID: 0, OTHER_ID: 0}
        self.system = 100_000
        # What GET /info answers; None, refused as a proxy that allows only the containers.
        self.info: dict[str, object] | None = {"NCPU": 10, "MemTotal": 64 * 2**30}
        # The CPUs Docker's stats count, and each container's memory limit: the host's
        # memory unless the container is capped.
        self.online_cpus = 10
        self.limits = {NZBGET_ID: 2 * 2**30}
        self.host_mem: float = 32 * 2**30

    def __call__(self, method, url, **kwargs):
        import requests

        self.calls.append(url)
        service = next(
            k
            for k, base in (("plex", PLEX), ("nzbget", NZB), ("docker", DOCKER))
            if url.startswith(base)
        )
        if service in self.down:
            raise requests.ConnectionError("down")
        if service in self.hang:
            self.released.wait(10)
            raise requests.ConnectionError("cut")
        r = self.fake_response
        if service in self.odd:
            return self.odd[service]
        if service == "plex":
            if "/statistics/resources" in url:
                return r(content=self.resources.encode())
            return r(content=SESSIONS.encode())
        if service == "nzbget":
            return r(json_data=nzb_reply(kwargs["json"]["method"]))
        if url.endswith("/info"):
            return r(json_data=self.info) if self.info is not None else r(status=403)
        if url.endswith("/containers/json"):
            return r(
                json_data=[
                    {"Id": NZBGET_ID, "Names": ["/nzbget"], "Image": "lscr.io/linuxserver/nzbget"},
                    {
                        "Id": SPARE_ID,
                        "Names": ["/tautulli"],
                        "Image": "lscr.io/linuxserver/tautulli",
                    },
                    {"Id": PLEX_ID, "Names": ["/plex"], "Image": "plexinc/pms-docker"},
                    {"Id": OTHER_ID, "Names": ["/homepage"], "Image": "ghcr.io/homepage"},
                    {"Id": "../../info", "Names": ["/sneaky"]},
                ]
            )
        cid = url.split("/containers/")[1].split("/")[0]
        return r(
            json_data={
                "cpu_stats": {
                    "cpu_usage": {"total_usage": self.cpu[cid]},
                    "system_cpu_usage": self.system,
                    "online_cpus": self.online_cpus,
                },
                "memory_stats": {
                    "usage": 700 * 2**20,
                    "limit": self.limits.get(cid, self.host_mem),
                    "stats": {"inactive_file": 100 * 2**20},
                },
            }
        )


def configure(
    conn, secret_key: str, *, docker: bool = True, nzbget: bool = True, plex: bool = True
) -> None:
    body: dict[str, object] = {}
    if plex:
        body |= {"plex_url": PLEX, "plex_token": "tok"}
    if nzbget:
        body |= {"nzbget_url": NZB, "nzbget_username": "u", "nzbget_password": "p"}
    if docker:
        body["docker_proxy_url"] = DOCKER
    write_settings(
        conn,
        body_dict=body,
        allowed_keys=list(body),
        secret_key=secret_key,
        now="2026-11-28T12:00:00+00:00",
    )
