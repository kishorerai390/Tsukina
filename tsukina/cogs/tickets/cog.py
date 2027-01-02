"""Tickets cog: slash/hybrid commands and persistent view registration."""

from __future__ import annotations

import asyncio
import io
import logging

import discord
from discord.ext import commands, tasks

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.services.sla_service import SLAService
from tsukina.services.ticket_service import TicketError, TicketService
from tsukina.ui.embeds import CYBER_VOID_ACCENT, CYBER_VOID_PRIMARY, cyber_embed, error_embed, success_embed
from tsukina.ui.ticket_views import (
    TicketConfigPanelView,
    TicketControlView,
    TicketPanelView,
    close_and_hide_ticket,
    is_ticket_staff,
    reopen_and_show_ticket,
)

logger = logging.getLogger(__name__)


class Tickets(commands.Cog):
    """Support ticket creation, management, configuration, and stats."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = TicketService(bot.db)  # type: ignore[attr-defined]
        self.sla = SLAService(bot.db)  # type: ignore[attr-defined]
        self._views_registered = False

    async def cog_load(self) -> None:
        await self.service.hydrate_open_channels()
        if not self._views_registered:
            self.bot.add_view(TicketPanelView(self.service))
            self.bot.add_view(TicketControlView(self.service))
            self._views_registered = True
        if not self.sla_monitor_loop.is_running():
            self.sla_monitor_loop.start()

    async def cog_unload(self) -> None:
        if self.sla_monitor_loop.is_running():
            self.sla_monitor_loop.cancel()

    @tasks.loop(seconds=60.0)
    async def sla_monitor_loop(self) -> None:
        try:
            await self.run_sla_cycle()
        except Exception:
            logger.exception("Unhandled error in SLA monitor loop")

    @sla_monitor_loop.before_loop
    async def _before_sla_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def run_sla_cycle(self) -> None:
        """Evaluate due SLA warnings and escalations across all enabled guilds."""
        for guild_id in await self.sla.list_enabled_guilds():
            try:
                await self._process_guild_sla(guild_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("SLA processing failed for guild %s", guild_id)

    async def _process_guild_sla(self, guild_id: int) -> None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        cfg = await self.sla.get_config(guild_id)
        if not cfg.escalation_channel_id:
            return
        esc_chan = guild.get_channel(cfg.escalation_channel_id)
        if not isinstance(esc_chan, discord.TextChannel) or esc_chan.guild.id != guild.id:
            return

        to_warn, to_escalate = await self.sla.claim_due_escalations(guild_id)
        for tnum in to_warn:
            t = await self.service.get_ticket(guild_id, tnum)
            if t is None or t.status != "OPEN":
                continue
            try:
                await esc_chan.send(
                    embed=cyber_embed(
                        f"⚠️ SLA Warning — Ticket #{tnum:04d}",
                        f"**Creator:** <@{t.creator_id}>\n"
                        f"**Target:** First response within `{cfg.first_response_minutes}m`",
                        color=CYBER_VOID_ACCENT,
                    )
                )
                await self.sla.mark_notification_delivered(guild_id, tnum, "warn")
            except discord.HTTPException as exc:
                await self.sla.mark_notification_failed(guild_id, tnum, "warn", str(exc))
                logger.warning("Failed to send SLA warning for #%s: %s", tnum, exc)

        for tnum in to_escalate:
            t = await self.service.get_ticket(guild_id, tnum)
            if t is None or t.status != "OPEN":
                continue
            try:
                await esc_chan.send(
                    embed=error_embed(
                        f"🚨 SLA Escalation — Ticket #{tnum:04d}",
                        f"**Creator:** <@{t.creator_id}>\n"
                        f"**Channel:** <#{t.channel_id}>\n"
                        f"**Breached:** First-response SLA (`{cfg.first_response_minutes}m`)",
                    )
                )
                await self.sla.mark_notification_delivered(guild_id, tnum, "escalate")
            except discord.HTTPException as exc:
                await self.sla.mark_notification_failed(guild_id, tnum, "escalate", str(exc))
                logger.warning("Failed to send SLA escalation for #%s: %s", tnum, exc)

    @commands.hybrid_group(
        name="ticket",
        description="Manage support tickets and ticket settings.",
        fallback="stats",
    )
    @guild_only()
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def ticket(self, ctx: commands.Context) -> None:
        await self._send_stats(ctx)

    async def _send_stats(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cnt, avg = await self.service.get_feedback_stats(ctx.guild.id)
        avg_txt = f"{avg}/5 ({cnt} reviews)" if avg is not None else "No feedback yet"
        await ctx.send(
            embed=cyber_embed(
                f"Ticket Statistics — {ctx.guild.name}",
                f"**Feedback:** {avg_txt}",
                color=CYBER_VOID_PRIMARY,
            )
        )

    @ticket.command(name="panel", description="Post the interactive ticket creation panel.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_panel(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await ctx.send(
            embed=cyber_embed(
                "Support Tickets",
                "Need assistance? Click **🎫 Create Ticket** below to open a private support channel.",
                color=CYBER_VOID_PRIMARY,
            ),
            view=TicketPanelView(self.service),
        )

    @ticket.command(name="config", description="Open the Ticket Configuration Panel.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_config(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        view = TicketConfigPanelView(ctx.author.id, ctx.guild, self.service)
        await ctx.send(embed=await view.build_embed(), view=view, ephemeral=True)

    @ticket.command(name="claim", description="Claim the current ticket.")
    @guild_only()
    async def ticket_claim(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None:
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can claim tickets."), ephemeral=True)
            return
        try:
            await self.service.claim_ticket(ctx.guild.id, t.ticket_number, ctx.author.id)
        except TicketError as exc:
            await ctx.send(embed=error_embed("Claim Failed", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Ticket Claimed", f"Claimed by {ctx.author.mention}."))

    @ticket.command(name="unclaim", description="Unclaim the current ticket.")
    @guild_only()
    async def ticket_unclaim(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None:
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can unclaim tickets."), ephemeral=True)
            return
        try:
            await self.service.unclaim_ticket(ctx.guild.id, t.ticket_number)
        except TicketError as exc:
            await ctx.send(embed=error_embed("Unclaim Failed", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Ticket Unclaimed", "Ticket is now unclaimed."))

    @ticket.command(name="add", description="Add a member to the current ticket.")
    @guild_only()
    async def ticket_add(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can add members."), ephemeral=True)
            return
        try:
            await ctx.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Permission Error", f"Failed to add member: {exc}"), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Member Added", f"Added {member.mention} to this ticket."))

    @ticket.command(name="remove", description="Remove a member from the current ticket.")
    @guild_only()
    async def ticket_remove(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can remove members."), ephemeral=True)
            return
        try:
            await ctx.channel.set_permissions(member, overwrite=None)
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Permission Error", f"Failed to remove member: {exc}"), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Member Removed", f"Removed {member.mention} from this ticket."))

    @ticket.command(name="rename", description="Rename the current ticket channel.")
    @guild_only()
    async def ticket_rename(self, ctx: commands.Context, *, name: str) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can rename tickets."), ephemeral=True)
            return
        try:
            await ctx.channel.edit(name=name.strip()[:90])
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Rename Failed", f"Failed to rename ticket: {exc}"), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Ticket Renamed", f"Channel renamed to `{name.strip()[:90]}`."))

    @ticket.command(name="close", description="Close the current ticket.")
    @guild_only()
    async def ticket_close(self, ctx: commands.Context, *, reason: str | None = None) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not an active ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if ctx.author.id != t.creator_id and not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Access Denied", "Only the creator or staff can close this ticket."), ephemeral=True)
            return
        try:
            await close_and_hide_ticket(ctx.guild, ctx.channel, t, self.service, ctx.author, reason=reason)
        except (TicketError, discord.HTTPException) as exc:
            await ctx.send(embed=error_embed("Close Failed", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=cyber_embed("Ticket Closed", f"Closed by {ctx.author.mention}. Creator access removed.", color=CYBER_VOID_ACCENT))

    @ticket.command(name="reopen", description="Reopen a closed ticket.")
    @guild_only()
    async def ticket_reopen(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not a ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can reopen tickets."), ephemeral=True)
            return
        try:
            await reopen_and_show_ticket(ctx.guild, ctx.channel, t, self.service, ctx.author)
        except (TicketError, discord.HTTPException) as exc:
            await ctx.send(embed=error_embed("Reopen Failed", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Ticket Reopened", f"Reopened by {ctx.author.mention}. Creator access restored."))

    @ticket.command(name="delete", description="Delete the current ticket channel.")
    @guild_only()
    async def ticket_delete(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        t = await self.service.get_ticket_by_channel(ctx.guild.id, ctx.channel.id)
        if t is None or not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Not a Ticket", "This channel is not a ticket."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can delete tickets."), ephemeral=True)
            return
        try:
            await self.service.delete_ticket(ctx.guild.id, t.ticket_number)
        except TicketError as exc:
            await ctx.send(embed=error_embed("Delete Failed", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=error_embed("Deleting Ticket", "Channel will be deleted shortly."), ephemeral=True)
        try:
            await ctx.channel.delete(reason=f"Ticket #{t.ticket_number} deleted by {ctx.author}")
        except discord.HTTPException as exc:
            logger.warning("Failed to delete ticket channel %s: %s", ctx.channel.id, exc)

    @ticket.command(name="feedback", description="View ticket feedback statistics and recent reviews.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_feedback(self, ctx: commands.Context, rating: int | None = None) -> None:
        assert ctx.guild is not None
        try:
            items = await self.service.list_feedback(ctx.guild.id, rating=rating, limit=10)
        except TicketError as exc:
            await ctx.send(embed=error_embed("Invalid Filter", str(exc)), ephemeral=True)
            return

        cnt, avg = await self.service.get_feedback_stats(ctx.guild.id)
        avg_txt = f"{avg}/5 ({cnt} total)" if avg is not None else "No feedback yet"
        embed = cyber_embed(
            f"Ticket Feedback — {ctx.guild.name}",
            f"**Average Rating:** {avg_txt}",
            color=CYBER_VOID_PRIMARY,
        )
        for fb in items:
            embed.add_field(
                name=f"Ticket #{fb.ticket_number:04d} • {fb.rating}★",
                value=f"**User:** <@{fb.user_id}>\n**Comment:** {fb.comment or 'No comment'}",
                inline=False,
            )
        await ctx.send(embed=embed, ephemeral=True)

    @ticket.command(name="transcript", description="Retrieve the latest HTML transcript for a ticket.")
    @guild_only()
    async def ticket_transcript(self, ctx: commands.Context, ticket_number: int) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can retrieve transcripts."), ephemeral=True)
            return

        t = await self.service.get_ticket(ctx.guild.id, ticket_number)
        if t is None:
            await ctx.send(embed=error_embed("Not Found", f"Ticket `#{ticket_number}` was not found."), ephemeral=True)
            return

        row = await self.service.get_latest_transcript(ctx.guild.id, ticket_number)
        if row is None or not row["transcript_html"]:
            await ctx.send(embed=error_embed("No Transcript", f"No transcript is stored for Ticket `#{ticket_number:04d}`."), ephemeral=True)
            return

        html_bytes = str(row["transcript_html"]).encode("utf-8")
        file = discord.File(io.BytesIO(html_bytes), filename=f"ticket-{ticket_number:04d}.html")
        embed = cyber_embed(
            f"Transcript — Ticket #{ticket_number:04d}",
            f"- **Creator:** <@{t.creator_id}>\n"
            f"- **Messages:** `{row['message_count']}`\n"
            f"- **Generated:** {row['created_at']}",
            color=CYBER_VOID_PRIMARY,
        )
        try:
            await ctx.send(embed=embed, file=file, ephemeral=True)
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Delivery Failed", f"Could not send transcript: {exc}"), ephemeral=True)

    @ticket.command(name="transcripts", description="List or retrieve historical transcript versions for a ticket.")
    @guild_only()
    async def ticket_transcripts(
        self,
        ctx: commands.Context,
        ticket_number: int,
        version: int | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        cfg = await self.service.get_config(ctx.guild.id)
        if not is_ticket_staff(ctx.author, cfg.support_role_id):
            await ctx.send(embed=error_embed("Staff Only", "Only support staff can view transcript archives."), ephemeral=True)
            return

        versions = await self.service.list_transcripts(ctx.guild.id, ticket_number)
        if not versions:
            await ctx.send(embed=error_embed("Empty Archive", f"No transcripts found for Ticket `#{ticket_number:04d}`."), ephemeral=True)
            return

        if version is not None:
            if version < 1 or version > len(versions):
                await ctx.send(embed=error_embed("Invalid Version", f"Choose a version between `1` and `{len(versions)}`."), ephemeral=True)
                return
            row = versions[version - 1]
            html_bytes = str(row["transcript_html"]).encode("utf-8")
            file = discord.File(io.BytesIO(html_bytes), filename=f"ticket-{ticket_number:04d}-v{version}.html")
            await ctx.send(
                embed=cyber_embed(
                    f"Transcript v{version} — Ticket #{ticket_number:04d}",
                    f"**Messages:** `{row['message_count']}` | **Created:** {row['created_at']}",
                    color=CYBER_VOID_PRIMARY,
                ),
                file=file,
                ephemeral=True,
            )
            return

        embed = cyber_embed(
            f"Transcript Archive — Ticket #{ticket_number:04d}",
            f"Total versions: **{len(versions)}** (use `/ticket transcripts {ticket_number} <version>` to download).",
            color=CYBER_VOID_PRIMARY,
        )
        for idx, row in enumerate(versions[:10], start=1):
            embed.add_field(
                name=f"Version {idx}",
                value=f"Messages: `{row['message_count']}` | Created: {row['created_at']}",
                inline=False,
            )
        await ctx.send(embed=embed, ephemeral=True)

    @ticket.group(name="sla", description="Configure and view ticket SLA monitoring.", fallback="status")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_sla(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cfg = await self.sla.get_config(ctx.guild.id)
        await ctx.send(
            embed=cyber_embed(
                f"Ticket SLA Status — {ctx.guild.name}",
                f"- **Enabled:** `{cfg.enabled}`\n"
                f"- **First Response Target:** `{cfg.first_response_minutes}m`\n"
                f"- **Resolution Target:** `{cfg.resolution_minutes}m`\n"
                f"- **Warning Threshold:** `{cfg.warning_percent}%`",
                color=CYBER_VOID_PRIMARY,
            ),
            ephemeral=True,
        )

    @ticket_sla.command(name="config", description="Configure ticket SLA targets.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_sla_config(
        self,
        ctx: commands.Context,
        enabled: bool,
        first_response_minutes: int = 30,
        resolution_minutes: int = 240,
        warning_percent: int = 80,
    ) -> None:
        assert ctx.guild is not None
        try:
            cfg = await self.sla.update_config(
                ctx.guild.id,
                enabled=enabled,
                first_response_minutes=first_response_minutes,
                resolution_minutes=resolution_minutes,
                warning_percent=warning_percent,
            )
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid SLA Config", str(exc)), ephemeral=True)
            return
        await ctx.send(
            embed=success_embed(
                "SLA Configured",
                f"**Enabled:** `{cfg.enabled}` | **Response:** `{cfg.first_response_minutes}m` | **Resolution:** `{cfg.resolution_minutes}m`",
            ),
            ephemeral=True,
        )

    @ticket_sla.command(name="report", description="View ticket SLA compliance report.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def ticket_sla_report(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        rep = await self.sla.get_sla_report(ctx.guild.id)
        avg_txt = f"{rep['avg_response_seconds']}s" if rep["avg_response_seconds"] is not None else "N/A"
        await ctx.send(
            embed=cyber_embed(
                f"Ticket SLA Report — {ctx.guild.name}",
                f"- **Tracked Tickets:** `{rep['total']}`\n"
                f"- **Breached / Escalated:** `{rep['breached']}`\n"
                f"- **Avg First Response:** `{avg_txt}`",
                color=CYBER_VOID_PRIMARY,
            ),
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or not isinstance(message.author, discord.Member):
            return
        if not self.service.is_open_ticket_channel(message.channel.id):
            return
        ticket = await self.service.get_ticket_by_channel(message.guild.id, message.channel.id)
        if ticket is None or ticket.status != "OPEN":
            self.service.discard_open_channel(message.channel.id)
            return
        if message.author.id == ticket.creator_id:
            return
        cfg = await self.service.get_config(message.guild.id)
        if is_ticket_staff(message.author, cfg.support_role_id):
            await self.sla.record_staff_response(message.guild.id, ticket.ticket_number)
