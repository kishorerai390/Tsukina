"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { getLoginUrl } from "@/lib/api";

function LoginContent() {
  const params = useSearchParams();
  const error = params.get("error");

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-md flex-col items-center justify-center px-4 py-16 text-center">
      <div className="glass-card w-full rounded-3xl p-8">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src="/tsukina-logo.jpg"
          alt="Tsukina"
          className="mx-auto mb-5 h-14 w-14 rounded-2xl object-cover ring-1 ring-white/20"
        />
        <h1 className="text-2xl font-bold text-white">Sign in to Tsukina</h1>
        <p className="mt-2 text-sm text-slate-400">
          Authenticate securely with Discord OAuth2 to manage servers where you
          have Administrator or Manage Server permission.
        </p>

        {error && (
          <div className="mt-5 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
            Authentication error: {error}
          </div>
        )}

        <a
          href={getLoginUrl()}
          className="mt-7 block w-full rounded-xl bg-gradient-to-r from-violet-600 to-cyan-500 px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-violet-500/20 transition-opacity hover:opacity-90"
        >
          Login with Discord
        </a>

        <p className="mt-4 text-xs text-slate-500">
          Requests only <code>identify</code> and <code>guilds</code> scopes.
          Tokens are never exposed to the browser.
        </p>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={<div className="p-16 text-center text-slate-400">Loading...</div>}>
      <LoginContent />
    </Suspense>
  );
}
