"""Provider webhooks and the public unsubscribe page.

None of these routes use Supabase auth; each verifies its provider's
signature (or a shared token) instead. Webhooks acknowledge fast and
hand real work (running the conversation agent) to the job queue.

    POST /webhooks/resend          delivery events + inbound email (Svix-signed)
    POST /webhooks/twilio/sms      inbound SMS               (X-Twilio-Signature)
    POST /webhooks/twilio/status   SMS / call status         (X-Twilio-Signature)
    POST /webhooks/unipile         LinkedIn messages         (X-Webhook-Secret)
    POST /webhooks/apollo/phone    async phone reveals       (?token=)
    GET  /unsubscribe/{token}      confirmation page
    POST /unsubscribe/{token}      unsubscribe (RFC 8058 one-click)
"""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from core import compliance, config, jobs
from core.providers import resend, twilio
from db.supabase_client import supabase

logger = logging.getLogger("drona.webhooks")

router = APIRouter(tags=["webhooks"])

REPLY_ADDRESS = re.compile(r"reply\+([0-9a-f-]{36})@", re.IGNORECASE)
STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "optout", "opt out", "remove me"}

TWIML_EMPTY = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


# ============================================================
# SHARED HELPERS
# ============================================================

def _message_by_provider_id(channel_message_id: str | None) -> dict[str, Any] | None:
    if not channel_message_id:
        return None

    response = (
        supabase.table("conversation_messages")
        .select("id, conversation_id, delivery_status, conversations(campaign_id, prospect_id, channel)")
        .eq("channel_message_id", channel_message_id)
        .limit(1)
        .execute()
    )

    return response.data[0] if response.data else None


# Later states never get overwritten by earlier ones (webhooks arrive out of order).
STATUS_RANK = {
    None: 0, "simulated": 0, "queued": 1, "sent": 2, "delivered": 3,
    "opened": 4, "clicked": 5, "failed": 6, "bounced": 6, "complained": 7,
}


