"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Send } from "lucide-react";

import {
  api,
  type ChannelMode,
  type IntegrationsStatus,
  type Job,
  type SendSettingsResponse,
} from "../../../lib/api";
import { Badge, Button, ErrorNote, Field, Metric, Panel, Spinner, SuccessNote, TextInput, formatDate } from "./ui";

const DAYS = [
  { id: 1, label: "Mon" },
  { id: 2, label: "Tue" },
  { id: 3, label: "Wed" },
  { id: 4, label: "Thu" },
  { id: 5, label: "Fri" },
  { id: 6, label: "Sat" },
  { id: 7, label: "Sun" },
];

const CHANNELS = ["email", "linkedin", "sms", "voice"];

const MODE_STYLE: Record<ChannelMode, string> = {
  live: "bg-emerald-500/10 text-emerald-300 border-emerald-500/20",
  simulated: "bg-indigo-500/10 text-indigo-300 border-indigo-500/20",
  misconfigured: "bg-red-500/10 text-red-300 border-red-500/20",
  disabled: "bg-gray-500/10 text-gray-400 border-white/10",
};

function hourLabel(hour: number) {
  return `${String(hour).padStart(2, "0")}:00`;
}

export default function CampaignDelivery({
  campaignId,
  refreshToken,
}: {
  campaignId: string;
  refreshToken: number;
}) {
  const [data, setData] = useState<SendSettingsResponse | null>(null);
  const [integrations, setIntegrations] = useState<IntegrationsStatus | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);

  const [timezone, setTimezone] = useState("UTC");
  const [startHour, setStartHour] = useState(8);
  const [endHour, setEndHour] = useState(18);
  const [days, setDays] = useState<number[]>([1, 2, 3, 4, 5]);
  const [caps, setCaps] = useState<Record<string, number>>({});
  const [fromName, setFromName] = useState("");
  const [fromEmail, setFromEmail] = useState("");
  const [autoFollowups, setAutoFollowups] = useState(true);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [enriching, setEnriching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const apply = (response: SendSettingsResponse) => {
    const s = response.settings;

    setData(response);
    setTimezone(s.timezone);
    setStartHour(s.window_start_hour);
    setEndHour(s.window_end_hour);
    setDays(s.send_days);
    setCaps(s.daily_caps);
    setFromName(s.from_name || "");
    setFromEmail(s.from_email || "");
    setAutoFollowups(s.auto_send_followups);
  };

  useEffect(() => {
    let ignore = false;

    Promise.all([
      api.getSendSettings(campaignId),
      api.getIntegrations(),
      api.listJobs(campaignId),
    ])
      .then(([settings, status, jobList]) => {
        if (ignore) return;
        setError(null);
        apply(settings);
        setIntegrations(status);
        setJobs(jobList.jobs);
      })
      .catch((err) => {
        if (!ignore) {
          setError(err instanceof Error ? err.message : "Unable to load delivery settings.");
        }
      })
      .finally(() => {
        if (!ignore) setLoading(false);
      });

    return () => {
      ignore = true;
    };
  }, [campaignId, refreshToken]);

  const save = async () => {
    setSaving(true);
    setError(null);
    setSuccess(null);

    try {
      apply(
        await api.updateSendSettings(campaignId, {
          timezone,
          window_start_hour: startHour,
          window_end_hour: endHour,
          send_days: days,
          daily_caps: caps,
          from_name: fromName || null,
          from_email: fromEmail || null,
          auto_send_followups: autoFollowups,
        })
      );
      setSuccess("Sending rules saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to save.");
    } finally {
      setSaving(false);
    }
  };

  const enrich = async () => {
    setEnriching(true);
    setError(null);
    setSuccess(null);

    try {
      await api.enrichCampaign(campaignId);
      setSuccess("Enrichment queued. Qualified prospects without an email are being looked up in Apollo.");
      setJobs((await api.listJobs(campaignId)).jobs);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start enrichment.");
    } finally {
      setEnriching(false);
    }
  };

  if (loading) return <Spinner label="Loading delivery settings..." />;

  return (
    <div className="space-y-6">
      <ErrorNote message={error} />
      <SuccessNote message={success} />

      {/* ---------------- channel status ---------------- */}
      <Panel
        title="Channels"
        description="Live channels deliver through your providers. Simulated channels record messages without sending them."
        action={
          <Link href="/dashboard/settings" className="text-sm text-indigo-300 hover:text-indigo-200">
            Manage integrations →
          </Link>
        }
      >
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {CHANNELS.map((channel) => {
            const mode = integrations?.channels[channel] || "disabled";

            return (
              <div key={channel} className="rounded-xl border border-white/10 bg-white/[0.03] p-4">
                <div className="flex items-center justify-between">
                  <p className="text-sm font-medium capitalize text-white">{channel}</p>
                  <span className={`rounded-full border px-2 py-0.5 text-xs ${MODE_STYLE[mode]}`}>{mode}</span>
                </div>

                <p className="mt-3 text-xs text-gray-500">Sent today</p>
                <p className="text-lg font-semibold text-white tabular-nums">
                  {data?.sent_today[channel] ?? 0}
                  <span className="text-sm font-normal text-gray-500"> / {caps[channel] ?? "—"}</span>
                </p>
              </div>
            );
          })}
        </div>

        <p className="mt-4 text-sm text-gray-400">
          {data?.in_window
            ? "Inside the send window now — live sends will go out."
            : `Outside the send window. Next window opens ${formatDate(data?.next_window_opens)}.`}
        </p>
      </Panel>

      {/* ---------------- sending rules ---------------- */}
      <Panel
        title="Sending rules"
        description="Enforced in code for every live send, including automatic follow-ups."
        action={
          <Button variant="primary" onClick={save} loading={saving}>
            Save rules
          </Button>
        }
      >
        <div className="grid gap-5 md:grid-cols-2">
          <Field label="Timezone" hint="IANA name, e.g. America/New_York or Asia/Kolkata.">
            <TextInput value={timezone} onChange={setTimezone} placeholder="UTC" />
          </Field>

          <Field label="Send window" hint={`${hourLabel(startHour)} – ${hourLabel(endHour)} in ${timezone}`}>
            <div className="flex items-center gap-3">
              <select
                value={startHour}
                onChange={(e) => setStartHour(Number(e.target.value))}
                className="h-12 flex-1 rounded-xl border border-white/10 bg-white/5 px-3 text-white"
              >
                {Array.from({ length: 24 }, (_, h) => (
                  <option key={h} value={h} className="bg-gray-900">{hourLabel(h)}</option>
                ))}
              </select>
              <span className="text-gray-500">to</span>
              <select
                value={endHour}
                onChange={(e) => setEndHour(Number(e.target.value))}
                className="h-12 flex-1 rounded-xl border border-white/10 bg-white/5 px-3 text-white"
              >
                {Array.from({ length: 24 }, (_, h) => h + 1).map((h) => (
                  <option key={h} value={h} className="bg-gray-900">{hourLabel(h)}</option>
                ))}
              </select>
            </div>
          </Field>

          <Field label="Send days">
            <div className="flex flex-wrap gap-2">
              {DAYS.map((day) => {
                const on = days.includes(day.id);

                return (
                  <button
                    key={day.id}
                    type="button"
                    onClick={() =>
                      setDays((current) =>
                        on ? current.filter((d) => d !== day.id) : [...current, day.id].sort()
                      )
                    }
                    className={`h-10 w-12 rounded-lg border text-sm ${
                      on
                        ? "border-indigo-500/40 bg-indigo-500/15 text-white"
                        : "border-white/10 bg-white/5 text-gray-500"
                    }`}
                  >
                    {day.label}
                  </button>
                );
              })}
            </div>
          </Field>

          <Field label="Daily caps per channel" hint="Protects sender reputation and LinkedIn account health.">
            <div className="grid grid-cols-4 gap-2">
              {CHANNELS.map((channel) => (
                <label key={channel} className="text-xs capitalize text-gray-400">
                  {channel}
                  <input
                    type="number"
                    min={0}
                    value={caps[channel] ?? 0}
                    onChange={(e) => setCaps((c) => ({ ...c, [channel]: Math.max(0, Number(e.target.value)) }))}
                    className="mt-1 h-10 w-full rounded-lg border border-white/10 bg-white/5 px-2 text-sm text-white"
                  />
                </label>
              ))}
            </div>
          </Field>

          <Field label="From name" hint="Leave blank to use the EMAIL_FROM default.">
            <TextInput value={fromName} onChange={setFromName} placeholder="Asha from Acme" />
          </Field>

          <Field label="From email" hint="Must be on a domain verified in Resend.">
            <TextInput value={fromEmail} onChange={setFromEmail} placeholder="asha@mail.acme.com" type="email" />
          </Field>
        </div>

        <label className="mt-6 flex items-center gap-3 text-sm text-gray-200">
          <input
            type="checkbox"
            checked={autoFollowups}
            onChange={(e) => setAutoFollowups(e.target.checked)}
            className="h-4 w-4 accent-indigo-500"
          />
          Send follow-ups automatically when they come due
        </label>
      </Panel>

      {/* ---------------- enrichment + jobs ---------------- */}
      <Panel
        title="Background jobs"
        description="Pipelines, enrichment, inbound replies and follow-ups run here, off the request path."
        action={
          <Button onClick={enrich} loading={enriching} disabled={!integrations?.providers.find((p) => p.id === "apollo")?.configured}>
            <Send size={14} /> Enrich with Apollo
          </Button>
        }
      >
        {!integrations?.worker_enabled && (
          <p className="mb-3 text-sm text-amber-300">
            The worker is disabled on this server (WORKER_ENABLED=false). Jobs will wait until a worker runs.
          </p>
        )}

        {jobs.length === 0 ? (
          <p className="text-sm text-gray-500">No jobs yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-gray-500">
                <tr>
                  <th className="pb-2 font-medium">Job</th>
                  <th className="pb-2 font-medium">Status</th>
                  <th className="pb-2 font-medium">Created</th>
                  <th className="pb-2 font-medium">Finished</th>
                  <th className="pb-2 font-medium">Error</th>
                </tr>
              </thead>
              <tbody className="text-gray-200">
                {jobs.slice(0, 15).map((job) => (
                  <tr key={job.id} className="border-t border-white/5 align-top">
                    <td className="py-2">{job.kind.replace(/_/g, " ")}</td>
                    <td className="py-2"><Badge value={job.status} /></td>
                    <td className="py-2 text-gray-400">{formatDate(job.created_at)}</td>
                    <td className="py-2 text-gray-400">{formatDate(job.finished_at)}</td>
                    <td className="max-w-xs truncate py-2 text-red-300" title={job.error || ""}>
                      {job.error?.split("\n")[0] || ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Metric label="Simulation fallback" value={integrations?.simulation ? "On" : "Off"} />
        <Metric label="Send window enforced" value={integrations?.enforce_send_window ? "Yes" : "No"} />
      </div>
    </div>
  );
}
