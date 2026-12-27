"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiFetch, getLoginUrl } from "@/lib/api";
import type { AuthUser, GuildSummary } from "@/types";

export default function DashboardServersPage() {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [guilds, setGuilds] = useState<GuildSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [unauthorized, setUnauthorized] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([
      apiFetch<{ user: AuthUser }>("/api/v1/auth/me"),
      apiFetch<{ guilds: GuildSummary[] }>("/api/v1/guilds"),
    ])
      .then(([me, g]) => {
        if (!active) return;
        setUser(me.user);
        setGuilds(g.guilds);
        setUnauthorized(false);
        setError(null);
      })
      .catch((err: Error & { status?: number }) => {
        if (!active) return;
        if (err.status === 401) {
          setUnauthorized(true);
        } else {
          setError(err.message || "Unable to load servers.");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const handleLogout = async () => {
    await apiFetch("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
    setUser(null);
    setUnauthorized(true);
  };

  if (loading) {
    return (
      <div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 lg:px-8">
        <div className="h-8 w-48 animate-pulse rounded-lg bg-white/10" />
        <div className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {[1, 2, 3].map((n) => (
            <div key={n} className="h-32 animate-pulse rounded-2xl bg-white/5" />
          ))}
        </div>
      </div>
    );
  }

  if (unauthorized) {
    return (
      <div className="mx-auto flex min-h-[65vh] max-w-md flex-col items-center justify-center px-4 text-center">
        <div className="glass-card w-full rounded-3xl p-8">
          <h1 className="text-2xl font-bold text-white">Dashboard Login Required</h1>
          <p className="mt-3 text-sm text-slate-400">
            Sign in with Discord to view and manage your authorized servers.
          </p>
          <a
            href={getLoginUrl()}
            className="mt-6 block w-full rounded-xl bg-linear-to-r from-violet-600 to-cyan-500 px-5 py-3 text-sm font-semibold text-white hover:opacity-90"
          >
            Login with Discord
          </a>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold text-white">Select a Server</h1>
          <p className="mt-1 text-sm text-slate-400">
            Signed in as <span className="text-white">{user?.global_name}</span>
          </p>
        </div>
        <button
          type="button"
          onClick={handleLogout}
          className="rounded-xl border border-white/10 bg-white/5 px-4 py-2 text-sm text-slate-200 hover:bg-white/10"
        >
          Logout
        </button>
      </div>

      {error && (
        <div className="mt-6 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {guilds.map((guild) => (
          <div
            key={guild.id}
            className="glass-card flex flex-col justify-between rounded-2xl p-5"
          >
            <div className="flex items-center gap-3">
              {guild.icon_url ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={guild.icon_url}
                  alt={guild.name}
                  className="h-11 w-11 rounded-xl object-cover"
                />
              ) : (
                <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-violet-500/20 text-base font-bold text-violet-300">
                  {guild.name.slice(0, 1).toUpperCase()}
                </div>
              )}
              <div className="min-w-0">
                <h2 className="truncate font-semibold text-white">{guild.name}</h2>
                <p className="text-xs text-slate-400">
                  {guild.bot_present ? "Tsukina active" : "Tsukina not added"}
                  {guild.member_count != null ? ` • ${guild.member_count} members` : ""}
                </p>
              </div>
            </div>

            <div className="mt-5">
              {guild.bot_present && guild.can_manage ? (
                <Link
                  href={`/dashboard/${guild.id}`}
                  className="block w-full rounded-xl bg-violet-600/90 px-4 py-2 text-center text-sm font-medium text-white hover:bg-violet-500"
                >
                  Manage Server
                </Link>
              ) : !guild.bot_present && guild.can_manage && guild.invite_url ? (
                <a
                  href={guild.invite_url}
                  target="_blank"
                  rel="noreferrer"
                  className="block w-full rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-4 py-2 text-center text-sm font-medium text-cyan-300 hover:bg-cyan-500/20"
                >
                  Add Tsukina
                </a>
              ) : (
                <span className="block w-full rounded-xl border border-white/10 bg-white/5 px-4 py-2 text-center text-xs text-slate-500">
                  No manage permission
                </span>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
