"""Welcome, goodbye, autorole, and member onboarding service."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from string import Formatter
from typing import Any

import discord

from tsukina.database import Database

logger = logging.getLogger(__name__)

ALLOWED_PLACEHOLDERS: frozenset[str] = frozenset(
    {"user", "username", "server", "member_count", "mention"}
)

DEFAULT_WELCOME_MESSAGE = "Welcome to {server}, {mention}! You are member #{member_count}."
DEFAULT_GOODBYE_MESSAGE = "Goodbye, {mention}. Thanks for visiting {server}!"
DEFAULT_ONBOARDING_RULES = "Please follow Discord ToS and be respectful to all members."


@dataclass(frozen=True)
class WelcomeConfig:
    """Per-guild welcome, goodbye, autorole, and onboarding configuration."""

    guild_id: int
    welcome_enabled: bool = False
    welcome_channel_id: int | None = None
    welcome_message: str = DEFAULT_WELCOME_MESSAGE
    welcome_use_embed: bool = True
    welcome_dm_enabled: bool = False
    goodbye_enabled: bool = False
    goodbye_channel_id: int | None = None
    goodbye_message: str = DEFAULT_GOODBYE_MESSAGE
    goodbye_use_embed: bool = True
    autorole_ids: tuple[int, ...] = ()
    autorole_delay_seconds: int = 0
    autorole_ignore_bots: bool = True
    onboarding_enabled: bool = False
    onboarding_rules: str = DEFAULT_ONBOARDING_RULES
    onboarding_role_id: int | None = None


def validate_template(template: str) -> None:
    """Validate that a welcome/goodbye template only uses allowed placeholders."""
    if not template or not template.strip():
        raise ValueError("Template cannot be empty.")
    try:
        fields = [fname for _, fname, _, _ in Formatter().parse(template) if fname is not None]
    except ValueError as exc:
        raise ValueError(f"Invalid template syntax: {exc}") from exc

    unknown = [f for f in fields if f not in ALLOWED_PLACEHOLDERS]
    if unknown:
        allowed = ", ".join(f"{{{p}}}" for p in sorted(ALLOWED_PLACEHOLDERS))
        raise ValueError(
            f"Unsupported placeholder(s): {', '.join(unknown)}. Allowed: {allowed}."
        )


def render_template(template: str, member: discord.abc.User, guild: discord.Guild) -> str:
    """Safely render a validated template for a member and guild."""
    validate_template(template)
    return template.format(
        user=str(member),
        username=member.name,
        server=guild.name,
        member_count=guild.member_count or len(guild.members),
        mention=member.mention,
    )


def _parse_ids(raw: str) -> tuple[int, ...]:
    if not raw.strip():
        return ()
    return tuple(int(p) for p in raw.split(",") if p.strip().isdigit())


class WelcomeService:
    """Manages guild-scoped welcome, goodbye, autorole, and onboarding settings."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_config(self, guild_id: int) -> WelcomeConfig:
        row = await self.db.fetchone(
            "SELECT * FROM welcome_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            return WelcomeConfig(guild_id=guild_id)
        return WelcomeConfig(
            guild_id=int(row["guild_id"]),
            welcome_enabled=bool(row["welcome_enabled"]),
            welcome_channel_id=row["welcome_channel_id"],
            welcome_message=str(row["welcome_message"]),
            welcome_use_embed=bool(row["welcome_use_embed"]),
            welcome_dm_enabled=bool(row["welcome_dm_enabled"]),
            goodbye_enabled=bool(row["goodbye_enabled"]),
            goodbye_channel_id=row["goodbye_channel_id"],
            goodbye_message=str(row["goodbye_message"]),
            goodbye_use_embed=bool(row["goodbye_use_embed"]),
            autorole_ids=_parse_ids(str(row["autorole_ids"])),
            autorole_delay_seconds=int(row["autorole_delay_seconds"]),
            autorole_ignore_bots=bool(row["autorole_ignore_bots"]),
            onboarding_enabled=bool(row["onboarding_enabled"]),
            onboarding_rules=str(row["onboarding_rules"]),
            onboarding_role_id=row["onboarding_role_id"],
        )

    async def update_fields(self, guild_id: int, **fields: Any) -> WelcomeConfig:
        if not fields:
            return await self.get_config(guild_id)
        if "welcome_message" in fields:
            validate_template(str(fields["welcome_message"]))
        if "goodbye_message" in fields:
            validate_template(str(fields["goodbye_message"]))
        if "autorole_delay_seconds" in fields:
            delay = int(fields["autorole_delay_seconds"])
            if delay < 0 or delay > 3600:
                raise ValueError("Auto-role delay must be between 0 and 3600 seconds.")

        cols = list(fields.keys())
        vals = [
            int(v) if isinstance(v, bool) else v
            for v in fields.values()
        ]
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols)
        await self.db.execute(
            f"""
            INSERT INTO welcome_configs (guild_id, {col_list})
            VALUES (?, {placeholders})
            ON CONFLICT(guild_id) DO UPDATE SET
                {updates},
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, *vals),
        )
        return await self.get_config(guild_id)

    async def reset_config(self, guild_id: int) -> None:
        await self.db.execute(
            "DELETE FROM welcome_configs WHERE guild_id = ?",
            (guild_id,),
        )

    async def toggle_autorole(self, guild_id: int, role_id: int) -> tuple[bool, tuple[int, ...]]:
        cfg = await self.get_config(guild_id)
        roles = list(cfg.autorole_ids)
        if role_id in roles:
            roles.remove(role_id)
            added = False
        else:
            roles.append(role_id)
            added = True
        await self.update_fields(guild_id, autorole_ids=",".join(str(r) for r in roles))
        return added, tuple(roles)

    async def assign_autoroles(self, member: discord.Member, cfg: WelcomeConfig) -> list[int]:
        """Assign configured autoroles safely, respecting bot permissions and hierarchy."""
        if not cfg.autorole_ids:
            return []
        if cfg.autorole_ignore_bots and member.bot:
            return []
        if cfg.autorole_delay_seconds > 0:
            await asyncio.sleep(cfg.autorole_delay_seconds)

        guild = member.guild
        bot_member = guild.me
        if not bot_member.guild_permissions.manage_roles:
            logger.warning("Skipping autoroles in guild %s: missing Manage Roles permission.", guild.id)
            return []

        to_add: list[discord.Role] = []
        for rid in cfg.autorole_ids:
            role = guild.get_role(rid)
            if role is None or role.is_default() or role.managed:
                continue
            if role >= bot_member.top_role:
                logger.warning("Skipping autorole %s in guild %s: role >= bot top role.", rid, guild.id)
                continue
            if role not in member.roles:
                to_add.append(role)

        if not to_add:
            return []

        try:
            await member.add_roles(*to_add, reason="Tsukina Auto-Role")
            return [r.id for r in to_add]
        except discord.HTTPException as exc:
            logger.warning("Failed to assign autoroles to %s in guild %s: %s", member.id, guild.id, exc)
            return []
