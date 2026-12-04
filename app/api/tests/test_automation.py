"""Offline tests for the automation layer (no network, no database writes).

Run from app/api:  python -m pytest tests -q
"""

import base64
import hashlib
import hmac
import time
from datetime import datetime, timezone

import pytest

from core import channels, compliance, config
from core.providers import apollo, resend, twilio, unipile


# ---------------- normalisation ----------------

@pytest.mark.parametrize("raw,expected", [
    (" Asha@Acme.COM ", "asha@acme.com"),
    ("not-an-email", None),
    (None, None),
])
def test_normalize_email(raw, expected):
    assert compliance.normalize_email(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("+1 (415) 555-0100", "+14155550100"),
    ("0044 20 7946 0000", "+442079460000"),
    ("415-555-0100", None),  # no country code: refuse rather than guess
])
def test_normalize_phone(raw, expected):
    assert compliance.normalize_phone(raw) == expected


def test_normalize_linkedin():
    assert compliance.normalize_linkedin("https://www.linkedin.com/in/Asha-K/?x=1") == "linkedin.com/in/asha-k"
    assert unipile.public_identifier("https://linkedin.com/in/asha-k/") == "asha-k"
    assert compliance.normalize_linkedin("https://linkedin.com/company/acme") is None


# ---------------- unsubscribe tokens ----------------

def test_unsubscribe_token_roundtrip_and_tamper():
    token = compliance.make_unsubscribe_token("p1", "email", "a@b.co", "c1")
    data = compliance.read_unsubscribe_token(token)

    assert data == {"profile_id": "p1", "channel": "email", "value": "a@b.co", "campaign_id": "c1"}

    encoded, sig = token.rsplit(".", 1)
    forged = compliance.make_unsubscribe_token("p2", "email", "a@b.co", "c1").rsplit(".", 1)[0]

    assert compliance.read_unsubscribe_token(f"{forged}.{sig}") is None
    assert compliance.read_unsubscribe_token("garbage") is None


# ---------------- send windows ----------------

SETTINGS = {
    "timezone": "America/New_York",
    "window_start_hour": 9,
    "window_end_hour": 17,
    "send_days": [1, 2, 3, 4, 5],
}


def test_inside_window():
    # Monday 2026-11-30 15:00 UTC = 10:00 New York
    now = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
    assert compliance.next_window_start(SETTINGS, now) is None


def test_after_hours_opens_next_morning():
    # Monday 23:00 UTC = 18:00 NY -> Tuesday 09:00 NY = 14:00 UTC
    now = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)
    assert compliance.next_window_start(SETTINGS, now) == datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)


def test_weekend_rolls_to_monday():
    # Saturday 2026-12-05 15:00 UTC -> Monday 2026-12-07 09:00 NY
    now = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert compliance.next_window_start(SETTINGS, now) == datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)


def test_send_settings_merges_overrides():
    merged = compliance.send_settings({"send_settings": {"daily_caps": {"email": "5"}, "timezone": "Asia/Kolkata"}})
    assert merged["daily_caps"]["email"] == 5
    assert merged["daily_caps"]["sms"] == config.DEFAULT_DAILY_CAPS["sms"]
    assert merged["timezone"] == "Asia/Kolkata"


# ---------------- webhook signatures ----------------

def test_resend_svix_signature(monkeypatch):
    secret_bytes = b"supersecretkey-supersecretkey-32"
    monkeypatch.setattr(config, "RESEND_WEBHOOK_SECRET", "whsec_" + base64.b64encode(secret_bytes).decode())

    body = b'{"type":"email.delivered"}'
    ts = str(int(time.time()))
    sig = base64.b64encode(hmac.new(secret_bytes, f"msg_1.{ts}.".encode() + body, hashlib.sha256).digest()).decode()

    good = {"svix-id": "msg_1", "svix-timestamp": ts, "svix-signature": f"v1,bad v1,{sig}"}
    assert resend.verify_webhook(body, good)
    assert not resend.verify_webhook(body + b" ", good)
    assert not resend.verify_webhook(body, {**good, "svix-timestamp": str(int(time.time()) - 3600)})


