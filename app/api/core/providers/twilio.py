"""Twilio: SMS, voice calls, inbound SMS and status callbacks.

Docs: https://www.twilio.com/docs/usage/api
"""

import base64
import hashlib
import hmac
from typing import Any
from xml.sax.saxutils import escape

import httpx

from core import config
from core.providers import TIMEOUT, ProviderError, raise_for_response

NAME = "twilio"


def configured() -> bool:
    return bool(
        config.TWILIO_ACCOUNT_SID
        and config.TWILIO_AUTH_TOKEN
        and (config.TWILIO_FROM_NUMBER or config.TWILIO_MESSAGING_SERVICE_SID)
    )


def voice_configured() -> bool:
    return bool(
        config.TWILIO_ACCOUNT_SID
        and config.TWILIO_AUTH_TOKEN
        and config.TWILIO_FROM_NUMBER
    )


def _base() -> str:
    if not (config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN):
        raise ProviderError(NAME, "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN are not set.")

    return f"https://api.twilio.com/2010-04-01/Accounts/{config.TWILIO_ACCOUNT_SID}"


def _auth() -> tuple[str, str]:
    return (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)


def status_callback_url() -> str:
    return f"{config.PUBLIC_API_URL}/webhooks/twilio/status"


def send_sms(*, to: str, body: str) -> dict[str, Any]:
    form = {
        "To": to,
        "Body": body,
        "StatusCallback": status_callback_url(),
    }

    if config.TWILIO_MESSAGING_SERVICE_SID:
        form["MessagingServiceSid"] = config.TWILIO_MESSAGING_SERVICE_SID
    elif config.TWILIO_FROM_NUMBER:
        form["From"] = config.TWILIO_FROM_NUMBER
    else:
        raise ProviderError(NAME, "Set TWILIO_FROM_NUMBER or TWILIO_MESSAGING_SERVICE_SID.")

    response = httpx.post(
        f"{_base()}/Messages.json",
        data=form,
        auth=_auth(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def place_call(*, to: str, script: str) -> dict[str, Any]:
    """Call `to`, read `script` aloud, then hang up.

    This is a scripted voicemail-style touch. A live AI voice agent would
    replace the TwiML here with <Connect><Stream> to that agent.
    """

    if not config.TWILIO_FROM_NUMBER:
        raise ProviderError(NAME, "TWILIO_FROM_NUMBER is required for voice.")

    twiml = (
        "<Response>"
        f'<Say voice="{escape(config.TWILIO_VOICE_NAME)}">{escape(script)}</Say>'
        "</Response>"
    )

    response = httpx.post(
        f"{_base()}/Calls.json",
        data={
            "To": to,
            "From": config.TWILIO_FROM_NUMBER,
            "Twiml": twiml,
            "MachineDetection": "Enable",
            "StatusCallback": status_callback_url(),
        },
        auth=_auth(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def verify_signature(url: str, params: dict[str, str], signature: str) -> bool:
    """Validate X-Twilio-Signature for a form-encoded webhook."""

    if not (config.TWILIO_AUTH_TOKEN and signature):
        return False

    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(
        config.TWILIO_AUTH_TOKEN.encode(),
        data.encode(),
        hashlib.sha1,
    ).digest()

    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)
