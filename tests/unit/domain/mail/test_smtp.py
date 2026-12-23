"""The SMTP client against a small SMTP server on this machine, over STARTTLS and TLS."""

from __future__ import annotations

import base64
import datetime
import email
import ipaddress
import smtplib
import socket
import ssl
import threading
from email import policy

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mediaman.domain.mail import smtp
from mediaman.domain.mail.sending import MailTransportError, describe_refusal, may_have_gone
from mediaman.domain.mail.smtp import SmtpClient

HOST_NAME = "mail.example.test"


@pytest.fixture(scope="module")
def tls_files(tmp_path_factory):
    """A self-signed certificate for 127.0.0.1 and mail.example.test, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mediaman test mail")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(HOST_NAME), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("tls")
    cert_path, key_path = folder / "cert.pem", folder / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture(autouse=True)
def local_dns(monkeypatch):
    """An IP address resolves to itself and a name under example.test to this machine."""
    looked_up: list[str] = []

    def resolve(host, port, *args, **kwargs):
        looked_up.append(host)
        address = "127.0.0.1" if host.endswith(".example.test") else host
        ipaddress.ip_address(address)
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return looked_up


@pytest.fixture
def trust_test_cert(monkeypatch, tls_files):
    cert_path, _ = tls_files
    monkeypatch.setattr(smtp, "_tls_context", lambda: ssl.create_default_context(cafile=cert_path))


class FakeSmtpServer:
    """Speaks just enough SMTP for one client at a time, and keeps what it was told."""

    def __init__(
        self, tls_files, *, implicit_tls=False, starttls=True, refuse_rcpt=False, hangs_up_after=""
    ):
        cert_path, key_path = tls_files
        self.context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.context.load_cert_chain(cert_path, key_path)
        self.implicit_tls = implicit_tls
        self.starttls = starttls
        self.refuse_rcpt = refuse_rcpt
        self.hangs_up_after = hangs_up_after
        self.commands: list[str] = []
        self.mails: list[tuple[str, list[str], bytes]] = []
        self.logins: list[tuple[str, str]] = []
        self.secure_at: int | None = None
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            opened = [conn]
            try:
                self._handle(conn, opened)
            except (OSError, ssl.SSLError):
                pass
            finally:
                for sock in reversed(opened):
                    sock.close()

    def _handle(self, conn: socket.socket, opened: list[socket.socket]) -> None:
        secure = False
        if self.implicit_tls:
            conn = self.context.wrap_socket(conn, server_side=True)
            opened.append(conn)
            secure = True
            self.secure_at = 0
        reader = conn.makefile("rb")

        def say(line: str) -> None:
            conn.sendall(line.encode() + b"\r\n")

        say("220 fake ESMTP")
        mail_from, rcpts = "", []
        while True:
            raw = reader.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            self.commands.append(verb)
            if verb in ("EHLO", "HELO"):
                lines = ["fake"]
                if self.starttls and not secure:
                    lines.append("STARTTLS")
                if secure:
                    lines.append("AUTH PLAIN")
                lines.append("SIZE 1000000")
                for i, text in enumerate(lines):
                    say(("250 " if i == len(lines) - 1 else "250-") + text)
            elif verb == "STARTTLS":
                say("220 go ahead")
                conn = self.context.wrap_socket(conn, server_side=True)
                opened.append(conn)
                reader = conn.makefile("rb")
                secure = True
                self.secure_at = len(self.commands)
            elif verb == "AUTH":
                _, user, password = base64.b64decode(line.split()[2]).decode().split("\0")
                self.logins.append((user, password))
                say("235 ok" if password == "right" else "535 no")
            elif verb == "MAIL" and self.hangs_up_after == "MAIL":
                return
            elif verb == "MAIL":
                mail_from = line.split(":", 1)[1].strip().split()[0].strip("<>")
                say("250 ok")
            elif verb == "RCPT":
                rcpts.append(line.split(":", 1)[1].strip().strip("<>"))
                say("550 no such user" if self.refuse_rcpt else "250 ok")
            elif verb == "DATA":
                say("354 go")
                data = b""
                while not data.endswith(b"\r\n.\r\n"):
                    data += reader.readline()
                self.mails.append((mail_from, rcpts, data[:-5]))
                if self.hangs_up_after == "DATA":
                    return
                say("250 queued")
            elif verb in ("NOOP", "RSET"):
                say("250 ok")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("502 no")

    def close(self) -> None:
        self.listener.close()


@pytest.fixture
def server_for(tls_files):
    made: list[FakeSmtpServer] = []

    def make(**kwargs) -> FakeSmtpServer:
        made.append(FakeSmtpServer(tls_files, **kwargs))
        return made[-1]

    yield make
    for server in made:
        server.close()


def _client(server, *, security="starttls", username="mediaman", password="right", host=None):
    return SmtpClient(
        host or "127.0.0.1",
        server.port,
        security,
        username,
        password,
        "Mediaman <mediaman@example.com>",
    )


@pytest.mark.usefixtures("trust_test_cert")
class TestSending:
    def test_starttls_then_login_then_the_message(self, server_for):
        server = server_for()
        unsub = "https://m.example/unsubscribe?token=abc"
        _client(server).send(
            to="user@example.com",
            subject="Amélie — 3 new",
            html='<p>Hello <a href="https://m.example/keep">Keep</a></p>',
            unsubscribe_url=unsub,
        )
        assert server.secure_at is not None
        assert server.commands.index("AUTH") > server.secure_at
        assert server.logins == [("mediaman", "right")]
        [(mail_from, rcpts, data)] = server.mails
        assert (mail_from, rcpts) == ("mediaman@example.com", ["user@example.com"])
        msg = email.message_from_bytes(data, policy=policy.default)
        assert msg["From"] == "Mediaman <mediaman@example.com>"
        assert msg["To"] == "user@example.com"
        assert msg["Subject"] == "Amélie — 3 new"
        assert msg["List-Unsubscribe"] == f"<{unsub}>"
        assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert msg["Message-ID"].endswith("@example.com>")
        assert msg["Date"]
        text = msg.get_body(("plain",)).get_content()
        assert "Hello Keep (https://m.example/keep)" in text
        assert "Keep</a>" in msg.get_body(("html",)).get_content()

    def test_a_long_unsubscribe_link_goes_out_whole_on_one_line(self, server_for):
        server = server_for()
        unsub = "https://media.example.com/unsubscribe?token=" + "aB3-_x9Z" * 14
        assert len(unsub) > 150
        _client(server).send(
            to="user@example.com",
            subject="Amélie — " + "a long subject that has to be folded " * 3,
            html="<p>Amélie is back</p>",
            unsubscribe_url=unsub,
        )
        [(_, _, data)] = server.mails
        assert f"\r\nList-Unsubscribe: <{unsub}>\r\n".encode() in b"\r\n" + data
        # Every byte ASCII: the subject and the body outside ASCII are encoded, not sent 8-bit.
        assert data.isascii()
        assert max(len(line) for line in data.split(b"\r\n")) <= 998
        msg = email.message_from_bytes(data, policy=policy.default)
        assert msg["Subject"].startswith("Amélie — a long subject")
        assert "Amélie is back" in msg.get_body(("plain",)).get_content()

    def test_implicit_tls(self, server_for):
        server = server_for(implicit_tls=True)
        _client(server, security="tls").send(to="user@example.com", subject="W", html="<p>x</p>")
        assert "STARTTLS" not in server.commands
        assert len(server.mails) == 1

    def test_no_login_when_no_user_is_set(self, server_for):
        server = server_for()
        _client(server, username="", password="").send(
            to="user@example.com", subject="W", html="<p>x</p>"
        )
        assert "AUTH" not in server.commands
        assert len(server.mails) == 1

    def test_the_address_checked_is_the_one_connected_to_and_its_name_is_verified(
        self, server_for, local_dns
    ):
        server = server_for()
        _client(server, host=HOST_NAME).send(to="user@example.com", subject="W", html="<p>x</p>")
        # Looked up once, by the SSRF guard; the connection goes to the address it checked.
        assert local_dns.count(HOST_NAME) == 1
        assert len(server.mails) == 1

    def test_each_checked_address_is_tried_in_turn_until_one_answers(self, server_for, monkeypatch):
        server = server_for()
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **k: [
                (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2606:4700::9", port or 0, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port or 0)),
            ],
        )
        tried = []

        def connect(address, *args, **kwargs):
            tried.append(address[0])
            if address[0] == "2606:4700::9":
                raise ConnectionRefusedError("refused")
            sock = socket.socket()
            sock.connect(address)
            return sock

        monkeypatch.setattr(socket, "create_connection", connect)
        _client(server, host=HOST_NAME).send(to="user@example.com", subject="W", html="<p>x</p>")
        # The guard checks the first IPv6 and the first IPv4 address; both are tried, in order.
        assert tried == ["2606:4700::9", "127.0.0.1"]
        assert len(server.mails) == 1

    def test_the_check_says_noop_and_sends_nothing(self, server_for):
        server = server_for()
        _client(server).check_reachable()
        assert "NOOP" in server.commands
        assert "MAIL" not in server.commands
        assert server.logins == [("mediaman", "right")]


@pytest.mark.usefixtures("trust_test_cert")
class TestFailures:
    def test_a_server_without_starttls_is_never_spoken_to_in_the_clear(self, server_for):
        server = server_for(starttls=False)
        with pytest.raises(MailTransportError) as caught:
            _client(server).send(to="user@example.com", subject="W", html="<p>x</p>")
        assert isinstance(caught.value.__cause__, smtplib.SMTPNotSupportedError)
        assert "AUTH" not in server.commands
        assert "MAIL" not in server.commands

    def test_a_refused_login(self, server_for):
        server = server_for()
        with pytest.raises(MailTransportError) as caught:
            _client(server, password="wrong").send(
                to="user@example.com", subject="W", html="<p>x</p>"
            )
        assert isinstance(caught.value.__cause__, smtplib.SMTPAuthenticationError)
        assert server.mails == []

    @pytest.mark.parametrize("security", ["starttls", "tls"])
    def test_a_certificate_for_another_name_is_refused(self, server_for, security):
        server = server_for(implicit_tls=security == "tls")
        with pytest.raises(MailTransportError) as caught:
            _client(server, security=security, host="other.example.test").send(
                to="user@example.com", subject="W", html="<p>x</p>"
            )
        assert isinstance(caught.value.__cause__, ssl.SSLCertVerificationError)
        assert server.logins == []

    def test_a_subject_with_line_separators_beyond_cr_and_lf_goes_out_on_one_line(self, server_for):
        server = server_for()
        subject = "A\x0bB\x0cC\x1cD\x1dE\x1eF\x85G\u2028H\u2029I"
        _client(server).send(to="user@example.com", subject=subject, html="<p>x</p>")
        [(_, _, data)] = server.mails
        msg = email.message_from_bytes(data, policy=policy.default)
        assert msg["Subject"] == "A B C D E F G H I"

    def test_a_refused_recipient_is_a_transport_error_to_try_again(self, server_for):
        server = server_for(refuse_rcpt=True)
        with pytest.raises(MailTransportError):
            _client(server).send(to="user@example.com", subject="W", html="<p>x</p>")

    @pytest.mark.parametrize(
        ("server", "maybe"),
        [
            ({"hangs_up_after": "DATA"}, True),
            ({"hangs_up_after": "MAIL"}, False),
            ({"refuse_rcpt": True}, False),
        ],
        ids=["given whole", "not given", "refused"],
    )
    def test_only_a_message_given_whole_and_not_answered_may_have_been_taken(
        self, server_for, server, maybe
    ):
        with pytest.raises(MailTransportError) as failure:
            _client(server_for(**server)).send(to="u@example.com", subject="W", html="<p>x</p>")

        assert may_have_gone(failure.value) is maybe

    def test_when_no_checked_address_answers_the_last_failure_is_raised(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **k: [
                (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2606:4700::8", port or 0, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.9.9.9", port or 0)),
            ],
        )
        tried = []

        def connect(address, *args, **kwargs):
            tried.append(address[0])
            raise (ConnectionRefusedError if len(tried) == 1 else TimeoutError)("no")

        monkeypatch.setattr(socket, "create_connection", connect)
        client = SmtpClient(HOST_NAME, 587, "starttls", "", "", "m@example.com")
        with pytest.raises(MailTransportError) as caught:
            client.send(to="user@example.com", subject="W", html="<p>x</p>")
        assert tried == ["2606:4700::8", "10.9.9.9"]
        assert isinstance(caught.value.__cause__, TimeoutError)

    def test_a_login_smtplib_cannot_encode_is_a_transport_error_not_a_bad_recipient(
        self, server_for, monkeypatch
    ):
        server = server_for()
        client = _client(server)

        def login(self, user, password, **kwargs):
            raise UnicodeEncodeError("ascii", "pässword", 1, 2, "ordinal not in range")

        monkeypatch.setattr(smtplib.SMTP, "login", login)
        with pytest.raises(MailTransportError) as caught:
            client.send(to="user@example.com", subject="W", html="<p>x</p>")
        assert isinstance(caught.value.__cause__, UnicodeEncodeError)

    def test_nothing_listening(self, monkeypatch):
        # A stubbed refusal: a port left free may be taken by a parallel test's server.
        tried = []

        def refuse(address, *args, **kwargs):
            tried.append(address)
            raise ConnectionRefusedError(111, "Connection refused")

        monkeypatch.setattr(socket, "create_connection", refuse)
        client = SmtpClient("127.0.0.1", 2525, "starttls", "mediaman", "right", "m@example.com")
        with pytest.raises(MailTransportError) as caught:
            client.send(to="user@example.com", subject="W", html="<p>x</p>")
        assert tried and all(address == ("127.0.0.1", 2525) for address in tried)
        assert isinstance(caught.value.__cause__, ConnectionRefusedError)
        said = describe_refusal(caught.value)
        assert said == "127.0.0.1:2525 ConnectionRefusedError: [Errno 111] Connection refused"
        assert "mediaman" not in said

    def test_an_address_the_ssrf_guard_refuses_is_never_connected_to(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", 25))],
        )
        connected = []
        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: connected.append(a))
        client = SmtpClient(HOST_NAME, 587, "starttls", "", "", "m@example.com")
        with pytest.raises(MailTransportError, match="refused by SSRF guard"):
            client.send(to="user@example.com", subject="W", html="<p>x</p>")
        assert connected == []


def test_a_certificate_the_system_does_not_trust_is_refused(server_for, monkeypatch):
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    server = server_for()
    with pytest.raises(MailTransportError) as caught:
        _client(server).send(to="user@example.com", subject="W", html="<p>x</p>")
    assert isinstance(caught.value.__cause__, ssl.SSLError)
    assert "AUTH" not in server.commands


@pytest.mark.parametrize(
    ("host", "port", "security", "user", "password", "sender"),
    [
        ("smtp.example.com/x", 587, "starttls", "", "", "m@example.com"),
        ("user@smtp.example.com", 587, "starttls", "", "", "m@example.com"),
        ("smtp.example.com", 0, "starttls", "", "", "m@example.com"),
        ("smtp.example.com", 70000, "starttls", "", "", "m@example.com"),
        ("smtp.example.com", 25, "none", "", "", "m@example.com"),
        ("smtp.example.com", 587, "starttls", "user", "", "m@example.com"),
        ("smtp.example.com", 587, "starttls", "user", "pässword", "m@example.com"),
        ("smtp.example.com", 587, "starttls", "üser", "password", "m@example.com"),
        ("smtp.example.com", 587, "starttls", "", "", "m@example.com\r\nBcc: x@example.com"),
        ("smtp.example.com", 587, "starttls", "", "", "not an address"),
    ],
)
def test_settings_that_cannot_be_used_are_refused(host, port, security, user, password, sender):
    with pytest.raises(ValueError):
        SmtpClient(host, port, security, user, password, sender)


def test_what_could_inject_a_header_is_refused_before_connecting(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    client = SmtpClient("smtp.example.com", 587, "starttls", "", "", "m@example.com")
    for to, subject, unsub in (
        ("not-an-address", "W", None),
        ("u@example.com", "W\r\nBcc: x@example.com", None),
        ("u@example.com", "W", "https://m.example/u\r\nBcc: x@example.com"),
    ):
        with pytest.raises(ValueError):
            client.send(to=to, subject=subject, html="<p>x</p>", unsubscribe_url=unsub)


def test_the_ca_bundle_named_for_https_is_trusted_for_smtp_too(server_for, tls_files, monkeypatch):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tls_files[0]))
    server = server_for()
    _client(server).send(to="user@example.com", subject="W", html="<p>x</p>")
    assert len(server.mails) == 1


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, {"cafile": "requests-bundle"}),
        ({"CURL_CA_BUNDLE": "/certs/curl.pem"}, {"cafile": "/certs/curl.pem"}),
        (
            {"REQUESTS_CA_BUNDLE": "/certs/ca.pem", "CURL_CA_BUNDLE": "/certs/curl.pem"},
            {"cafile": "/certs/ca.pem"},
        ),
        ({"REQUESTS_CA_BUNDLE": "DIR"}, {"capath": "DIR"}),
    ],
)
def test_the_tls_context_trusts_what_requests_would(monkeypatch, tmp_path, env, expected):
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, str(tmp_path) if value == "DIR" else value)
    monkeypatch.setattr(smtp, "DEFAULT_CA_BUNDLE_PATH", "requests-bundle")
    made = []
    monkeypatch.setattr(smtp.ssl, "create_default_context", lambda **kw: made.append(kw))
    smtp._tls_context()
    want = {k: (str(tmp_path) if v == "DIR" else v) for k, v in expected.items()}
    assert made == [want]


@pytest.mark.parametrize("bundle", ["missing.pem", "not-a-cert.pem"])
def test_a_ca_bundle_that_cannot_be_read_is_a_transport_error(monkeypatch, tmp_path, bundle):
    (tmp_path / "not-a-cert.pem").write_text("not a certificate")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / bundle))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    client = SmtpClient("smtp.example.com", 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.send(to="user@example.com", subject="W", html="<p>x</p>")
    assert isinstance(caught.value.__cause__, OSError)


def test_smtps_bundle_is_the_one_requests_uses():
    import requests.utils

    assert smtp.DEFAULT_CA_BUNDLE_PATH == requests.utils.DEFAULT_CA_BUNDLE_PATH


def test_a_host_name_that_does_not_resolve_is_told_apart_from_a_refused_address(monkeypatch):
    def nothing(*a, **k):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", nothing)
    client = SmtpClient(HOST_NAME, 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.check_reachable()
    assert str(caught.value) == "host not found"


@pytest.mark.parametrize("host", ["a..b.example.com", "a" * 64 + ".example.com"])
def test_a_malformed_host_name_is_not_found_rather_than_a_crash(monkeypatch, host):
    def malformed(*a, **k):
        raise UnicodeError("label empty or too long")

    monkeypatch.setattr(socket, "getaddrinfo", malformed)
    client = SmtpClient(host, 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.check_reachable()
    assert str(caught.value) == "host not found"


def test_a_name_refused_by_policy_is_never_looked_up_again_to_say_not_found(monkeypatch):
    def nothing(*a, **k):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", nothing)
    client = SmtpClient("metadata.google.internal", 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.check_reachable()
    assert str(caught.value) == "refused by SSRF guard"


def test_a_name_that_resolves_to_a_private_range_is_refused_not_missing(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", 25))],
    )
    client = SmtpClient(HOST_NAME, 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.check_reachable()
    assert str(caught.value) == "refused by SSRF guard"


def test_a_temporary_dns_failure_is_not_reported_as_a_missing_name(monkeypatch):
    def again(*a, **k):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", again)
    client = SmtpClient(HOST_NAME, 587, "starttls", "", "", "m@example.com")
    with pytest.raises(MailTransportError) as caught:
        client.check_reachable()
    assert str(caught.value) == "host lookup failed"
