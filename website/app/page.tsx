"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { BotStats } from "@/types";

const ROTATING_FEATURES = [
  "AutoMod",
  "Moderation",
  "Welcome",
  "Tickets",
  "Leveling",
  "Music",
];

const PROTECTION_PREVIEW = [
  {
    id: "spam",
    title: "Spam & flood protection",
    subtitle: "Detect message bursts and repeat patterns",
    defaultOn: true,
  },
  {
    id: "mentions",
    title: "Mention protection",
    subtitle: "Limit mass mentions across server channels",
    defaultOn: true,
  },
  {
    id: "caps",
    title: "Excessive caps filter",
    subtitle: "Enforce configurable caps ratio thresholds",
    defaultOn: false,
  },
];

export default function HomePage() {
  const [stats, setStats] = useState<BotStats | null>(null);
  const [featureIdx, setFeatureIdx] = useState(0);
  const [previewToggles, setPreviewToggles] = useState<Record<string, boolean>>({
    spam: true,
    mentions: true,
    caps: false,
  });

  useEffect(() => {
    apiFetch<BotStats>("/api/v1/stats")
      .then((data) => setStats(data))
      .catch(() => setStats(null));
  }, []);

  useEffect(() => {
    const id = setInterval(() => {
      setFeatureIdx((i) => (i + 1) % ROTATING_FEATURES.length);
    }, 2600);
    return () => clearInterval(id);
  }, []);

  return (
    <div className="relative min-h-screen bg-[#07080a] text-white">
      {/* Fixed full-bleed background video (stays in place while cards scroll over it) */}
      <div className="fixed inset-0 z-0 overflow-hidden pointer-events-none">
        <video
          autoPlay
          loop
          muted
          playsInline
          preload="auto"
          aria-hidden="true"
          className="h-full w-full object-cover"
        >
          <source src="/hero-bg.mp4" type="video/mp4" />
        </video>
        <div className="absolute inset-0 bg-linear-to-b from-black/55 via-black/35 to-black/75" />
      </div>

      {/* Scrollable foreground content */}
      <div className="relative z-10">
        {/* Hero */}
        <section id="home" className="flex min-h-screen flex-col items-center justify-center px-4 pt-20 text-center">
          <div className="mx-auto flex max-w-3xl flex-col items-center">
            <div className="glass-pill mb-4 rounded-full px-4 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-100">
              Discord Server Management
            </div>

            <div className="glass-pill mb-7 inline-flex items-center gap-2 rounded-full px-4 py-1.5 text-sm text-neutral-200">
              <span
                className={`h-2 w-2 rounded-full ${
                  stats?.online ? "bg-emerald-400" : "bg-emerald-300/80"
                }`}
              />
              <span>
                Live protection for{" "}
                <strong className="font-semibold text-white">
                  {ROTATING_FEATURES[featureIdx]}
                </strong>
              </span>
            </div>

            <h1 className="text-5xl font-semibold tracking-tight text-white drop-shadow-[0_6px_30px_rgba(0,0,0,0.5)] sm:text-7xl">
              Your server
              <br />
              is guarded.
            </h1>

            <p className="mt-6 max-w-xl text-base leading-7 text-neutral-200/90 sm:text-lg">
              AutoMod, moderation, welcome cards, tickets and leveling. One bot,
              one dashboard.
            </p>

            <div className="mt-9 flex flex-wrap items-center justify-center gap-4">
              {stats?.invite_url ? (
                <a
                  href={stats.invite_url}
                  target="_blank"
                  rel="noreferrer"
                  className="rounded-full border border-white/30 bg-white/18 px-7 py-3 text-sm font-semibold text-white backdrop-blur-md transition-colors hover:bg-white/28"
                >
                  Add to Discord ↗
                </a>
              ) : (
                <Link
                  href="/documentation"
                  className="rounded-full border border-white/30 bg-white/18 px-7 py-3 text-sm font-semibold text-white backdrop-blur-md transition-colors hover:bg-white/28"
                >
                  Add to Discord ↗
                </Link>
              )}
              <Link
                href="/dashboard"
                className="rounded-full border border-white/25 bg-black/25 px-7 py-3 text-sm font-semibold text-white backdrop-blur-md transition-colors hover:bg-white/15"
              >
                Open dashboard →
              </Link>
            </div>

            <p className="mt-6 text-xs text-neutral-300/80">
              Connect with Discord to configure servers you manage.
            </p>
          </div>
        </section>

        {/* Glassmorphic Scroll Showcase Cards */}
        <section className="mx-auto max-w-5xl space-y-12 px-4 pb-24">
          {/* Card 1: Watch it protect (simulated preview) */}
          <div id="features" className="glass-nav scroll-mt-24 rounded-3xl p-6 sm:p-10">
            <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-400">
              Watch it protect
            </div>
            <h2 className="mt-2 text-3xl font-semibold tracking-tight text-white sm:text-4xl">
              A calmer response
              <br />
              when things get noisy.
            </h2>
            <p className="mt-3 max-w-md text-sm leading-6 text-neutral-300">
              A short, clearly labeled preview of how configured AutoMod rules
              keep channels clean during bursts of unwanted messages.
            </p>

            <div className="mt-8 overflow-hidden rounded-2xl border border-white/10 bg-black/55 backdrop-blur-md">
              <div className="flex items-center justify-between border-b border-white/10 px-4 py-2.5 text-[11px] text-neutral-400">
                <div className="flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
                  <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
                  <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
                </div>
                <span className="uppercase tracking-widest">
                  Demo Environment
                </span>
                <span className="uppercase tracking-widest text-neutral-500">
                  Simulated
                </span>
              </div>

              <div className="grid sm:grid-cols-[180px_1fr]">
                <div className="hidden border-r border-white/10 p-3 text-xs text-neutral-400 sm:block">
                  <div className="px-2 pb-2 text-[10px] font-semibold uppercase tracking-wider text-neutral-500">
                    Channels
                  </div>
                  <div className="rounded-lg bg-white/10 px-2.5 py-1.5 font-medium text-white">
                    # general
                  </div>
                  <div className="px-2.5 py-1.5 text-neutral-500">
                    # mod-logs
                  </div>
                  <div className="px-2.5 py-1.5 text-neutral-500">
                    # welcome
                  </div>
                </div>
                <div className="space-y-3 p-4 text-left text-sm">
                  <div className="flex items-start gap-3">
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/10 text-xs font-semibold text-white">
                      M
                    </div>
                    <div>
                      <div className="text-xs font-semibold text-white">
                        Mira{" "}
                        <span className="ml-1 font-normal text-neutral-500">
                          10:42
                        </span>
                      </div>
                      <p className="text-neutral-300">
                        Welcome, everyone. Glad you&apos;re here.
                      </p>
                    </div>
                  </div>
                  <div className="flex items-start gap-3 rounded-xl border border-white/10 bg-white/5 p-3">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                      src="/tsukina-logo.jpg"
                      alt="Tsukina"
                      className="h-8 w-8 shrink-0 rounded-full object-cover ring-1 ring-white/20"
                    />
                    <div>
                      <div className="text-xs font-semibold text-white">
                        Tsukina{" "}
                        <span className="ml-1 rounded bg-white/15 px-1.5 py-0.5 text-[10px] uppercase tracking-wider">
                          Bot
                        </span>
                      </div>
                      <p className="mt-0.5 text-neutral-300">
                        AutoMod detected a message burst and logged a moderation
                        case in <span className="text-white">#mod-logs</span>.
                      </p>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Card 2: Dashboard preview */}
          <div id="dashboard-preview" className="glass-nav scroll-mt-24 overflow-hidden rounded-3xl p-6 sm:p-10">
            <div className="grid gap-6 sm:grid-cols-[160px_1fr]">
              <div className="hidden space-y-1 text-left text-[11px] font-semibold uppercase tracking-wider text-neutral-500 sm:block">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src="/tsukina-logo.jpg"
                  alt="Tsukina"
                  className="mb-4 h-7 w-7 rounded-lg object-cover ring-1 ring-white/20"
                />
                <div className="rounded-lg px-2 py-1.5 text-neutral-400">
                  Overview
                </div>
                <div className="rounded-lg bg-white/10 px-2 py-1.5 text-white">
                  AutoMod
                </div>
                <div className="rounded-lg px-2 py-1.5 text-neutral-400">
                  Welcome
                </div>
                <div className="rounded-lg px-2 py-1.5 text-neutral-400">
                  Logging
                </div>
                <div className="rounded-lg px-2 py-1.5 text-neutral-400">
                  Settings
                </div>
              </div>

              <div>
                <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-400">
                  Safety / AutoMod
                </div>
                <h2 className="mt-1 text-2xl font-semibold text-white sm:text-3xl">
                  Server event protection
                </h2>
                <p className="mt-2 text-sm text-neutral-300">
                  Choose the protections Tsukina enforces when configured limits
                  are reached.
                </p>

                <div className="mt-6 space-y-3">
                  {PROTECTION_PREVIEW.map((item) => {
                    const on = previewToggles[item.id];
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() =>
                          setPreviewToggles((prev) => ({
                            ...prev,
                            [item.id]: !prev[item.id],
                          }))
                        }
                        className="flex w-full items-center justify-between rounded-2xl border border-white/10 bg-black/40 px-4 py-3.5 text-left transition-colors hover:border-white/20"
                      >
                        <div>
                          <div className="text-sm font-medium text-white">
                            {item.title}
                          </div>
                          <div className="text-xs text-neutral-400">
                            {item.subtitle}
                          </div>
                        </div>
                        <span
                          className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors ${
                            on ? "bg-white/80" : "bg-white/15"
                          }`}
                        >
                          <span
                            className={`inline-block h-4 w-4 transform rounded-full bg-black transition-transform ${
                              on ? "translate-x-6" : "translate-x-1"
                            }`}
                          />
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>

          {/* Card 3: Bot profile preview & live stats */}
          <div className="glass-nav grid items-center gap-8 rounded-3xl p-6 sm:grid-cols-2 sm:p-10">
            <div>
              <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-400">
                Unified Ecosystem
              </div>
              <h2 className="mt-2 text-3xl font-semibold tracking-tight text-white">
                Make Tsukina
                <br />
                feel like yours.
              </h2>
              <p className="mt-3 text-sm leading-6 text-neutral-300">
                Configure prefixes, AutoMod thresholds, welcome flows, logging
                channels, tickets, and suggestions from one live control panel.
              </p>
              <Link
                href="/dashboard"
                className="mt-6 inline-block rounded-full border border-white/25 bg-white/15 px-5 py-2 text-sm font-semibold text-white transition-colors hover:bg-white/25"
              >
                Open Dashboard →
              </Link>
            </div>

            <div className="rounded-2xl border border-white/10 bg-black/55 p-6 backdrop-blur-md">
              <div className="flex items-center gap-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src="/tsukina-logo.jpg"
                  alt="Tsukina"
                  className="h-12 w-12 rounded-2xl object-cover ring-1 ring-white/20"
                />
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-neutral-400">
                    ● Bot Profile Preview
                  </div>
                  <div className="text-lg font-semibold text-white">
                    {stats?.bot_name ?? "Tsukina"}{" "}
                    <span className="ml-1 rounded bg-white/15 px-1.5 py-0.5 text-[10px] uppercase tracking-wider">
                      Bot
                    </span>
                  </div>
                </div>
              </div>
              <p className="mt-4 text-sm text-neutral-300">
                Here to help your community stay organized and protected.
              </p>

              <div className="mt-5 grid grid-cols-2 gap-3 text-center">
                <MiniStat
                  label="Servers"
                  value={stats ? stats.guild_count.toLocaleString() : "—"}
                />
                <MiniStat
                  label="Members"
                  value={stats ? stats.member_count.toLocaleString() : "—"}
                />
                <MiniStat
                  label="Commands"
                  value={stats ? stats.command_count.toLocaleString() : "—"}
                />
                <MiniStat
                  label="Latency"
                  value={
                    stats?.latency_ms != null ? `${stats.latency_ms} ms` : "—"
                  }
                />
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-white/10 bg-white/5 p-3">
      <div className="text-lg font-semibold text-white">{value}</div>
      <div className="text-[10px] uppercase tracking-wider text-neutral-400">
        {label}
      </div>
    </div>
  );
}
