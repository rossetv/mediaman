"""The Amazon SES client: the request it sends, how it is signed, and how a failure is told."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
import requests

from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail import sigv4
from mediaman.services.mail.ses import SesCheckError, SesClient

# Shaped like AWS's documented example key, and no key at all.
KEY_ID = "AKIAIOSFODNN7EXAMPLE"
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
URL = "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails"
NOW = datetime(2026, 12, 14, 9, 30, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fixed_time_and_no_sleep(monkeypatch):
    monkeypatch.setattr("mediaman.services.mail.ses.now_utc", lambda: NOW)
    monkeypatch.setattr("mediaman.services.infra.http.retry.time.sleep", lambda _: None)
    monkeypatch.setattr("mediaman.services.infra.http.retry.random.uniform", lambda _a, _b: 0.0)


@pytest.fixture
def client():
    return SesClient("eu-west-1", KEY_ID, SECRET, "mediaman@example.com")


def _sent(fake_http, at=0):
    method, url, kwargs = fake_http.calls[at]
    return method, url, kwargs, json.loads(kwargs["data"])


class TestTheMessage:
    def test_one_signed_post_to_the_region_s_endpoint(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={"MessageId": "m-1"}))
        client.send(to="user@example.com", subject="Weekly", html="<p>Hi</p>")
        assert len(fake_http.calls) == 1
        method, url, kwargs, _ = _sent(fake_http)
        assert (method, url) == ("POST", URL)
        assert kwargs["headers"]["Content-Type"] == "application/json"
        assert kwargs["headers"]["X-Amz-Date"] == "20261214T093005Z"

    def test_the_body_is_a_simple_message_with_html_and_text(
        self, client, fake_http, fake_response
    ):
        fake_http.queue("POST", fake_response(json_data={}))
        html = '<div>Hello <b>there</b></div><a href="https://m.example/keep">Keep</a>'
        client.send(to="user@example.com", subject="Weekly", html=html)
        body = _sent(fake_http)[3]
        assert body["FromEmailAddress"] == "mediaman@example.com"
        assert body["Destination"] == {"ToAddresses": ["user@example.com"]}
        simple = body["Content"]["Simple"]
        assert simple["Subject"] == {"Data": "Weekly", "Charset": "UTF-8"}
        assert simple["Body"]["Html"] == {"Data": html, "Charset": "UTF-8"}
        assert "Hello there" in simple["Body"]["Text"]["Data"]
        assert "Keep (https://m.example/keep)" in simple["Body"]["Text"]["Data"]
        assert "<" not in simple["Body"]["Text"]["Data"]
        assert "Headers" not in simple
        # The sending identity's own configuration set applies.
        assert "ConfigurationSetName" not in body
        assert set(body) == {"FromEmailAddress", "Destination", "Content"}

    def test_an_unsubscribe_url_is_sent_as_list_unsubscribe(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={}))
        url = "https://m.example/unsubscribe?token=abc.def%3D"
        client.send(to="user@example.com", subject="W", html="<p>Hi</p>", unsubscribe_url=url)
        headers = _sent(fake_http)[3]["Content"]["Simple"]["Headers"]
        assert headers == [
            {"Name": "List-Unsubscribe", "Value": f"<{url}>"},
            {"Name": "List-Unsubscribe-Post", "Value": "List-Unsubscribe=One-Click"},
        ]

    def test_an_unsubscribe_url_ses_would_refuse_is_left_to_the_body(
        self, client, fake_http, fake_response
    ):
        fake_http.default(fake_response(json_data={}))
        for url in ("https://m.example/ü", "https://m.example/" + "a" * 1000):
            fake_http.calls.clear()
            client.send(to="user@example.com", subject="W", html="<p>x</p>", unsubscribe_url=url)
            assert "Headers" not in _sent(fake_http)[3]["Content"]["Simple"]

    @pytest.mark.parametrize(("length", "sent"), [(980, True), (981, False)])
    def test_list_unsubscribe_fits_ses_s_996_characters_for_name_and_value(
        self, client, fake_http, fake_response, length, sent
    ):
        fake_http.queue("POST", fake_response(json_data={}))
        base = "https://m.example/u?t="
        url = base + "a" * (length - 2 - len(base))
        assert len(f"<{url}>") == length
        client.send(to="user@example.com", subject="W", html="<p>x</p>", unsubscribe_url=url)
        assert ("Headers" in _sent(fake_http)[3]["Content"]["Simple"]) is sent

    def test_words_beyond_ascii_keep_their_letters(self, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={}))
        client = SesClient("eu-west-1", KEY_ID, SECRET, "Médiathèque <mediaman@example.com>")
        client.send(to="user@example.com", subject="Amélie — 3 new", html="<p>Café</p>")
        body = _sent(fake_http)[3]
        assert body["Content"]["Simple"]["Subject"] == {
            "Data": "Amélie — 3 new",
            "Charset": "UTF-8",
        }
        # A display name outside ASCII is sent RFC 2047 encoded, the address left bare.
        assert body["FromEmailAddress"].startswith("=?utf-8?")
        assert body["FromEmailAddress"].endswith(" <mediaman@example.com>")

    def test_a_subject_with_line_separators_beyond_cr_and_lf_is_folded_to_spaces(self, client):
        body = client.message(to="user@example.com", subject="A\x0bB\u2028C\x85D", html="<p>x</p>")
        assert body["Content"]["Simple"]["Subject"]["Data"] == "A B C D"

    @pytest.mark.parametrize(
        ("to", "subject", "unsub"),
        [
            ("not-an-address", "W", None),
            ("Admin <a@example.com>", "W", None),
            ("user@example.com", "W\r\nBcc: x@example.com", None),
            ("user@example.com", "W", "https://m.example/u\r\nBcc: x@example.com"),
        ],
    )
    def test_what_could_inject_a_header_is_refused_before_any_call(
        self, client, fake_http, to, subject, unsub
    ):
        with pytest.raises(ValueError):
            client.send(to=to, subject=subject, html="<p>x</p>", unsubscribe_url=unsub)
        assert fake_http.calls == []


class TestTheSignature:
    def test_the_authorization_signs_the_exact_bytes_sent(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={}))
        client.send(to="user@example.com", subject="W", html="<p>Hi</p>")
        _, _, kwargs, _ = _sent(fake_http)
        expected = sigv4.sign(
            method="POST",
            path="/v2/email/outbound-emails",
            headers={
                "host": "email.eu-west-1.amazonaws.com",
                "content-type": "application/json",
                "x-amz-date": "20261214T093005Z",
            },
            body=kwargs["data"],
            access_key_id=KEY_ID,
            secret_access_key=SECRET,
            region="eu-west-1",
            service="ses",
            amz_date="20261214T093005Z",
        )
        auth = kwargs["headers"]["Authorization"]
        assert auth == expected.authorization
        assert auth.startswith(
            f"AWS4-HMAC-SHA256 Credential={KEY_ID}/20261214/eu-west-1/ses/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-date, Signature="
        )

    def test_the_secret_key_is_never_sent(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={}))
        client.send(to="user@example.com", subject="W", html="<p>Hi</p>")
        _, _, kwargs, _ = _sent(fake_http)
        assert SECRET not in json.dumps(kwargs["headers"])
        assert SECRET.encode() not in kwargs["data"]


class TestFailures:
    def test_a_429_is_tried_again(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(status=429, text="TooManyRequestsException"))
        fake_http.queue("POST", fake_response(json_data={}))
        client.send(to="user@example.com", subject="W", html="<p>Hi</p>")
        assert len(fake_http.calls) == 2

    @pytest.mark.parametrize("status", [400, 403, 500, 503])
    def test_any_other_refusal_is_raised_once(self, client, fake_http, fake_response, status):
        """A 5xx may follow a message SES accepted; sending again could deliver it twice."""
        fake_http.default(fake_response(status=status, text='{"message":"no"}'))
        with pytest.raises(SafeHTTPError) as caught:
            client.send(to="user@example.com", subject="W", html="<p>Hi</p>")
        assert caught.value.status_code == status
        assert len(fake_http.calls) == 1

    def test_a_read_timeout_is_not_tried_again(self, client, fake_http):
        fake_http.raise_on("POST", requests.exceptions.ReadTimeout("slow"))
        with pytest.raises((SafeHTTPError, requests.RequestException)):
            client.send(to="user@example.com", subject="W", html="<p>Hi</p>")
        assert len(fake_http.calls) == 1


NO_CONTENT = (
    '{"message":"1 validation error detected: Value at \'content\' failed to satisfy '
    'constraint: Member must not be null"}'
)


class TestTheCheck:
    def test_it_passes_on_ses_s_answer_to_a_request_with_no_content(
        self, client, fake_http, fake_response
    ):
        fake_http.queue("POST", fake_response(status=400, text=NO_CONTENT))
        client.check_reachable()
        method, url, kwargs = fake_http.calls[0]
        assert (method, url, kwargs["data"]) == ("POST", URL, b"{}")
        assert kwargs["headers"]["Authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert len(fake_http.calls) == 1

    @pytest.mark.parametrize(
        ("status", "body", "code", "words"),
        [
            (
                403,
                '{"message":"The security token included in the request is invalid."}',
                "auth_failed",
                "doesn’t know this access key ID",
            ),
            (
                403,
                '{"message":"The request signature we calculated does not match the signature '
                'you provided."}',
                "auth_failed",
                "secret access key doesn’t match",
            ),
            (403, '{"message":"User is not authorized"}', "auth_failed", "refused the key"),
            (400, '{"message":"Sending paused for this account."}', "other: HTTP 400", "paused"),
            (400, '{"message":null}', "other: HTTP 400", "HTTP 400"),
            (400, "not json", "other: HTTP 400", "not json"),
            (404, '{"message":"Not found"}', "other: HTTP 404", "Not found"),
        ],
    )
    def test_any_other_answer_fails_it_and_says_what_ses_said(
        self, client, fake_http, fake_response, status, body, code, words
    ):
        fake_http.queue("POST", fake_response(status=status, text=body))
        with pytest.raises(SesCheckError) as caught:
            client.check_reachable()
        assert caught.value.code == code
        assert words in str(caught.value)

    @pytest.mark.parametrize(
        "text",
        [
            '{"message":"1 validation error detected: Value null at \'content\' failed to '
            'satisfy constraint: Member must not be null"}',
            '{"message":"1 validation error detected: Value at \'content\' failed to satisfy '
            'constraint: Member must not be null"}',
        ],
    )
    def test_the_check_passes_however_ses_words_the_missing_content(
        self, client, fake_http, fake_response, text
    ):
        fake_http.queue("POST", fake_response(status=400, text=text))
        client.check_reachable()

    @pytest.mark.parametrize(
        "text",
        [
            '{"message":"Signature expired: 20261214T120000Z is now earlier than '
            '20261214T120500Z (20261214T121000Z - 5 min.)"}',
            '{"message":"Signature not yet current: 20261214T125000Z is still later than '
            '20261214T121000Z (20261214T120500Z + 5 min.)"}',
        ],
    )
    def test_a_clock_that_is_off_is_not_taken_for_a_wrong_secret(
        self, client, fake_http, fake_response, text
    ):
        fake_http.queue("POST", fake_response(status=403, text=text))
        with pytest.raises(SesCheckError) as caught:
            client.check_reachable()
        assert caught.value.code == "clock_skew"
        assert "clock" in str(caught.value)

    def test_a_request_ses_took_fails_it(self, client, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={"MessageId": "m-1"}))
        with pytest.raises(SesCheckError):
            client.check_reachable()

    @pytest.mark.parametrize("status", [401, 500])
    def test_other_statuses_are_raised_as_they_came(self, client, fake_http, fake_response, status):
        fake_http.queue("POST", fake_response(status=status, text="no"))
        with pytest.raises(SafeHTTPError):
            client.check_reachable()


class TestSettings:
    @pytest.mark.parametrize(
        "region",
        [
            "eu-west-1.evil.example",
            "evil.example/x",
            "EU-WEST-1",
            "eu-west",
            "cn-north-1",
            "",
            "eu-west-1 ",
        ],
    )
    def test_a_region_that_is_not_an_aws_region_is_refused(self, region):
        with pytest.raises(ValueError):
            SesClient(region, KEY_ID, SECRET, "mediaman@example.com")

    @pytest.mark.parametrize(
        "region", ["eu-west-1", "us-east-1", "ap-southeast-2", "us-gov-west-1"]
    )
    def test_a_region_names_its_endpoint(self, region, fake_http, fake_response):
        fake_http.queue("POST", fake_response(json_data={}))
        SesClient(region, KEY_ID, SECRET, "m@example.com").send(
            to="u@example.com", subject="W", html="<p>x</p>"
        )
        assert (
            fake_http.calls[0][1]
            == f"https://email.{region}.amazonaws.com/v2/email/outbound-emails"
        )

    @pytest.mark.parametrize(
        ("key_id", "secret", "sender"),
        [
            ("akia-lower", SECRET, "m@example.com"),
            (KEY_ID, "", "m@example.com"),
            (KEY_ID, SECRET, "m@example.com\r\nBcc: x@example.com"),
            (KEY_ID, SECRET, "no address"),
        ],
    )
    def test_settings_that_cannot_be_used_are_refused(self, key_id, secret, sender):
        with pytest.raises(ValueError):
            SesClient("eu-west-1", key_id, secret, sender)
