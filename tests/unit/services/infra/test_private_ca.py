"""Services on https with a certificate from the admin's own CA.

The install guide tells admins to trust such a CA by pointing
``REQUESTS_CA_BUNDLE`` at a file that holds it. These tests pin that every
session mediaman reaches Plex, Radarr, Sonarr and NZBGet with checks the
certificate, and reads that variable.
"""

from __future__ import annotations

import http.server
import ssl
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from ipaddress import IPv4Address
from pathlib import Path

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from mediaman.services.activity import cutoff
from mediaman.services.infra import SafeHTTPClient, SafeHTTPError
from mediaman.services.infra.http import pin
from mediaman.services.media_meta._plex_session import _SafePlexSession
from mediaman.services.media_meta.plex_stream import StreamManager

_NOT_BEFORE = datetime(2000, 1, 1, tzinfo=UTC)
_NOT_AFTER = datetime(2100, 1, 1, tzinfo=UTC)


def _pem(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


@pytest.fixture(scope="module")
def private_ca(tmp_path_factory) -> tuple[Path, Path]:
    """A CA and a server certificate it signed for 127.0.0.1: ``(ca file, server key and cert)``."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Home CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(1)
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(2)
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("private_ca")
    ca_file = folder / "ca.pem"
    ca_file.write_bytes(_pem(ca))
    server_file = folder / "server.pem"
    server_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + _pem(server)
    )
    return ca_file, server_file


class _OkHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def https_url(private_ca, monkeypatch) -> Iterator[str]:
    """An https server on 127.0.0.1 with the private CA's certificate; yields its URL."""
    for name in (
        "MEDIAMAN_STRICT_EGRESS",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(private_ca[1])
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def _safe_client(url: str) -> int:
    return SafeHTTPClient().get(url, retry=False).status_code


def _plexapi_session(url: str) -> int:
    return _SafePlexSession().get(url).status_code


def _plex_stream_session(url: str) -> int:
    session = StreamManager(lambda: None)._session
    # The stream manager pins the address the SSRF guard passed before each request.
    with pin("127.0.0.1", ("127.0.0.1",)):
        response = session.request("GET", url, stream=True, allow_redirects=False, timeout=5)
    return response.status_code


def _activity_session(url: str) -> int:
    return SafeHTTPClient(session=cutoff.session()).get(url, retry=False).status_code


_SESSIONS: list[Callable[[str], int]] = [
    _safe_client,
    _plexapi_session,
    _plex_stream_session,
    _activity_session,
]


@pytest.mark.parametrize("fetch", _SESSIONS)
def test_unknown_ca_is_refused(fetch, https_url):
    with pytest.raises((SafeHTTPError, requests.exceptions.SSLError)) as refused:
        fetch(https_url)
    # SafeHTTPError names only the error's type; the verification failure is in its cause.
    assert "CERTIFICATE_VERIFY_FAILED" in f"{refused.value} {refused.value.__cause__}"


@pytest.mark.parametrize("fetch", _SESSIONS)
def test_requests_ca_bundle_is_trusted(fetch, https_url, private_ca, monkeypatch):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(private_ca[0]))
    assert fetch(https_url) == 200
