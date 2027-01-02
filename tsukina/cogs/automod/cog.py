"""Automod cog: detection listeners, config persistence, and /automod commands."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict

import discord
from discord.ext import commands

from tsukina.cogs.automod.detectors import (
    AutomodConfig,
    CapsDetector,
    LinkDetector,
    MentionDetector,
    RepeatDetector,
    SpamDetector,
    WarningThresholdDetector,
)
from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel, get_user_access_level
from tsukina.services.moderation_service import ModerationService
from tsukina.services.punishment_service import (
    PunishmentService,
    build_event_id,
    build_message_event_id,
)
from tsukina.ui.automod_panel import AutomodControlCenterView
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    cyber_embed,
    error_embed,
    success_embed,
)

logger = logging.getLogger(__name__)

_THRESHOLD_BOUNDS: dict[str, tuple[float, float, type]] = {
    "spam_threshold": (2, 50, int),
    "spam_window_seconds": (2, 120, int),
    "repeat_threshold": (2, 20, int),
    "caps_ratio": (0.1, 1.0, float),
    "caps_min_length": (4, 200, int),
    "mentions_threshold": (2, 50, int),
    "warning_threshold": (1, 20, int),
}


def _parse_id_list(raw: str) -> tuple[int, ...]:
    if not raw.strip():
        return ()
    return tuple(int(part) for part in raw.split(",") if part.strip().isdigit())


class Automod(commands.Cog):
    """Automatic moderation detection and configuration."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = bot.db  # type: ignore[attr-defined]
        self.mod_service = ModerationService(self.db)
        self.punishments = PunishmentService(self.db, self.mod_service)
        self.spam = SpamDetector()
        self.repeat = RepeatDetector()
        # Message listeners consult guild config for every message. A short-lived,
        # bounded LRU cache avoids serializing SQLite reads on busy servers, while
        # the monotonic epoch prevents stale in-flight reads from repopulating it.
        self._config_cache: OrderedDict[int, tuple[float, AutomodConfig]] = OrderedDict()
        self._config_cache_version = 0
        self._config_cache_ttl = 5.0
        self._config_cache_max_entries = 4096

    def _invalidate_config(self, guild_id: int) -> None:
        self._config_cache_version += 1
        self._config_cache.pop(guild_id, None)

    async def get_config(self, guild_id: int) -> AutomodConfig:
        now = time.monotonic()
        cached = self._config_cache.get(guild_id)
        if cached is not None:
            cached_at, config = cached
            if now - cached_at < self._config_cache_ttl:
                self._config_cache.move_to_end(guild_id)
                return config
            self._config_cache.pop(guild_id, None)

        version_before = self._config_cache_version
        row = await self.db.fetchone(
            "SELECT * FROM automod_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            config = AutomodConfig(guild_id=guild_id)
        else:
            config = AutomodConfig(
                guild_id=int(row["guild_id"]),
                enabled=bool(row["enabled"]),
                spam_threshold=int(row["spam_threshold"]),
                spam_window_seconds=int(row["spam_window_seconds"]),
                repeat_threshold=int(row["repeat_threshold"]),
                caps_ratio=float(row["caps_ratio"]),
                caps_min_length=int(row["caps_min_length"]),
                mentions_threshold=int(row["mentions_threshold"]),
                warning_threshold=int(row["warning_threshold"]),
                exempt_roles=_parse_id_list(str(row["exempt_roles"])),
                exempt_channels=_parse_id_list(str(row["exempt_channels"])),
            )

        if self._config_cache_version == version_before:
            self._config_cache[guild_id] = (time.monotonic(), config)
            self._config_cache.move_to_end(guild_id)
            while len(self._config_cache) > self._config_cache_max_entries:
                self._config_cache.popitem(last=False)
        return config

    async def set_enabled(self, guild_id: int, enabled: bool) -> None:
        await self.db.execute(
            """
            INSERT INTO automod_configs (guild_id, enabled)
            VALUES (?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                enabled = excluded.enabled,
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, 1 if enabled else 0),
        )
        self._invalidate_config(guild_id)

    async def update_threshold(self, guild_id: int, key: str, value: float | int) -> None:
        if key not in _THRESHOLD_BOUNDS:
            raise ValueError(f"Unknown threshold '{key}'. Valid: {', '.join(sorted(_THRESHOLD_BOUNDS))}.")
        low, high, typ = _THRESHOLD_BOUNDS[key]
        cast_val = typ(value)
        if cast_val < low or cast_val > high:
            raise ValueError(f"'{key}' must be between {low} and {high}.")

        await self.db.execute(
            f"""
            INSERT INTO automod_configs (guild_id, {key})
            VALUES (?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                {key} = excluded.{key},
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, cast_val),
        )
        self._invalidate_config(guild_id)

    async def toggle_exempt_role(self, guild_id: int, role_id: int) -> tuple[bool, tuple[int, ...]]:
        """Add or remove an exempt role ID for a guild; returns (added, updated_tuple)."""
        cfg = await self.get_config(guild_id)
        roles = list(cfg.exempt_roles)
        if role_id in roles:
            roles.remove(role_id)
            added = False
        else:
            roles.append(role_id)
            added = True
        serialized = ",".join(str(r) for r in roles)
        await self.db.execute(
            """
            INSERT INTO automod_configs (guild_id, exempt_roles)
            VALUES (?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                exempt_roles = excluded.exempt_roles,
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, serialized),
        )
        self._invalidate_config(guild_id)
        return added, tuple(roles)

    async def toggle_exempt_channel(self, guild_id: int, channel_id: int) -> tuple[bool, tuple[int, ...]]:
        """Add or remove an exempt channel ID for a guild; returns (added, updated_tuple)."""
        cfg = await self.get_config(guild_id)
        channels = list(cfg.exempt_channels)
        if channel_id in channels:
            channels.remove(channel_id)
            added = False
        else:
            channels.append(channel_id)
            added = True
        serialized = ",".join(str(c) for c in channels)
        await self.db.execute(
            """
            INSERT INTO automod_configs (guild_id, exempt_channels)
            VALUES (?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                exempt_channels = excluded.exempt_channels,
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, serialized),
        )
        self._invalidate_config(guild_id)
        return added, tuple(channels)

    async def _is_exempt(self, message: discord.Message, cfg: AutomodConfig) -> bool:
        if message.guild is None or not isinstance(message.author, discord.Member):
            return True
        if message.author.bot or message.webhook_id is not None:
            return True
        if message.channel.id in cfg.exempt_channels:
            return True
        if any(r.id in cfg.exempt_roles for r in message.author.roles):
            return True
        level = await get_user_access_level(self.bot, message.author, message.guild)
        return level >= AccessLevel.MODERATOR

    async def process_message(
        self,
        message: discord.Message,
        *,
        is_edit: bool = False,
    ) -> list[str]:
        """Run all detectors on a message and enforce configured punishments."""
        if message.guild is None or not isinstance(message.author, discord.Member):
            return []
        cfg = await self.get_config(message.guild.id)
        if not cfg.enabled:
            return []
        if await self._is_exempt(message, cfg):
            logger.debug(
                "Automod skipped exempt message (guild=%s user=%s channel=%s)",
                message.guild.id,
                message.author.id,
                message.channel.id,
            )
            return []

        triggered: list[tuple[str, str]] = []
        if not is_edit:
            if self.spam.check(
                message.guild.id,
                message.author.id,
                threshold=cfg.spam_threshold,
                window_seconds=cfg.spam_window_seconds,
            ):
                triggered.append(("spam", "Message rate exceeded spam threshold."))

            if self.repeat.check(
                message.guild.id,
                message.author.id,
                message.content,
                threshold=cfg.repeat_threshold,
            ):
                triggered.append(("spam", "Repeated identical messages."))

        if LinkDetector.check(message.content):
            triggered.append(("links", "Disallowed link or invite detected."))

        if CapsDetector.check(message.content, ratio=cfg.caps_ratio, min_length=cfg.caps_min_length):
            triggered.append(("caps", "Excessive capital letters."))

        mention_count = MentionDetector.count_mentions(
            message.content,
            len(message.mentions),
            len(message.role_mentions),
            user_mention_ids=[u.id for u in message.mentions],
            role_mention_ids=[r.id for r in message.role_mentions],
        )
        if MentionDetector.check(mention_count, threshold=cfg.mentions_threshold):
            triggered.append(("mentions", f"Excessive mentions ({mention_count})."))

        enforced: list[str] = []
        for violation, reason in triggered:
            logger.info(
                "Automod detector triggered (guild=%s user=%s msg=%s violation=%s)",
                message.guild.id,
                message.author.id,
                message.id,
                violation,
            )
            eid = build_message_event_id(
                message.guild.id, message.channel.id, message.id, violation
            )
            res = await self.punishments.enforce_punishment(
                message.guild, message.author, violation, reason, event_id=eid
            )
            if res.executed:
                logger.info(
                    "Automod punishment executed (guild=%s user=%s violation=%s action=%s case=%s)",
                    message.guild.id,
                    message.author.id,
                    violation,
                    res.punishment_type,
                    res.case_id,
                )
                enforced.append(violation)
            elif res.error:
                logger.warning(
                    "Automod enforcement skipped/failed (guild=%s user=%s violation=%s): %s",
                    message.guild.id,
                    message.author.id,
                    violation,
                    res.error,
                )

        if enforced:
            try:
                await message.delete()
            except discord.NotFound:
                logger.debug(
                    "Automod offending message already deleted (guild=%s channel=%s msg=%s)",
                    message.guild.id,
                    message.channel.id,
                    message.id,
                )
            except discord.Forbidden as exc:
                logger.warning(
                    "Automod lacks permission to delete offending message (guild=%s channel=%s msg=%s): %s",
                    message.guild.id,
                    message.channel.id,
                    message.id,
                    exc,
                )
            except discord.HTTPException as exc:
                logger.warning(
                    "Automod could not delete offending message (guild=%s channel=%s msg=%s): %s",
                    message.guild.id,
                    message.channel.id,
                    message.id,
                    exc,
                )

        # Check warning threshold if warnings exist
        active_warnings = await self.mod_service.get_warnings(
            message.guild.id, message.author.id, active_only=True
        )
        if WarningThresholdDetector.check(len(active_warnings), threshold=cfg.warning_threshold):
            latest_case = active_warnings[0]["case_id"]
            weid = build_event_id(
                message.guild.id, message.author.id, "warning_threshold", latest_case
            )
            wres = await self.punishments.enforce_punishment(
                message.guild,
                message.author,
                "warning_threshold",
                f"Reached {len(active_warnings)} active warnings.",
                event_id=weid,
            )
            if wres.executed:
                enforced.append("warning_threshold")

        return enforced

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self.process_message(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.content != after.content:
            await self.process_message(after, is_edit=True)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @commands.hybrid_group(
        name="automod",
        description="Configure automatic moderation detection.",
        fallback="status",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def automod(self, ctx: commands.Context) -> None:
        await self._send_status(ctx)

    async def _send_status(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cfg = await self.get_config(ctx.guild.id)
        state = "Enabled" if cfg.enabled else "Disabled"
        embed = cyber_embed(
            f"Automod Status — {ctx.guild.name}",
            f"**State:** `{state}`",
            color=CYBER_VOID_PRIMARY if cfg.enabled else CYBER_VOID_ACCENT,
        )
        embed.add_field(
            name="Thresholds",
            value=(
                f"Spam: `{cfg.spam_threshold}` / `{cfg.spam_window_seconds}s`\n"
                f"Repeat: `{cfg.repeat_threshold}`\n"
                f"Caps: `{int(cfg.caps_ratio * 100)}%` (min `{cfg.caps_min_length}` chars)\n"
                f"Mentions: `{cfg.mentions_threshold}`\n"
                f"Warnings: `{cfg.warning_threshold}`"
            ),
            inline=False,
        )
        await ctx.send(embed=embed)

    @automod.command(name="enable", description="Enable automod detection in this server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def automod_enable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.set_enabled(ctx.guild.id, True)
        await ctx.send(embed=success_embed("Automod Enabled", "Automatic moderation is now enabled."))

    @automod.command(name="disable", description="Disable automod detection in this server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def automod_disable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.set_enabled(ctx.guild.id, False)
        await ctx.send(embed=success_embed("Automod Disabled", "Automatic moderation is now disabled."))

    @automod.command(name="config", description="View detailed automod configuration.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def automod_config(self, ctx: commands.Context) -> None:
        await self._send_status(ctx)

    @automod.command(name="threshold", description="Update an automod detection threshold.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def automod_threshold(self, ctx: commands.Context, setting: str, value: float) -> None:
        assert ctx.guild is not None
        try:
            await self.update_threshold(ctx.guild.id, setting.strip().lower(), value)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Threshold", str(exc)))
            return
        await ctx.send(
            embed=success_embed(
                "Threshold Updated",
                f"Set `{setting.strip().lower()}` to `{value}`.",
            )
        )

    @automod.command(name="panel", description="Open the interactive Automod Control Center.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def automod_panel(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        view = AutomodControlCenterView(
            author_id=ctx.author.id,
            guild=ctx.guild,
            automod=self,
        )
        embed = await view.build_embed()
        await ctx.send(embed=embed, view=view, ephemeral=True)
