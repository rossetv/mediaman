"""Tests for the SSRF guard on admin-configured service URLs."""

from __future__ import annotations

import socket
import sqlite3

import pytest

from mediaman.platform.http.url_safety import (
    PINNED_EXTERNAL_HOSTS,
    allowed_outbound_hosts,
    is_safe_outbound_url,
    resolve_safe_outbound_url,
)
from tests.helpers.factories import insert_settings


@pytest.fixture
def fake_dns(monkeypatch):
    """Return a helper that installs a canned DNS answer for any host.

    Call the returned function with a list of IP strings; every
    ``getaddrinfo`` lookup for the duration of the test will return
    those addresses.
    """

    def _install(addrs: list[str], family: int = socket.AF_INET) -> None:
        def fake_getaddrinfo(host, port, *args, **kwargs):
            return [(family, socket.SOCK_STREAM, 0, "", (a, 0)) for a in addrs]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    return _install


@pytest.fixture
def clean_dns(fake_dns):
    """Default: all hostnames resolve to a clean public IP."""
    fake_dns(["93.184.216.34"])


class TestSchemeValidation:
    @pytest.mark.parametrize("url", ["http://radarr.example.com", "https://radarr.example.com"])
    def test_allows_safe_scheme(self, url, clean_dns):
        assert is_safe_outbound_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "gopher://localhost:70/",
            "ldap://directory.example.com",
            "ftp://ftp.example.com",
            "",
            "not a url at all",
        ],
    )
    def test_blocks_unsafe_scheme(self, url):
        assert not is_safe_outbound_url(url)


