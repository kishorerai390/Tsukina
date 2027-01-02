"""Central /security (!security) hybrid command center for Tsukina's security system."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.repositories.security_repository import (
    MODULE_LABELS,
    SECURITY_MODULES,
    SecurityRepository,
    normalize_module,
)
from tsukina.services.moderation_service import ModerationService
from tsukina.services.security import (
    IncidentService,
    ResponseEngine,
    SecurityAuditService,
    SecurityNotificationService,
    ThreatAnalyzer,
    WhitelistService,
)
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_WARNING,
    add_safe_field,
    cyber_embed,
    error_embed,
    success_embed,
)
from tsukina.ui.views import ConfirmActionView

logger = logging.getLogger(__name__)


async def _safe_edit_message(message: discord.Message, *, embed: discord.Embed) -> None:
    """Edit a confirmation message safely without masking unrelated exceptions."""
    try:
        await message.edit(embed=embed, view=None)
    except discord.NotFound:
        logger.debug("Security reset confirmation message was already deleted or expired.")
    except discord.HTTPException as exc:
        logger.warning("Failed to update security reset confirmation message: %s", exc)


class Security(commands.Cog):
    """Central security configuration, whitelist, and incident command center."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.repo = SecurityRepository(bot.db)  # type: ignore[attr-defined]
        self.whitelist = WhitelistService(self.repo)
        self.incidents = IncidentService(self.repo)
        self.notifications = SecurityNotificationService(bot, self.repo)
        self.audit = SecurityAuditService(bot.db, self.incidents, self.notifications)  # type: ignore[attr-defined]
        self.analyzer = ThreatAnalyzer()
        self.moderation = ModerationService(bot.db)  # type: ignore[attr-defined]
        self.response = ResponseEngine(self.moderation, self.whitelist, self.audit)

    @commands.hybrid_group(
        name="security",
        description="Manage Tsukina's security system, whitelist, and incidents.",
        fallback="status",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def security_group(self, ctx: commands.Context) -> None:
        await self._send_status(ctx)

    async def _send_status(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cfg = await self.repo.get_config(ctx.guild.id)
        master = "Enabled" if cfg.enabled else "Disabled"
        alert_ch = f"<#{cfg.alert_channel_id}>" if cfg.alert_channel_id else "`Logging fallback / Not set`"
        lines = [
            f"- `{mod}` ({MODULE_LABELS[mod]}): **{'ON' if cfg.is_module_enabled(mod) else 'OFF'}**"
            for mod in SECURITY_MODULES
        ]
        embed = cyber_embed(
            f"Security Status — {ctx.guild.name}",
            f"**Master State:** `{master}`\n**Alert Channel:** {alert_ch}",
            color=CYBER_VOID_PRIMARY if cfg.enabled else CYBER_VOID_ACCENT,
        )
        add_safe_field(embed, "Protection Modules", "\n".join(lines), inline=False)
        await ctx.send(embed=embed, ephemeral=True)

    @security_group.command(name="enable", description="Enable Tsukina's master security switch.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_enable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.repo.set_enabled(ctx.guild.id, True)
        await ctx.send(
            embed=success_embed("Security Enabled", "Master security protection is now enabled."),
            ephemeral=True,
        )

    @security_group.command(name="disable", description="Disable Tsukina's master security switch.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_disable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.repo.set_enabled(ctx.guild.id, False)
        await ctx.send(
            embed=success_embed("Security Disabled", "Master security protection is now disabled."),
            ephemeral=True,
        )

    @security_group.command(name="toggle", description="Toggle a specific security protection module.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_toggle(self, ctx: commands.Context, module: str) -> None:
        assert ctx.guild is not None
        try:
            norm = normalize_module(module)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Module", str(exc)), ephemeral=True)
            return
        new_state, _ = await self.repo.toggle_module(ctx.guild.id, norm)
        state_txt = "enabled" if new_state else "disabled"
        await ctx.send(
            embed=success_embed(
                "Security Module Updated",
                f"**{MODULE_LABELS[norm]}** (`{norm}`) is now **{state_txt}**.",
            ),
            ephemeral=True,
        )

    @security_group.command(name="whitelist", description="Add, remove, or list trusted security whitelist entries.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_whitelist(
        self,
        ctx: commands.Context,
        action: str,
        target_type: str | None = None,
        target_id: str | None = None,
        *,
        reason: str = "",
    ) -> None:
        assert ctx.guild is not None
        op = action.strip().lower()
        if op == "list":
            try:
                entries = await self.whitelist.list_entries(ctx.guild.id, target_type=target_type)
            except ValueError as exc:
                await ctx.send(embed=error_embed("Invalid Whitelist Filter", str(exc)), ephemeral=True)
                return
            if not entries:
                await ctx.send(
                    embed=cyber_embed("Security Whitelist", "No whitelist entries configured."),
                    ephemeral=True,
                )
                return
            lines = [f"- `{e.target_type}`: `{e.target_id}`" for e in entries[:25]]
            await ctx.send(
                embed=cyber_embed(f"Security Whitelist ({len(entries)})", "\n".join(lines)),
                ephemeral=True,
            )
            return

        if op not in {"add", "remove"} or not target_type or not target_id:
            await ctx.send(
                embed=error_embed(
                    "Invalid Arguments",
                    "Usage: `/security whitelist <add|remove|list> [user|role|bot|channel|domain] [id_or_domain]`",
                ),
                ephemeral=True,
            )
            return

        try:
            if op == "add":
                entry = await self.whitelist.add(
                    ctx.guild.id,
                    target_type,
                    target_id,
                    added_by=ctx.author.id,
                    reason=reason,
                )
                await ctx.send(
                    embed=success_embed(
                        "Whitelist Updated",
                        f"Added `{entry.target_type}` `{entry.target_id}` to the security whitelist.",
                    ),
                    ephemeral=True,
                )
            else:
                removed = await self.whitelist.remove(ctx.guild.id, target_type, target_id)
                if removed:
                    await ctx.send(
                        embed=success_embed(
                            "Whitelist Updated",
                            f"Removed `{target_type}` `{target_id}` from the security whitelist.",
                        ),
                        ephemeral=True,
                    )
                else:
                    await ctx.send(
                        embed=error_embed("Not Found", f"No whitelist entry found for `{target_type}` `{target_id}`."),
                        ephemeral=True,
                    )
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Whitelist Entry", str(exc)), ephemeral=True)

    @security_group.command(name="incidents", description="View recent security incidents for this server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_incidents(self, ctx: commands.Context, limit: int = 10) -> None:
        assert ctx.guild is not None
        rows = await self.incidents.list_recent(ctx.guild.id, limit=limit)
        if not rows:
            await ctx.send(
                embed=cyber_embed("Security Incidents", "No security incidents recorded yet."),
                ephemeral=True,
            )
            return
        lines = [
            f"- `#{inc.id}` **{inc.severity.upper()}** `{inc.module}` — action `{inc.action_taken}` (`{int(inc.confidence * 100)}%`)"
            for inc in rows
        ]
        await ctx.send(
            embed=cyber_embed(f"Recent Security Incidents ({len(rows)})", "\n".join(lines)),
            ephemeral=True,
        )

    @security_group.command(name="reset", description="Reset security module configuration after confirmation.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def security_reset(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        view = ConfirmActionView(author_id=ctx.author.id)
        msg = await ctx.send(
            embed=cyber_embed(
                "Confirm Security Reset",
                "Reset all security module flags and settings for this server?",
                color=CYBER_VOID_WARNING,
            ),
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            await _safe_edit_message(
                msg,
                embed=error_embed("Cancelled", "Security configuration reset was cancelled."),
            )
            return
        await self.repo.reset_config(ctx.guild.id)
        await _safe_edit_message(
            msg,
            embed=success_embed("Security Reset", "All security settings for this server have been reset."),
        )
