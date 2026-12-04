"""Executes due follow-up plans.

The Follow-up Agent decides *whether* and *when* to touch a prospect
again. This module does the touch: when a plan's `next_action_at` has
passed, it drafts the follow-up from the full thread, sends it through
the same compliance-checked channel layer as first touches, and asks the
Follow-up Agent to plan the step after.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from agents.conversation_agent.agent import ConversationAgent, recipient_for
from agents.followup_agent.agent import FollowupAgent
from core.channels import SendBlocked, send_message
from core.config import model_for
from core.gemini import generate_json
from core.runs import record_event
from db.supabase_client import supabase
from rag.retrieval import format_knowledge_context, retrieve_knowledge


DRAFT_PROMPT = """
You are writing follow-up #{step} of at most {max_steps} in a B2B outreach
sequence. The prospect has not replied to the earlier messages.

Write a short, human follow-up for the {channel} channel that:
- adds one NEW, specific reason to reply (an insight, proof point or
  question grounded in the research or knowledge below) - never "just
  bumping this" or "circling back"
- does not repeat earlier messages
- keeps to {length}
- ends with a single low-friction question
- uses ONLY supplied facts; never invent customers, numbers or claims

Return JSON only: {{"subject": "", "message": ""}}
Leave subject empty unless the channel is email.

CAMPAIGN:
{campaign}

PROSPECT:
{prospect}

RESEARCH:
{research}

THREAD SO FAR (oldest first):
{thread}

FOLLOW-UP PLAN REASONING:
{reasoning}

