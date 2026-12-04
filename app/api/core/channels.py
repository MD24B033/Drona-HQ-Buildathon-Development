"""Outbound channel adapters.

A drafted message becomes a real send here:

    email     -> Resend         (CHANNEL_EMAIL_ENABLED=true)
    sms       -> Twilio         (CHANNEL_SMS_ENABLED=true)
    voice     -> Twilio voice   (CHANNEL_VOICE_ENABLED=true)
    linkedin  -> Unipile        (CHANNEL_LINKEDIN_ENABLED=true)

A channel that is not enabled falls back to simulation (recorded, not
delivered) while CHANNEL_SIMULATION=true. Every send - live or
simulated - first passes core.compliance: suppression list always,
plus send window and daily caps for live sends.
"""

from __future__ import annotations

import html
import os
import uuid
from typing import Any

from core import compliance, config
from core.providers import ProviderError, resend, twilio, unipile


SUPPORTED_CHANNELS = {"email", "linkedin", "sms", "voice"}

SMS_OPT_OUT = "Reply STOP to opt out."


class ChannelError(RuntimeError):
    """Raised when a channel cannot deliver a message."""


SendBlocked = compliance.SendBlocked


def simulation_enabled() -> bool:
    """Simulated delivery is the default until providers are configured."""

    return os.getenv("CHANNEL_SIMULATION", "true").lower() != "false"


def channel_enabled(channel: str) -> bool:
    return os.getenv(
        f"CHANNEL_{channel.upper()}_ENABLED",
        "false",
    ).lower() == "true"


def provider_configured(channel: str) -> bool:
    return {
        "email": resend.configured,
        "sms": twilio.configured,
        "voice": twilio.voice_configured,
        "linkedin": unipile.configured,
    }[channel]()


def channel_mode(channel: str) -> str:
    """live | simulated | misconfigured | disabled"""

    if channel_enabled(channel):
        return "live" if provider_configured(channel) else "misconfigured"

    return "simulated" if simulation_enabled() else "disabled"


def send_message(
    channel: str,
    recipient: dict[str, Any],
    subject: str,
    body: str,
    *,
    campaign: dict[str, Any] | None = None,
    conversation_id: str | None = None,
    first_touch: bool = False,
) -> dict[str, Any]:
    """Deliver `body` to `recipient` over `channel`.

    `recipient` carries prospect_id, full_name, email, phone,
    linkedin_url and (optionally) linkedin_provider_id.

    Returns a receipt: channel, provider, channel_message_id, simulated,
    delivery_status. Raises SendBlocked when compliance stops the send
    and ChannelError when the channel cannot deliver at all.
    """

    if channel not in SUPPORTED_CHANNELS:
        raise ChannelError(f"Unsupported channel: {channel}")

    mode = channel_mode(channel)

    if mode == "misconfigured":
        raise ChannelError(
            f"CHANNEL_{channel.upper()}_ENABLED=true but the provider "
            "credentials are incomplete. Check GET /integrations."
        )

    if mode == "disabled":
        raise ChannelError(
            f"The {channel} channel is not enabled. Set "
            f"CHANNEL_{channel.upper()}_ENABLED=true with provider "
            "credentials, or enable CHANNEL_SIMULATION."
        )

    live = mode == "live"

    if campaign:
        compliance.check_can_send(campaign, channel, recipient, live=live)

    if not live:
        return {
            "channel": channel,
            "provider": "simulation",
            "channel_message_id": f"sim-{uuid.uuid4()}",
            "simulated": True,
            "delivery_status": "simulated",
            "recipient": recipient,
        }

    sender = {
        "email": _send_email,
        "sms": _send_sms,
        "voice": _send_voice,
        "linkedin": _send_linkedin,
    }[channel]

    try:
        receipt = sender(
            recipient=recipient,
            subject=subject,
            body=body,
            campaign=campaign or {},
            conversation_id=conversation_id,
            first_touch=first_touch,
        )

    except ProviderError as exc:
        raise ChannelError(str(exc)) from exc

    return {
        "channel": channel,
        "simulated": False,
        "delivery_status": "sent",
        "recipient": recipient,
        **receipt,
    }


