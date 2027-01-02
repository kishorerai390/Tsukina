
import asyncio
import logging
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    prefix TEXT NOT NULL DEFAULT '!',
    language TEXT NOT NULL DEFAULT 'en',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY,
    language TEXT NOT NULL DEFAULT 'en',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    actor_id INTEGER,
    action TEXT NOT NULL,
    details TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_audit_guild
ON audit_logs(guild_id);

CREATE INDEX IF NOT EXISTS idx_audit_actor
ON audit_logs(actor_id);

CREATE TABLE IF NOT EXISTS moderation_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    case_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    duration_seconds INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(guild_id, case_id)
);

CREATE INDEX IF NOT EXISTS idx_mod_cases_guild_target
ON moderation_cases(guild_id, target_id);

CREATE TABLE IF NOT EXISTS moderation_warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    case_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    revoked_at TIMESTAMP,
    revoked_by INTEGER,
    FOREIGN KEY(guild_id, case_id) REFERENCES moderation_cases(guild_id, case_id)
);

CREATE INDEX IF NOT EXISTS idx_mod_warnings_guild_target_active
ON moderation_warnings(guild_id, target_id, active);

CREATE TABLE IF NOT EXISTS punishment_configs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    violation_type TEXT NOT NULL,
    punishment_type TEXT NOT NULL,
    duration_seconds INTEGER,
    trigger_count INTEGER NOT NULL DEFAULT 1,
    updated_by INTEGER NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(guild_id, violation_type)
);

CREATE TABLE IF NOT EXISTS violation_counters (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    violation_type TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    window_started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_id, violation_type)
);

CREATE INDEX IF NOT EXISTS idx_punishment_configs_guild
ON punishment_configs(guild_id);

CREATE TABLE IF NOT EXISTS enforcement_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    violation_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    lease_expires_at TIMESTAMP NOT NULL,
    case_id INTEGER,
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(guild_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_enforcement_events_lease
ON enforcement_events(status, lease_expires_at);

CREATE TABLE IF NOT EXISTS automod_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    spam_threshold INTEGER NOT NULL DEFAULT 5,
    spam_window_seconds INTEGER NOT NULL DEFAULT 10,
    repeat_threshold INTEGER NOT NULL DEFAULT 3,
    caps_ratio REAL NOT NULL DEFAULT 0.7,
    caps_min_length INTEGER NOT NULL DEFAULT 10,
    mentions_threshold INTEGER NOT NULL DEFAULT 5,
    warning_threshold INTEGER NOT NULL DEFAULT 3,
    exempt_roles TEXT NOT NULL DEFAULT '',
    exempt_channels TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS welcome_configs (
    guild_id INTEGER PRIMARY KEY,
    welcome_enabled INTEGER NOT NULL DEFAULT 0,
    welcome_channel_id INTEGER,
    welcome_message TEXT NOT NULL DEFAULT 'Welcome to {server}, {mention}! You are member #{member_count}.',
    welcome_use_embed INTEGER NOT NULL DEFAULT 1,
    welcome_dm_enabled INTEGER NOT NULL DEFAULT 0,
    goodbye_enabled INTEGER NOT NULL DEFAULT 0,
    goodbye_channel_id INTEGER,
    goodbye_message TEXT NOT NULL DEFAULT 'Goodbye, {mention}. Thanks for visiting {server}!',
    goodbye_use_embed INTEGER NOT NULL DEFAULT 1,
    autorole_ids TEXT NOT NULL DEFAULT '',
    autorole_delay_seconds INTEGER NOT NULL DEFAULT 0,
    autorole_ignore_bots INTEGER NOT NULL DEFAULT 1,
    onboarding_enabled INTEGER NOT NULL DEFAULT 0,
    onboarding_rules TEXT NOT NULL DEFAULT 'Please follow Discord ToS and be respectful to all members.',
    onboarding_role_id INTEGER,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ticket_configs (
    guild_id INTEGER PRIMARY KEY,
    panel_channel_id INTEGER,
    category_id INTEGER,
    log_channel_id INTEGER,
    support_role_id INTEGER,
    max_open_per_user INTEGER NOT NULL DEFAULT 1,
    cooldown_seconds INTEGER NOT NULL DEFAULT 60,
    rating_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ticket_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    emoji TEXT NOT NULL DEFAULT '🎫',
    UNIQUE(guild_id, name)
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    ticket_number INTEGER NOT NULL,
    channel_id INTEGER,
    creator_id INTEGER NOT NULL,
    claimed_by INTEGER,
    category_name TEXT NOT NULL DEFAULT 'General',
    status TEXT NOT NULL DEFAULT 'OPEN',
    close_reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP,
    UNIQUE(guild_id, ticket_number)
);

CREATE INDEX IF NOT EXISTS idx_tickets_guild_creator_status
ON tickets(guild_id, creator_id, status);

CREATE INDEX IF NOT EXISTS idx_tickets_channel
ON tickets(channel_id);

CREATE TABLE IF NOT EXISTS ticket_transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    ticket_number INTEGER NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    generated_by INTEGER NOT NULL,
    transcript_html TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'GENERATED',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(guild_id, ticket_number) REFERENCES tickets(guild_id, ticket_number)
);

CREATE TABLE IF NOT EXISTS ticket_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    ticket_number INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    rating INTEGER NOT NULL,
    comment TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(guild_id, ticket_number, user_id),
    FOREIGN KEY(guild_id, ticket_number) REFERENCES tickets(guild_id, ticket_number)
);

