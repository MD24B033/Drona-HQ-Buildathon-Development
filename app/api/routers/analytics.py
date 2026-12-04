"""Campaign analytics: the outreach funnel, per-channel performance and a
daily time series.

    GET /analytics/campaigns/{id}   ?days=30
    GET /analytics/overview                    all of the caller's campaigns

Computed in Python from a handful of queries; fine into the tens of
thousands of messages per campaign. Move to a SQL view beyond that.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query

from core.auth import get_current_profile, require_campaign
from db.supabase_client import supabase

router = APIRouter(prefix="/analytics", tags=["analytics"])

MAX_ROWS = 20000
POSITIVE_INTENTS = {"interested", "meeting_request", "referral"}


def _all(query) -> list[dict[str, Any]]:
    return query.range(0, MAX_ROWS - 1).execute().data or []


def _rate(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def campaign_analytics(campaign_id: str, days: int = 30) -> dict[str, Any]:
    icp_ids = [row["id"] for row in _all(supabase.table("icps").select("id").eq("campaign_id", campaign_id))]

    matches = _all(
        supabase.table("prospect_icp_matches")
        .select("prospect_id, decision, prospects(email, phone)")
        .in_("icp_id", icp_ids or ["00000000-0000-0000-0000-000000000000"])
    )

    conversations = _all(
        supabase.table("conversations")
        .select("id, prospect_id, channel, status, intent, next_action")
        .eq("campaign_id", campaign_id)
    )

    conversation_ids = [c["id"] for c in conversations]
    channel_of = {c["id"]: c["channel"] for c in conversations}

    messages: list[dict[str, Any]] = []
    for start in range(0, len(conversation_ids), 200):
        messages += _all(
            supabase.table("conversation_messages")
            .select("id, conversation_id, direction, delivery_status, metadata, created_at")
            .in_("conversation_id", conversation_ids[start:start + 200])
        )

    events = _all(
        supabase.table("message_events")
        .select("message_id, event_type, channel, prospect_id")
        .eq("campaign_id", campaign_id)
    )

    # ---------------- funnel ----------------

    discovered = {m["prospect_id"] for m in matches}
    qualified = {m["prospect_id"] for m in matches if m.get("decision") == "qualified"}
    reachable = {
        m["prospect_id"] for m in matches
        if m.get("decision") == "qualified" and ((m.get("prospects") or {}).get("email") or (m.get("prospects") or {}).get("phone"))
    }

    outbound = [m for m in messages if m["direction"] == "outbound"]
    live_outbound = [m for m in outbound if not (m.get("metadata") or {}).get("simulated")]
    inbound = [m for m in messages if m["direction"] == "inbound"]

    events_by_type: dict[str, set[str]] = defaultdict(set)
    for event in events:
        key = event.get("message_id") or event.get("prospect_id")
        if key:
            events_by_type[event["event_type"]].add(key)

    outbound_conversations = {m["conversation_id"] for m in outbound}
    contacted = {c["prospect_id"] for c in conversations if c["id"] in outbound_conversations}
    replied_conversations = {m["conversation_id"] for m in inbound}
    replied = {c["prospect_id"] for c in conversations if c["id"] in replied_conversations}
    positive = {c["prospect_id"] for c in conversations if c.get("intent") in POSITIVE_INTENTS}
    meetings = {
        c["prospect_id"] for c in conversations
        if c.get("intent") == "meeting_request" or c.get("next_action") == "book_meeting"
    }
    unsubscribed = {c["prospect_id"] for c in conversations if c.get("intent") == "unsubscribe"} | {
        e["prospect_id"] for e in events if e["event_type"] == "unsubscribed" and e.get("prospect_id")
    }

    delivered = len(events_by_type["delivered"])
    opened = len(events_by_type["opened"])
    clicked = len(events_by_type["clicked"])
    bounced = len(events_by_type["bounced"])

    funnel = [
        {"stage": "discovered", "count": len(discovered)},
        {"stage": "qualified", "count": len(qualified)},
        {"stage": "reachable", "count": len(reachable)},
        {"stage": "contacted", "count": len(contacted)},
        {"stage": "replied", "count": len(replied)},
        {"stage": "positive", "count": len(positive)},
        {"stage": "meetings", "count": len(meetings)},
    ]

    totals = {
        "messages_sent": len(outbound),
        "messages_live": len(live_outbound),
        "messages_simulated": len(outbound) - len(live_outbound),
        "delivered": delivered,
        "opened": opened,
        "clicked": clicked,
        "bounced": bounced,
        "complained": len(events_by_type["complained"]),
        "replies": len(inbound),
        "unsubscribed": len(unsubscribed),
        "escalated": sum(1 for c in conversations if c.get("status") == "escalated"),
    }

    rates = {
        "reply_rate": _rate(len(replied), len(contacted)),
        "positive_rate": _rate(len(positive), len(contacted)),
        "meeting_rate": _rate(len(meetings), len(contacted)),
        "delivery_rate": _rate(delivered, len(live_outbound)),
        "open_rate": _rate(opened, delivered),
        "click_rate": _rate(clicked, delivered),
        "bounce_rate": _rate(bounced, len(live_outbound)),
        "qualification_rate": _rate(len(qualified), len(discovered)),
    }

    # ---------------- per channel ----------------

    by_channel: dict[str, dict[str, int]] = defaultdict(lambda: Counter())
    for m in outbound:
        by_channel[channel_of.get(m["conversation_id"], "unknown")]["sent"] += 1
    for c in conversations:
        if c["id"] in replied_conversations:
            by_channel[c["channel"]]["replied"] += 1
        if c.get("intent") in POSITIVE_INTENTS:
            by_channel[c["channel"]]["positive"] += 1
        by_channel[c["channel"]]["conversations"] += 1

    channels = [
        {
            "channel": channel,
            "sent": counts["sent"],
            "conversations": counts["conversations"],
            "replied": counts["replied"],
            "positive": counts["positive"],
            "reply_rate": _rate(counts["replied"], counts["conversations"]),
        }
        for channel, counts in sorted(by_channel.items())
    ]

    # ---------------- daily series ----------------

    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    series = {(first + timedelta(days=i)).isoformat(): {"sent": 0, "replies": 0} for i in range(days)}

    for m in messages:
        day = str(m.get("created_at") or "")[:10]
        if day in series:
            series[day]["sent" if m["direction"] == "outbound" else "replies"] += 1

    intents = Counter(c.get("intent") for c in conversations if c.get("intent"))

    return {
        "campaign_id": campaign_id,
        "funnel": funnel,
        "totals": totals,
        "rates": rates,
        "channels": channels,
        "intents": dict(intents),
        "daily": [{"date": d, **v} for d, v in series.items()],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/campaigns/{campaign_id}")
async def get_campaign_analytics(
    campaign_id: str,
    days: int = Query(default=30, ge=7, le=180),
    profile: dict[str, Any] = Depends(get_current_profile),
):
    require_campaign(campaign_id, profile["id"])

    return await asyncio.to_thread(campaign_analytics, campaign_id, days)


@router.get("/overview")
async def overview(profile: dict[str, Any] = Depends(get_current_profile)):
    campaigns = (
        supabase.table("campaigns").select("id, objective").eq("profile_id", profile["id"]).execute()
    ).data or []

    results = await asyncio.gather(*(
        asyncio.to_thread(campaign_analytics, c["id"], 30) for c in campaigns
    ))

    rows = []
    totals: Counter = Counter()

    for campaign, data in zip(campaigns, results):
        funnel = {f["stage"]: f["count"] for f in data["funnel"]}
        rows.append({
            "campaign_id": campaign["id"],
            "objective": campaign["objective"],
            **funnel,
            "reply_rate": data["rates"]["reply_rate"],
            "messages_sent": data["totals"]["messages_sent"],
        })
        totals.update(funnel)
        totals["messages_sent"] += data["totals"]["messages_sent"]

    return {
        "campaigns": rows,
        "totals": dict(totals),
        "reply_rate": _rate(totals["replied"], totals["contacted"]),
        "meeting_rate": _rate(totals["meetings"], totals["contacted"]),
    }
