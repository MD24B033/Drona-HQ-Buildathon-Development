"""Sending rules enforced in code, never left to a model.

- Suppression list: unsubscribes, STOP keywords, hard bounces and spam
  complaints block every future send to that address.
- Send windows: real sends only go out inside the campaign's working
  hours, in the campaign's timezone.
- Daily caps per channel per campaign protect sender reputation and
  LinkedIn account health.
- Signed unsubscribe links + RFC 8058 one-click headers on every email.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core import config
from db.supabase_client import supabase


class SendBlocked(RuntimeError):
    """A send is not allowed (suppressed, missing contact data, cap hit)."""

    def __init__(self, reason: str, code: str = "blocked", retry_at: datetime | None = None):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.retry_at = retry_at


# ============================================================
# NORMALISATION
# ============================================================

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(value: str | None) -> str | None:
    if not value:
        return None

    value = value.strip().lower()

    return value if EMAIL_RE.match(value) else None


def normalize_phone(value: str | None) -> str | None:
    """Best-effort E.164. Numbers without a country code are rejected."""

    if not value:
        return None

    digits = re.sub(r"[^\d+]", "", value.strip())

    if digits.startswith("00"):
        digits = "+" + digits[2:]

    if not digits.startswith("+"):
        return None

    return digits if 8 <= len(digits) <= 16 else None


def normalize_linkedin(value: str | None) -> str | None:
    if not value:
        return None

    match = re.search(r"linkedin\.com/in/([^/?#]+)", value)

    return f"linkedin.com/in/{match.group(1).lower()}" if match else None


def suppression_key(channel: str, recipient: dict[str, Any]) -> str | None:
    if channel == "email":
        return normalize_email(recipient.get("email"))
    if channel in {"sms", "voice"}:
        return normalize_phone(recipient.get("phone"))
    if channel == "linkedin":
        return normalize_linkedin(recipient.get("linkedin_url"))
    return None


# ============================================================
# SUPPRESSION LIST
# ============================================================

def is_suppressed(profile_id: str, channel: str, value: str | None) -> bool:
    if not value:
        return False

    channels = ["all", channel]

    # A phone number opted out of SMS is also off-limits for calls.
    if channel in {"sms", "voice"}:
        channels = ["all", "sms", "voice"]

    response = (
        supabase
        .table("suppression_list")
        .select("id")
        .eq("profile_id", profile_id)
        .eq("value", value)
        .in_("channel", channels)
        .limit(1)
        .execute()
    )

    return bool(response.data)


def suppress(
    profile_id: str,
    channel: str,
    value: str | None,
    reason: str,
    source: str | None = None,
) -> None:
    if not (profile_id and value):
        return

    supabase.table("suppression_list").upsert(
        {
            "profile_id": profile_id,
            "channel": channel,
            "value": value,
            "reason": reason,
            "source": source,
        },
        on_conflict="profile_id,channel,value",
        ignore_duplicates=True,
    ).execute()


def suppress_prospect(
    profile_id: str,
    prospect: dict[str, Any],
    reason: str,
    source: str | None = None,
) -> None:
    """Opt a prospect out of every channel we hold contact data for."""

    for channel, value in (
        ("email", normalize_email(prospect.get("email"))),
        ("sms", normalize_phone(prospect.get("phone"))),
        ("linkedin", normalize_linkedin(prospect.get("linkedin_url"))),
    ):
        if value:
            suppress(profile_id, channel, value, reason, source)


# ============================================================
# SEND SETTINGS
# ============================================================

def send_settings(campaign: dict[str, Any]) -> dict[str, Any]:
    """Campaign overrides layered on top of the environment defaults."""

    raw = campaign.get("send_settings")
    custom = raw if isinstance(raw, dict) else {}

    caps = dict(config.DEFAULT_DAILY_CAPS)

    if isinstance(custom.get("daily_caps"), dict):
        for channel, value in custom["daily_caps"].items():
            try:
                caps[channel] = max(0, int(value))
            except (TypeError, ValueError):
                pass

    return {
        "timezone": custom.get("timezone") or config.DEFAULT_SEND_TIMEZONE,
        "window_start_hour": int(custom.get("window_start_hour", config.DEFAULT_WINDOW_START_HOUR)),
        "window_end_hour": int(custom.get("window_end_hour", config.DEFAULT_WINDOW_END_HOUR)),
        "send_days": custom.get("send_days") or config.DEFAULT_SEND_DAYS,
        "daily_caps": caps,
        "from_name": custom.get("from_name"),
        "from_email": custom.get("from_email"),
        "auto_send_followups": bool(custom.get("auto_send_followups", True)),
    }


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def next_window_start(settings: dict[str, Any], now: datetime | None = None) -> datetime | None:
    """None when `now` is inside the window, else when the window next opens."""

    zone = _zone(settings["timezone"])
    local = (now or datetime.now(timezone.utc)).astimezone(zone)

    start, end = settings["window_start_hour"], settings["window_end_hour"]
    days = set(settings["send_days"] or [1, 2, 3, 4, 5, 6, 7])

    if local.isoweekday() in days and start <= local.hour < end:
        return None

    candidate = local.replace(hour=start, minute=0, second=0, microsecond=0)

    if local.hour >= start:
        candidate += timedelta(days=1)

    for _ in range(8):
        if candidate.isoweekday() in days:
            return candidate.astimezone(timezone.utc)
        candidate += timedelta(days=1)

    return None


def sent_today(campaign_id: str, channel: str, settings: dict[str, Any]) -> int:
    zone = _zone(settings["timezone"])
    day_start = (
        datetime.now(timezone.utc)
        .astimezone(zone)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(timezone.utc)
    )

    response = (
        supabase
        .table("outreach_events")
        .select("id", count="exact")
        .eq("campaign_id", campaign_id)
        .eq("event_type", "message_sent")
        .eq("channel", channel)
        .eq("payload->>simulated", "false")
        .gte("created_at", day_start.isoformat())
        .limit(1)
        .execute()
    )

    return response.count or 0


def check_can_send(
    campaign: dict[str, Any],
    channel: str,
    recipient: dict[str, Any],
    *,
    live: bool,
) -> None:
    """Raise SendBlocked if this send must not happen now.

    Suppression is always enforced, even in simulation, so testing
    reflects production behaviour. Windows and caps apply to live sends.
    """

    key = suppression_key(channel, recipient)

    if live and not key:
        field = {"email": "email address", "sms": "phone number", "voice": "phone number",
                 "linkedin": "LinkedIn profile URL"}.get(channel, "contact")
        raise SendBlocked(
            f"No valid {field} for this prospect. Run enrichment first.",
            code="missing_contact",
        )

    if is_suppressed(campaign["profile_id"], channel, key):
        raise SendBlocked("Recipient is on the suppression list.", code="suppressed")

    if not live:
        return

    settings = send_settings(campaign)

    if config.ENFORCE_SEND_WINDOW:
        opens = next_window_start(settings)

        if opens:
            raise SendBlocked(
                f"Outside the send window; next window opens {opens.isoformat()}.",
                code="outside_window",
                retry_at=opens,
            )

    cap = settings["daily_caps"].get(channel)

    if cap is not None and sent_today(campaign["id"], channel, settings) >= cap:
        raise SendBlocked(
            f"Daily {channel} cap of {cap} reached for this campaign.",
            code="daily_cap",
            retry_at=next_window_start(settings, datetime.now(timezone.utc) + timedelta(days=1))
            or datetime.now(timezone.utc) + timedelta(days=1),
        )


# ============================================================
# UNSUBSCRIBE TOKENS
# ============================================================

def _sign(data: bytes) -> str:
    digest = hmac.new(config.APP_SECRET.encode(), data, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode().rstrip("=")


def make_unsubscribe_token(profile_id: str, channel: str, value: str, campaign_id: str | None) -> str:
    data = json.dumps(
        {"p": profile_id, "c": channel, "v": value, "k": campaign_id},
        separators=(",", ":"),
    ).encode()

    return base64.urlsafe_b64encode(data).decode().rstrip("=") + "." + _sign(data)


def read_unsubscribe_token(token: str) -> dict[str, Any] | None:
    try:
        encoded, signature = token.rsplit(".", 1)
        data = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (ValueError, TypeError):
        return None

    if not hmac.compare_digest(_sign(data), signature):
        return None

    try:
        payload = json.loads(data)
    except ValueError:
        return None

    return {
        "profile_id": payload.get("p"),
        "channel": payload.get("c"),
        "value": payload.get("v"),
        "campaign_id": payload.get("k"),
    }


def webhook_token(name: str) -> str:
    """Shared secret for providers that cannot sign their webhooks."""

    return _sign(f"webhook:{name}".encode())


def unsubscribe_url(token: str) -> str:
    return f"{config.PUBLIC_API_URL}/unsubscribe/{token}"


def email_footer(unsubscribe_link: str, postal_address: str | None) -> str:
    lines = ["", "--"]

    if postal_address:
        lines.append(postal_address)

    lines.append(f"Not relevant? Unsubscribe: {unsubscribe_link}")

    return "\n".join(lines)
