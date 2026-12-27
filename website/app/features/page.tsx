const FEATURE_SECTIONS = [
  {
    name: "Moderation",
    summary:
      "Case-based moderation with warnings, kicks, bans, timeouts, and configurable escalation.",
  },
  {
    name: "AutoMod",
    summary:
      "Automated spam, repeat message, excessive caps, and mention-threshold detection with exemptions.",
  },
  {
    name: "Welcome & Goodbye",
    summary:
      "Custom welcome/goodbye messages, embeds, optional DMs, autoroles, and onboarding rules.",
  },
  {
    name: "Logging",
    summary:
      "Configurable per-category Discord log channels stored in SQLite.",
  },
  {
    name: "Roles & Channels",
    summary:
      "Server role hierarchy inspection, assignable role checks, and channel management commands.",
  },
  {
    name: "Leveling",
    summary:
      "XP gain per message with cooldowns, ignored channels, level-up announcements, and leaderboards.",
  },
  {
    name: "Music",
    summary:
      "Wavelink + Lavalink music playback with Spotify track/playlist import and fallback support.",
  },
  {
    name: "Tickets",
    summary:
      "Persistent ticket panels, categories, claiming, transcripts, feedback ratings, and SLA tracking.",
  },
  {
    name: "Suggestions",
    summary:
      "Community suggestion submissions with voting, staff review, and status history.",
  },
  {
    name: "Social, Fun & Games",
    summary:
      "Community engagement commands including social actions, mini-games, and fun utilities.",
  },
  {
    name: "Utility",
    summary:
      "Reminders, server information, custom prefix management, and general utility commands.",
  },
];

export default function FeaturesPage() {
  return (
    <div className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="max-w-2xl">
        <h1 className="text-4xl font-bold text-white">Features</h1>
        <p className="mt-4 text-slate-400">
          Every feature listed below maps directly to existing cogs and services
          inside the Tsukina repository.
        </p>
      </div>

      <div className="mt-12 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
        {FEATURE_SECTIONS.map((feature) => (
          <div
            key={feature.name}
            className="glass-card rounded-2xl p-6 transition-colors hover:border-cyan-400/40"
          >
            <h2 className="text-lg font-semibold text-white">{feature.name}</h2>
            <p className="mt-2 text-sm leading-6 text-slate-400">
              {feature.summary}
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}
