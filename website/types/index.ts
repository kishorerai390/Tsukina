export interface BotStats {
  online: boolean;
  bot_name: string;
  username: string | null;
  avatar_url: string | null;
  guild_count: number;
  member_count: number;
  command_count: number;
  slash_command_count: number;
  latency_ms: number | null;
  default_prefix: string;
  invite_url: string | null;
  lavalink: {
    enabled: boolean;
    connected_nodes: number;
    available: boolean;
  };
  oauth_configured: boolean;
}

export interface CommandItem {
  name: string;
  category: string;
  description: string;
  usage: string;
  aliases: string[];
  has_prefix: boolean;
  has_slash: boolean;
}

export interface CommandsManifest {
  total: number;
  categories: string[];
  commands: CommandItem[];
}

export interface BotStatusResponse {
  application: string;
  bot: {
    status: string;
    username: string | null;
    guild_count: number;
    latency_ms: number | null;
    uptime_seconds: number;
  };
  database: { status: string };
  music: {
    lavalink: { enabled: boolean; connected_nodes: number; available: boolean };
    fallback_available: boolean;
  };
  oauth_configured: boolean;
  timestamp: number;
}

export interface AuthUser {
  id: string;
  username: string;
  global_name: string;
  avatar: string | null;
}

export interface GuildSummary {
  id: string;
  name: string;
  icon_url: string | null;
  bot_present: boolean;
  can_manage: boolean;
  owner: boolean;
  member_count: number | null;
  invite_url: string | null;
}

export interface GuildOverview {
  guild: {
    id: string;
    name: string;
    icon_url: string | null;
    member_count: number;
    channel_count: number;
    role_count: number;
  };
  features: {
    prefix: string;
    automod_enabled: boolean;
    welcome_enabled: boolean;
    logging_enabled: boolean;
    leveling_enabled: boolean;
  };
  recent_mod_cases: Array<{
    case_id: number;
    target_id: string;
    moderator_id: string;
    action: string;
    reason: string;
    created_at: string;
  }>;
}

export interface GuildChannel {
  id: string;
  name: string;
  type: string;
  position: number;
  category_id: string | null;
}

export interface GuildRole {
  id: string;
  name: string;
  color: string;
  position: number;
  managed: boolean;
  assignable: boolean;
}
