"""Jobs, integrations, suppression list, enrichment and send settings.

    POST   /jobs/pipeline                    enqueue a pipeline run (returns at once)
    GET    /jobs                ?campaign_id= recent jobs
    GET    /jobs/{id}
    POST   /jobs/{id}/cancel

    GET    /integrations                     which providers are live (no secrets)

    GET    /suppression         ?search=
    POST   /suppression
    DELETE /suppression/{id}

    POST   /prospects/{id}/enrich            Apollo lookup for one prospect
    POST   /campaigns/{id}/enrich            enqueue enrichment for a campaign

    GET    /campaigns/{id}/send-settings     effective sending rules
    PUT    /campaigns/{id}/send-settings
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from agents.orchestrator import STAGES
from core import channels, compliance, config, jobs
from core.auth import get_current_profile, require_campaign, require_icp
from core.providers import ProviderError, apollo
from db.supabase_client import supabase

router = APIRouter(tags=["automation"])


# ============================================================
# JOBS
# ============================================================

class PipelineJobRequest(BaseModel):
    campaign_id: str
    stages: list[str] | None = None
    icp_id: str | None = None
    send_outreach: bool = False


@router.post("/jobs/pipeline", status_code=202)
async def enqueue_pipeline(
    body: PipelineJobRequest,
    profile: dict[str, Any] = Depends(get_current_profile),
):
    require_campaign(body.campaign_id, profile["id"])

    unknown = [s for s in (body.stages or []) if s not in STAGES]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown pipeline stages: {unknown}")

    if body.icp_id:
        require_icp(body.icp_id, profile["id"])

    job = jobs.enqueue(
        "pipeline",
        body.model_dump(),
        campaign_id=body.campaign_id,
        profile_id=profile["id"],
        max_attempts=1,
    )

    return {"job": job, "worker_enabled": config.WORKER_ENABLED}


JOB_COLUMNS = (
    "id, kind, status, campaign_id, payload, error, attempts, max_attempts, "
    "run_after, started_at, finished_at, created_at"
)


@router.get("/jobs")
async def list_jobs(
    campaign_id: str = Query(...),
    limit: int = Query(default=30, le=200),
    profile: dict[str, Any] = Depends(get_current_profile),
):
    require_campaign(campaign_id, profile["id"])

    response = (
        supabase.table("jobs").select(JOB_COLUMNS)
        .eq("campaign_id", campaign_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )

    return {"jobs": response.data or []}


def _owned_job(job_id: str, profile_id: str) -> dict[str, Any]:
    response = (
        supabase.table("jobs").select("*, campaigns!inner(profile_id)")
        .eq("id", job_id).eq("campaigns.profile_id", profile_id)
        .maybe_single().execute()
    )

    if not response or not response.data:
        raise HTTPException(status_code=404, detail="Job not found.")

    job = response.data
    job.pop("campaigns", None)

    return job


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, profile: dict[str, Any] = Depends(get_current_profile)):
    return {"job": _owned_job(job_id, profile["id"])}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, profile: dict[str, Any] = Depends(get_current_profile)):
    job = _owned_job(job_id, profile["id"])

    if job["status"] != "queued":
        raise HTTPException(status_code=409, detail=f"Job is {job['status']}; only queued jobs can be cancelled.")

    supabase.table("jobs").update({"status": "cancelled"}).eq("id", job_id).eq("status", "queued").execute()

    return {"job": {**job, "status": "cancelled"}}


# ============================================================
# INTEGRATIONS
# ============================================================

def _webhook(path: str) -> str:
    return f"{config.PUBLIC_API_URL}{path}"


@router.get("/integrations")
async def integrations(profile: dict[str, Any] = Depends(get_current_profile)):
    """Configuration status of every provider. Never returns secrets."""

    from core.providers import resend, twilio, unipile

    def missing(pairs: dict[str, str]) -> list[str]:
        return [name for name, value in pairs.items() if not value]

    providers = [
        {
            "id": "resend", "name": "Resend", "channels": ["email"],
            "configured": resend.configured(),
            "missing": missing({
                "RESEND_API_KEY": config.RESEND_API_KEY, "EMAIL_FROM": config.EMAIL_FROM,
            }),
            "recommended_missing": missing({
                "RESEND_WEBHOOK_SECRET": config.RESEND_WEBHOOK_SECRET,
                "EMAIL_REPLY_DOMAIN": config.EMAIL_REPLY_DOMAIN,
                "COMPANY_POSTAL_ADDRESS": config.COMPANY_POSTAL_ADDRESS,
            }),
            "webhooks": [_webhook("/webhooks/resend")],
            "docs": "https://resend.com/docs",
        },
        {
            "id": "twilio", "name": "Twilio", "channels": ["sms", "voice"],
            "configured": twilio.configured(),
            "missing": missing({
                "TWILIO_ACCOUNT_SID": config.TWILIO_ACCOUNT_SID,
                "TWILIO_AUTH_TOKEN": config.TWILIO_AUTH_TOKEN,
                "TWILIO_FROM_NUMBER or TWILIO_MESSAGING_SERVICE_SID":
                    config.TWILIO_FROM_NUMBER or config.TWILIO_MESSAGING_SERVICE_SID,
            }),
            "recommended_missing": [],
            "webhooks": [_webhook("/webhooks/twilio/sms"), _webhook("/webhooks/twilio/status")],
            "docs": "https://www.twilio.com/docs/messaging",
        },
        {
            "id": "unipile", "name": "Unipile (LinkedIn)", "channels": ["linkedin"],
            "configured": unipile.configured(),
            "missing": missing({
                "UNIPILE_DSN": config.UNIPILE_DSN, "UNIPILE_API_KEY": config.UNIPILE_API_KEY,
                "UNIPILE_ACCOUNT_ID": config.UNIPILE_ACCOUNT_ID,
            }),
            "recommended_missing": missing({"UNIPILE_WEBHOOK_SECRET": config.UNIPILE_WEBHOOK_SECRET}),
            "webhooks": [_webhook("/webhooks/unipile")],
            "docs": "https://developer.unipile.com",
        },
        {
            "id": "apollo", "name": "Apollo", "channels": [],
            "configured": apollo.configured(),
            "missing": missing({"APOLLO_API_KEY": config.APOLLO_API_KEY}),
            "recommended_missing": [],
            "webhooks": [],
            "docs": "https://docs.apollo.io",
        },
    ]

    channel_status = {
        channel: channels.channel_mode(channel)
        for channel in sorted(channels.SUPPORTED_CHANNELS)
    }

    return {
        "providers": providers,
        "channels": channel_status,
        "simulation": channels.simulation_enabled(),
        "worker_enabled": config.WORKER_ENABLED,
        "enforce_send_window": config.ENFORCE_SEND_WINDOW,
        "public_api_url": config.PUBLIC_API_URL,
    }


# ============================================================
# SUPPRESSION LIST
# ============================================================

class SuppressionCreate(BaseModel):
    channel: Literal["email", "sms", "voice", "linkedin", "all"] = "email"
    value: str = Field(min_length=3)
    reason: str = "manual"


@router.get("/suppression")
async def list_suppression(
    search: str | None = Query(default=None),
    limit: int = Query(default=200, le=1000),
    profile: dict[str, Any] = Depends(get_current_profile),
):
    query = (
        supabase.table("suppression_list").select("*")
        .eq("profile_id", profile["id"])
        .order("created_at", desc=True)
        .limit(limit)
    )

    if search:
        query = query.ilike("value", f"%{search.strip()}%")

    return {"entries": query.execute().data or []}


@router.post("/suppression", status_code=201)
async def add_suppression(
    body: SuppressionCreate,
    profile: dict[str, Any] = Depends(get_current_profile),
):
    normalizer = {
        "email": compliance.normalize_email,
        "sms": compliance.normalize_phone,
        "voice": compliance.normalize_phone,
        "linkedin": compliance.normalize_linkedin,
    }.get(body.channel)

    value = normalizer(body.value) if normalizer else body.value.strip().lower()

    if not value:
        raise HTTPException(
            status_code=400,
            detail=f"Not a valid {body.channel} value. Phones need a +country code.",
        )

    compliance.suppress(profile["id"], body.channel, value, body.reason, source="manual")

    return {"entry": {"channel": body.channel, "value": value, "reason": body.reason}}


@router.delete("/suppression/{entry_id}", status_code=204)
async def remove_suppression(entry_id: str, profile: dict[str, Any] = Depends(get_current_profile)):
    supabase.table("suppression_list").delete().eq("id", entry_id).eq("profile_id", profile["id"]).execute()


# ============================================================
# ENRICHMENT
# ============================================================

def _require_prospect_access(prospect_id: str, profile_id: str) -> None:
    """A prospect is reachable if any of the caller's campaigns targets its company."""

    prospect = (
        supabase.table("prospects").select("company_id").eq("id", prospect_id).maybe_single().execute()
    )

    if not prospect or not prospect.data:
        raise HTTPException(status_code=404, detail="Prospect not found.")

    owned = (
        supabase.table("campaign_companies")
        .select("campaign_id, campaigns!inner(profile_id)")
        .eq("company_id", prospect.data["company_id"])
        .eq("campaigns.profile_id", profile_id)
        .limit(1)
        .execute()
    )

    if not owned.data:
        raise HTTPException(status_code=404, detail="Prospect not found.")


