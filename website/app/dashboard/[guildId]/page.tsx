"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { GuildChannel, GuildOverview, GuildRole } from "@/types";

const TABS = [
  "Overview",
  "Command Center",
  "Moderation",
  "AutoMod",
  "Welcome",
  "Logging",
  "Roles",
  "Leveling",
  "Tickets",
  "Suggestions",
  "Music",
  "Audit Logs",
  "Settings",
] as const;

type Tab = (typeof TABS)[number];

function GuildDashboardContent() {
  const params = useParams<{ guildId: string }>();
  const guildId = params.guildId;
  const [tab, setTab] = useState<Tab>("Overview");
  const [overview, setOverview] = useState<GuildOverview | null>(null);
  const [channels, setChannels] = useState<GuildChannel[]>([]);
  const [roles, setRoles] = useState<GuildRole[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 3000);
  };

  const loadBase = useCallback(() => {
    Promise.all([
      apiFetch<GuildOverview>(`/api/v1/guilds/${guildId}/overview`),
      apiFetch<{ channels: GuildChannel[] }>(`/api/v1/guilds/${guildId}/channels`),
      apiFetch<{ roles: GuildRole[] }>(`/api/v1/guilds/${guildId}/roles`),
    ])
      .then(([ov, ch, ro]) => {
        setOverview(ov);
        setChannels(ch.channels);
        setRoles(ro.roles);
        setError(null);
      })
      .catch((err) => setError(err.message || "Failed to load guild data."));
  }, [guildId]);

  useEffect(() => {
    loadBase();
  }, [loadBase]);

  if (error) {
    return (
      <div className="mx-auto max-w-4xl px-4 py-16">
        <div className="rounded-2xl border border-rose-500/30 bg-rose-500/10 p-6 text-rose-200">
          {error}
        </div>
        <Link href="/dashboard" className="mt-4 inline-block text-sm text-cyan-300">
          ← Back to servers
        </Link>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
      {toast && (
        <div className="fixed bottom-6 right-6 z-50 rounded-xl border border-emerald-500/40 bg-[#0b1020] px-4 py-2.5 text-sm text-emerald-300 shadow-xl">
          {toast}
        </div>
      )}

      <div className="mb-6 flex flex-wrap items-center justify-between gap-4">
        <div>
          <Link href="/dashboard" className="text-xs text-slate-400 hover:text-white">
            ← All Servers
          </Link>
          <h1 className="mt-1 text-2xl font-bold text-white">
            {overview?.guild.name ?? "Loading server..."}
          </h1>
        </div>
      </div>

      <div className="flex flex-col gap-6 lg:flex-row">
        <aside className="flex gap-1 overflow-x-auto lg:w-52 lg:flex-col lg:overflow-visible">
          {TABS.map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTab(t)}
              className={`shrink-0 rounded-xl px-3.5 py-2 text-left text-sm font-medium transition-colors ${
                tab === t
                  ? "bg-violet-600/20 text-cyan-300 border border-violet-500/30"
                  : "text-slate-400 hover:bg-white/5 hover:text-white"
              }`}
            >
              {t}
            </button>
          ))}
        </aside>

        <section className="min-w-0 flex-1">
          {tab === "Overview" && overview && (
            <div className="space-y-6">
              <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                <Metric label="Members" value={String(overview.guild.member_count)} />
                <Metric label="Channels" value={String(overview.guild.channel_count)} />
                <Metric label="Roles" value={String(overview.guild.role_count)} />
                <Metric label="Prefix" value={overview.features.prefix} />
              </div>

              <div className="glass-card rounded-2xl p-6">
                <h2 className="text-lg font-semibold text-white">Module Status</h2>
                <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4 text-sm">
                  <Badge label="AutoMod" on={overview.features.automod_enabled} />
                  <Badge label="Welcome" on={overview.features.welcome_enabled} />
                  <Badge label="Logging" on={overview.features.logging_enabled} />
                  <Badge label="Leveling" on={overview.features.leveling_enabled} />
                </div>
              </div>

              <div className="glass-card rounded-2xl p-6">
                <h2 className="text-lg font-semibold text-white">Recent Moderation Cases</h2>
                {overview.recent_mod_cases.length === 0 ? (
                  <p className="mt-3 text-sm text-slate-400">No moderation cases recorded.</p>
                ) : (
                  <ul className="mt-4 space-y-2 text-sm">
                    {overview.recent_mod_cases.map((c) => (
                      <li
                        key={c.case_id}
                        className="flex items-center justify-between rounded-xl bg-black/25 px-4 py-2.5"
                      >
                        <span className="text-slate-200">
                          <span className="font-mono text-cyan-300">#{c.case_id}</span>{" "}
                          {c.action} — {c.reason}
                        </span>
                        <span className="text-xs text-slate-500">{c.created_at}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}

          {tab === "Command Center" && (
            <CommandCenterPanel guildId={guildId} onExecuted={(msg) => { notify(msg); loadBase(); }} />
          )}
          {tab === "Settings" && (
            <SettingsPanel guildId={guildId} onSaved={notify} />
          )}
          {tab === "AutoMod" && (
            <AutoModPanel guildId={guildId} onSaved={notify} />
          )}
          {tab === "Welcome" && (
            <WelcomePanel guildId={guildId} channels={channels} onSaved={notify} />
          )}
          {tab === "Logging" && (
            <LoggingPanel guildId={guildId} channels={channels} onSaved={notify} />
          )}
          {tab === "Roles" && (
            <div className="glass-card rounded-2xl p-6">
              <h2 className="text-lg font-semibold text-white">Server Roles</h2>
              <div className="mt-4 space-y-2">
                {roles.map((r) => (
                  <div
                    key={r.id}
                    className="flex items-center justify-between rounded-xl bg-black/25 px-4 py-2 text-sm"
                  >
                    <span className="flex items-center gap-2 text-white">
                      <span
                        className="h-3 w-3 rounded-full"
                        style={{ backgroundColor: r.color === "#000000" ? "#64748b" : r.color }}
                      />
                      {r.name}
                    </span>
                    <span className="text-xs text-slate-400">
                      {r.assignable ? "Assignable" : r.managed ? "Managed" : "Above bot role"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
          {tab === "Leveling" && (
            <LevelingPanel guildId={guildId} channels={channels} onSaved={notify} />
          )}
          {tab === "Moderation" && <ModerationPanel guildId={guildId} onChanged={(m) => { notify(m); loadBase(); }} />}
          {tab === "Tickets" && <TicketsPanel guildId={guildId} channels={channels} roles={roles} onSaved={notify} />}
          {tab === "Suggestions" && <SuggestionsPanel guildId={guildId} channels={channels} roles={roles} onSaved={notify} />}
          {tab === "Music" && <MusicPanel guildId={guildId} />}
          {tab === "Audit Logs" && <AuditLogsPanel guildId={guildId} />}
        </section>
      </div>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="glass-card rounded-2xl p-4">
      <div className="text-xs uppercase tracking-wider text-slate-400">{label}</div>
      <div className="mt-1 text-2xl font-bold text-white">{value}</div>
    </div>
  );
}

function Badge({ label, on }: { label: string; on: boolean }) {
  return (
    <div className="flex items-center justify-between rounded-xl bg-black/25 px-3 py-2">
      <span className="text-slate-300">{label}</span>
      <span className={on ? "text-emerald-300 font-medium" : "text-slate-500"}>
        {on ? "On" : "Off"}
      </span>
    </div>
  );
}

function SettingsPanel({ guildId, onSaved }: { guildId: string; onSaved: (m: string) => void }) {
  const [prefix, setPrefix] = useState("!");
  useEffect(() => {
    apiFetch<{ prefix: string }>(`/api/v1/guilds/${guildId}/settings`).then((d) => setPrefix(d.prefix));
  }, [guildId]);

  const save = async () => {
    await apiFetch(`/api/v1/guilds/${guildId}/settings`, {
      method: "PATCH",
      body: JSON.stringify({ prefix }),
    });
    onSaved("Prefix updated.");
  };

  return (
    <div className="glass-card rounded-2xl p-6 space-y-4">
      <h2 className="text-lg font-semibold text-white">General Settings</h2>
      <div>
        <label className="block text-sm text-slate-300">Command Prefix</label>
        <input
          value={prefix}
          maxLength={5}
          onChange={(e) => setPrefix(e.target.value)}
          className="mt-1.5 w-32 rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
        />
      </div>
      <button onClick={save} className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500">
        Save Settings
      </button>
    </div>
  );
}

function AutoModPanel({ guildId, onSaved }: { guildId: string; onSaved: (m: string) => void }) {
  const [form, setForm] = useState({
    enabled: false,
    spam_threshold: 5,
    spam_window_seconds: 10,
    mentions_threshold: 5,
    warning_threshold: 3,
  });

  useEffect(() => {
    apiFetch<typeof form>(`/api/v1/guilds/${guildId}/automod`).then(setForm);
  }, [guildId]);

  const save = async () => {
    await apiFetch(`/api/v1/guilds/${guildId}/automod`, {
      method: "PATCH",
      body: JSON.stringify(form),
    });
    onSaved("AutoMod settings saved.");
  };

  return (
    <div className="glass-card rounded-2xl p-6 space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">AutoMod Configuration</h2>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
          />
          Enabled
        </label>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <NumField label="Spam threshold" value={form.spam_threshold} onChange={(v) => setForm({ ...form, spam_threshold: v })} />
        <NumField label="Spam window (s)" value={form.spam_window_seconds} onChange={(v) => setForm({ ...form, spam_window_seconds: v })} />
        <NumField label="Mentions threshold" value={form.mentions_threshold} onChange={(v) => setForm({ ...form, mentions_threshold: v })} />
        <NumField label="Warning threshold" value={form.warning_threshold} onChange={(v) => setForm({ ...form, warning_threshold: v })} />
      </div>
      <button onClick={save} className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500">
        Save AutoMod
      </button>
    </div>
  );
}

function WelcomePanel({ guildId, channels, onSaved }: { guildId: string; channels: GuildChannel[]; onSaved: (m: string) => void }) {
  const [form, setForm] = useState({
    welcome_enabled: false,
    welcome_channel_id: "",
    welcome_message: "",
    goodbye_enabled: false,
    goodbye_channel_id: "",
    goodbye_message: "",
  });

  useEffect(() => {
    apiFetch<typeof form>(`/api/v1/guilds/${guildId}/welcome`).then((d) =>
      setForm({
        ...d,
        welcome_channel_id: d.welcome_channel_id || "",
        goodbye_channel_id: d.goodbye_channel_id || "",
      })
    );
  }, [guildId]);

  const textChannels = channels.filter((c) => c.type.includes("text"));

  const save = async () => {
    await apiFetch(`/api/v1/guilds/${guildId}/welcome`, {
      method: "PATCH",
      body: JSON.stringify(form),
    });
    onSaved("Welcome settings saved.");
  };

  return (
    <div className="glass-card rounded-2xl p-6 space-y-4">
      <h2 className="text-lg font-semibold text-white">Welcome & Goodbye</h2>
      <label className="flex items-center gap-2 text-sm text-slate-300">
        <input type="checkbox" checked={form.welcome_enabled} onChange={(e) => setForm({ ...form, welcome_enabled: e.target.checked })} />
        Enable welcome messages
      </label>
      <select
        value={form.welcome_channel_id}
        onChange={(e) => setForm({ ...form, welcome_channel_id: e.target.value })}
        className="w-full rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
      >
        <option value="">Select welcome channel</option>
        {textChannels.map((c) => (
          <option key={c.id} value={c.id}>#{c.name}</option>
        ))}
      </select>
      <textarea
        rows={3}
        value={form.welcome_message}
        onChange={(e) => setForm({ ...form, welcome_message: e.target.value })}
        className="w-full rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
      />
      <button onClick={save} className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500">
        Save Welcome
      </button>
    </div>
  );
}

function LoggingPanel({ guildId, channels, onSaved }: { guildId: string; channels: GuildChannel[]; onSaved: (m: string) => void }) {
  const [enabled, setEnabled] = useState(false);
  const [channelMap, setChannelMap] = useState<Record<string, string>>({});

  useEffect(() => {
    apiFetch<{ enabled: boolean; channels: Record<string, string> }>(`/api/v1/guilds/${guildId}/logging`).then((d) => {
      setEnabled(d.enabled);
      setChannelMap(d.channels || {});
    });
  }, [guildId]);

  const textChannels = channels.filter((c) => c.type.includes("text"));
  const save = async () => {
    await apiFetch(`/api/v1/guilds/${guildId}/logging`, {
      method: "PATCH",
      body: JSON.stringify({ enabled, channels: channelMap }),
    });
    onSaved("Logging configuration saved.");
  };

  return (
    <div className="glass-card rounded-2xl p-6 space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">Logging</h2>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enabled
        </label>
      </div>
      <select
        value={channelMap.moderation || ""}
        onChange={(e) => setChannelMap({ ...channelMap, moderation: e.target.value })}
        className="w-full rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
      >
        <option value="">Moderation log channel</option>
        {textChannels.map((c) => (
          <option key={c.id} value={c.id}>#{c.name}</option>
        ))}
      </select>
      <button onClick={save} className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500">
        Save Logging
      </button>
    </div>
  );
}

function LevelingPanel({ guildId, channels, onSaved }: { guildId: string; channels: GuildChannel[]; onSaved: (m: string) => void }) {
  const [config, setConfig] = useState({ enabled: false, min_xp: 15, max_xp: 25, cooldown_seconds: 60, announcement_channel_id: "" });
  const [leaderboard, setLeaderboard] = useState<Array<{ user_id: string; xp: number; level: number }>>([]);

  useEffect(() => {
    apiFetch<{ config: typeof config; leaderboard: typeof leaderboard }>(`/api/v1/guilds/${guildId}/leveling`).then((d) => {
      setConfig({ ...d.config, announcement_channel_id: d.config.announcement_channel_id || "" });
      setLeaderboard(d.leaderboard);
    });
  }, [guildId]);

  const textChannels = channels.filter((c) => c.type.includes("text"));
  const save = async () => {
    await apiFetch(`/api/v1/guilds/${guildId}/leveling`, {
      method: "PATCH",
      body: JSON.stringify(config),
    });
    onSaved("Leveling settings saved.");
  };

  return (
    <div className="space-y-6">
      <div className="glass-card rounded-2xl p-6 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-white">Leveling</h2>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input type="checkbox" checked={config.enabled} onChange={(e) => setConfig({ ...config, enabled: e.target.checked })} />
            Enabled
          </label>
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          <NumField label="Min XP" value={config.min_xp} onChange={(v) => setConfig({ ...config, min_xp: v })} />
          <NumField label="Max XP" value={config.max_xp} onChange={(v) => setConfig({ ...config, max_xp: v })} />
          <NumField label="Cooldown (s)" value={config.cooldown_seconds} onChange={(v) => setConfig({ ...config, cooldown_seconds: v })} />
        </div>
        <select
          value={config.announcement_channel_id}
          onChange={(e) => setConfig({ ...config, announcement_channel_id: e.target.value })}
          className="w-full rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
        >
          <option value="">Level-up channel</option>
          {textChannels.map((c) => (
            <option key={c.id} value={c.id}>#{c.name}</option>
          ))}
        </select>
        <button onClick={save} className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-medium text-white hover:bg-violet-500">
          Save Leveling
        </button>
      </div>

      <div className="glass-card rounded-2xl p-6">
        <h3 className="text-base font-semibold text-white">Top Leaderboard</h3>
        {leaderboard.length === 0 ? (
          <p className="mt-3 text-sm text-slate-400">No XP data yet.</p>
        ) : (
          <div className="mt-3 space-y-2 text-sm">
            {leaderboard.map((row, idx) => (
              <div key={row.user_id} className="flex justify-between rounded-xl bg-black/25 px-4 py-2">
                <span className="text-slate-200">#{idx + 1} • User {row.user_id}</span>
                <span className="text-cyan-300">Lvl {row.level} ({row.xp} XP)</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function SimpleJsonPanel({ guildId, endpoint, title }: { guildId: string; endpoint: string; title: string }) {
  const [data, setData] = useState<unknown>(null);
  useEffect(() => {
    apiFetch(`/api/v1/guilds/${guildId}/${endpoint}`).then(setData);
  }, [guildId, endpoint]);

  return (
    <div className="glass-card rounded-2xl p-6">
      <h2 className="text-lg font-semibold text-white">{title}</h2>
      <pre className="mt-4 overflow-x-auto rounded-xl bg-black/30 p-4 text-xs text-slate-300">
        {data ? JSON.stringify(data, null, 2) : "Loading..."}
      </pre>
    </div>
  );
}

function NumField({ label, value, onChange }: { label: string; value: number; onChange: (n: number) => void }) {
  return (
    <div>
      <label className="block text-xs text-slate-400">{label}</label>
      <input
        type="number"
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-1 w-full rounded-xl border border-white/10 bg-[#0b1020] px-3 py-2 text-sm text-white"
      />
    </div>
  );
}

function CommandCenterPanel({ guildId, onExecuted }: { guildId: string; onExecuted: (m: string) => void }) {
  type ActionDef = {
    id: string;
    category: string;
    description: string;
    destructive: boolean;
    params: Array<{ name: string; type: string; required: boolean; placeholder?: string }>;
  };
  const [actions, setActions] = useState<ActionDef[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [values, setValues] = useState<Record<string, string | boolean>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<{ actions: ActionDef[] }>(`/api/v1/guilds/${guildId}/actions`)
      .then((d) => {
        setActions(d.actions);
        if (d.actions.length > 0) setSelected(d.actions[0].id);
      })
      .catch((e) => setError(e.message || "Failed to load actions."));
  }, [guildId]);

  const current = actions.find((a) => a.id === selected);

  const run = async () => {
    if (!current) return;
    if (current.destructive && !window.confirm(`Confirm destructive action: ${current.id}?`)) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = {};
      for (const p of current.params) {
        if (p.type === "boolean") payload[p.name] = Boolean(values[p.name]);
        else if (p.type === "number") payload[p.name] = Number(values[p.name] || 0);
        else payload[p.name] = String(values[p.name] || "");
      }
      const res = await apiFetch<{ message: string }>(`/api/v1/guilds/${guildId}/execute`, {
        method: "POST",
        body: JSON.stringify({ action: current.id, params: payload }),
      });
      onExecuted(res.message || "Action executed.");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Execution failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="glass-card rounded-2xl p-6 space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-white">Web Command Center</h2>
        <p className="mt-1 text-xs text-neutral-400">
          Execute allowlisted Tsukina actions directly against the live bot &amp; SQLite database. Every execution is audit-logged.
        </p>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      <div>
        <label className="block text-xs text-neutral-400">Select Action</label>
        <select
          value={selected}
          onChange={(e) => {
            setSelected(e.target.value);
            setValues({});
            setError(null);
          }}
          className="mt-1 w-full rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white"
        >
          {actions.map((a) => (
            <option key={a.id} value={a.id}>
              [{a.category}] {a.id}
            </option>
          ))}
        </select>
      </div>

      {current && (
        <div className="space-y-4 rounded-xl border border-white/10 bg-black/25 p-4">
          <p className="text-sm text-neutral-200">{current.description}</p>
          {current.params.map((p) => (
            <div key={p.name}>
              {p.type === "boolean" ? (
                <label className="flex items-center gap-2 text-sm text-neutral-200">
                  <input
                    type="checkbox"
                    checked={Boolean(values[p.name])}
                    onChange={(e) => setValues({ ...values, [p.name]: e.target.checked })}
                  />
                  {p.name}
                </label>
              ) : (
                <>
                  <label className="block text-xs text-neutral-400">{p.name}</label>
                  <input
                    type={p.type === "number" ? "number" : "text"}
                    placeholder={p.placeholder || ""}
                    value={String(values[p.name] ?? "")}
                    onChange={(e) => setValues({ ...values, [p.name]: e.target.value })}
                    className="mt-1 w-full rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white"
                  />
                </>
              )}
            </div>
          ))}
          <button
            type="button"
            disabled={busy}
            onClick={run}
            className="rounded-full border border-white/25 bg-white/15 px-5 py-2 text-sm font-semibold text-white transition-colors hover:bg-white/25 disabled:opacity-50"
          >
            {busy ? "Executing..." : current.destructive ? "Execute (Confirm)" : "Execute Action"}
          </button>
        </div>
      )}
    </div>
  );
}

function AuditLogsPanel({ guildId }: { guildId: string }) {
  const [logs, setLogs] = useState<Array<{ id: number; actor_id: string | null; action: string; details: string; created_at: string }>>([]);
  useEffect(() => {
    apiFetch<{ logs: typeof logs }>(`/api/v1/guilds/${guildId}/audit-logs`)
      .then((d) => setLogs(d.logs))
      .catch(() => setLogs([]));
  }, [guildId]);

  return (
    <div className="glass-card rounded-2xl p-6">
      <h2 className="text-lg font-semibold text-white">Audit Logs</h2>
      {logs.length === 0 ? (
        <p className="mt-3 text-sm text-neutral-400">No audit log entries recorded yet.</p>
      ) : (
        <div className="mt-4 space-y-2 text-sm">
          {logs.map((l) => (
            <div key={l.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-black/25 px-4 py-2.5">
              <div>
                <span className="font-mono text-xs text-white">{l.action}</span>
                <span className="ml-2 text-neutral-400">{l.details}</span>
              </div>
              <span className="text-xs text-neutral-500">
                {l.actor_id ? `User ${l.actor_id} • ` : ""}
                {l.created_at}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function TicketsPanel({
  guildId,
  channels,
  roles,
  onSaved,
}: {
  guildId: string;
  channels: GuildChannel[];
  roles: GuildRole[];
  onSaved: (m: string) => void;
}) {
  const [form, setForm] = useState({
    panel_channel_id: "",
    category_id: "",
    log_channel_id: "",
    support_role_id: "",
    max_open_per_user: 1,
    cooldown_seconds: 60,
    rating_enabled: true,
  });
  const [tickets, setTickets] = useState<Array<{ ticket_number: number; creator_id: string; category_name: string; status: string; created_at: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    apiFetch<{ config: typeof form | null; tickets: typeof tickets }>(`/api/v1/guilds/${guildId}/tickets`)
      .then((d) => {
        if (d.config) {
          setForm({
            panel_channel_id: d.config.panel_channel_id || "",
            category_id: d.config.category_id || "",
            log_channel_id: d.config.log_channel_id || "",
            support_role_id: d.config.support_role_id || "",
            max_open_per_user: d.config.max_open_per_user ?? 1,
            cooldown_seconds: d.config.cooldown_seconds ?? 60,
            rating_enabled: Boolean(d.config.rating_enabled),
          });
        }
        setTickets(d.tickets || []);
        setError(null);
      })
      .catch((e) => setError(e.message || "Failed to load ticket configuration."))
      .finally(() => setLoading(false));
  }, [guildId]);

  useEffect(() => {
    load();
  }, [load]);

  const textChannels = channels.filter((c) => c.type.includes("text"));
  const categoryChannels = channels.filter((c) => c.type.includes("category"));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await apiFetch(`/api/v1/guilds/${guildId}/tickets`, {
        method: "PATCH",
        body: JSON.stringify(form),
      });
      onSaved("Ticket settings saved.");
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to save ticket settings.");
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <div className="glass-card rounded-2xl p-6 text-sm text-neutral-400">Loading ticket settings...</div>;

  return (
    <div className="space-y-6">
      <div className="glass-card rounded-2xl p-6 space-y-4">
        <h2 className="text-lg font-semibold text-white">Ticket Configuration</h2>
        {error && <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">{error}</div>}
        <div className="grid gap-4 sm:grid-cols-2">
          <select value={form.panel_channel_id} onChange={(e) => setForm({ ...form, panel_channel_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Panel channel</option>
            {textChannels.map((c) => <option key={c.id} value={c.id}>#{c.name}</option>)}
          </select>
          <select value={form.category_id} onChange={(e) => setForm({ ...form, category_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Ticket category</option>
            {categoryChannels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <select value={form.log_channel_id} onChange={(e) => setForm({ ...form, log_channel_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Log channel</option>
            {textChannels.map((c) => <option key={c.id} value={c.id}>#{c.name}</option>)}
          </select>
          <select value={form.support_role_id} onChange={(e) => setForm({ ...form, support_role_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Support role</option>
            {roles.filter((r) => !r.managed).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
          <NumField label="Max open per user (1-10)" value={form.max_open_per_user} onChange={(v) => setForm({ ...form, max_open_per_user: v })} />
          <NumField label="Cooldown seconds (0-3600)" value={form.cooldown_seconds} onChange={(v) => setForm({ ...form, cooldown_seconds: v })} />
        </div>
        <label className="flex items-center gap-2 text-sm text-neutral-300">
          <input type="checkbox" checked={form.rating_enabled} onChange={(e) => setForm({ ...form, rating_enabled: e.target.checked })} />
          Enable post-close feedback rating
        </label>
        <button type="button" disabled={saving} onClick={save} className="rounded-full border border-white/25 bg-white/15 px-5 py-2 text-sm font-semibold text-white hover:bg-white/25 disabled:opacity-50">
          {saving ? "Saving..." : "Save Tickets"}
        </button>
      </div>

      <div className="glass-card rounded-2xl p-6">
        <h3 className="text-base font-semibold text-white">Recent Tickets</h3>
        {tickets.length === 0 ? (
          <p className="mt-3 text-sm text-neutral-400">No tickets recorded yet.</p>
        ) : (
          <div className="mt-3 space-y-2 text-sm">
            {tickets.map((t) => (
              <div key={t.ticket_number} className="flex flex-wrap justify-between gap-2 rounded-xl bg-black/25 px-4 py-2">
                <span className="text-neutral-200">#{t.ticket_number} • {t.category_name} ({t.status})</span>
                <span className="text-xs text-neutral-500">{t.created_at}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function SuggestionsPanel({
  guildId,
  channels,
  roles,
  onSaved,
}: {
  guildId: string;
  channels: GuildChannel[];
  roles: GuildRole[];
  onSaved: (m: string) => void;
}) {
  const [form, setForm] = useState({
    suggestion_channel_id: "",
    review_channel_id: "",
    staff_role_id: "",
    notify_author: true,
    allow_voting: true,
  });
  const [suggestions, setSuggestions] = useState<Array<{ id: number; author_id: string; content: string; status: string; created_at: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    apiFetch<{ config: typeof form | null; suggestions: typeof suggestions }>(`/api/v1/guilds/${guildId}/suggestions`)
      .then((d) => {
        if (d.config) {
          setForm({
            suggestion_channel_id: d.config.suggestion_channel_id || "",
            review_channel_id: d.config.review_channel_id || "",
            staff_role_id: d.config.staff_role_id || "",
            notify_author: Boolean(d.config.notify_author),
            allow_voting: Boolean(d.config.allow_voting),
          });
        }
        setSuggestions(d.suggestions || []);
        setError(null);
      })
      .catch((e) => setError(e.message || "Failed to load suggestion configuration."))
      .finally(() => setLoading(false));
  }, [guildId]);

  useEffect(() => {
    load();
  }, [load]);

  const textChannels = channels.filter((c) => c.type.includes("text"));

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await apiFetch(`/api/v1/guilds/${guildId}/suggestions`, {
        method: "PATCH",
        body: JSON.stringify(form),
      });
      onSaved("Suggestion settings saved.");
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to save suggestion settings.");
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <div className="glass-card rounded-2xl p-6 text-sm text-neutral-400">Loading suggestion settings...</div>;

  return (
    <div className="space-y-6">
      <div className="glass-card rounded-2xl p-6 space-y-4">
        <h2 className="text-lg font-semibold text-white">Suggestion Configuration</h2>
        {error && <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">{error}</div>}
        <div className="grid gap-4 sm:grid-cols-3">
          <select value={form.suggestion_channel_id} onChange={(e) => setForm({ ...form, suggestion_channel_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Suggestion channel</option>
            {textChannels.map((c) => <option key={c.id} value={c.id}>#{c.name}</option>)}
          </select>
          <select value={form.review_channel_id} onChange={(e) => setForm({ ...form, review_channel_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Review channel</option>
            {textChannels.map((c) => <option key={c.id} value={c.id}>#{c.name}</option>)}
          </select>
          <select value={form.staff_role_id} onChange={(e) => setForm({ ...form, staff_role_id: e.target.value })} className="rounded-xl border border-white/15 bg-[#0b1020] px-3 py-2 text-sm text-white">
            <option value="">Staff role</option>
            {roles.filter((r) => !r.managed).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </div>
        <div className="flex flex-wrap gap-6 text-sm text-neutral-300">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={form.notify_author} onChange={(e) => setForm({ ...form, notify_author: e.target.checked })} />
            Notify author on decision
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={form.allow_voting} onChange={(e) => setForm({ ...form, allow_voting: e.target.checked })} />
            Allow community voting
          </label>
        </div>
        <button type="button" disabled={saving} onClick={save} className="rounded-full border border-white/25 bg-white/15 px-5 py-2 text-sm font-semibold text-white hover:bg-white/25 disabled:opacity-50">
          {saving ? "Saving..." : "Save Suggestions"}
        </button>
      </div>

      <div className="glass-card rounded-2xl p-6">
        <h3 className="text-base font-semibold text-white">Recent Suggestions</h3>
        {suggestions.length === 0 ? (
          <p className="mt-3 text-sm text-neutral-400">No suggestions submitted yet.</p>
        ) : (
          <div className="mt-3 space-y-2 text-sm">
            {suggestions.map((s) => (
              <div key={s.id} className="flex flex-wrap justify-between gap-2 rounded-xl bg-black/25 px-4 py-2">
                <span className="text-neutral-200">#{s.id} ({s.status}) — {s.content}</span>
                <span className="text-xs text-neutral-500">{s.created_at}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function ModerationPanel({ guildId, onChanged }: { guildId: string; onChanged: (m: string) => void }) {
  const [cases, setCases] = useState<Array<{ case_id: number; target_id: string; moderator_id: string; action: string; reason: string; active: boolean; created_at: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    apiFetch<{ cases: typeof cases }>(`/api/v1/guilds/${guildId}/moderation`)
      .then((d) => {
        setCases(d.cases || []);
        setError(null);
      })
      .catch((e) => setError(e.message || "Failed to load moderation cases."))
      .finally(() => setLoading(false));
  }, [guildId]);

  useEffect(() => {
    load();
  }, [load]);

  const revokeWarning = async (caseId: number) => {
    if (!window.confirm(`Revoke warning case #${caseId}?`)) return;
    setBusyId(caseId);
    setError(null);
    try {
      const res = await apiFetch<{ message: string }>(`/api/v1/guilds/${guildId}/execute`, {
        method: "POST",
        body: JSON.stringify({ action: "moderation.revoke_warning", params: { case_id: caseId } }),
      });
      onChanged(res.message || `Warning #${caseId} revoked.`);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to revoke warning.");
    } finally {
      setBusyId(null);
    }
  };

  if (loading) return <div className="glass-card rounded-2xl p-6 text-sm text-neutral-400">Loading moderation cases...</div>;

  return (
    <div className="glass-card rounded-2xl p-6 space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">Moderation Cases</h2>
        <button type="button" onClick={load} className="rounded-full border border-white/15 bg-white/5 px-3 py-1 text-xs text-neutral-200 hover:bg-white/10">
          Refresh
        </button>
      </div>
      {error && <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">{error}</div>}
      {cases.length === 0 ? (
        <p className="text-sm text-neutral-400">No moderation cases recorded for this server.</p>
      ) : (
        <div className="space-y-2">
          {cases.map((c) => (
            <div key={c.case_id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-black/25 px-4 py-3 text-sm">
              <div>
                <div className="text-white">
                  <span className="font-mono text-xs text-neutral-400">#{c.case_id}</span>{" "}
                  <span className="font-semibold capitalize">{c.action}</span>
                  <span className="ml-2 text-xs text-neutral-400">Target {c.target_id}</span>
                </div>
                <div className="mt-0.5 text-xs text-neutral-300">{c.reason}</div>
              </div>
              <div className="flex items-center gap-3">
                <span className="text-xs text-neutral-500">{c.created_at}</span>
                {c.action.toLowerCase() === "warn" && c.active && (
                  <button
                    type="button"
                    disabled={busyId === c.case_id}
                    onClick={() => revokeWarning(c.case_id)}
                    className="rounded-full border border-rose-400/30 bg-rose-500/10 px-3 py-1 text-xs font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-50"
                  >
                    {busyId === c.case_id ? "Revoking..." : "Revoke"}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function MusicPanel({ guildId }: { guildId: string }) {
  type MusicState = {
    lavalink: { enabled: boolean; connected_nodes: number; available: boolean };
    connected: boolean;
    channel_name: string | null;
    current_track: { title: string | null; author: string | null; length_ms: number | null } | null;
    fallback_available: boolean;
  };
  const [music, setMusic] = useState<MusicState | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    apiFetch<MusicState>(`/api/v1/guilds/${guildId}/music`)
      .then((d) => {
        setMusic(d);
        setError(null);
      })
      .catch((e) => setError(e.message || "Failed to load music status."));
  }, [guildId]);

  useEffect(() => {
    load();
  }, [load]);

  if (error) return <div className="glass-card rounded-2xl p-6 text-sm text-rose-200">{error}</div>;
  if (!music) return <div className="glass-card rounded-2xl p-6 text-sm text-neutral-400">Loading music status...</div>;

  return (
    <div className="glass-card rounded-2xl p-6 space-y-5">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">Music System</h2>
        <button type="button" onClick={load} className="rounded-full border border-white/15 bg-white/5 px-3 py-1 text-xs text-neutral-200 hover:bg-white/10">
          Refresh
        </button>
      </div>
      <div className="grid gap-3 sm:grid-cols-3 text-sm">
        <div className="rounded-xl bg-black/25 p-4">
          <div className="text-xs text-neutral-400">Lavalink</div>
          <div className="mt-1 font-semibold text-white">{music.lavalink.available ? "Available" : music.lavalink.enabled ? "Degraded" : "Disabled"}</div>
        </div>
        <div className="rounded-xl bg-black/25 p-4">
          <div className="text-xs text-neutral-400">Voice Channel</div>
          <div className="mt-1 font-semibold text-white">{music.connected ? music.channel_name || "Connected" : "Disconnected"}</div>
        </div>
        <div className="rounded-xl bg-black/25 p-4">
          <div className="text-xs text-neutral-400">Fallback Playback</div>
          <div className="mt-1 font-semibold text-white">{music.fallback_available ? "Ready" : "Unavailable"}</div>
        </div>
      </div>
      <div className="rounded-xl bg-black/25 p-4 text-sm">
        <div className="text-xs text-neutral-400">Now Playing</div>
        {music.current_track?.title ? (
          <div className="mt-1 text-white">
            {music.current_track.title}
            {music.current_track.author ? <span className="text-neutral-400"> — {music.current_track.author}</span> : null}
          </div>
        ) : (
          <div className="mt-1 text-neutral-500">Nothing currently playing.</div>
        )}
      </div>
    </div>
  );
}

export default function GuildDashboardPage() {
  return (
    <Suspense fallback={<div className="mx-auto max-w-7xl px-4 py-16 text-slate-400">Loading dashboard...</div>}>
      <GuildDashboardContent />
    </Suspense>
  );
}
