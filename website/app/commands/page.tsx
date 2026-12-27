"use client";

import { useEffect, useMemo, useState } from "react";
import { apiFetch } from "@/lib/api";
import type { CommandsManifest } from "@/types";

export default function CommandsPage() {
  const [manifest, setManifest] = useState<CommandsManifest | null>(null);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("All");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<CommandsManifest>("/api/v1/commands")
      .then((data) => {
        setManifest(data);
        setError(null);
      })
      .catch((err) => setError(err.message || "Unable to load live commands."));
  }, []);

  const filtered = useMemo(() => {
    if (!manifest) return [];
    const q = query.trim().toLowerCase();
    return manifest.commands.filter((cmd) => {
      if (category !== "All" && cmd.category !== category) return false;
      if (!q) return true;
      return (
        cmd.name.toLowerCase().includes(q) ||
        cmd.description.toLowerCase().includes(q) ||
        cmd.category.toLowerCase().includes(q)
      );
    });
  }, [manifest, query, category]);

  return (
    <div className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="flex flex-col gap-6 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-4xl font-bold text-white">Commands</h1>
          <p className="mt-2 text-slate-400">
            Loaded live from Tsukina&apos;s command registry
            {manifest ? ` (${manifest.total} commands)` : ""}.
          </p>
        </div>

        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search commands..."
          className="w-full rounded-xl border border-white/10 bg-[#0b1020] px-4 py-2.5 text-sm text-white placeholder-slate-500 focus:border-cyan-400 focus:outline-none sm:w-72"
        />
      </div>

      {error && (
        <div className="mt-8 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-5 text-sm text-rose-200">
          {error} — Start the Tsukina bot backend to view the live command list.
        </div>
      )}

      {manifest && (
        <>
          <div className="mt-8 flex flex-wrap gap-2">
            {["All", ...manifest.categories].map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setCategory(cat)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                  category === cat
                    ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                    : "border border-white/10 bg-white/5 text-slate-300 hover:bg-white/10"
                }`}
              >
                {cat}
              </button>
            ))}
          </div>

          <div className="mt-8 grid gap-4 md:grid-cols-2">
            {filtered.map((cmd) => (
              <div key={cmd.name} className="glass-card rounded-2xl p-5">
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <h2 className="font-mono text-base font-semibold text-white">
                      {cmd.name}
                    </h2>
                    <span className="mt-1 inline-block rounded bg-white/5 px-2 py-0.5 text-[11px] text-slate-400">
                      {cmd.category}
                    </span>
                  </div>
                  <div className="flex gap-1.5">
                    {cmd.has_prefix && (
                      <span className="rounded bg-violet-500/20 px-2 py-0.5 text-[11px] font-medium text-violet-300">
                        Prefix
                      </span>
                    )}
                    {cmd.has_slash && (
                      <span className="rounded bg-cyan-500/20 px-2 py-0.5 text-[11px] font-medium text-cyan-300">
                        Slash
                      </span>
                    )}
                  </div>
                </div>
                <p className="mt-3 text-sm text-slate-300">{cmd.description}</p>
                <div className="mt-3 rounded-lg bg-black/30 px-3 py-2 font-mono text-xs text-slate-400">
                  {cmd.usage}
                </div>
              </div>
            ))}
          </div>

          {filtered.length === 0 && (
            <p className="mt-12 text-center text-sm text-slate-400">
              No commands match your search.
            </p>
          )}
        </>
      )}
    </div>
  );
}