@router.post("/prospects/{prospect_id}/enrich")
async def enrich_one(
    prospect_id: str,
    force: bool = Query(default=False),
    profile: dict[str, Any] = Depends(get_current_profile),
):
    _require_prospect_access(prospect_id, profile["id"])

    from agents.enrichment import enrich_prospect

    try:
        return await enrich_prospect(prospect_id, force=force)
    except ProviderError as exc:
        status = 400 if exc.status is None else (429 if exc.status == 429 else 502)
        raise HTTPException(status_code=status, detail=str(exc))


@router.post("/campaigns/{campaign_id}/enrich", status_code=202)
async def enrich_campaign_job(campaign_id: str, profile: dict[str, Any] = Depends(get_current_profile)):
    require_campaign(campaign_id, profile["id"])

    if not apollo.configured():
        raise HTTPException(status_code=400, detail="Apollo is not configured (APOLLO_API_KEY).")

    job = jobs.enqueue(
        "enrichment", {"campaign_id": campaign_id},
        campaign_id=campaign_id, profile_id=profile["id"], max_attempts=1,
    )

    return {"job": job}


# ============================================================
# SEND SETTINGS
# ============================================================

class SendSettings(BaseModel):
    timezone: str | None = None
    window_start_hour: int | None = Field(default=None, ge=0, le=23)
    window_end_hour: int | None = Field(default=None, ge=1, le=24)
    send_days: list[int] | None = None
    daily_caps: dict[str, int] | None = None
    from_name: str | None = None
    from_email: str | None = None
    auto_send_followups: bool | None = None


