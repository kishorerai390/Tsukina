import Link from "next/link";

export default function SupportPage() {
  return (
    <div className="mx-auto max-w-4xl px-4 py-16 sm:px-6 lg:px-8">
      <h1 className="text-4xl font-bold text-white">Support</h1>
      <p className="mt-4 text-slate-400">
        Need help configuring Tsukina or reporting a bug? Use the verified
        resources below.
      </p>

      <div className="mt-10 grid gap-6 sm:grid-cols-2">
        <div className="glass-card rounded-2xl p-6">
          <h2 className="text-lg font-semibold text-white">Documentation</h2>
          <p className="mt-2 text-sm text-slate-400">
            Setup guides for permissions, AutoMod, welcome, logging, and music.
          </p>
          <Link
            href="/documentation"
            className="mt-4 inline-block text-sm font-medium text-cyan-300 hover:text-cyan-200"
          >
            Open Docs →
          </Link>
        </div>

        <div className="glass-card rounded-2xl p-6">
          <h2 className="text-lg font-semibold text-white">Bug Reports</h2>
          <p className="mt-2 text-sm text-slate-400">
            Report issues or track development directly in the GitHub repository.
          </p>
          <a
            href="https://github.com/kishorerai390/Tsukina/issues"
            target="_blank"
            rel="noreferrer"
            className="mt-4 inline-block text-sm font-medium text-cyan-300 hover:text-cyan-200"
          >
            GitHub Issues →
          </a>
        </div>
      </div>
    </div>
  );
}
