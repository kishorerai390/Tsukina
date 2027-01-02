"""Safe security alert notification dispatch with AllowedMentions.none()."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import discord
from discord.ext import commands

from tsukina.repositories.security_repository import MODULE_LABELS, SecurityIncident, SecurityRepository
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_ERROR,
    CYBER_VOID_WARNING,
    add_safe_field,
    cyber_embed,
)

logger = logging.getLogger(__name__)

_SEVERITY_COLORS: dict[str, int] = {
    "low": CYBER_VOID_ACCENT,
    "medium": CYBER_VOID_WARNING,
    "high": CYBER_VOID_ERROR,
    "critical": CYBER_VOID_ERROR,
}


class SecurityNotificationService:
    """Dispatches structured incident embeds without crashing callers on API/permission errors."""

    def __init__(self, bot: commands.Bot, repo: SecurityRepository) -> None:
        self.bot = bot
        self.repo = repo

    def build_incident_embed(self, incident: SecurityIncident) -> discord.Embed:
        label = MODULE_LABELS.get(incident.module, incident.module)
        color = _SEVERITY_COLORS.get(incident.severity, CYBER_VOID_WARNING)
        embed = cyber_embed(
            f"Security Alert — {label} ({incident.severity.upper()})",
            f"**Incident:** `#{incident.id}`\n"
            f"**Action Taken:** `{incident.action_taken}`\n"
            f"**Confidence:** `{int(incident.confidence * 100)}%`",
            color=color,
        )
        if incident.actor_id is not None:
            add_safe_field(embed, "Actor", f"<@{incident.actor_id}> (`{incident.actor_id}`)", inline=True)
        if incident.target_id is not None:
            add_safe_field(embed, "Target", f"`{incident.target_id}`", inline=True)
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    async def notify_incident(self, guild: discord.Guild, incident: SecurityIncident) -> bool:
        """Send an incident alert to the guild's alert channel or Logging cog fallback."""
        embed = self.build_incident_embed(incident)
        try:
            cfg = await self.repo.get_config(guild.id)
            if cfg.alert_channel_id is not None:
                channel = guild.get_channel(cfg.alert_channel_id)
                send = getattr(channel, "send", None) if channel is not None else None
                if callable(send):
                    bot_member = getattr(guild, "me", None)
                    perms_for = getattr(channel, "permissions_for", None)
                    if bot_member is not None and callable(perms_for):
                        perms = perms_for(bot_member)
                        if not getattr(perms, "send_messages", True) or not getattr(perms, "embed_links", True):
                            logger.warning(
                                "Missing Send Messages / Embed Links in security alert channel %s (guild=%s)",
                                cfg.alert_channel_id,
                                guild.id,
                            )
                            return False
                    await send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    return True

            logging_cog = self.bot.get_cog("Logging")
            service = getattr(logging_cog, "service", None) if logging_cog is not None else None
            dispatch = getattr(service, "dispatch_log", None)
            if callable(dispatch):
                return bool(
                    await dispatch(
                        guild,
                        "moderation",
                        embed,
                        dedup_key=f"sec:{incident.id}",
                    )
                )
            return False
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("Failed to dispatch security alert in guild %s: %s", guild.id, exc)
            return False
        except Exception:
            logger.exception("Unexpected error dispatching security alert in guild %s", guild.id)
            return False
