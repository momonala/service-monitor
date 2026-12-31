"""Alerts to the Hub iPhone app through the Apple Push Notification service (APNs)."""

import re
import time
from pathlib import Path

import httpx
import jwt

from src.env import APNS_KEY, APNS_KEY_ID, APNS_TEAM_ID
from src.services import ServiceStatus, parse_active_line

# Development-signed builds get sandbox tokens; a TestFlight build needs api.push.apple.com.
APNS_HOST = "https://api.sandbox.push.apple.com"
HUB_BUNDLE_ID = "org.mnalavadi.Hub"
SERVICE_MONITOR_APP = "service-monitor"
DEVICE_TOKEN_PATH = Path(__file__).parent.parent / "data" / "push_device_token"
EXPIRY_SECONDS = 24 * 60 * 60
# APNs refuses payloads over 4 KB.
MAX_TITLE_LENGTH = 100
MAX_BODY_LENGTH = 800


class PushError(Exception):
    """The alert did not reach Apple."""


def save_device_token(token: str) -> None:
    """Store the phone's push token, replacing the previous one. Raises ValueError if it isn't hex."""
    if not re.fullmatch(r"[0-9a-fA-F]+", token):
        raise ValueError("device token must be a hex string")
    DEVICE_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEVICE_TOKEN_PATH.write_text(token)


def send_service_failure_alert(status: ServiceStatus, transport: httpx.BaseTransport | None = None) -> None:
    """Raises PushError if the alert could not be sent."""
    reason = status.last_error or parse_active_line(status.full_status) or ""
    send_push(f"{status.display_name} failed", reason, transport, item=status.name)


def send_markdown_alert(
    message: str,
    transport: httpx.BaseTransport | None = None,
    *,
    app: str = SERVICE_MONITOR_APP,
    item: str | None = None,
) -> None:
    """Send another project's alert, titled with its first line. Raises PushError if it could not be sent."""
    title, _, body = re.sub(r"[*`]", "", message).strip().partition("\n")
    send_push(title, body, transport, app=app, item=item)


def send_push(
    title: str,
    body: str,
    transport: httpx.BaseTransport | None = None,
    *,
    app: str = SERVICE_MONITOR_APP,
    item: str | None = None,
) -> None:
    """Tapping the alert opens `item` in Hub's mini app `app`. Raises PushError if it could not be sent."""
    try:
        response = _post(title[:MAX_TITLE_LENGTH], body[:MAX_BODY_LENGTH], app, item, transport)
    except (OSError, ValueError, httpx.HTTPError, jwt.PyJWTError) as error:
        raise PushError(f"{type(error).__name__}: {error}") from error
    if response.status_code != 200:
        raise PushError(f"APNs returned {response.status_code}: {response.text}")


def _post(
    title: str, body: str, app: str, item: str | None, transport: httpx.BaseTransport | None
) -> httpx.Response:
    device_token = DEVICE_TOKEN_PATH.read_text()
    now = int(time.time())
    provider_token = jwt.encode(
        {"iss": APNS_TEAM_ID, "iat": now}, APNS_KEY, algorithm="ES256", headers={"kid": APNS_KEY_ID}
    )
    headers = {
        "authorization": f"bearer {provider_token}",
        "apns-topic": HUB_BUNDLE_ID,
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-expiration": str(now + EXPIRY_SECONDS),
    }
    payload = {
        "aps": {"alert": {"title": title, "body": body}, "sound": "default", "mutable-content": 1},
        "app": app,
    }
    if item:
        payload["item"] = item
    with httpx.Client(http2=True, timeout=10, transport=transport) as client:
        return client.post(f"{APNS_HOST}/3/device/{device_token}", json=payload, headers=headers)