def record_delivery_event(
    *,
    provider: str,
    channel: str,
    channel_message_id: str | None,
    event_type: str,
    provider_event_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Store a provider event and advance the message's delivery_status."""

    message = _message_by_provider_id(channel_message_id)
    conversation = (message or {}).get("conversations") or {}

    row = {
        "provider": provider,
        "provider_event_id": provider_event_id,
        "channel": channel,
        "channel_message_id": channel_message_id,
        "event_type": event_type,
        "payload": payload or {},
        "message_id": (message or {}).get("id"),
        "conversation_id": (message or {}).get("conversation_id"),
        "campaign_id": conversation.get("campaign_id"),
        "prospect_id": conversation.get("prospect_id"),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        supabase.table("message_events").insert(row).execute()
    except Exception as exc:
        # Duplicate provider_event_id = a webhook retry; nothing to do.
        if "duplicate" in str(exc).lower() or "23505" in str(exc):
            return None
        raise

    if message and STATUS_RANK.get(event_type, -1) > STATUS_RANK.get(message.get("delivery_status"), 0):
        (
            supabase.table("conversation_messages")
            .update({"delivery_status": event_type})
            .eq("id", message["id"])
            .execute()
        )

    return {**row, "message": message}


def _profile_for_conversation(conversation_id: str) -> tuple[str | None, dict[str, Any] | None]:
    response = (
        supabase.table("conversations")
        .select("id, campaign_id, prospect_id, channel, campaigns(profile_id), prospects(*)")
        .eq("id", conversation_id)
        .maybe_single()
        .execute()
    )

    if not response or not response.data:
        return None, None

    data = response.data

    return (data.get("campaigns") or {}).get("profile_id"), data


def _stop_followups(prospect_id: str, reason: str) -> None:
    (
        supabase.table("followup_plans")
        .update({"status": "stopped", "stop_reason": reason, "next_action_at": None})
        .eq("prospect_id", prospect_id)
        .eq("status", "active")
        .execute()
    )


def _latest_conversation(prospect_ids: list[str], channel: str) -> dict[str, Any] | None:
    if not prospect_ids:
        return None

    response = (
        supabase.table("conversations")
        .select("id, campaign_id, prospect_id, channel, status")
        .in_("prospect_id", prospect_ids)
        .eq("channel", channel)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )

    return response.data[0] if response.data else None


def _already_received(channel_message_id: str | None) -> bool:
    if not channel_message_id:
        return False

    response = (
        supabase.table("conversation_messages")
        .select("id")
        .eq("channel_message_id", channel_message_id)
        .eq("direction", "inbound")
        .limit(1)
        .execute()
    )

    return bool(response.data)


def _queue_reply(conversation: dict[str, Any], content: str, channel_message_id: str | None) -> dict[str, Any]:
    return jobs.enqueue(
        "inbound_reply",
        {
            "conversation_id": conversation["id"],
            "content": content,
            "channel_message_id": channel_message_id,
        },
        campaign_id=conversation.get("campaign_id"),
        max_attempts=3,
    )


def strip_quoted_reply(text: str) -> str:
    """Keep only the new part of an email reply."""

    kept: list[str] = []

    for line in text.splitlines():
        stripped = line.strip()

        if stripped.startswith(">"):
            break
        if stripped.startswith("On ") and stripped.endswith("wrote:"):
            break
        if stripped in {"-----Original Message-----", "________________________________"}:
            break
        if re.match(r"^From: .+", stripped) and kept:
            break

        kept.append(line)

    result = "\n".join(kept).strip()

    return result or text.strip()


# ============================================================
# RESEND
# ============================================================

RESEND_EVENTS = {
    "email.sent": "sent",
    "email.delivered": "delivered",
    "email.opened": "opened",
    "email.clicked": "clicked",
    "email.bounced": "bounced",
    "email.complained": "complained",
    "email.failed": "failed",
}


@router.post("/webhooks/resend")
async def resend_webhook(request: Request):
    raw = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}

    if not resend.verify_webhook(raw, headers):
        raise HTTPException(status_code=401, detail="Invalid signature.")

    event = await request.json()
    event_type = event.get("type", "")
    data = event.get("data") or {}

    if event_type == "email.received":
        return await asyncio.to_thread(_resend_inbound, data, headers.get("svix-id"))

    mapped = RESEND_EVENTS.get(event_type)

    if not mapped:
        return {"ok": True, "ignored": event_type}

    stored = await asyncio.to_thread(
        lambda: record_delivery_event(
            provider=resend.NAME,
            channel="email",
            channel_message_id=data.get("email_id"),
            event_type=mapped,
            provider_event_id=headers.get("svix-id"),
            payload={"type": event_type, "data": data},
        )
    )

    if stored and mapped in {"bounced", "complained"}:
        await asyncio.to_thread(_suppress_from_email_event, stored, data, mapped)

    return {"ok": True}


def _suppress_from_email_event(stored: dict[str, Any], data: dict[str, Any], kind: str) -> None:
    bounce = data.get("bounce") or {}

    # Soft/transient bounces are not suppressed.
    if kind == "bounced" and str(bounce.get("type", "Permanent")).lower() not in {"permanent", "hard", ""}:
        return

    conversation_id = stored.get("conversation_id")

    if not conversation_id:
        return

    profile_id, conversation = _profile_for_conversation(conversation_id)

    for address in data.get("to") or []:
        compliance.suppress(
            profile_id, "email", compliance.normalize_email(address),
            reason="bounce" if kind == "bounced" else "complaint",
            source=f"resend:{data.get('email_id')}",
        )

    if conversation:
        _stop_followups(conversation["prospect_id"], kind)
        (
            supabase.table("conversations")
            .update({"status": "closed", "next_action": "stop"})
            .eq("id", conversation_id)
            .execute()
        )


def _resend_inbound(data: dict[str, Any], event_id: str | None) -> dict[str, Any]:
    email_id = data.get("email_id")

    if _already_received(email_id):
        return {"ok": True, "duplicate": True}

    recipients = data.get("to") or []
    sender = compliance.normalize_email(_address(data.get("from")))

    conversation = None

    for address in recipients:
        match = REPLY_ADDRESS.search(str(address))
        if match:
            _, conversation = _profile_for_conversation(match.group(1))
            if conversation:
                break

    if not conversation and sender:
        prospects = (
            supabase.table("prospects").select("id").ilike("email", sender).execute()
        ).data or []
        conversation = _latest_conversation([p["id"] for p in prospects], "email")

    if not conversation:
        logger.info("Inbound email from %s matched no conversation", sender)
        return {"ok": True, "matched": False}

    body = data.get("text")

    if not body and email_id:
        try:
            full = resend.get_received_email(email_id)
            body = full.get("text") or _html_to_text(full.get("html") or "")
        except Exception as exc:
            logger.warning("Could not fetch inbound email %s: %s", email_id, exc)

    content = strip_quoted_reply(body or data.get("subject") or "")

    if not content:
        return {"ok": True, "matched": True, "empty": True}

    job = _queue_reply(conversation, content, email_id)

    return {"ok": True, "matched": True, "job_id": job["id"]}


def _address(value: Any) -> str | None:
    if not value:
        return None

    text = value if isinstance(value, str) else str(value)
    match = re.search(r"<([^>]+)>", text)

    return match.group(1) if match else text


def _html_to_text(markup: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", markup)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


# ============================================================
# TWILIO
# ============================================================

async def _twilio_form(request: Request) -> dict[str, str]:
    form = await request.form()
    params = {key: str(value) for key, value in form.items()}

    # Behind Railway's proxy request.url is http://internal; Twilio signs
    # the public URL it called.
    url = f"{config.PUBLIC_API_URL}{request.url.path}"

    if request.url.query:
        url += f"?{request.url.query}"

    if not twilio.verify_signature(url, params, request.headers.get("X-Twilio-Signature", "")):
        raise HTTPException(status_code=401, detail="Invalid signature.")

    return params


@router.post("/webhooks/twilio/sms")
async def twilio_inbound_sms(request: Request):
    params = await _twilio_form(request)
    await asyncio.to_thread(_twilio_inbound, params)

    return Response(content=TWIML_EMPTY, media_type="application/xml")


def _twilio_inbound(params: dict[str, str]) -> None:
    sid = params.get("MessageSid")

    if _already_received(sid):
        return

    phone = compliance.normalize_phone(params.get("From"))
    body = (params.get("Body") or "").strip()

    if not phone:
        return

    prospects = (supabase.table("prospects").select("id").eq("phone", phone).execute()).data or []
    conversation = _latest_conversation([p["id"] for p in prospects], "sms")

    if not conversation:
        logger.info("Inbound SMS from %s matched no conversation", phone)
        return

    if body.lower().strip(" .!") in STOP_WORDS:
        profile_id, _ = _profile_for_conversation(conversation["id"])
        compliance.suppress(profile_id, "sms", phone, reason="stop_keyword", source=f"twilio:{sid}")

    _queue_reply(conversation, body, sid)


TWILIO_STATUS = {
    "queued": "queued", "accepted": "queued", "sending": "sent", "sent": "sent",
    "delivered": "delivered", "undelivered": "failed", "failed": "failed",
    "completed": "delivered", "busy": "failed", "no-answer": "failed", "canceled": "failed",
}


@router.post("/webhooks/twilio/status")
async def twilio_status(request: Request):
    params = await _twilio_form(request)

    sid = params.get("MessageSid") or params.get("CallSid")
    raw_status = params.get("MessageStatus") or params.get("CallStatus") or ""
    mapped = TWILIO_STATUS.get(raw_status)

    if sid and mapped:
        channel = "voice" if params.get("CallSid") and not params.get("MessageSid") else "sms"

        await asyncio.to_thread(
            lambda: record_delivery_event(
                provider=twilio.NAME,
                channel=channel,
                channel_message_id=sid,
                event_type=mapped,
                provider_event_id=f"{sid}:{raw_status}",
                payload={"status": raw_status, "error_code": params.get("ErrorCode"),
                         "answered_by": params.get("AnsweredBy")},
            )
        )

    return Response(content=TWIML_EMPTY, media_type="application/xml")


# ============================================================
# UNIPILE (LINKEDIN)
# ============================================================

@router.post("/webhooks/unipile")
async def unipile_webhook(request: Request):
    secret = request.headers.get("X-Webhook-Secret", "")

    if not (config.UNIPILE_WEBHOOK_SECRET and hmac.compare_digest(secret, config.UNIPILE_WEBHOOK_SECRET)):
        raise HTTPException(status_code=401, detail="Invalid secret.")

    event = await request.json()

    return await asyncio.to_thread(_unipile_event, event)


def _unipile_event(event: dict[str, Any]) -> dict[str, Any]:
    kind = event.get("event")

    if kind == "new_relation":
        # An invitation was accepted - log it against the prospect.
        provider_id = event.get("user_provider_id")
        prospects = (
            supabase.table("prospects").select("id").eq("linkedin_provider_id", provider_id).execute()
        ).data or [] if provider_id else []
        conversation = _latest_conversation([p["id"] for p in prospects], "linkedin")

        if conversation:
            supabase.table("message_events").insert({
                "provider": "unipile", "channel": "linkedin", "event_type": "connection_accepted",
                "campaign_id": conversation["campaign_id"], "prospect_id": conversation["prospect_id"],
                "conversation_id": conversation["id"], "payload": event,
            }).execute()

        return {"ok": True}

    if kind != "message_received":
        return {"ok": True, "ignored": kind}

    sender = event.get("sender") or {}
    sender_id = sender.get("attendee_provider_id")
    account_user = (event.get("account_info") or {}).get("user_id")

    if event.get("is_sender") or (sender_id and sender_id == account_user):
        return {"ok": True, "ignored": "own_message"}

    message_id = event.get("message_id")

    if _already_received(message_id):
        return {"ok": True, "duplicate": True}

    prospects = []

    if sender_id:
        prospects = (
            supabase.table("prospects").select("id").eq("linkedin_provider_id", sender_id).execute()
        ).data or []

    if not prospects and sender.get("attendee_profile_url"):
        key = compliance.normalize_linkedin(sender["attendee_profile_url"])
        if key:
            handle = key.split("/in/")[-1]
            prospects = (
                supabase.table("prospects").select("id").ilike("linkedin_url", f"%/in/{handle}%").execute()
            ).data or []

    conversation = _latest_conversation([p["id"] for p in prospects], "linkedin")

    if not conversation:
        return {"ok": True, "matched": False}

    content = str(event.get("message") or "").strip()

    if not content:
        return {"ok": True, "empty": True}

    job = _queue_reply(conversation, content, message_id)

    return {"ok": True, "matched": True, "job_id": job["id"]}


# ============================================================
# APOLLO (async phone reveals)
# ============================================================

@router.post("/webhooks/apollo/phone")
async def apollo_phone(request: Request, token: str = ""):
    if not hmac.compare_digest(token, compliance.webhook_token("apollo")):
        raise HTTPException(status_code=401, detail="Invalid token.")

    body = await request.json()

    def apply() -> int:
        updated = 0

        for person in body.get("people") or []:
            apollo_id = person.get("id")
            phone = None

            for number in person.get("phone_numbers") or []:
                phone = compliance.normalize_phone(number.get("sanitized_number") or number.get("raw_number"))
                if phone:
                    break

            if apollo_id and phone:
                result = (
                    supabase.table("prospects").update({"phone": phone})
                    .eq("enrichment->apollo->>id", apollo_id).execute()
                )
                updated += len(result.data or [])

        return updated

    return {"ok": True, "updated": await asyncio.to_thread(apply)}


# ============================================================
# UNSUBSCRIBE
# ============================================================

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>body{{font-family:system-ui,-apple-system,sans-serif;background:#f6f6f4;color:#1a1a1a;
display:grid;place-items:center;min-height:100vh;margin:0;padding:16px}}
.card{{background:#fff;border:1px solid #e5e5e0;border-radius:12px;padding:32px;max-width:420px;width:100%}}
h1{{font-size:20px;margin:0 0 8px}}p{{color:#555;line-height:1.5}}
button{{background:#1a1a1a;color:#fff;border:0;border-radius:8px;padding:10px 18px;font-size:15px;cursor:pointer}}
</style></head><body><div class="card">{body}</div></body></html>"""


@router.get("/unsubscribe/{token}", response_class=HTMLResponse)
async def unsubscribe_page(token: str):
    data = compliance.read_unsubscribe_token(token)

    if not data:
        return HTMLResponse(PAGE.format(title="Invalid link", body="<h1>This link is not valid.</h1>"), status_code=400)

    # A GET only confirms, so link scanners cannot unsubscribe people.
    address = html.escape(data["value"] or "")

    return PAGE.format(
        title="Unsubscribe",
        body=(
            f"<h1>Unsubscribe</h1><p>Stop all further messages to <b>{address}</b>?</p>"
            f'<form method="post"><button type="submit">Unsubscribe</button></form>'
        ),
    )


@router.post("/unsubscribe/{token}", response_class=HTMLResponse)
async def unsubscribe(token: str):
    data = compliance.read_unsubscribe_token(token)

    if not data or not data.get("profile_id"):
        return HTMLResponse(PAGE.format(title="Invalid link", body="<h1>This link is not valid.</h1>"), status_code=400)

    def apply() -> None:
        compliance.suppress(
            data["profile_id"], data["channel"], data["value"],
            reason="unsubscribe", source=f"link:{data.get('campaign_id') or ''}",
        )

        prospects = (
            supabase.table("prospects").select("id").ilike("email", data["value"]).execute()
        ).data or []

        for prospect in prospects:
            _stop_followups(prospect["id"], "unsubscribed")

            if data.get("campaign_id"):
                supabase.table("message_events").insert({
                    "provider": "drona", "channel": data["channel"], "event_type": "unsubscribed",
                    "campaign_id": data["campaign_id"], "prospect_id": prospect["id"], "payload": {},
                }).execute()

    await asyncio.to_thread(apply)

    return PAGE.format(
        title="Unsubscribed",
        body="<h1>You're unsubscribed.</h1><p>You won't receive further messages from us.</p>",
    )
