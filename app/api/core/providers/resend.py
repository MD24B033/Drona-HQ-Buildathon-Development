"""Resend: outbound email, inbound replies and delivery webhooks.

Docs: https://resend.com/docs/api-reference
"""

import base64
import hashlib
import hmac
import time
from typing import Any

import httpx

from core import config
from core.providers import TIMEOUT, ProviderError, raise_for_response

API = "https://api.resend.com"
NAME = "resend"


def configured() -> bool:
    return bool(config.RESEND_API_KEY and config.EMAIL_FROM)


def _headers() -> dict[str, str]:
    if not config.RESEND_API_KEY:
        raise ProviderError(NAME, "RESEND_API_KEY is not set.")

    return {
        "Authorization": f"Bearer {config.RESEND_API_KEY}",
        "Content-Type": "application/json",
    }


def _tag_value(value: str) -> str:
    # Resend tag values allow only ASCII letters, digits, _ and -.
    return "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in value)


def send_email(
    *,
    to: str,
    subject: str,
    text: str,
    html: str | None = None,
    from_address: str | None = None,
    reply_to: str | None = None,
    headers: dict[str, str] | None = None,
    tags: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    sender = from_address or config.EMAIL_FROM

    if not sender:
        raise ProviderError(NAME, "EMAIL_FROM is not set.")

    body: dict[str, Any] = {
        "from": sender,
        "to": [to],
        "subject": subject or "(no subject)",
        "text": text,
    }

    if html:
        body["html"] = html
    if reply_to:
        body["reply_to"] = reply_to
    if headers:
        body["headers"] = headers
    if tags:
        body["tags"] = [
            {"name": key, "value": _tag_value(value)}
            for key, value in tags.items()
            if value
        ]

    request_headers = _headers()

    if idempotency_key:
        request_headers["Idempotency-Key"] = idempotency_key

    response = httpx.post(
        f"{API}/emails",
        json=body,
        headers=request_headers,
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def get_received_email(email_id: str) -> dict[str, Any]:
    """Fetch the full body of an inbound email (webhooks carry metadata only)."""

    response = httpx.get(
        f"{API}/emails/receiving/{email_id}",
        headers=_headers(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def verify_webhook(payload: bytes, headers: dict[str, str]) -> bool:
    """Verify a Svix-signed Resend webhook.

    Signed content is "{svix-id}.{svix-timestamp}.{body}", HMAC-SHA256
    with the base64-decoded part of the whsec_ secret.
    """

    secret = config.RESEND_WEBHOOK_SECRET

    if not secret:
        return False

    msg_id = headers.get("svix-id", "")
    timestamp = headers.get("svix-timestamp", "")
    signatures = headers.get("svix-signature", "")

    if not (msg_id and timestamp and signatures):
        return False

    try:
        if abs(time.time() - int(timestamp)) > 5 * 60:
            return False
    except ValueError:
        return False

    try:
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False

    signed = f"{msg_id}.{timestamp}.".encode() + payload
    expected = base64.b64encode(
        hmac.new(key, signed, hashlib.sha256).digest()
    ).decode()

    for item in signatures.split():
        _, _, value = item.partition(",")
        if hmac.compare_digest(value, expected):
            return True

    return False
