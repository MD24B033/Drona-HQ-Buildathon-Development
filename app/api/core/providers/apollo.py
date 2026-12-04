"""Apollo.io: people search and contact enrichment.

Docs: https://docs.apollo.io/reference
People search is free; every successful people/match call spends credits.
"""

from typing import Any
from urllib.parse import urlparse

import httpx

from core import config
from core.providers import TIMEOUT, ProviderError, raise_for_response

API = "https://api.apollo.io/api/v1"
NAME = "apollo"


def configured() -> bool:
    return bool(config.APOLLO_API_KEY)


def _headers() -> dict[str, str]:
    if not config.APOLLO_API_KEY:
        raise ProviderError(NAME, "APOLLO_API_KEY is not set.")

    return {
        "x-api-key": config.APOLLO_API_KEY,
        "Content-Type": "application/json",
        "Cache-Control": "no-cache",
    }


def domain_from_url(url: str | None) -> str | None:
    if not url:
        return None

    if "://" not in url:
        url = f"https://{url}"

    host = (urlparse(url).hostname or "").lower()

    return host.removeprefix("www.") or None


def search_people(
    *,
    domain: str | None,
    organization_name: str | None,
    titles: list[str] | None = None,
    seniorities: list[str] | None = None,
    locations: list[str] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Find people at a company. Returns Apollo's (partial) person objects."""

    body: dict[str, Any] = {
        "page": 1,
        "per_page": max(1, min(limit or config.APOLLO_SEARCH_LIMIT, 100)),
    }

    if domain:
        body["q_organization_domains_list"] = [domain]
    elif organization_name:
        body["q_keywords"] = organization_name
    else:
        raise ProviderError(NAME, "A company domain or name is required.")

    if titles:
        body["person_titles"] = titles[:10]
        body["include_similar_titles"] = True
    if seniorities:
        body["person_seniorities"] = seniorities
    if locations:
        body["person_locations"] = locations[:5]

    response = httpx.post(
        f"{API}/mixed_people/api_search",
        json=body,
        headers=_headers(),
        timeout=TIMEOUT,
    )

    data = raise_for_response(NAME, response)

    return data.get("people") or []


def match_person(
    *,
    apollo_id: str | None = None,
    full_name: str | None = None,
    domain: str | None = None,
    organization_name: str | None = None,
    linkedin_url: str | None = None,
) -> dict[str, Any] | None:
    """Enrich one person (spends credits). Returns Apollo's person or None."""

    identity: dict[str, Any] = {}

    if apollo_id:
        identity["id"] = apollo_id
    if linkedin_url:
        identity["linkedin_url"] = linkedin_url
    if full_name:
        identity["name"] = full_name
    if domain:
        identity["domain"] = domain
    if organization_name:
        identity["organization_name"] = organization_name

    if not (apollo_id or linkedin_url or (full_name and (domain or organization_name))):
        raise ProviderError(NAME, "Not enough identifying data to enrich this person.")

    body: dict[str, Any] = {
        **identity,
        "reveal_personal_emails": False,
        "reveal_phone_number": config.APOLLO_REVEAL_PHONE,
    }

    if config.APOLLO_REVEAL_PHONE:
        # Apollo delivers phone numbers asynchronously to this webhook.
        from core.compliance import webhook_token

        body["webhook_url"] = (
            f"{config.PUBLIC_API_URL}/webhooks/apollo/phone"
            f"?token={webhook_token('apollo')}"
        )

    response = httpx.post(
        f"{API}/people/match",
        json=body,
        headers=_headers(),
        timeout=TIMEOUT,
    )

    data = raise_for_response(NAME, response)

    return data.get("person")


def contact_fields(person: dict[str, Any]) -> dict[str, Any]:
    """Map an Apollo person onto prospect columns (None = unknown)."""

    phone = None

    for number in person.get("phone_numbers") or []:
        phone = number.get("sanitized_number") or number.get("raw_number")
        if phone:
            break

    email = person.get("email")

    if email and "not_unlocked" in email:
        email = None

    return {
        "email": email,
        "email_status": person.get("email_status") or (None if email else "unavailable"),
        "phone": phone,
        "linkedin_url": person.get("linkedin_url"),
        "current_title": person.get("title"),
        "city": person.get("city"),
        "country": person.get("country"),
    }