CREATE TABLE IF NOT EXISTS ticket_sla_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    first_response_minutes INTEGER NOT NULL DEFAULT 30,
    resolution_minutes INTEGER NOT NULL DEFAULT 240,
    warning_percent INTEGER NOT NULL DEFAULT 80,
    escalation_channel_id INTEGER,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ticket_sla_tracking (
    guild_id INTEGER NOT NULL,
    ticket_number INTEGER NOT NULL,
    first_response_at TIMESTAMP,
    response_seconds INTEGER,
    paused_at TIMESTAMP,
    total_paused_seconds INTEGER NOT NULL DEFAULT 0,
    warned INTEGER NOT NULL DEFAULT 0,
    escalated INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, ticket_number),
    FOREIGN KEY(guild_id, ticket_number) REFERENCES tickets(guild_id, ticket_number)
);

CREATE TABLE IF NOT EXISTS ticket_sla_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    ticket_number INTEGER NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PROCESSING',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TIMESTAMP,
    lease_expires_at TIMESTAMP NOT NULL,
    last_error TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(guild_id, ticket_number, kind)
);

CREATE TABLE IF NOT EXISTS leveling_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    min_xp INTEGER NOT NULL DEFAULT 15,
    max_xp INTEGER NOT NULL DEFAULT 25,
    cooldown_seconds INTEGER NOT NULL DEFAULT 60,
    announcement_channel_id INTEGER,
    announcement_template TEXT NOT NULL DEFAULT 'Congratulations {mention}! You reached **Level {level}**!',
    ignored_channels TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS member_xp (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 0,
    last_xp_at TIMESTAMP,
    PRIMARY KEY (guild_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_member_xp_leaderboard
ON member_xp(guild_id, xp DESC);

CREATE TABLE IF NOT EXISTS level_rewards (
    guild_id INTEGER NOT NULL,
    level INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, level)
);

CREATE TABLE IF NOT EXISTS suggestion_configs (
    guild_id INTEGER PRIMARY KEY,
    suggestion_channel_id INTEGER,
    review_channel_id INTEGER,
    staff_role_id INTEGER,
    notify_author INTEGER NOT NULL DEFAULT 1,
    allow_voting INTEGER NOT NULL DEFAULT 1,
    allow_edit_pending INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    staff_id INTEGER,
    staff_response TEXT,
    channel_id INTEGER,
    message_id INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_suggestions_guild_status
ON suggestions(guild_id, status, id DESC);

CREATE INDEX IF NOT EXISTS idx_suggestions_guild_author
ON suggestions(guild_id, author_id, id DESC);

CREATE TABLE IF NOT EXISTS suggestion_votes (
    suggestion_id INTEGER NOT NULL,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    vote INTEGER NOT NULL CHECK (vote IN (1, -1)),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (suggestion_id, user_id),
    FOREIGN KEY (suggestion_id) REFERENCES suggestions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS suggestion_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestion_id INTEGER NOT NULL,
    guild_id INTEGER NOT NULL,
    actor_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    details TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (suggestion_id) REFERENCES suggestions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_suggestion_history_lookup
ON suggestion_history(guild_id, suggestion_id, id ASC);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    channel_id INTEGER,
    message TEXT NOT NULL,
    due_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    claimed_at REAL,
    delivered_at REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_reminders_due
ON reminders(status, due_at, next_attempt_at);

CREATE INDEX IF NOT EXISTS idx_reminders_user
ON reminders(user_id, guild_id, status);

CREATE TABLE IF NOT EXISTS marriages (
    guild_id INTEGER NOT NULL,
    user_a INTEGER NOT NULL,
    user_b INTEGER NOT NULL,
    married_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_a),
    UNIQUE (guild_id, user_b)
);

CREATE TABLE IF NOT EXISTS friendships (
    guild_id INTEGER NOT NULL,
    user_a INTEGER NOT NULL,
    user_b INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_a, user_b)
);

CREATE TABLE IF NOT EXISTS guild_prefixes (
    guild_id INTEGER PRIMARY KEY,
    prefix TEXT NOT NULL,
    updated_by INTEGER,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS logging_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    default_channel_id INTEGER,
    message_edit_channel_id INTEGER,
    message_delete_channel_id INTEGER,
    member_join_channel_id INTEGER,
    member_leave_channel_id INTEGER,
    member_ban_channel_id INTEGER,
    role_channel_id INTEGER,
    channel_channel_id INTEGER,
    voice_channel_id INTEGER,
    moderation_channel_id INTEGER,
    log_message_edit INTEGER NOT NULL DEFAULT 1,
    log_message_delete INTEGER NOT NULL DEFAULT 1,
    log_member_join INTEGER NOT NULL DEFAULT 1,
    log_member_leave INTEGER NOT NULL DEFAULT 1,
    log_member_ban INTEGER NOT NULL DEFAULT 1,
    log_role INTEGER NOT NULL DEFAULT 1,
    log_channel INTEGER NOT NULL DEFAULT 1,
    log_voice INTEGER NOT NULL DEFAULT 1,
    log_moderation INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS security_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    alert_channel_id INTEGER,
    antinuke_enabled INTEGER NOT NULL DEFAULT 0,
    antiraid_enabled INTEGER NOT NULL DEFAULT 0,
    antispam_enabled INTEGER NOT NULL DEFAULT 0,
    antilink_enabled INTEGER NOT NULL DEFAULT 0,
    antiscam_enabled INTEGER NOT NULL DEFAULT 0,
    antiphishing_enabled INTEGER NOT NULL DEFAULT 0,
    antibot_enabled INTEGER NOT NULL DEFAULT 0,
    antimention_enabled INTEGER NOT NULL DEFAULT 0,
    antiwebhook_enabled INTEGER NOT NULL DEFAULT 0,
    permguard_enabled INTEGER NOT NULL DEFAULT 0,
    verification_enabled INTEGER NOT NULL DEFAULT 0,
    lockdown_enabled INTEGER NOT NULL DEFAULT 0,
    antialt_enabled INTEGER NOT NULL DEFAULT 0,
    options_json TEXT NOT NULL DEFAULT '{}',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS security_whitelist (
    guild_id INTEGER NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    added_by INTEGER,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, target_type, target_id)
);

CREATE TABLE IF NOT EXISTS security_incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    module TEXT NOT NULL,
    severity TEXT NOT NULL,
    actor_id INTEGER,
    target_id INTEGER,
    confidence REAL NOT NULL DEFAULT 0.0,
    action_taken TEXT NOT NULL DEFAULT 'log',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_security_incidents_guild_created
ON security_incidents(guild_id, created_at DESC);

CREATE TABLE IF NOT EXISTS security_lockdowns (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    original_allow INTEGER NOT NULL DEFAULT 0,
    original_deny INTEGER NOT NULL DEFAULT 0,
    locked_by INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    locked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS security_backups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    created_by INTEGER,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_security_backups_guild
ON security_backups(guild_id, created_at DESC);

CREATE TABLE IF NOT EXISTS security_threat_indicators (
    guild_id INTEGER NOT NULL,
    indicator_type TEXT NOT NULL,
    value TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'high',
    source TEXT NOT NULL DEFAULT 'manual',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, indicator_type, value)
);

CREATE TABLE IF NOT EXISTS security_verification_configs (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER,
    verified_role_id INTEGER,
    min_account_age_hours INTEGER NOT NULL DEFAULT 24,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

class Database:
    def __init__(self, database_path: Path):
        self.path = Path(database_path)
        self.connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self.connection is not None:
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)

        connection = await aiosqlite.connect(
            self.path,
            timeout=10,
        )

        connection.row_factory = aiosqlite.Row

        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.execute("PRAGMA busy_timeout=10000")

        self.connection = connection

        logger.info("SQLite database connected: %s", self.path)

    async def initialize(self) -> None:
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            await self.connection.executescript(SCHEMA)
            cursor = await self.connection.execute("PRAGMA table_info(punishment_configs)")
            cols = {row["name"] for row in await cursor.fetchall()}
            await cursor.close()
            if "trigger_count" not in cols:
                await self.connection.execute(
                    "ALTER TABLE punishment_configs ADD COLUMN trigger_count INTEGER NOT NULL DEFAULT 1"
                )
            t_cur = await self.connection.execute("PRAGMA table_info(ticket_transcripts)")
            t_cols = {row["name"] for row in await t_cur.fetchall()}
            await t_cur.close()
            if "transcript_html" not in t_cols:
                await self.connection.execute(
                    "ALTER TABLE ticket_transcripts ADD COLUMN transcript_html TEXT NOT NULL DEFAULT ''"
                )
            if "status" not in t_cols:
                await self.connection.execute(
                    "ALTER TABLE ticket_transcripts ADD COLUMN status TEXT NOT NULL DEFAULT 'GENERATED'"
                )
            s_cur = await self.connection.execute("PRAGMA table_info(suggestion_configs)")
            s_cols = {row["name"] for row in await s_cur.fetchall()}
            await s_cur.close()
            if "staff_role_id" not in s_cols:
                await self.connection.execute(
                    "ALTER TABLE suggestion_configs ADD COLUMN staff_role_id INTEGER"
                )
            await self.connection.commit()

        logger.info("Database schema initialized.")

    async def execute(self, query: str, parameters=()) -> int:
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            await self.connection.commit()

            last_id = cursor.lastrowid or 0

            await cursor.close()

            return last_id

    async def fetchone(self, query: str, parameters=()):
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            result = await cursor.fetchone()

            await cursor.close()

            return result

    async def fetchall(self, query: str, parameters=()):
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            result = await cursor.fetchall()

            await cursor.close()

            return result

    async def log_audit(
        self,
        guild_id: int | None,
        actor_id: int | None,
        action: str,
        details: str | None = None,
    ) -> int:
        """Record an audit log entry for a sensitive action."""
        return await self.execute(
            "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
            (guild_id, actor_id, action, details),
        )

    async def close(self) -> None:
        if self.connection is None:
            return

        async with self._lock:
            await self.connection.close()
            self.connection = None

        logger.info("SQLite database connection closed.")