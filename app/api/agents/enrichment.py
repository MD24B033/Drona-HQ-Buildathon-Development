"""Contact enrichment (Apollo).

Discovery finds *who* to talk to; enrichment finds *how* to reach them:
verified work email, phone and a canonical LinkedIn URL. It runs after
ICP fitment so Apollo credits are only spent on qualified prospects.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from core.providers import ProviderError, apollo
from core.runs import record_event
from db.supabase_client import supabase


ENRICH_CONCURRENCY = 4


def _load(prospect_id: str) -> dict[str, Any]:
    response = (
        supabase
        .table("prospects")
        .select("*, companies(name, website)")
        .eq("id", prospect_id)
        .maybe_single()
        .execute()
    )

    if not response or not response.data:
        raise ValueError("Prospect not found")

    return response.data


def apply_contact(prospect: dict[str, Any], person: dict[str, Any] | None) -> dict[str, Any]:
    """Write Apollo data onto the prospect without clobbering known values."""

    now = datetime.now(timezone.utc).isoformat()
    update: dict[str, Any] = {"enriched_at": now}

    enrichment = prospect.get("enrichment") if isinstance(prospect.get("enrichment"), dict) else {}

    if person:
        fields = apollo.contact_fields(person)

        for key in ("email", "email_status", "phone", "linkedin_url", "current_title", "city", "country"):
            if fields.get(key) and (key in {"email", "email_status", "phone"} or not prospect.get(key)):
                update[key] = fields[key]

        enrichment["apollo"] = {
            "id": person.get("id"),
            "headline": person.get("headline"),
            "seniority": person.get("seniority"),
            "departments": person.get("departments"),
            "enriched_at": now,
        }
    else:
        enrichment["apollo"] = {"matched": False, "enriched_at": now}
        update["email_status"] = prospect.get("email_status") or "unavailable"

    update["enrichment"] = enrichment

    response = supabase.table("prospects").update(update).eq("id", prospect["id"]).execute()

    return response.data[0] if response.data else {**prospect, **update}


def enrich_prospect_sync(prospect_id: str, force: bool = False) -> dict[str, Any]:
    prospect = _load(prospect_id)

    if prospect.get("email") and not force:
        return {"prospect_id": prospect_id, "skipped": True, "reason": "Already has an email."}

    company = prospect.get("companies") or {}
    apollo_id = ((prospect.get("enrichment") or {}).get("apollo") or {}).get("id")

    person = apollo.match_person(
        apollo_id=apollo_id,
        full_name=prospect.get("full_name"),
        domain=apollo.domain_from_url(company.get("website")),
        organization_name=company.get("name"),
        linkedin_url=prospect.get("linkedin_url"),
    )

    updated = apply_contact(prospect, person)

    return {
        "prospect_id": prospect_id,
        "matched": person is not None,
        "email": updated.get("email"),
        "email_status": updated.get("email_status"),
        "phone": updated.get("phone"),
    }


async def enrich_prospect(prospect_id: str, force: bool = False) -> dict[str, Any]:
    if not apollo.configured():
        raise ProviderError(apollo.NAME, "APOLLO_API_KEY is not set.")

    return await asyncio.to_thread(enrich_prospect_sync, prospect_id, force)


def _qualified_without_email(campaign_id: str) -> list[str]:
    icps = supabase.table("icps").select("id").eq("campaign_id", campaign_id).execute().data or []
    icp_ids = [row["id"] for row in icps]

    if not icp_ids:
        return []

    matches = (
        supabase.table("prospect_icp_matches")
        .select("prospect_id, prospects!inner(email, enriched_at)")
        .in_("icp_id", icp_ids)
        .eq("decision", "qualified")
        .is_("prospects.email", "null")
        .execute()
    ).data or []

    seen: list[str] = []

    for row in matches:
        # Do not re-spend credits on people Apollo already could not match.
        if (row.get("prospects") or {}).get("enriched_at"):
            continue
        if row["prospect_id"] not in seen:
            seen.append(row["prospect_id"])

    return seen


async def enrich_campaign(campaign_id: str, limit: int = 100) -> dict[str, Any]:
    if not apollo.configured():
        return {
            "success": True,
            "skipped": True,
            "reason": "Apollo is not configured (APOLLO_API_KEY).",
        }

    prospect_ids = (await asyncio.to_thread(_qualified_without_email, campaign_id))[:limit]
    semaphore = asyncio.Semaphore(ENRICH_CONCURRENCY)

    async def one(prospect_id: str) -> dict[str, Any]:
        async with semaphore:
            try:
                return await enrich_prospect(prospect_id)
            except Exception as exc:
                return {"prospect_id": prospect_id, "error": str(exc)}

    results = await asyncio.gather(*(one(pid) for pid in prospect_ids))

    found = sum(1 for r in results if r.get("email"))

    record_event(
        campaign_id=campaign_id,
        event_type="enrichment_completed",
        status="completed",
        payload={"attempted": len(results), "emails_found": found},
        agent_type="enrichment",
    )

    return {
        "success": True,
        "attempted": len(results),
        "emails_found": found,
        "failed": sum(1 for r in results if r.get("error")),
        "results": results,
    }


# ============================================================
# APOLLO-SOURCED DISCOVERY CANDIDATES
# ============================================================

def _titles_from(icp: dict[str, Any], campaign: dict[str, Any]) -> list[str]:
    titles: list[str] = []
    criteria = icp.get("criteria") if isinstance(icp.get("criteria"), dict) else {}

    for key, value in criteria.items():
        if "title" in key.lower() or "persona" in key.lower() or "role" in key.lower():
            if isinstance(value, list):
                titles.extend(str(v) for v in value if v)
            elif isinstance(value, str) and value.strip():
                titles.extend(part.strip() for part in value.split(",") if part.strip())

    for persona in campaign.get("target_personas") or []:
        if persona:
            titles.append(str(persona))

    deduped: list[str] = []
    for title in titles:
        if title.lower() not in {t.lower() for t in deduped}:
            deduped.append(title)

    return deduped[:10]


def apollo_candidates(company: dict[str, Any], icp: dict[str, Any], campaign: dict[str, Any]) -> list[dict[str, Any]]:
    """Search Apollo for ICP-titled people at the company, then enrich them.

    Returns candidates in the discovery agent's normalized shape plus a
    `contact` block, or [] when Apollo is not configured.
    """

    if not apollo.configured():
        return []

    people = apollo.search_people(
        domain=apollo.domain_from_url(company.get("website")),
        organization_name=company.get("name"),
        titles=_titles_from(icp, campaign),
        locations=[g for g in (campaign.get("geography") or []) if g] or None,
    )

    candidates: list[dict[str, Any]] = []

    for person in people:
        try:
            full = apollo.match_person(apollo_id=person.get("id")) or person
        except ProviderError:
            full = person

        name = full.get("name") or " ".join(
            part for part in (full.get("first_name"), full.get("last_name")) if part
        )

        if not name or not name.strip():
            continue

        contact = apollo.contact_fields(full)

        candidates.append({
            "full_name": name.strip(),
            "current_title": contact.get("current_title"),
            "linkedin_url": contact.get("linkedin_url"),
            "country": contact.get("country"),
            "city": contact.get("city"),
            "functional_area": ", ".join(full.get("departments") or []) or None,
            "areas_of_expertise": [],
            "reasoning": "Matched ICP titles in Apollo's people database.",
            "evidence": {"source": "apollo", "apollo_id": full.get("id")},
            "sources": ["apollo.io"],
            "contact": {
                "email": contact.get("email"),
                "email_status": contact.get("email_status"),
                "phone": contact.get("phone"),
                "apollo_id": full.get("id"),
            },
        })

    return candidates
