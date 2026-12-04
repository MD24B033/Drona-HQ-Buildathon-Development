"""Background job queue, worker and scheduler.

Long agent work (pipelines take minutes) and webhook-triggered work
(inbound replies must be acknowledged within seconds) is enqueued in the
`jobs` table and executed here, off the request path.

The worker and scheduler run inside the API process by default
(WORKER_ENABLED=true), so a single Railway service is enough. Jobs are
claimed with `claim_next_job()` (FOR UPDATE SKIP LOCKED), so running
several replicas is safe.

Job kinds:
    pipeline        {campaign_id, stages, icp_id, send_outreach}
    inbound_reply   {conversation_id, content, channel_message_id}
    followup_send   {plan_id}
    enrichment      {campaign_id} or {prospect_id}
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from core import config
from db.supabase_client import supabase

logger = logging.getLogger("drona.jobs")

JOB_KINDS = {"pipeline", "inbound_reply", "followup_send", "enrichment"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value if value is not None else {}, default=str))


# ============================================================
# QUEUE API
# ============================================================

def enqueue(
    kind: str,
    payload: dict[str, Any],
    *,
    campaign_id: str | None = None,
    profile_id: str | None = None,
    run_after: datetime | None = None,
    max_attempts: int = 3,
) -> dict[str, Any]:
    if kind not in JOB_KINDS:
        raise ValueError(f"Unknown job kind: {kind}")

    response = supabase.table("jobs").insert({
        "kind": kind,
        "payload": _jsonable(payload),
        "campaign_id": campaign_id,
        "profile_id": profile_id,
        "run_after": (run_after or _now()).isoformat(),
        "max_attempts": max_attempts,
    }).execute()

    if not response.data:
        raise RuntimeError("Failed to enqueue job")

    return response.data[0]


def _claim() -> dict[str, Any] | None:
    response = supabase.rpc("claim_next_job", {"stale_after_seconds": 900}).execute()
    rows = response.data or []
    return rows[0] if rows else None


def _finish(job_id: str, result: Any) -> None:
    supabase.table("jobs").update({
        "status": "completed",
        "result": _jsonable(result),
        "error": None,
        "finished_at": _now().isoformat(),
        "locked_at": None,
    }).eq("id", job_id).execute()


def _fail(job: dict[str, Any], error: str) -> None:
    attempts = int(job.get("attempts") or 1)
    retry = attempts < int(job.get("max_attempts") or 3)

    fields: dict[str, Any] = {
        "error": error[-4000:],
        "locked_at": None,
    }

    if retry:
        # Exponential backoff: 30s, 2m, 8m, ...
        fields["status"] = "queued"
        fields["run_after"] = (_now() + timedelta(seconds=30 * 4 ** (attempts - 1))).isoformat()
    else:
        fields["status"] = "failed"
        fields["finished_at"] = _now().isoformat()

    supabase.table("jobs").update(fields).eq("id", job["id"]).execute()


# ============================================================
# HANDLERS
# ============================================================

async def _pipeline(job: dict[str, Any]) -> Any:
    from agents.orchestrator import run_pipeline

    payload = job["payload"]

    return await run_pipeline(
        campaign_id=payload["campaign_id"],
        stages=payload.get("stages"),
        icp_id=payload.get("icp_id"),
        send_outreach=bool(payload.get("send_outreach")),
    )


async def _inbound_reply(job: dict[str, Any]) -> Any:
    from agents.registry import build_agent
    from core.runs import track_run

    payload = job["payload"]
    conversation = (
        supabase.table("conversations").select("id, campaign_id, prospect_id")
        .eq("id", payload["conversation_id"]).maybe_single().execute()
    )

    if not conversation or not conversation.data:
        raise ValueError("Conversation not found")

    campaign_id = conversation.data["campaign_id"]
    agent = build_agent(campaign_id, "conversation")

    async with track_run(
        agent_type="conversation",
        campaign_id=campaign_id,
        prospect_id=conversation.data["prospect_id"],
        payload={**payload, "source": "webhook"},
        model=agent.model,
    ) as run:
        result = await agent.handle_reply(
            conversation_id=payload["conversation_id"],
            content=payload["content"],
            channel_message_id=payload.get("channel_message_id"),
        )
        run["output"] = result

    return {k: result.get(k) for k in ("conversation_id", "analysis", "reply_sent")}


async def _followup_send(job: dict[str, Any]) -> Any:
    from agents.followup_agent.sender import send_due_followup
    from core.runs import track_run

    plan_id = job["payload"]["plan_id"]

    async with track_run(
        agent_type="followup",
        campaign_id=job.get("campaign_id"),
        payload={"plan_id": plan_id, "action": "send"},
    ) as run:
        result = await send_due_followup(plan_id)
        run["output"] = result

    return {k: v for k, v in result.items() if k not in {"next_plan", "message"}}


async def _enrichment(job: dict[str, Any]) -> Any:
    from agents.enrichment import enrich_campaign, enrich_prospect

    payload = job["payload"]

    if payload.get("prospect_id"):
        return await enrich_prospect(payload["prospect_id"], force=bool(payload.get("force")))

    return await enrich_campaign(payload["campaign_id"])


HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
    "pipeline": _pipeline,
    "inbound_reply": _inbound_reply,
    "followup_send": _followup_send,
    "enrichment": _enrichment,
}


async def run_job(job: dict[str, Any]) -> None:
    handler = HANDLERS.get(job["kind"])

    if not handler:
        await asyncio.to_thread(_fail, {**job, "max_attempts": 0}, f"No handler for {job['kind']}")
        return

    try:
        result = await handler(job)
        await asyncio.to_thread(_finish, job["id"], result)

    except Exception as exc:
        logger.exception("Job %s (%s) failed", job["id"], job["kind"])

        # Permanent errors (missing rows, disabled agents) are not retried.
        permanent = isinstance(exc, (ValueError, PermissionError))
        failed_job = {**job, "max_attempts": 0} if permanent else job

        await asyncio.to_thread(
            _fail,
            failed_job,
            f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}",
        )


# ============================================================
# LOOPS
# ============================================================

async def worker_loop(stop: asyncio.Event) -> None:
    logger.info("Job worker started")

    while not stop.is_set():
        try:
            job = await asyncio.to_thread(_claim)
        except Exception as exc:
            logger.warning("Job claim failed (has the migration run?): %s", exc)
            job = None
            await _sleep(stop, 30)
            continue

        if not job:
            await _sleep(stop, config.WORKER_POLL_SECONDS)
            continue

        await run_job(job)


async def scheduler_loop(stop: asyncio.Event) -> None:
    """Turn due follow-up plans into followup_send jobs."""

    from agents.followup_agent.sender import claim_due_plans

    logger.info("Follow-up scheduler started")

    while not stop.is_set():
        try:
            plans = await asyncio.to_thread(claim_due_plans)

            for plan in plans:
                await asyncio.to_thread(
                    enqueue,
                    "followup_send",
                    {"plan_id": plan["id"]},
                    campaign_id=plan["campaign_id"],
                    max_attempts=2,
                )

            if plans:
                logger.info("Scheduled %d follow-up(s)", len(plans))

        except Exception as exc:
            logger.warning("Scheduler tick failed: %s", exc)

        await _sleep(stop, config.SCHEDULER_INTERVAL_SECONDS)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


def start_background(stop: asyncio.Event) -> list[asyncio.Task]:
    if not config.WORKER_ENABLED:
        return []

    tasks = [
        asyncio.create_task(worker_loop(stop), name=f"job-worker-{i}")
        for i in range(max(1, config.WORKER_CONCURRENCY))
    ]
    tasks.append(asyncio.create_task(scheduler_loop(stop), name="followup-scheduler"))

    return tasks