def test_twilio_signature(monkeypatch):
    monkeypatch.setattr(config, "TWILIO_AUTH_TOKEN", "12345")
    url = "https://api.example.com/webhooks/twilio/sms"
    params = {"From": "+14155550100", "Body": "hi", "MessageSid": "SM1"}

    data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    sig = base64.b64encode(hmac.new(b"12345", data.encode(), hashlib.sha1).digest()).decode()

    assert twilio.verify_signature(url, params, sig)
    assert not twilio.verify_signature(url, {**params, "Body": "changed"}, sig)


# ---------------- channels ----------------

def test_channel_modes(monkeypatch):
    monkeypatch.setenv("CHANNEL_EMAIL_ENABLED", "true")
    monkeypatch.setattr(config, "RESEND_API_KEY", "")
    assert channels.channel_mode("email") == "misconfigured"

    monkeypatch.setattr(config, "RESEND_API_KEY", "re_x")
    monkeypatch.setattr(config, "EMAIL_FROM", "a@b.co")
    assert channels.channel_mode("email") == "live"

    monkeypatch.setenv("CHANNEL_SMS_ENABLED", "false")
    monkeypatch.setenv("CHANNEL_SIMULATION", "true")
    assert channels.channel_mode("sms") == "simulated"

    monkeypatch.setenv("CHANNEL_SIMULATION", "false")
    assert channels.channel_mode("sms") == "disabled"


def test_simulated_send_without_campaign(monkeypatch):
    monkeypatch.setenv("CHANNEL_LINKEDIN_ENABLED", "false")
    monkeypatch.setenv("CHANNEL_SIMULATION", "true")

    receipt = channels.send_message("linkedin", {"full_name": "A"}, "", "hello")

    assert receipt["simulated"] is True
    assert receipt["delivery_status"] == "simulated"
    assert receipt["channel_message_id"].startswith("sim-")


def test_email_html_escapes():
    assert "&lt;script&gt;" in channels._to_html("<script>x</script>")


# ---------------- parsing helpers ----------------

def test_strip_quoted_reply():
    from routers.webhooks import strip_quoted_reply

    text = "Sounds good, Tuesday works.\n\nOn Mon, Nov 30, 2026 at 9:00 AM Asha <a@b.co> wrote:\n> earlier"
    assert strip_quoted_reply(text) == "Sounds good, Tuesday works."


def test_parse_ts_handles_postgres_fractions():
    from agents.followup_agent.sender import parse_ts

    assert parse_ts("2026-11-30T10:00:00.12345+00:00").microsecond == 123450
    assert parse_ts("2026-11-30T10:00:00Z").tzinfo is not None


def test_merge_candidates_prefers_primary_and_fills_gaps():
    from agents.prospect_discovery.agent import merge_candidates

    apollo_side = [{"full_name": "Asha K", "linkedin_url": "https://linkedin.com/in/asha", "contact": {"email": "a@b.co"},
                    "city": None}]
    gemini_side = [{"full_name": "asha k", "linkedin_url": None, "city": "Pune"},
                   {"full_name": "Ravi S", "linkedin_url": None}]

    merged = merge_candidates(apollo_side, gemini_side)

    assert [c["full_name"] for c in merged] == ["Asha K", "Ravi S"]
    assert merged[0]["city"] == "Pune"
    assert merged[0]["contact"]["email"] == "a@b.co"


def test_apollo_contact_fields():
    fields = apollo.contact_fields({
        "email": "email_not_unlocked@domain.com",
        "phone_numbers": [{"sanitized_number": "+14155550100"}],
        "title": "CTO",
    })
    assert fields["email"] is None
    assert fields["email_status"] == "unavailable"
    assert fields["phone"] == "+14155550100"
    assert apollo.domain_from_url("https://www.Acme.io/about") == "acme.io"