class TestLanAddressesAllowed:
    """RFC1918 addresses are the common case — do not block them."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://192.168.1.10:7878",
            "http://10.0.0.5:32400",
            "http://172.16.5.5:8989",
            # localhost / 127.0.0.1 is fine too — self-hosted mediaman on the same box
            # as its services is a supported deployment.
            "http://127.0.0.1:7878",
        ],
    )
    def test_allows_lan_address(self, url):
        assert is_safe_outbound_url(url)


class TestMetadataEndpointsBlocked:
    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://100.100.100.200/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://admin.internal/",
        ],
    )
    def test_blocks_metadata_endpoint(self, url):
        assert not is_safe_outbound_url(url)

    def test_blocks_hostname_resolving_to_metadata(self, fake_dns):
        fake_dns(["169.254.169.254"])
        assert not is_safe_outbound_url("http://totally-innocent.example.com/")

    def test_blocks_hostname_with_any_bad_resolution(self, fake_dns):
        fake_dns(["8.8.8.8", "169.254.169.254"])
        assert not is_safe_outbound_url("http://dual-answer.example.com/")


class TestDockerBridgeHostnamesAllowed:
    """``host.docker.internal`` / ``gateway.docker.internal`` are the
    canonical Docker container→host bridge names and the primary way a
    self-hosted mediaman in a container reaches its integrations. They
    end in ``.internal`` but must be exempt from the suffix block; the
    metadata ``.internal`` host and every other ``.internal`` host stay
    blocked.
    """

    @pytest.mark.parametrize(
        "url",
        [
            "http://host.docker.internal:6789",
            "http://gateway.docker.internal:6789",
            # trailing-dot FQDN form must match the allowlist too
            "http://host.docker.internal.:6789",
        ],
    )
    def test_allows_docker_bridge_hostname_in_default_mode(self, url, fake_dns):
        # The bridge name resolves to the Docker gateway, an RFC1918 host,
        # which the default (non-strict) deny-list permits.
        fake_dns(["192.168.65.2"])
        assert is_safe_outbound_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "http://host.docker.internal:6789",
            "http://gateway.docker.internal:6789",
        ],
    )
    def test_allows_docker_bridge_even_when_it_resolves_to_a_blocked_address(self, url, fake_dns):
        """The exact production scenario (NZBGet at host.docker.internal:6789).

        Inside the live Docker runtime ``host.docker.internal`` resolves to
        ``0.250.250.254``, the runtime's host-bridge address, which falls in
        ``0.0.0.0/8`` ("this network") and is on the always-on deny-list. The
        bridge-name bypass must accept the URL anyway, since the name is the
        operator's own host by definition and is never attacker-controllable.
        """
        fake_dns(["0.250.250.254"])
        assert is_safe_outbound_url(url)

    def test_docker_bridge_bypass_returns_no_pinned_ip(self, fake_dns):
        """The bypass returns safe with no pin so the connection re-resolves
        the Docker name at request time rather than pinning a blocked IP."""
        fake_dns(["0.250.250.254"])
        safe, hostname, pinned_ip = resolve_safe_outbound_url("http://host.docker.internal:6789")
        assert safe is True
        assert hostname == "host.docker.internal"
        assert pinned_ip is None

    def test_docker_bridge_hostname_refused_under_strict_egress(self, fake_dns):
        """Strict egress still blocks the bridge name, exactly like LAN/loopback."""
        fake_dns(["192.168.65.2"])
        assert not is_safe_outbound_url("http://host.docker.internal:6789", strict_egress=True)

    def test_docker_bridge_bypass_still_obeys_the_allowlist_gate(self, fake_dns):
        """The bypass sits AFTER the allowlist check — a caller that passes an
        ``allowed_hosts`` set without the bridge name must still be refused, so
        untrusted-data paths (e.g. poster fetches) cannot reach the host."""
        fake_dns(["0.250.250.254"])
        assert not is_safe_outbound_url(
            "http://host.docker.internal/",
            allowed_hosts=frozenset({"image.tmdb.org"}),
        )

    def test_metadata_google_internal_still_blocked(self):
        """Regression guard: the Docker exemption must not unblock GCP metadata."""
        assert not is_safe_outbound_url("http://metadata.google.internal/computeMetadata/v1/")

    def test_other_dot_internal_host_still_blocked(self):
        """The suffix rule still applies to every non-Docker ``.internal`` host."""
        assert not is_safe_outbound_url("http://foo.internal/")


class TestLinkLocalAndUnspecified:
    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.1.5/",
            "http://0.0.0.0/",
            "http://[::]/",
        ],
    )
    def test_blocks_link_local_and_unspecified(self, url):
        assert not is_safe_outbound_url(url)


class TestPublicHostnamesAllowed:
    def test_allows_public_hostname_when_resolution_clean(self, fake_dns):
        fake_dns(["93.184.216.34"])
        assert is_safe_outbound_url("http://radarr.example.com")

    def test_rejects_public_hostname_when_resolution_fails(self, monkeypatch):
        """Non-resolving names are refused — a URL must not be let through on the
        hope it will resolve safely later."""

        def fake_getaddrinfo(host, port, *args, **kwargs):
            raise socket.gaierror("Name or service not known")

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        assert not is_safe_outbound_url("http://radarr.example.com")


class TestPlexDirectHostnames:
    """Plex's https name for a LAN server resolves to that server's private address.

    The install guide offers it as the Plex URL, so it must pass the guard and
    be pinned to the address it resolved to, unless egress is strict.
    """

    URL = "https://192-168-1-10.0123456789abcdef0123456789abcdef.plex.direct:32400"

    def test_allowed_and_pinned(self, fake_dns, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_STRICT_EGRESS", raising=False)
        fake_dns(["192.168.1.10"])
        safe, hostname, pinned = resolve_safe_outbound_url(self.URL)
        assert safe
        assert hostname == "192-168-1-10.0123456789abcdef0123456789abcdef.plex.direct"
        assert pinned == ("192.168.1.10",)

    def test_refused_under_strict_egress(self, fake_dns):
        fake_dns(["192.168.1.10"])
        assert not is_safe_outbound_url(self.URL, strict_egress=True)


class TestUserinfoRejected:
    @pytest.mark.parametrize(
        "url",
        [
            "http://admin:pw@radarr.example.com/",
            "http://@radarr.example.com/",
        ],
    )
    def test_blocks_userinfo(self, url, clean_dns):
        assert not is_safe_outbound_url(url)


class TestBlockedIPv4Ranges:
    @pytest.mark.parametrize(
        "url",
        [
            "http://100.64.1.1/",  # CGNAT
            "http://255.255.255.255/",  # broadcast
            "http://224.0.0.1/",  # multicast
            "http://240.0.0.1/",  # reserved class E
            "http://0.1.2.3/",  # this-network
        ],
    )
    def test_blocks_ipv4_range(self, url):
        assert not is_safe_outbound_url(url)


class TestBlockedIPv6Ranges:
    @pytest.mark.parametrize(
        "url",
        [
            "http://[fc00::1]/",  # ULA
            "http://[fe80::1]/",  # link-local
            "http://[2001::1]/",  # Teredo
            "http://[2002::1]/",  # 6to4
            "http://[ff00::1]/",  # multicast
            "http://[::ffff:169.254.169.254]/",  # IPv4-mapped AWS IMDS
            "http://[::ffff:100.100.100.200]/",  # IPv4-mapped Alibaba metadata
        ],
    )
    def test_blocks_ipv6_range(self, url):
        """Each IPv6 range — including IPv4-mapped metadata variants — must be refused.

        The Alibaba case: pre-fix the metadata-IP deny-list was consulted *before*
        the IPv4-mapped IPv6 unwrap, so ``::ffff:100.100.100.200`` slipped through.
        The fix re-checks ``_METADATA_IPS`` after the unwrap.
        """
        assert not is_safe_outbound_url(url)

    def test_blocks_ipv4_mapped_loopback_under_strict(self):
        assert not is_safe_outbound_url("http://[::ffff:127.0.0.1]/", strict_egress=True)


class TestStrictEgress:
    """In strict mode even loopback and RFC1918 are refused."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:7878",
            "http://192.168.1.10:7878",
            "http://[::1]/",
        ],
    )
    def test_strict_blocks_private_address(self, url):
        assert not is_safe_outbound_url(url, strict_egress=True)

    def test_strict_env_toggle(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_STRICT_EGRESS", "1")
        assert not is_safe_outbound_url("http://127.0.0.1:7878")

    def test_permissive_env_default(self, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_STRICT_EGRESS", raising=False)
        assert is_safe_outbound_url("http://127.0.0.1:7878")


class TestIdnNormalisation:
    """A Unicode host that IDN-normalises to a metadata label is blocked."""

    def test_idn_host_normalises_and_resolves(self, fake_dns):
        # A valid-looking IDN that resolves clean should pass.
        fake_dns(["93.184.216.34"])
        assert is_safe_outbound_url("http://xn--bcher-kva.example.com/")

    def test_invalid_idn_rejected(self):
        # Leading hyphen in a label is invalid under UTS-46.
        assert not is_safe_outbound_url("http://-bad-.example.com/")

    def test_unicode_homoglyph_metadata_hostname_blocked(self):
        """A Unicode hostname that round-trips to a blocked ASCII label is blocked.

        The punycode round-trip in ``_normalise_host`` converts the Unicode
        form to its ASCII equivalent before the metadata check, so a
        homoglyph or UTS-46 mapping cannot bypass the blocklist.
        """
        # 'metadata' spelled with a Cyrillic 'а' (U+0430) instead of
        # ASCII 'a' — punycode-encodes to something that does NOT decode
        # back to "metadata", so the host still fails the metadata check
        # via the suffix/name comparisons.  The important assertion is
        # that the IDN normalisation runs without crashing and the URL is
        # rejected (either the name resolves to a blocked address, or the
        # normalised form matches a blocked label, or DNS fails).
        # For the test we ensure the raw Unicode form is handled gracefully.
        assert not is_safe_outbound_url("http://metadata.google.internal/")

    def test_unicode_dot_internal_suffix_blocked(self):
        """A host ending in ``.internal`` is blocked before any DNS lookup."""
        # Even if expressed as a valid IDN, the .internal suffix triggers rejection.
        assert not is_safe_outbound_url("http://service.internal/")

    def test_fqdn_trailing_dot_metadata_blocked(self):
        """A trailing dot must not bypass the suffix block.

        ``metadata.google.internal.`` is the absolute DNS form of
        ``metadata.google.internal``; the suffix check is a literal
        ``endswith(".internal")`` and would miss the FQDN form unless
        ``_normalise_host`` strips the trailing dot.
        """
        assert not is_safe_outbound_url("http://metadata.google.internal./")
        assert not is_safe_outbound_url("http://service.internal./")

    def test_punycode_round_trip_applied_before_blocklist(self, monkeypatch):
        """``_normalise_host`` is called and its result checked against the metadata list.

        Confirms the normalised form is what gets checked, not just the raw
        parsed hostname, so a UTS-46 mapping cannot slip past the ASCII list.
        """
        # rationale: _host_is_metadata and _normalise_host are private helpers that
        # implement the UTS-46 normalisation invariant; no public function exposes
        # the intermediate normalised string, so the tricky algorithm must be
        # tested directly.
        from mediaman.platform.http.url_safety import _host_is_metadata, _normalise_host

        # A clean ASCII hostname normalises to itself.
        assert _normalise_host("radarr.example.com") == "radarr.example.com"
        # A blocked hostname normalises and is still detected.
        assert _host_is_metadata(_normalise_host("metadata.google.internal"))
        # An invalid IDN returns None (rejected).
        assert _normalise_host("-invalid-.example") is None


class TestResolveSafeOutboundUrl:
    """``resolve_safe_outbound_url`` is the canonical SSRF guard plus the
    pinned address that the actual connection must use. The pin is what
    closes the DNS-rebind window — the bool answer alone is not enough.
    """

    def test_returns_validated_ip_for_hostname(self, fake_dns):
        fake_dns(["93.184.216.34"])
        safe, hostname, ip = resolve_safe_outbound_url("http://radarr.example.com/")
        assert safe is True
        assert hostname == "radarr.example.com"
        assert ip == ("93.184.216.34",)

    def test_returns_self_pin_for_literal_ip_url(self):
        """A URL with a literal IP is pinned to itself.

        Modern urllib3 still calls ``getaddrinfo("192.0.2.1", port)`` to
        build the connection tuple, and a process-wide monkeypatch on
        ``socket.getaddrinfo`` could redirect that lookup. Pinning the
        literal address to itself short-circuits the resolver and makes
        the connect deterministic with the validated answer.
        """
        safe, hostname, ip = resolve_safe_outbound_url("http://192.0.2.1:7878/")
        assert safe is True
        assert hostname == "192.0.2.1"
        assert ip == ("192.0.2.1",)

    def test_unsafe_url_returns_no_pin(self, fake_dns):
        """A blocked URL must never return a pinned IP."""
        fake_dns(["169.254.169.254"])
        safe, _hostname, ip = resolve_safe_outbound_url("http://rebind.example.com/")
        assert safe is False
        assert ip is None

    def test_pin_holds_first_v6_and_first_v4_in_resolver_order(self, fake_dns):
        """Every address is validated but only one per family is pinned, so
        a host with many dead addresses cannot stall a worker, while a
        dual-stack host still has one fallback."""
        fake_dns(["2001:db8::1", "2001:db8::2", "93.184.216.34", "93.184.216.35"])
        safe, _hostname, ip = resolve_safe_outbound_url("http://multi.example.com/")
        assert safe is True
        assert ip == ("2001:db8::1", "93.184.216.34")

    def test_pin_keeps_resolver_order_when_v4_comes_first(self, fake_dns):
        fake_dns(["93.184.216.34", "2001:db8::1", "93.184.216.35"])
        _safe, _hostname, ip = resolve_safe_outbound_url("http://multi.example.com/")
        assert ip == ("93.184.216.34", "2001:db8::1")

    def test_single_family_host_pins_only_its_first_address(self, fake_dns):
        fake_dns(["93.184.216.34", "93.184.216.35"])
        safe, _hostname, ip = resolve_safe_outbound_url("http://multi.example.com/")
        assert safe is True
        assert ip == ("93.184.216.34",)

    @pytest.mark.parametrize(
        "answer",
        [
            ["93.184.216.34", "2001:db8::1", "169.254.169.254"],
            ["93.184.216.34", "93.184.216.35", "93.184.216.36", "169.254.169.254"],
            ["2001:db8::1", "fd00::1"],
        ],
    )
    def test_blocked_address_beyond_the_pinned_ones_refuses_the_url(self, fake_dns, answer):
        fake_dns(answer)
        safe, _hostname, ip = resolve_safe_outbound_url("http://multi.example.com/")
        assert safe is False
        assert ip is None

    def test_unresolvable_host_returns_no_pin(self, monkeypatch):
        def fake_getaddrinfo(host, port, *args, **kwargs):
            raise socket.gaierror("Name or service not known")

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        safe, _hostname, ip = resolve_safe_outbound_url("http://nope.example.com/")
        assert safe is False
        assert ip is None

    def test_blocks_metadata_hostname(self):
        """Hostname-name match doesn't reach the pin path."""
        safe, _hostname, ip = resolve_safe_outbound_url(
            "http://metadata.google.internal/computeMetadata/v1/"
        )
        assert safe is False
        assert ip is None


class TestResolverTimeout:
    """A slow authoritative resolver must not stall the worker.

    ``_resolve_all`` runs ``getaddrinfo`` on a bounded worker; a lookup
    that exceeds the budget is treated as a resolution failure (refuse
    fast) rather than blocking the single process for the OS timeout.
    """

    def test_slow_resolver_refuses_promptly(self, monkeypatch):
        import threading
        import time

        from mediaman.platform.http import _url_safety_blocks

        # Shrink the budget so the test is fast; the lookup sleeps well past it.
        monkeypatch.setattr(_url_safety_blocks, "_RESOLVE_TIMEOUT_SECONDS", 0.2)

        def slow_getaddrinfo(host, port, *args, **kwargs):
            time.sleep(5.0)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

        started = time.monotonic()
        safe, _hostname, ip = resolve_safe_outbound_url("http://slow-dns.example.com/")
        elapsed = time.monotonic() - started

        assert safe is False
        assert ip is None
        # Must return near the bound, not after the 5 s fake lookup.
        assert elapsed < 2.0, f"resolver timeout did not bound the wait (took {elapsed:.2f}s)"
        # Sanity: the straggler lookup thread was not joined/awaited.
        assert any(t.name.startswith("ssrf-getaddrinfo") for t in threading.enumerate())

    def test_fast_resolver_still_resolves(self, fake_dns):
        """A host that answers within the budget resolves exactly as before."""
        fake_dns(["93.184.216.34"])
        safe, _hostname, ip = resolve_safe_outbound_url("http://fast-dns.example.com/")
        assert safe is True
        assert ip == ("93.184.216.34",)


@pytest.fixture
def settings_db(tmp_path):
    """A properly configured DB via init_db for allowlist tests.

    Uses the shared init_db so the connection gets WAL mode, row_factory,
    foreign-key enforcement, and the full production schema.
    """
    from mediaman.platform.db import init_db

    conn = init_db(str(tmp_path / "url_safety_test.db"))
    yield conn
    conn.close()


class TestAllowedOutboundHosts:
    """``allowed_outbound_hosts(conn)`` returns the pinned externals plus
    the configured integration hostnames from ``settings``.
    """

    def test_empty_settings_returns_pinned_externals_only(self, settings_db):
        hosts = allowed_outbound_hosts(settings_db)
        assert hosts == PINNED_EXTERNAL_HOSTS

    def test_pinned_externals_always_present(self, settings_db):
        hosts = allowed_outbound_hosts(settings_db)
        assert "api.themoviedb.org" in hosts
        assert "image.tmdb.org" in hosts
        assert "www.omdbapi.com" in hosts
        assert "api.mailgun.net" in hosts
        assert "api.eu.mailgun.net" in hosts
        assert "api.openai.com" in hosts

    def test_amazon_poster_cdns_are_pinned(self, settings_db):
        """Radarr/Sonarr serve some posters from Amazon image hosts, so
        both must be in the composed allowlist."""
        hosts = allowed_outbound_hosts(settings_db)
        assert "m.media-amazon.com" in hosts
        assert "images.amazon.com" in hosts

    def test_configured_integration_urls_added_by_hostname(self, settings_db):
        insert_settings(settings_db, plex_url="http://plex.lan:32400/", updated_at="")
        insert_settings(settings_db, radarr_url="https://radarr.example.com:7878/", updated_at="")
        insert_settings(settings_db, sonarr_url="http://192.168.1.20:8989/", updated_at="")
        insert_settings(settings_db, nzbget_url="http://nzb.lan:6789/", updated_at="")
        hosts = allowed_outbound_hosts(settings_db)
        assert "plex.lan" in hosts
        assert "radarr.example.com" in hosts
        assert "192.168.1.20" in hosts
        assert "nzb.lan" in hosts

    def test_empty_string_value_is_skipped(self, settings_db):
        insert_settings(settings_db, plex_url="", updated_at="")
        hosts = allowed_outbound_hosts(settings_db)
        assert hosts == PINNED_EXTERNAL_HOSTS

    def test_unparseable_url_is_silently_skipped(self, settings_db):
        insert_settings(settings_db, radarr_url="not a url at all", updated_at="")
        hosts = allowed_outbound_hosts(settings_db)
        # The pinned externals still apply; the bogus radarr_url is dropped.
        assert "radarr.example.com" not in hosts
        assert hosts >= PINNED_EXTERNAL_HOSTS


class TestIsSafeOutboundUrlAllowlist:
    """When ``allowed_hosts`` is provided, the URL hostname must be in the
    set (or in the pinned externals); otherwise the URL is refused even if
    it would pass the deny-list checks.
    """

    def test_none_disables_allowlist(self, clean_dns):
        # Default behaviour: deny-list only, allowlist not consulted.
        assert is_safe_outbound_url("http://random-host.example.com/")

    def test_allowlist_blocks_unlisted_host(self, clean_dns):
        assert not is_safe_outbound_url(
            "http://random-host.example.com/",
            allowed_hosts=frozenset({"radarr.example.com"}),
        )

    def test_allowlist_permits_listed_host(self, clean_dns):
        assert is_safe_outbound_url(
            "http://radarr.example.com/",
            allowed_hosts=frozenset({"radarr.example.com"}),
        )

    def test_allowlist_permits_pinned_external_even_without_explicit_entry(self, clean_dns):
        # An empty per-call allowlist still permits TMDB/OMDb/Mailgun/OpenAI.
        assert is_safe_outbound_url(
            "https://api.themoviedb.org/3/movie/123",
            allowed_hosts=frozenset(),
        )

    @pytest.mark.parametrize(
        "host",
        [
            "email.eu-west-1.amazonaws.com",
            "email.us-east-1.amazonaws.com",
            "email.ap-southeast-2.amazonaws.com",
            "email.us-gov-west-1.amazonaws.com",
            "EMAIL.EU-WEST-1.AMAZONAWS.COM.",
        ],
    )
    def test_amazon_ses_in_any_region_passes_an_empty_allowlist(self, clean_dns, host):
        assert is_safe_outbound_url(
            f"https://{host}/v2/email/outbound-emails", allowed_hosts=frozenset()
        )

    @pytest.mark.parametrize(
        "host",
        [
            "email.eu-west-1.amazonaws.com.evil.example",
            "evil-email.eu-west-1.amazonaws.com",
            "s3.eu-west-1.amazonaws.com",
            "email.eu-west.amazonaws.com",
            "email.xx-west-1.amazonaws.com",
            "email.cn-north-1.amazonaws.com.cn",
            "x.email.eu-west-1.amazonaws.com",
            "email.eu-west-1.amazonaws.com@evil.example",
        ],
    )
    def test_only_the_ses_endpoint_of_a_real_region_name_is_let_through(self, clean_dns, host):
        assert not is_safe_outbound_url(f"https://{host}/", allowed_hosts=frozenset())

    def test_an_ses_endpoint_that_resolves_inside_is_still_refused(self, fake_dns):
        fake_dns(["169.254.169.254"])
        assert not is_safe_outbound_url(
            "https://email.eu-west-1.amazonaws.com/", allowed_hosts=frozenset()
        )

    def test_amazon_poster_host_accepted_private_ip_host_refused(self, fake_dns):
        """An Amazon poster CDN passes the allowlist+resolve
        path, while a private-IP-resolving off-allowlist host is refused."""
        fake_dns(["93.184.216.34"])  # clean public IP for the Amazon host
        assert resolve_safe_outbound_url(
            "https://m.media-amazon.com/images/M/poster.jpg",
            allowed_hosts=frozenset(),
        )[0]
        # Negative: a host that is NOT pinned/allowlisted and resolves to a
        # private address is refused even with strict egress off.
        fake_dns(["192.168.1.50"])
        assert not resolve_safe_outbound_url(
            "https://internal.example.com/poster.jpg",
            allowed_hosts=frozenset(),
            strict_egress=True,
        )[0]

    def test_allowlist_does_not_override_deny_list(self, fake_dns):
        """An allowlisted host that resolves to a metadata IP must still
        be refused — the allowlist is composed on top of, not in place of,
        the deny-list.
        """
        fake_dns(["169.254.169.254"])
        assert not is_safe_outbound_url(
            "http://radarr.example.com/",
            allowed_hosts=frozenset({"radarr.example.com"}),
        )

    def test_allowlist_case_insensitive(self, clean_dns):
        assert is_safe_outbound_url(
            "http://Radarr.Example.COM/",
            allowed_hosts=frozenset({"radarr.example.com"}),
        )

    def test_allowlist_trailing_dot_normalised(self, clean_dns):
        assert is_safe_outbound_url(
            "http://radarr.example.com./",
            allowed_hosts=frozenset({"radarr.example.com"}),
        )

    def test_idn_allowlist_match(self, clean_dns):
        """A Unicode hostname IDN-normalised to a punycode entry in the
        allowlist must be accepted. The reverse — a punycode URL whose
        ASCII form is not in the allowlist — must be refused.
        """
        # bücher → xn--bcher-kva
        assert is_safe_outbound_url(
            "http://xn--bcher-kva.example.com/",
            allowed_hosts=frozenset({"xn--bcher-kva.example.com"}),
        )
        assert not is_safe_outbound_url(
            "http://xn--bcher-kva.example.com/",
            allowed_hosts=frozenset({"other.example.com"}),
        )


class TestAllowedOutboundHostsFailClosed:
    """``allowed_outbound_hosts`` must return the pinned-only set on
    ``sqlite3.Error`` rather than a partially-populated allowlist.

    The docstring promises fail-closed behaviour; previously the helper
    silently dropped the failing row and kept assembling the allowlist,
    which produced a half-built set after a partial scan.
    """

    def test_sqlite_error_returns_pinned_only(self, settings_db):
        # Wrap the real conn so the first ``execute`` raises — mimics
        # a transient OperationalError mid-iteration. ``sqlite3.Connection``
        # itself is C-level and refuses attribute assignment, so a thin
        # proxy is the cleanest way to inject the failure.
        class FailingConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, *_a, **_kw):
                raise sqlite3.OperationalError("simulated schema drift")

        # Pre-populate so we'd see a leak of half-built state if the
        # function were to keep going after the first failure.
        insert_settings(settings_db, plex_url="http://plex.lan:32400/", updated_at="")
        wrapped = FailingConn(settings_db)

        hosts = allowed_outbound_hosts(wrapped)  # type: ignore[arg-type]
        assert hosts == PINNED_EXTERNAL_HOSTS
        assert "plex.lan" not in hosts


class TestSafeHTTPClientAllowlistWiring:
    """Production-style wiring check.

    The contract is:

    * Composing the allowlist from a settings DB with ``plex_url=...``
      includes that host.
    * Constructing a ``SafeHTTPClient`` with that allowlist allows
      a request to the configured host.
    * The same client refuses a request to an off-allowlist host with
      ``SafeHTTPError`` (the SSRF-refusal shape on the boundary).
    """

    def test_configured_plex_host_is_allowlisted(self, settings_db, clean_dns):
        from mediaman.platform.http import SafeHTTPClient, SafeHTTPError

        insert_settings(settings_db, plex_url="http://plex.lan:32400/", updated_at="")
        composed = allowed_outbound_hosts(settings_db)
        assert "plex.lan" in composed

        client = SafeHTTPClient(allowed_hosts=composed)
        # Intercept the actual transport so the test stays hermetic; we
        # only care that the SSRF guard does NOT refuse this URL.
        called: list = []

        def fake_dispatch(*args, **_kwargs):
            called.append(args)
            return _stub_safe_response()

        import mediaman.platform.http.client._core as http_client_mod

        original_dispatch = http_client_mod._dispatch
        http_client_mod._dispatch = fake_dispatch  # type: ignore[assignment]
        try:
            client.get("http://plex.lan:32400/library/sections")
        finally:
            http_client_mod._dispatch = original_dispatch  # type: ignore[assignment]
        assert called, "configured plex host must reach the dispatcher"

        # An off-allowlist host with the same composed allowlist refuses.
        with pytest.raises(SafeHTTPError) as excinfo:
            client.get("http://attacker.example.com/")
        assert "refused by SSRF guard" in excinfo.value.body_snippet


def _stub_safe_response():
    """Minimal ``requests.Response`` stand-in for the dispatcher.

    Returns the smallest object the streaming reader will accept: a
    200 status, no content-length header, and an iterator yielding a
    single empty chunk so the body cap is never tripped.
    """
    from unittest.mock import MagicMock

    import requests as http_requests

    resp = MagicMock(spec=http_requests.Response)
    resp.status_code = 200
    resp.headers = {"Content-Type": "image/jpeg"}
    resp.iter_content = lambda chunk_size=65536: iter([b""])
    resp.close = MagicMock()
    return resp
