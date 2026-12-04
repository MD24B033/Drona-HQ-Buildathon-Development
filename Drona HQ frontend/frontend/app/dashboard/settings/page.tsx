"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, CheckCircle2, Copy, ShieldOff, Trash2, XCircle } from "lucide-react";

import {
  api,
  type IntegrationsStatus,
  type SuppressionEntry,
} from "../../lib/api";
import { getSession } from "../../lib/supabase/session";
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  Field,
  Panel,
  Spinner,
  SuccessNote,
  TextInput,
  formatDate,
} from "../../components/dashboard/campaign/ui";

export default function SettingsPage() {
  const router = useRouter();

  const [status, setStatus] = useState<IntegrationsStatus | null>(null);
  const [entries, setEntries] = useState<SuppressionEntry[]>([]);
  const [search, setSearch] = useState("");
  const [channel, setChannel] = useState("email");
  const [value, setValue] = useState("");

  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const loadSuppression = useCallback(async (term?: string) => {
    setEntries((await api.listSuppression(term || undefined)).entries);
  }, []);

  useEffect(() => {
    (async () => {
      try {
        if (!(await getSession())) {
          router.replace("/auth");
          return;
        }

        const [integrations] = await Promise.all([api.getIntegrations(), loadSuppression()]);
        setStatus(integrations);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Unable to load settings.");
      } finally {
        setLoading(false);
      }
    })();
  }, [router, loadSuppression]);

  const add = async () => {
    setAdding(true);
    setError(null);
    setSuccess(null);

    try {
      const { entry } = await api.addSuppression({ channel, value });
      setSuccess(`${entry.value} will never be contacted on ${entry.channel}.`);
      setValue("");
      await loadSuppression(search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to add the entry.");
    } finally {
      setAdding(false);
    }
  };

  const remove = async (entry: SuppressionEntry) => {
    if (!window.confirm(`Allow messages to ${entry.value} again? Only do this if they asked to be re-subscribed.`)) {
      return;
    }

    try {
      await api.removeSuppression(entry.id);
      setEntries((current) => current.filter((e) => e.id !== entry.id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to remove the entry.");
    }
  };

  const copy = (text: string) => {
    navigator.clipboard?.writeText(text);
    setSuccess("Webhook URL copied.");
  };

  return (
    <main className="min-h-screen bg-[#070b14] text-white">
      <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6">
        <Link href="/dashboard" className="inline-flex items-center gap-2 text-sm text-gray-400 hover:text-white">
          <ArrowLeft size={16} /> Back to campaigns
        </Link>

        <div>
          <h1 className="text-2xl font-semibold">Integrations & compliance</h1>
          <p className="mt-1 text-sm text-gray-400">
            Provider credentials live in the API&apos;s environment variables; this page shows what is connected.
          </p>
        </div>

        <ErrorNote message={error} />
        <SuccessNote message={success} />

        {loading ? (
          <Spinner />
        ) : (
          <>
            {/* ---------------- providers ---------------- */}
            <Panel
              title="Providers"
              description={
                status?.simulation
                  ? "Channels without a live provider fall back to simulation (recorded, not delivered)."
                  : "Simulation is off: channels without a live provider will refuse to send."
              }
            >
              <div className="space-y-3">
                {status?.providers.map((provider) => (
                  <div key={provider.id} className="rounded-xl border border-white/10 bg-white/[0.03] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-3">
                        {provider.configured ? (
                          <CheckCircle2 size={18} className="text-emerald-400" />
                        ) : (
                          <XCircle size={18} className="text-gray-500" />
                        )}
                        <div>
                          <p className="font-medium">{provider.name}</p>
                          <p className="text-xs text-gray-500">
                            {provider.channels.length
                              ? provider.channels
                                  .map((c) => `${c}: ${status.channels[c] || "disabled"}`)
                                  .join(" · ")
                              : "Contact enrichment"}
                          </p>
                        </div>
                      </div>

                      <a href={provider.docs} target="_blank" rel="noreferrer" className="text-xs text-indigo-300 hover:text-indigo-200">
                        Docs ↗
                      </a>
                    </div>

                    {provider.missing.length > 0 && (
                      <p className="mt-3 text-xs text-amber-300">
                        Missing: {provider.missing.join(", ")}
                      </p>
                    )}

                    {provider.configured && provider.recommended_missing.length > 0 && (
                      <p className="mt-2 text-xs text-gray-400">
                        Recommended: {provider.recommended_missing.join(", ")}
                      </p>
                    )}

                    {provider.webhooks.length > 0 && (
                      <div className="mt-3 space-y-1">
                        {provider.webhooks.map((url) => (
                          <button
                            key={url}
                            onClick={() => copy(url)}
                            className="flex w-full items-center gap-2 truncate rounded-lg bg-black/30 px-3 py-1.5 text-left font-mono text-xs text-gray-300 hover:bg-black/50"
                            title="Copy webhook URL"
                          >
                            <Copy size={12} className="shrink-0" /> {url}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {status && !status.worker_enabled && (
                <p className="mt-4 text-sm text-amber-300">
                  The background worker is off on this server (WORKER_ENABLED=false).
                </p>
              )}
            </Panel>

            {/* ---------------- suppression ---------------- */}
            <Panel
              title="Suppression list"
              description="Unsubscribes, STOP replies, hard bounces and spam complaints are added automatically. Nobody here is ever contacted."
            >
              <div className="grid gap-3 sm:grid-cols-[140px_1fr_auto] sm:items-end">
                <Field label="Channel">
                  <select
                    value={channel}
                    onChange={(e) => setChannel(e.target.value)}
                    className="h-12 w-full rounded-xl border border-white/10 bg-white/5 px-3 text-white"
                  >
                    {["email", "sms", "voice", "linkedin", "all"].map((c) => (
                      <option key={c} value={c} className="bg-gray-900">{c}</option>
                    ))}
                  </select>
                </Field>

                <Field label="Address">
                  <TextInput
                    value={value}
                    onChange={setValue}
                    placeholder={channel === "email" ? "name@company.com" : channel === "linkedin" ? "linkedin.com/in/handle" : "+14155550100"}
                  />
                </Field>

                <Button variant="primary" onClick={add} loading={adding} disabled={!value.trim()}>
                  Suppress
                </Button>
              </div>

              <div className="mt-5">
                <TextInput
                  value={search}
                  onChange={(term) => {
                    setSearch(term);
                    loadSuppression(term).catch(() => undefined);
                  }}
                  placeholder="Search..."
                />
              </div>

              <div className="mt-4">
                {entries.length === 0 ? (
                  <EmptyState
                    icon={<ShieldOff size={22} />}
                    title="Nobody suppressed yet"
                    description="Opt-outs will appear here as soon as anyone unsubscribes or bounces."
                  />
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead className="text-left text-xs text-gray-500">
                        <tr>
                          <th className="pb-2 font-medium">Address</th>
                          <th className="pb-2 font-medium">Channel</th>
                          <th className="pb-2 font-medium">Reason</th>
                          <th className="pb-2 font-medium">Added</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {entries.map((entry) => (
                          <tr key={entry.id} className="border-t border-white/5">
                            <td className="py-2 font-mono text-xs text-gray-200">{entry.value}</td>
                            <td className="py-2 text-gray-400">{entry.channel}</td>
                            <td className="py-2"><Badge value={entry.reason} /></td>
                            <td className="py-2 text-gray-400">{formatDate(entry.created_at)}</td>
                            <td className="py-2 text-right">
                              <button
                                onClick={() => remove(entry)}
                                className="text-gray-500 hover:text-red-300"
                                title="Remove from suppression list"
                              >
                                <Trash2 size={14} />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </Panel>
          </>
        )}
      </div>
    </main>
  );
}
