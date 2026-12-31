import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src import push
from src.services import ServiceState, ServiceStatus

DEVICE_TOKEN = "ab12" * 16


@pytest.fixture(autouse=True)
def signing_key(monkeypatch, tmp_path) -> ec.EllipticCurvePrivateKey:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    monkeypatch.setattr(push, "APNS_KEY", pem.decode())
    monkeypatch.setattr(push, "APNS_KEY_ID", "KEY1234567")
    monkeypatch.setattr(push, "APNS_TEAM_ID", "TEAM123456")
    monkeypatch.setattr(push, "DEVICE_TOKEN_PATH", tmp_path / "push_device_token")
    push.save_device_token(DEVICE_TOKEN)
    return key


class FakeApple:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.transport = httpx.MockTransport(self._accept)

    def _accept(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200)

    @property
    def payload(self) -> dict:
        [request] = self.requests
        return json.loads(request.content)

    @property
    def alert(self) -> dict:
        return self.payload["aps"]["alert"]


def test_push_matches_the_apns_contract(signing_key):
    apple = FakeApple()

    push.send_push("foo failed", "exit-code", apple.transport)

    [request] = apple.requests
    assert str(request.url) == f"https://api.sandbox.push.apple.com/3/device/{DEVICE_TOKEN}"
    assert request.headers["apns-topic"] == "org.mnalavadi.Hub"
    assert request.headers["apns-push-type"] == "alert"
    assert json.loads(request.content) == {
        "aps": {
            "alert": {"title": "foo failed", "body": "exit-code"},
            "sound": "default",
            "mutable-content": 1,
        },
        "app": "service-monitor",
    }
    token = request.headers["authorization"].removeprefix("bearer ")
    assert jwt.get_unverified_header(token)["kid"] == "KEY1234567"
    assert jwt.decode(token, signing_key.public_key(), algorithms=["ES256"])["iss"] == "TEAM123456"


@pytest.mark.parametrize(
    "last_error, body",
    [
        ("disk full", "disk full"),
        (None, "failed (Result: exit-code) since Tue 2026-11-10 11:58:01 CET; 2min ago"),
    ],
)
def test_failure_alert_names_the_service_and_the_reason(last_error, body):
    apple = FakeApple()
    status = ServiceStatus(
        name="projects_foo_mqtt.service",
        state=ServiceState.FAILED,
        uptime=None,
        memory=None,
        cpu=None,
        last_error=last_error,
        full_status=(
            "x projects_foo_mqtt.service - Foo\n"
            "     Active: failed (Result: exit-code) since Tue 2026-11-10 11:58:01 CET; 2min ago\n"
        ),
        project_group="foo",
        suffix="mqtt",
        ci_status=None,
    )

    push.send_service_failure_alert(status, apple.transport)

    assert apple.alert == {"title": "foo_mqtt failed", "body": body}
    assert apple.payload["item"] == "projects_foo_mqtt.service"


def test_markdown_alert_becomes_a_plain_title_and_body():
    apple = FakeApple()

    push.send_markdown_alert("*ENERGY MONITOR*\nNo readings for `5m`\nCheck the meter_id", apple.transport)

    assert apple.alert == {"title": "ENERGY MONITOR", "body": "No readings for 5m\nCheck the meter_id"}


def test_alert_opens_the_item_in_the_app_that_sent_it():
    apple = FakeApple()

    push.send_markdown_alert("Bike\nMoved 250 m", apple.transport, app="find-my", item="a/b=")

    assert (apple.payload["app"], apple.payload["item"]) == ("find-my", "a/b=")


def test_longest_alert_fits_apples_limit():
    apple = FakeApple()

    push.send_push("\U0001f525" * 5000, "\U0001f525" * 5000, apple.transport)

    assert len(apple.requests[0].content) <= 4096


def _refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(410, json={"reason": "Unregistered"})


def _drop(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("offline")


@pytest.mark.parametrize("apple", [_refuse, _drop])
def test_undelivered_push_raises(apple):
    with pytest.raises(push.PushError):
        push.send_push("foo failed", "", httpx.MockTransport(apple))


def test_missing_phone_or_key_raises(monkeypatch):
    push.DEVICE_TOKEN_PATH.unlink()
    with pytest.raises(push.PushError):
        push.send_push("no phone", "")
    push.save_device_token(DEVICE_TOKEN)
    monkeypatch.setattr(push, "APNS_KEY", "")
    with pytest.raises(push.PushError):
        push.send_push("no key", "")
