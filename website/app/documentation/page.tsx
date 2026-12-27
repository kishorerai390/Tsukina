const DOC_SECTIONS = [
  {
    title: "Getting Started",
    body: "Invite Tsukina with the bot and applications.commands scopes so both prefix and slash commands work immediately.",
  },
  {
    title: "Permissions Guide",
    body: "For moderation, logging, welcome, and roles, grant Manage Roles, Manage Channels, Kick/Ban Members, Moderate Members, and Send Messages. Keep Tsukina's role above any role it needs to assign.",
  },
  {
    title: "Dashboard Setup",
    body: "Sign in with Discord OAuth2 on the Dashboard page. Only servers where Tsukina is present and where you hold Administrator or Manage Server permission can be modified.",
  },
  {
    title: "AutoMod & Logging",
    body: "Use the AutoMod tab to configure spam, caps, repeat, and mention thresholds. Use the Logging tab to map event categories to dedicated log channels.",
  },
  {
    title: "Music Architecture",
    body: "Tsukina uses Wavelink + Lavalink when configured, with fallback playback support. Check the Status page to verify live node availability.",
  },
  {
    title: "Troubleshooting",
    body: "If the dashboard reports the API is unreachable, verify that NEXT_PUBLIC_API_URL points to your running Tsukina backend and that CORS allows your frontend origin.",
  },
];

export default function DocumentationPage() {
  return (
    <div className="mx-auto max-w-5xl px-4 py-16 sm:px-6 lg:px-8">
      <h1 className="text-4xl font-bold text-white">Documentation</h1>
      <p className="mt-4 text-slate-400">
        Practical guides for deploying, configuring, and troubleshooting Tsukina.
      </p>

      <div className="mt-12 space-y-6">
        {DOC_SECTIONS.map((doc) => (
          <section key={doc.title} className="glass-card rounded-2xl p-6">
            <h2 className="text-xl font-semibold text-white">{doc.title}</h2>
            <p className="mt-2 text-sm leading-7 text-slate-300">{doc.body}</p>
          </section>
        ))}
      </div>
    </div>
  );
}