# ============================================================
# PROVIDER ADAPTERS
# ============================================================

def _from_address(campaign: dict[str, Any]) -> str | None:
    settings = compliance.send_settings(campaign) if campaign else {}

    email = settings.get("from_email")
    name = settings.get("from_name")

    if email and name:
        return f"{name} <{email}>"
    if email:
        return email

    return config.EMAIL_FROM or None


def _to_html(text: str) -> str:
    paragraphs = [
        html.escape(block).replace("\n", "<br>")
        for block in text.strip().split("\n\n")
    ]

    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;'
        'line-height:1.5;color:#111">'
        + "".join(f"<p>{p}</p>" for p in paragraphs)
        + "</div>"
    )


def _send_email(
    *,
    recipient: dict[str, Any],
    subject: str,
    body: str,
    campaign: dict[str, Any],
    conversation_id: str | None,
    first_touch: bool,
) -> dict[str, Any]:
    to = compliance.normalize_email(recipient.get("email"))

    if not to:
        raise compliance.SendBlocked("Prospect has no valid email address.", code="missing_contact")

    headers: dict[str, str] = {}
    text = body

    if campaign.get("profile_id"):
        token = compliance.make_unsubscribe_token(
            campaign["profile_id"], "email", to, campaign.get("id"),
        )
        link = compliance.unsubscribe_url(token)

        text = body.rstrip() + "\n" + compliance.email_footer(
            link, config.COMPANY_POSTAL_ADDRESS or None,
        )
        headers["List-Unsubscribe"] = f"<{link}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    reply_to = None

    if conversation_id and config.EMAIL_REPLY_DOMAIN:
        reply_to = f"reply+{conversation_id}@{config.EMAIL_REPLY_DOMAIN}"

    if not subject and conversation_id:
        subject = "Re: following up"

    result = resend.send_email(
        to=to,
        subject=subject,
        text=text,
        html=_to_html(text),
        from_address=_from_address(campaign),
        reply_to=reply_to,
        headers=headers,
        tags={
            "campaign_id": campaign.get("id") or "",
            "conversation_id": conversation_id or "",
        },
        idempotency_key=f"{conversation_id}-{uuid.uuid4()}" if conversation_id else None,
    )

    return {
        "provider": resend.NAME,
        "channel_message_id": result.get("id"),
    }


def _send_sms(
    *,
    recipient: dict[str, Any],
    subject: str,
    body: str,
    campaign: dict[str, Any],
    conversation_id: str | None,
    first_touch: bool,
) -> dict[str, Any]:
    to = compliance.normalize_phone(recipient.get("phone"))

    if not to:
        raise compliance.SendBlocked("Prospect has no valid E.164 phone number.", code="missing_contact")

    text = body.strip()

    if first_touch and "STOP" not in text.upper():
        text = f"{text}\n\n{SMS_OPT_OUT}"

    result = twilio.send_sms(to=to, body=text)

    return {
        "provider": twilio.NAME,
        "channel_message_id": result.get("sid"),
    }


def _send_voice(
    *,
    recipient: dict[str, Any],
    subject: str,
    body: str,
    campaign: dict[str, Any],
    conversation_id: str | None,
    first_touch: bool,
) -> dict[str, Any]:
    to = compliance.normalize_phone(recipient.get("phone"))

    if not to:
        raise compliance.SendBlocked("Prospect has no valid E.164 phone number.", code="missing_contact")

    result = twilio.place_call(to=to, script=body)

    return {
        "provider": twilio.NAME,
        "channel_message_id": result.get("sid"),
    }


def _send_linkedin(
    *,
    recipient: dict[str, Any],
    subject: str,
    body: str,
    campaign: dict[str, Any],
    conversation_id: str | None,
    first_touch: bool,
) -> dict[str, Any]:
    result = unipile.send_linkedin(
        recipient.get("linkedin_url"),
        body,
        provider_id=recipient.get("linkedin_provider_id"),
    )

    return {
        "provider": unipile.NAME,
        "channel_message_id": result.get("id"),
        "linkedin_mode": result.get("mode"),
        "linkedin_provider_id": result.get("provider_id"),
        "linkedin_chat_id": result.get("chat_id"),
    }
