"use client";

import { useEffect, useState } from "react";
import { apiFetch, formatUptime } from "@/lib/api";
import type { BotStatusResponse } from "@/types";

export default function StatusPage() {
  const [status, setStatus] = useState<BotStatusResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    apiFetch<BotStatusResponse>("/api/v1/status")
      .then((data) => {
        setStatus(data);
        setError(null);
      })
      .catch((err) => setError(err.message || "Unable to reach bot API."));
  };

  useEffect(() => {
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, []);

  return (
    <div className="mx-auto max-w-5xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-4xl font-bold text-white">System Status</h1>
          <p className="mt-2 text-slate-400">
            Live service health from Tsukina&apos;s backend API (auto-refreshes every 15s).
          </p>
        </div>
        <button
          type="button"
          onClick={load}
          className="rounded-xl border border-white/10 bg-white/5 px-4 py-2 text-sm font-medium text-white hover:bg-white/10"
        >
          Refresh
        </button>
      </div>

      {error && (
        <div className="mt-8 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-5 text-sm text-rose-200">
          Offline / Unreachable: {error}
        </div>
      )}

      {status && (
        <div className="mt-10 grid gap-6 sm:grid-cols-2">
          <StatusCard
            title="Discord Bot"
            state={status.bot.status}
            ok={status.bot.status === "online"}
            details={[
              `User: ${status.bot.username ?? "Not connected"}`,
              `Guilds: ${status.bot.guild_count}`,
              `Latency: ${status.bot.latency_ms != null ? `${status.bot.latency_ms} ms` : "—"}`,
              `Uptime: ${formatUptime(status.bot.uptime_seconds)}`,
            ]}
          />
          <StatusCard
            title="SQLite Database"
            state={status.database.status}
            ok={status.database.status === "connected"}
            details={["Engine: SQLite (aiosqlite)"]}
          />
          <StatusCard
            title="Music / Lavalink"
            state={
              status.music.lavalink.available
                ? "available"
                : status.music.lavalink.enabled
                ? "degraded"
                : "disabled"
            }
            ok={status.music.lavalink.available}
            details={[
              `Lavalink enabled: ${status.music.lavalink.enabled ? "Yes" : "No"}`,
              `Connected nodes: ${status.music.lavalink.connected_nodes}`,
              `Fallback available: ${status.music.fallback_available ? "Yes" : "No"}`,
            ]}
          />
          <StatusCard
            title="Discord OAuth2"
            state={status.oauth_configured ? "configured" : "not configured"}
            ok={status.oauth_configured}
            details={[
              status.oauth_configured
                ? "Ready for dashboard sign-in."
                : "Set DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, and DISCORD_REDIRECT_URI on backend.",
            ]}
          />
        </div>
      )}
    </div>
  );
}

function StatusCard({
  title,
  state,
  ok,
  details,
}: {
  title: string;
  state: string;
  ok: boolean;
  details: string[];
}) {
  return (
    <div className="glass-card rounded-2xl p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">{title}</h2>
        <span
          className={`rounded-full px-3 py-1 text-xs font-medium capitalize ${
            ok
              ? "bg-emerald-500/15 text-emerald-300"
              : "bg-amber-500/15 text-amber-300"
          }`}
        >
          {state}
        </span>
      </div>
      <ul className="mt-4 space-y-1.5 text-sm text-slate-400">
        {details.map((d) => (
          <li key={d}>{d}</li>
        ))}
      </ul>
    </div>
  );
}
