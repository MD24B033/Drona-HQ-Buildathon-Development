"use client";

import { useCallback, useEffect, useState } from "react";
import { BarChart3, RefreshCw } from "lucide-react";

import { api, type CampaignAnalytics as Analytics } from "../../../lib/api";
import { Button, EmptyState, ErrorNote, Metric, Panel, Spinner } from "./ui";

const STAGE_LABELS: Record<string, string> = {
  discovered: "Discovered",
  qualified: "Qualified",
  reachable: "Reachable",
  contacted: "Contacted",
  replied: "Replied",
  positive: "Positive",
  meetings: "Meetings",
};

const RANGES = [7, 30, 90];

export default function CampaignAnalytics({
  campaignId,
  refreshToken,
}: {
  campaignId: string;
  refreshToken: number;
}) {
  const [data, setData] = useState<Analytics | null>(null);
  const [days, setDays] = useState(30);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const result = await api.getCampaignAnalytics(campaignId, days);
      setData(result);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load analytics.");
    } finally {
      setLoading(false);
    }
  }, [campaignId, days]);

  useEffect(() => {
    let ignore = false;

    api
      .getCampaignAnalytics(campaignId, days)
      .then((result) => {
        if (!ignore) {
          setData(result);
          setError(null);
        }
      })
      .catch((err) => {
        if (!ignore) {
          setError(err instanceof Error ? err.message : "Unable to load analytics.");
        }
      })
      .finally(() => {
        if (!ignore) setLoading(false);
      });

    return () => {
      ignore = true;
    };
  }, [campaignId, days, refreshToken]);

  if (loading && !data) return <Spinner label="Crunching numbers..." />;

  if (error && !data) return <ErrorNote message={error} />;

  if (!data) return null;

  const top = Math.max(1, ...data.funnel.map((stage) => stage.count));
  const peak = Math.max(1, ...data.daily.map((day) => day.sent + day.replies));
  const { totals, rates } = data;

  if (data.funnel[0].count === 0 && totals.messages_sent === 0) {
    return (
      <EmptyState
        icon={<BarChart3 size={24} />}
        title="No activity yet"
        description="Run discovery and outreach from the Agents tab. The funnel, reply rates and channel performance will show up here."
      />
    );
  }

  return (
    <div className="space-y-6">
      <ErrorNote message={error} />

      {/* ---------------- headline rates ---------------- */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Metric label="Reply rate" value={`${rates.reply_rate}%`} tone={rates.reply_rate >= 5 ? "good" : "default"} />
        <Metric label="Positive rate" value={`${rates.positive_rate}%`} tone={rates.positive_rate > 0 ? "good" : "default"} />
        <Metric label="Meetings" value={data.funnel.find((s) => s.stage === "meetings")?.count ?? 0} tone="good" />
        <Metric
          label="Bounce rate"
          value={`${rates.bounce_rate}%`}
          tone={rates.bounce_rate > 3 ? "bad" : rates.bounce_rate > 1 ? "warn" : "default"}
        />
      </div>

      {/* ---------------- funnel ---------------- */}
      <Panel
        title="Pipeline funnel"
        description="Unique prospects at each stage of this campaign."
        action={
          <Button
            size="sm"
            onClick={() => {
              setLoading(true);
              load();
            }}
            loading={loading}
          >
            <RefreshCw size={14} /> Refresh
          </Button>
        }
      >
        <div className="space-y-2.5">
          {data.funnel.map((stage, index) => {
            const previous = index > 0 ? data.funnel[index - 1].count : null;
            const conversion = previous ? Math.round((100 * stage.count) / previous) : null;

            return (
              <div key={stage.stage} className="flex items-center gap-3">
                <span className="w-24 shrink-0 text-sm text-gray-400">
                  {STAGE_LABELS[stage.stage] || stage.stage}
                </span>

                <div className="relative h-8 flex-1 overflow-hidden rounded-lg bg-white/[0.03]">
                  <div
                    className="h-full rounded-lg bg-gradient-to-r from-indigo-500/70 to-cyan-500/70 transition-all"
                    style={{ width: `${Math.max(stage.count ? 2 : 0, (100 * stage.count) / top)}%` }}
                  />
                  <span className="absolute inset-y-0 left-3 flex items-center text-sm font-medium text-white">
                    {stage.count.toLocaleString()}
                  </span>
                </div>

                <span className="w-14 shrink-0 text-right text-xs text-gray-500">
                  {conversion !== null ? `${conversion}%` : ""}
                </span>
              </div>
            );
          })}
        </div>
      </Panel>

      {/* ---------------- delivery ---------------- */}
      <Panel title="Delivery" description="Live sends only; simulated messages are counted separately.">
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Metric label="Messages sent" value={totals.messages_sent} />
          <Metric label="Live / simulated" value={`${totals.messages_live} / ${totals.messages_simulated}`} />
          <Metric label="Delivered" value={`${totals.delivered} (${rates.delivery_rate}%)`} />
          <Metric label="Opened" value={`${totals.opened} (${rates.open_rate}%)`} />
          <Metric label="Clicked" value={`${totals.clicked} (${rates.click_rate}%)`} />
          <Metric label="Replies" value={totals.replies} tone="good" />
          <Metric label="Unsubscribed" value={totals.unsubscribed} tone={totals.unsubscribed ? "warn" : "default"} />
          <Metric label="Escalated to you" value={totals.escalated} tone={totals.escalated ? "warn" : "default"} />
        </div>
      </Panel>

      {/* ---------------- activity over time ---------------- */}
      <Panel
        title="Activity"
        description="Messages sent and replies received per day."
        action={
          <div className="flex gap-1">
            {RANGES.map((range) => (
              <button
                key={range}
                onClick={() => setDays(range)}
                className={`rounded-lg px-3 py-1.5 text-xs ${
                  days === range ? "bg-white/10 text-white" : "text-gray-400 hover:text-white"
                }`}
              >
                {range}d
              </button>
            ))}
          </div>
        }
      >
        <div className="flex h-40 items-end gap-[2px]">
          {data.daily.map((day) => (
            <div
              key={day.date}
              className="group relative flex h-full flex-1 flex-col justify-end"
              title={`${day.date}: ${day.sent} sent, ${day.replies} replies`}
            >
              <div
                className="w-full rounded-t-sm bg-emerald-400/80"
                style={{ height: `${(100 * day.replies) / peak}%` }}
              />
              <div
                className="w-full bg-indigo-400/60"
                style={{ height: `${(100 * day.sent) / peak}%` }}
              />
            </div>
          ))}
        </div>

        <div className="mt-3 flex justify-between text-xs text-gray-500">
          <span>{data.daily[0]?.date}</span>
          <span className="flex gap-4">
            <span className="flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-sm bg-indigo-400/60" /> Sent
            </span>
            <span className="flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-sm bg-emerald-400/80" /> Replies
            </span>
          </span>
          <span>{data.daily[data.daily.length - 1]?.date}</span>
        </div>
      </Panel>

      {/* ---------------- channels + intents ---------------- */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Panel title="By channel">
          {data.channels.length === 0 ? (
            <p className="text-sm text-gray-500">No conversations yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-gray-500">
                  <tr>
                    <th className="pb-2 font-medium">Channel</th>
                    <th className="pb-2 text-right font-medium">Sent</th>
                    <th className="pb-2 text-right font-medium">Threads</th>
                    <th className="pb-2 text-right font-medium">Replied</th>
                    <th className="pb-2 text-right font-medium">Reply rate</th>
                  </tr>
                </thead>
                <tbody className="text-gray-200">
                  {data.channels.map((row) => (
                    <tr key={row.channel} className="border-t border-white/5">
                      <td className="py-2 capitalize">{row.channel}</td>
                      <td className="py-2 text-right tabular-nums">{row.sent}</td>
                      <td className="py-2 text-right tabular-nums">{row.conversations}</td>
                      <td className="py-2 text-right tabular-nums">{row.replied}</td>
                      <td className="py-2 text-right tabular-nums">{row.reply_rate}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>

        <Panel title="Reply intents" description="How the conversation agent classified replies.">
          {Object.keys(data.intents).length === 0 ? (
            <p className="text-sm text-gray-500">No replies classified yet.</p>
          ) : (
            <div className="space-y-2">
              {Object.entries(data.intents)
                .sort((a, b) => b[1] - a[1])
                .map(([intent, count]) => (
                  <div key={intent} className="flex items-center justify-between text-sm">
                    <span className="capitalize text-gray-300">{intent.replace(/_/g, " ")}</span>
                    <span className="tabular-nums text-white">{count}</span>
                  </div>
                ))}
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