@router.get("/campaigns/{campaign_id}/send-settings")
async def get_send_settings(campaign_id: str, profile: dict[str, Any] = Depends(get_current_profile)):
    campaign = require_campaign(campaign_id, profile["id"])
    settings = compliance.send_settings(campaign)
    opens = compliance.next_window_start(settings)

    usage = await asyncio.gather(*(
        asyncio.to_thread(compliance.sent_today, campaign_id, channel, settings)
        for channel in settings["daily_caps"]
    ))

    return {
        "settings": settings,
        "stored": campaign.get("send_settings") or {},
        "in_window": opens is None,
        "next_window_opens": opens.isoformat() if opens else None,
        "sent_today": dict(zip(settings["daily_caps"].keys(), usage)),
    }


@router.put("/campaigns/{campaign_id}/send-settings")
async def put_send_settings(
    campaign_id: str,
    body: SendSettings,
    profile: dict[str, Any] = Depends(get_current_profile),
):
    campaign = require_campaign(campaign_id, profile["id"])

    stored = dict(campaign.get("send_settings") or {})
    stored.update(body.model_dump(exclude_none=True))

    if body.timezone:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(body.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(status_code=400, detail=f"Unknown timezone: {body.timezone}")

    if body.send_days and any(day not in range(1, 8) for day in body.send_days):
        raise HTTPException(status_code=400, detail="send_days are ISO weekdays 1 (Mon) to 7 (Sun).")

    if body.from_email and not compliance.normalize_email(body.from_email):
        raise HTTPException(status_code=400, detail="from_email is not a valid address.")

    start = stored.get("window_start_hour", config.DEFAULT_WINDOW_START_HOUR)
    end = stored.get("window_end_hour", config.DEFAULT_WINDOW_END_HOUR)

    if start >= end:
        raise HTTPException(status_code=400, detail="window_start_hour must be before window_end_hour.")

    supabase.table("campaigns").update({"send_settings": stored}).eq("id", campaign_id).execute()

    return await get_send_settings(campaign_id, profile)
