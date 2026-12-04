"""Unipile: LinkedIn invitations and direct messages.

LinkedIn has no public outreach API; Unipile drives a connected LinkedIn
account on your behalf. Keep volumes modest (the default daily cap is
20) - LinkedIn restricts accounts that look automated.

Docs: https://developer.unipile.com
"""

import re
from typing import Any

import httpx

from core import config
from core.providers import TIMEOUT, ProviderError, raise_for_response

NAME = "unipile"

# LinkedIn caps invitation notes at 300 characters.
INVITE_NOTE_LIMIT = 300

FIRST_DEGREE = {"FIRST_DEGREE", "DISTANCE_1"}


def configured() -> bool:
    return bool(config.UNIPILE_DSN and config.UNIPILE_API_KEY and config.UNIPILE_ACCOUNT_ID)


def _base() -> str:
    if not configured():
        raise ProviderError(NAME, "UNIPILE_DSN / UNIPILE_API_KEY / UNIPILE_ACCOUNT_ID are not set.")

    dsn = config.UNIPILE_DSN

    if not dsn.startswith("http"):
        dsn = f"https://{dsn}"

    return f"{dsn}/api/v1"


def _headers() -> dict[str, str]:
    return {"X-API-KEY": config.UNIPILE_API_KEY, "accept": "application/json"}


def public_identifier(linkedin_url: str | None) -> str | None:
    match = re.search(r"linkedin\.com/in/([^/?#]+)", linkedin_url or "")
    return match.group(1) if match else None


def get_profile(identifier: str) -> dict[str, Any]:
    response = httpx.get(
        f"{_base()}/users/{identifier}",
        params={"account_id": config.UNIPILE_ACCOUNT_ID},
        headers=_headers(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def send_invitation(provider_id: str, note: str) -> dict[str, Any]:
    response = httpx.post(
        f"{_base()}/users/invite",
        json={
            "provider_id": provider_id,
            "account_id": config.UNIPILE_ACCOUNT_ID,
            "message": note[:INVITE_NOTE_LIMIT],
        },
        headers=_headers(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def start_chat(provider_id: str, text: str) -> dict[str, Any]:
    response = httpx.post(
        f"{_base()}/chats",
        data={
            "account_id": config.UNIPILE_ACCOUNT_ID,
            "attendees_ids": provider_id,
            "text": text,
        },
        headers=_headers(),
        timeout=TIMEOUT,
    )

    return raise_for_response(NAME, response)


def send_linkedin(
    linkedin_url: str | None,
    text: str,
    provider_id: str | None = None,
) -> dict[str, Any]:
    """Message a 1st-degree connection, otherwise send an invitation with a note.

    Returns {"mode": "message"|"invitation", "provider_id", "id", ...}.
    """

    profile: dict[str, Any] = {}

    if not provider_id:
        identifier = public_identifier(linkedin_url)

        if not identifier:
            raise ProviderError(NAME, f"Not a LinkedIn profile URL: {linkedin_url!r}")

        profile = get_profile(identifier)
        provider_id = profile.get("provider_id")

        if not provider_id:
            raise ProviderError(NAME, "Could not resolve the LinkedIn member id.")

    distance = str(profile.get("network_distance") or "").upper()

    # With a cached id we do not know the distance, so try a message first.
    if not profile or distance in FIRST_DEGREE:
        try:
            result = start_chat(provider_id, text)

            return {
                "mode": "message",
                "provider_id": provider_id,
                "id": result.get("message_id") or result.get("chat_id"),
                "chat_id": result.get("chat_id"),
            }

        except ProviderError:
            if profile:
                raise

    result = send_invitation(provider_id, text)

    return {
        "mode": "invitation",
        "provider_id": provider_id,
        "id": result.get("invitation_id") or result.get("id") or f"invite-{provider_id}",
    }