RELEVANT KNOWLEDGE:
{knowledge}
"""

LENGTHS = {
    "email": "60-110 words",
    "linkedin": "under 400 characters",
    "sms": "under 300 characters",
    "voice": "a 20-second spoken voicemail script",
}


class FollowupSender:

    agent_type = "followup"

    def __init__(self) -> None:
        self.model = model_for("followup")
        self.conversation = ConversationAgent()

    async def send_due(self, plan_id: str) -> dict[str, Any]:

        plan = await asyncio.to_thread(self._get_plan, plan_id)

        if not plan or plan.get("status") != "active":
            return {"success": False, "skipped": True, "reason": "Plan is not active."}

        campaign_id = plan["campaign_id"]
        prospect_id = plan["prospect_id"]

        campaign = await asyncio.to_thread(self.conversation._get_campaign, campaign_id)
        prospect = await asyncio.to_thread(self.conversation._get_prospect, prospect_id)

        if campaign.get("status") in {"paused", "archived", "completed"}:
            await asyncio.to_thread(self._release, plan_id, None)
            return {"success": False, "skipped": True, "reason": "Campaign is not active."}

        channel = plan.get("next_channel") or "email"

        conversation = await asyncio.to_thread(
            self._conversation_for, plan, prospect_id, campaign_id, channel,
        )

        if conversation.get("status") in {"closed", "escalated"}:
            await asyncio.to_thread(
                self._update_plan, plan_id,
                {"status": "stopped", "stop_reason": f"conversation_{conversation['status']}",
                 "next_action_at": None, "locked_until": None},
            )
            return {"success": False, "skipped": True, "reason": f"Conversation is {conversation['status']}."}

        context = await asyncio.to_thread(self.conversation._load_context, conversation)
        messages = context["messages"]

        if messages and messages[-1].get("direction") == "inbound":
            # The prospect replied; the conversation agent owns the thread now.
            await asyncio.to_thread(
                self._update_plan, plan_id,
                {"status": "paused", "stop_reason": "prospect_replied",
                 "next_action_at": None, "locked_until": None},
            )
            return {"success": False, "skipped": True, "reason": "Prospect has replied."}

        step = int(plan.get("current_step") or 1) + 1
        max_steps = int(plan.get("max_steps") or 3)

        rag_chunks = await retrieve_knowledge(
            campaign_id=campaign_id,
            query=f"{campaign.get('objective', '')} follow-up for {prospect.get('current_title', '')}",
        )

        draft = await generate_json(
            model=self.model,
            prompt=DRAFT_PROMPT.format(
                step=step,
                max_steps=max_steps,
                channel=channel,
                length=LENGTHS.get(channel, "under 120 words"),
                campaign=_dump(campaign),
                prospect=_dump(prospect),
                research=_dump(context.get("research")),
                thread=_dump([
                    {"direction": m.get("direction"), "content": m.get("content"),
                     "at": m.get("created_at")}
                    for m in messages
                ]),
                reasoning=plan.get("reasoning") or "",
                knowledge=format_knowledge_context(rag_chunks),
            ),
        )

        message_text = str(draft.get("message") or "").strip()

        if not message_text:
            raise RuntimeError("The model returned an empty follow-up.")

        subject = str(draft.get("subject") or "").strip() or self.conversation._reply_subject(messages)

        try:
            receipt = await asyncio.to_thread(
                lambda: send_message(
                    channel,
                    recipient_for(prospect),
                    subject,
                    message_text,
                    campaign=campaign,
                    conversation_id=conversation["id"],
                    first_touch=not messages,
                )
            )

        except SendBlocked as blocked:
            if blocked.code in {"outside_window", "daily_cap"} and blocked.retry_at:
                await asyncio.to_thread(
                    self._update_plan, plan_id,
                    {"next_action_at": blocked.retry_at.isoformat(), "locked_until": None},
                )
            else:
                await asyncio.to_thread(
                    self._update_plan, plan_id,
                    {"status": "stopped", "stop_reason": blocked.code,
                     "next_action_at": None, "locked_until": None},
                )

            await asyncio.to_thread(
                record_event, campaign_id, "message_blocked", "skipped",
                {"reason": blocked.reason, "code": blocked.code, "plan_id": plan_id},
                prospect_id, self.agent_type, channel,
            )

            return {"success": False, "skipped": True, "reason": blocked.reason, "code": blocked.code}

        message = await asyncio.to_thread(
            self.conversation._record_message,
            conversation["id"], "outbound", "agent", message_text,
            receipt.get("channel_message_id"),
            {"subject": subject or None, "followup_step": step,
             "simulated": receipt.get("simulated", False), "agent": self.agent_type},
            receipt,
        )

        await asyncio.to_thread(self.conversation._cache_receipt, prospect, receipt)

        await asyncio.to_thread(
            record_event, campaign_id, "message_sent", "completed",
            {"conversation_id": conversation["id"], "message_id": message["id"],
             "followup_step": step, "simulated": receipt.get("simulated", False)},
            prospect_id, self.agent_type, channel,
        )

        # Plan the next touch from the updated thread. The step counter is
        # enforced here so the model cannot reset the sequence.
        next_plan = await FollowupAgent().run(
            prospect_id=prospect_id,
            campaign_id=campaign_id,
            conversation_id=conversation["id"],
        )

        fields: dict[str, Any] = {
            "current_step": step,
            "last_sent_at": datetime.now(timezone.utc).isoformat(),
            "locked_until": None,
        }

        if step >= max_steps:
            fields.update({"status": "completed", "next_action_at": None,
                           "stop_reason": "sequence_complete"})

        await asyncio.to_thread(self._update_plan, plan_id, fields)

        return {
            "success": True,
            "plan_id": plan_id,
            "prospect_id": prospect_id,
            "campaign_id": campaign_id,
            "channel": channel,
            "step": step,
            "simulated": receipt.get("simulated", False),
            "message": message,
            "next_plan": next_plan,
        }

    # --------------------------------------------------------

    def _get_plan(self, plan_id: str) -> dict[str, Any] | None:
        response = (
            supabase.table("followup_plans").select("*")
            .eq("id", plan_id).maybe_single().execute()
        )
        return response.data if response else None

    def _update_plan(self, plan_id: str, fields: dict[str, Any]) -> None:
        supabase.table("followup_plans").update(fields).eq("id", plan_id).execute()

    def _release(self, plan_id: str, retry_at: datetime | None) -> None:
        fields: dict[str, Any] = {"locked_until": None}
        if retry_at:
            fields["next_action_at"] = retry_at.isoformat()
        self._update_plan(plan_id, fields)

    def _conversation_for(
        self,
        plan: dict[str, Any],
        prospect_id: str,
        campaign_id: str,
        channel: str,
    ) -> dict[str, Any]:

        if plan.get("conversation_id"):
            response = (
                supabase.table("conversations").select("*")
                .eq("id", plan["conversation_id"]).maybe_single().execute()
            )
            if response and response.data and response.data.get("channel") == channel:
                return response.data

        return self.conversation._get_or_create_conversation(prospect_id, campaign_id, channel)


def claim_due_plans(limit: int = 25) -> list[dict[str, Any]]:
    """Lock due plans for 15 minutes so no two workers send the same touch."""

    now = datetime.now(timezone.utc)

    due = (
        supabase.table("followup_plans")
        .select("id, campaign_id, prospect_id, locked_until, campaigns!inner(send_settings)")
        .eq("status", "active")
        .lte("next_action_at", now.isoformat())
        .order("next_action_at")
        .limit(limit)
        .execute()
    ).data or []

    claimed: list[dict[str, Any]] = []
    lock = (now + timedelta(minutes=15)).isoformat()

    for plan in due:
        settings = (plan.get("campaigns") or {}).get("send_settings") or {}

        if settings.get("auto_send_followups") is False:
            continue

        locked = plan.get("locked_until")

        if locked and parse_ts(locked) > now:
            continue

        # Conditional update: only one worker wins the lock.
        query = supabase.table("followup_plans").update({"locked_until": lock}).eq("id", plan["id"])

        if locked:
            query = query.eq("locked_until", locked)
        else:
            query = query.is_("locked_until", "null")

        if query.execute().data:
            claimed.append(plan)

    return claimed


def parse_ts(value: str) -> datetime:
    """Parse a Postgres timestamptz string (any fraction length, Z or offset)."""

    text = value.replace("Z", "+00:00")
    head, sep, tail = text.partition(".")

    if sep:
        digits = "".join(ch for ch in tail if ch.isdigit())
        zone = tail[len(digits):]
        text = f"{head}.{digits[:6].ljust(6, '0')}{zone}"

    parsed = datetime.fromisoformat(text)

    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, default=str)


async def send_due_followup(plan_id: str) -> dict[str, Any]:
    return await FollowupSender().send_due(plan_id)
