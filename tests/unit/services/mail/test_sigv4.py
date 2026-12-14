"""SigV4 against AWS's published signature test suite (aws4_testsuite).

The requests, canonical requests, strings to sign and Authorization headers below are AWS's,
as the suite publishes them, signed with its example credentials; none is made by this signer.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.services.mail import sigv4

# The suite's example credentials, region, service and time.
ACCESS_KEY = "AKIDEXAMPLE"
SECRET_KEY = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
REGION = "us-east-1"
SERVICE = "service"
AMZ_DATE = "20150830T123600Z"
HOST = "example.amazonaws.com"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
SCOPE = "20150830/us-east-1/service/aws4_request"

VECTORS = {
    "get-vanilla": {
        "method": "GET",
        "query": {},
        "headers": {"Host": HOST, "X-Amz-Date": AMZ_DATE},
        "body": b"",
        "creq": f"GET\n/\n\nhost:{HOST}\nx-amz-date:{AMZ_DATE}\n\nhost;x-amz-date\n{EMPTY_SHA256}",
        "sts_hash": "bb579772317eb040ac9ed261061d46c1f17a8133879d6129b6e1c25292927e63",
        "authz": (
            f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/{SCOPE}, SignedHeaders=host;x-amz-date, "
            "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
        ),
    },
    "get-vanilla-query-order-key-case": {
        "method": "GET",
        "query": {"Param2": "value2", "Param1": "value1"},
        "headers": {"Host": HOST, "X-Amz-Date": AMZ_DATE},
        "body": b"",
        "creq": (
            f"GET\n/\nParam1=value1&Param2=value2\nhost:{HOST}\nx-amz-date:{AMZ_DATE}\n\n"
            f"host;x-amz-date\n{EMPTY_SHA256}"
        ),
        "sts_hash": "816cd5b414d056048ba4f7c5386d6e0533120fb1fcfa93762cf0fc39e2cf19e0",
        "authz": (
            f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/{SCOPE}, SignedHeaders=host;x-amz-date, "
            "Signature=b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500"
        ),
    },
    "post-vanilla": {
        "method": "POST",
        "query": {},
        "headers": {"Host": HOST, "X-Amz-Date": AMZ_DATE},
        "body": b"",
        "creq": f"POST\n/\n\nhost:{HOST}\nx-amz-date:{AMZ_DATE}\n\nhost;x-amz-date\n{EMPTY_SHA256}",
        "sts_hash": "553f88c9e4d10fc9e109e2aeb65f030801b70c2f6468faca261d401ae622fc87",
        "authz": (
            f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/{SCOPE}, SignedHeaders=host;x-amz-date, "
            "Signature=5da7c1a2acd57cee7505fc6676e4e544621c30862966e37dddb68e92efbe5d6b"
        ),
    },
    "post-header-value-case": {
        "method": "POST",
        "query": {},
        "headers": {"Host": HOST, "My-Header1": "VALUE1", "X-Amz-Date": AMZ_DATE},
        "body": b"",
        "creq": (
            f"POST\n/\n\nhost:{HOST}\nmy-header1:VALUE1\nx-amz-date:{AMZ_DATE}\n\n"
            f"host;my-header1;x-amz-date\n{EMPTY_SHA256}"
        ),
        "sts_hash": "d51ced243e649e3de6ef63afbbdcbca03131a21a7103a1583706a64618606a93",
        "authz": (
            f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/{SCOPE}, "
            "SignedHeaders=host;my-header1;x-amz-date, "
            "Signature=cdbc9802e29d2942e5e10b5bccfdd67c5f22c7c4e8ae67b53629efa58b974b7d"
        ),
    },
    # A request with a body, signed with its content type, as the SES call is.
    "post-x-www-form-urlencoded": {
        "method": "POST",
        "query": {},
        "headers": {
            "Content-Type": "application/x-www-form-urlencoded",
            "Host": HOST,
            "X-Amz-Date": AMZ_DATE,
        },
        "body": b"Param1=value1",
        "creq": (
            "POST\n/\n\ncontent-type:application/x-www-form-urlencoded\n"
            f"host:{HOST}\nx-amz-date:{AMZ_DATE}\n\ncontent-type;host;x-amz-date\n"
            "9095672bbd1f56dfc5b65f3e153adc8731a4a654192329106275f4c7b24d0b6e"
        ),
        "sts_hash": "42a5e5bb34198acb3e84da4f085bb7927f2bc277ca766e6d19c73c2154021281",
        "authz": (
            f"AWS4-HMAC-SHA256 Credential={ACCESS_KEY}/{SCOPE}, "
            "SignedHeaders=content-type;host;x-amz-date, "
            "Signature=ff11897932ad3f4e8b18135d722051e5ac45fc38421b1da7b9d196a0fe09473a"
        ),
    },
}


def _sign(case: dict) -> sigv4.Signed:
    return sigv4.sign(
        method=case["method"],
        path="/",
        query=case["query"],
        headers=case["headers"],
        body=case["body"],
        access_key_id=ACCESS_KEY,
        secret_access_key=SECRET_KEY,
        region=REGION,
        service=SERVICE,
        amz_date=AMZ_DATE,
    )


@pytest.mark.parametrize("name", list(VECTORS))
def test_the_canonical_request_is_aws_s(name: str) -> None:
    assert _sign(VECTORS[name]).canonical_request == VECTORS[name]["creq"]


@pytest.mark.parametrize("name", list(VECTORS))
def test_the_string_to_sign_is_aws_s(name: str) -> None:
    case = VECTORS[name]
    assert _sign(case).string_to_sign == "\n".join(
        ["AWS4-HMAC-SHA256", AMZ_DATE, SCOPE, case["sts_hash"]]
    )


@pytest.mark.parametrize("name", list(VECTORS))
def test_the_authorization_header_is_aws_s(name: str) -> None:
    assert _sign(VECTORS[name]).authorization == VECTORS[name]["authz"]


def test_a_request_must_sign_its_host_and_its_time() -> None:
    case = dict(VECTORS["get-vanilla"])
    with pytest.raises(ValueError):
        _sign({**case, "headers": {"X-Amz-Date": AMZ_DATE}})
    with pytest.raises(ValueError):
        _sign({**case, "headers": {"Host": HOST, "X-Amz-Date": "20150830T123601Z"}})


def test_a_time_is_written_as_sigv4_writes_it() -> None:
    assert sigv4.amz_date(datetime(2015, 8, 30, 12, 36, tzinfo=UTC)) == AMZ_DATE
