"""Persistent Discord UI views and configuration panel for the Ticket System."""

from __future__ import annotations

import io
import logging

import discord

from tsukina.services.sla_service import SLAService
from tsukina.services.ticket_service import (
    TicketError,
    TicketRecord,
    TicketService,
    TranscriptMessage,
    build_html_transcript,
)
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    cyber_embed,
    error_embed,
    success_embed,
)

logger = logging.getLogger(__name__)


def is_ticket_staff(member: discord.Member, support_role_id: int | None) -> bool:
    """Return True if member is an administrator, has Manage Channels, or holds support_role_id."""
    if member.guild_permissions.administrator or member.guild_permissions.manage_channels:
        return True
    if support_role_id is not None and any(r.id == support_role_id for r in member.roles):
        return True
    return False


async def close_and_hide_ticket(
    guild: discord.Guild,
    channel: discord.TextChannel,
    ticket: TicketRecord,
    service: TicketService,
    actor: discord.abc.User,
    reason: str | None = None,
) -> TicketRecord:
    """Mark ticket CLOSED in SQLite and hide channel from the creator (rolling back on API failure)."""
    closed = await service.close_ticket(guild.id, ticket.ticket_number, reason=reason)
    try:
        await SLAService(service.db).pause_sla(guild.id, ticket.ticket_number)
    except Exception as exc:
        logger.warning("Failed to pause SLA for ticket #%s: %s", ticket.ticket_number, exc)
    creator = guild.get_member(ticket.creator_id)
    if creator is not None:
        try:
            await channel.set_permissions(
                creator,
                view_channel=False,
                send_messages=False,
                reason=f"Ticket #{ticket.ticket_number} closed by {actor}",
            )
        except discord.HTTPException:
            await service.reopen_ticket(guild.id, ticket.ticket_number)
            raise

    # Generate & persist transcript + send closure summary to log channel
    messages: list[TranscriptMessage] = []
    try:
        async for msg in channel.history(limit=None, oldest_first=True):
            atts = tuple((a.filename, a.url) for a in getattr(msg, "attachments", []))
            messages.append(
                TranscriptMessage(
                    author_name=str(msg.author) if msg.author else "Unknown User",
                    author_id=msg.author.id if msg.author else None,
                    content=msg.content or "",
                    timestamp=msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC") if msg.created_at else "",
                    attachments=atts,
                )
            )
    except Exception as exc:
        logger.warning("Failed to fetch history for ticket #%s: %s", ticket.ticket_number, exc)

    html_str = build_html_transcript(guild.name, ticket.ticket_number, messages)
    try:
        await service.record_transcript(
            guild.id,
            ticket.ticket_number,
            len(messages),
            actor.id,
            transcript_html=html_str,
            status="GENERATED",
        )
    except Exception:
        logger.exception("Failed to persist transcript for ticket #%s", ticket.ticket_number)

    cfg = await service.get_config(guild.id)
    if cfg.log_channel_id:
        log_chan = guild.get_channel(cfg.log_channel_id)
        if isinstance(log_chan, discord.TextChannel):
            staff_txt = f"<@{closed.claimed_by}>" if closed.claimed_by else "Unclaimed"
            summary = cyber_embed(
                f"Ticket #{closed.ticket_number:04d} Closed",
                f"- **Creator:** <@{closed.creator_id}>\n"
                f"- **Assigned Staff:** {staff_txt}\n"
                f"- **Closed By:** {actor.mention}\n"
                f"- **Messages:** `{len(messages)}`\n"
                f"- **Reason:** {closed.close_reason or 'No reason provided.'}",
                color=CYBER_VOID_ACCENT,
            )
            file = discord.File(
                io.BytesIO(html_str.encode("utf-8")),
                filename=f"ticket-{closed.ticket_number:04d}.html",
            )
            try:
                await log_chan.send(embed=summary, file=file)
            except discord.HTTPException as exc:
                logger.warning("Failed to send transcript to log channel %s: %s", cfg.log_channel_id, exc)

    if cfg.rating_enabled and creator is not None:
        fb_view = TicketFeedbackView(service, guild.id, closed.ticket_number, creator.id)
        try:
            await creator.send(
                embed=cyber_embed(
                    f"Rate Your Support — Ticket #{closed.ticket_number:04d}",
                    f"Your ticket in **{guild.name}** has been closed. Please select a rating (1–5 stars) below.",
                    color=CYBER_VOID_PRIMARY,
                ),
                view=fb_view,
            )
        except discord.HTTPException as exc:
            logger.info("Could not DM feedback prompt to user %s: %s", creator.id, exc)

    return closed


async def reopen_and_show_ticket(
    guild: discord.Guild,
    channel: discord.TextChannel,
    ticket: TicketRecord,
    service: TicketService,
    actor: discord.abc.User,
) -> TicketRecord:
    """Mark ticket OPEN in SQLite and restore creator channel access (rolling back on API failure)."""
    reopened = await service.reopen_ticket(guild.id, ticket.ticket_number)
    try:
        await SLAService(service.db).resume_sla(guild.id, ticket.ticket_number)
    except Exception as exc:
        logger.warning("Failed to resume SLA for ticket #%s: %s", ticket.ticket_number, exc)
    creator = guild.get_member(ticket.creator_id)
    if creator is not None:
        try:
            await channel.set_permissions(
                creator,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                reason=f"Ticket #{ticket.ticket_number} reopened by {actor}",
            )
        except discord.HTTPException:
            await service.close_ticket(guild.id, ticket.ticket_number, reason=ticket.close_reason)
            raise
    return reopened


async def create_ticket_channel_and_open(
    guild: discord.Guild,
    creator: discord.Member,
    service: TicketService,
    *,
    category_name: str = "General",
    subject: str = "",
) -> tuple[TicketRecord, discord.TextChannel]:
    """Reserve a ticket, create its private channel, and finalize it in SQLite."""
    if not guild.me.guild_permissions.manage_channels:
        raise TicketError("Bot lacks the Manage Channels permission.")

    reserved = await service.reserve_ticket(guild.id, creator.id, category_name)
    cfg = await service.get_config(guild.id)

    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        creator: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True
        ),
    }
    if cfg.support_role_id:
        srole = guild.get_role(cfg.support_role_id)
        if srole is not None:
            overwrites[srole] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )

    cat = guild.get_channel(cfg.category_id) if cfg.category_id else None
    category_obj = cat if isinstance(cat, discord.CategoryChannel) else None

    try:
        channel = await guild.create_text_channel(
            name=f"ticket-{reserved.ticket_number:04d}",
            category=category_obj,
            overwrites=overwrites,
            reason=f"Ticket #{reserved.ticket_number} created by {creator}",
        )
    except Exception:
        await service.release_reservation(guild.id, reserved.ticket_number)
        raise

    ticket = await service.finalize_ticket(guild.id, reserved.ticket_number, channel.id)

    desc = f"**Creator:** {creator.mention}\n**Category:** `{ticket.category_name}`"
    if subject.strip():
        desc += f"\n**Subject:** {subject.strip()[:300]}"

    await channel.send(
        embed=cyber_embed(f"Ticket #{ticket.ticket_number:04d}", desc, color=CYBER_VOID_PRIMARY),
        view=TicketControlView(service),
    )
    return ticket, channel


class TicketCreateModal(discord.ui.Modal, title="Create a Support Ticket"):
    """Modal collecting the ticket subject before creating a channel."""

    subject_input: discord.ui.TextInput = discord.ui.TextInput(
        label="How can we help?",
        style=discord.TextStyle.paragraph,
        placeholder="Briefly describe your issue...",
        required=True,
        max_length=300,
    )

    def __init__(self, service: TicketService, category_name: str = "General") -> None:
        super().__init__()
        self.service = service
        self.category_name = category_name

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                embed=error_embed("Server Only", "Tickets can only be created inside a server."),
                ephemeral=True,
            )
            return

        try:
            ticket, channel = await create_ticket_channel_and_open(
                interaction.guild,
                interaction.user,
                self.service,
                category_name=self.category_name,
                subject=str(self.subject_input.value),
            )
        except TicketError as exc:
            await interaction.response.send_message(
                embed=error_embed("Cannot Create Ticket", str(exc)),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                embed=error_embed("Discord Error", f"Failed to create ticket channel: {exc}"),
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            embed=success_embed(
                "Ticket Created",
                f"Your ticket **#{ticket.ticket_number:04d}** is ready: {channel.mention}",
            ),
            ephemeral=True,
        )


class TicketPanelView(discord.ui.View):
    """Persistent ticket creation panel."""

    def __init__(self, service: TicketService) -> None:
        super().__init__(timeout=None)
        self.service = service

    @discord.ui.button(
        label="🎫 Create Ticket",
        style=discord.ButtonStyle.primary,
        custom_id="tsukina:ticket:create",
    )
    async def create_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                embed=error_embed("Server Only", "Tickets can only be created inside a server."),
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(TicketCreateModal(self.service))


class TicketControlView(discord.ui.View):
    """Persistent management controls inside each ticket channel."""

    def __init__(self, service: TicketService) -> None:
        super().__init__(timeout=None)
        self.service = service

    async def _resolve(
        self,
        interaction: discord.Interaction,
        *,
        staff_only: bool = True,
    ) -> TicketRecord | None:
        if interaction.guild is None or interaction.channel is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                embed=error_embed("Invalid Context", "This control can only be used in a server ticket channel."),
                ephemeral=True,
            )
            return None

        ticket = await self.service.get_ticket_by_channel(interaction.guild.id, interaction.channel.id)
        if ticket is None or ticket.status == "DELETED":
            await interaction.response.send_message(
                embed=error_embed("Invalid Ticket", "No active ticket record found for this channel."),
                ephemeral=True,
            )
            return None

        cfg = await self.service.get_config(interaction.guild.id)
        if staff_only and not is_ticket_staff(interaction.user, cfg.support_role_id):
            await interaction.response.send_message(
                embed=error_embed("Staff Only", "Only support staff can perform this action."),
                ephemeral=True,
            )
            return None
        if not staff_only and interaction.user.id != ticket.creator_id and not is_ticket_staff(interaction.user, cfg.support_role_id):
            await interaction.response.send_message(
                embed=error_embed("Access Denied", "Only the ticket creator or staff can close this ticket."),
                ephemeral=True,
            )
            return None
        return ticket

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.primary, custom_id="tsukina:ticket:claim")
    async def claim_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve(interaction, staff_only=True)
        if ticket is None:
            return
        try:
            await self.service.claim_ticket(ticket.guild_id, ticket.ticket_number, interaction.user.id)
        except TicketError as exc:
            await interaction.response.send_message(embed=error_embed("Claim Failed", str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(
            embed=success_embed("Ticket Claimed", f"Claimed by {interaction.user.mention}.")
        )

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, custom_id="tsukina:ticket:close")
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve(interaction, staff_only=False)
        if ticket is None or not isinstance(interaction.channel, discord.TextChannel) or interaction.guild is None:
            return
        try:
            await close_and_hide_ticket(
                interaction.guild,
                interaction.channel,
                ticket,
                self.service,
                interaction.user,
                reason=f"Closed by {interaction.user}",
            )
        except (TicketError, discord.HTTPException) as exc:
            await interaction.response.send_message(embed=error_embed("Close Failed", str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(
            embed=cyber_embed("Ticket Closed", f"Closed by {interaction.user.mention}. Creator access removed.", color=CYBER_VOID_ACCENT)
        )

    @discord.ui.button(label="Reopen", style=discord.ButtonStyle.success, custom_id="tsukina:ticket:reopen")
    async def reopen_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve(interaction, staff_only=True)
        if ticket is None or not isinstance(interaction.channel, discord.TextChannel) or interaction.guild is None:
            return
        try:
            await reopen_and_show_ticket(
                interaction.guild,
                interaction.channel,
                ticket,
                self.service,
                interaction.user,
            )
        except (TicketError, discord.HTTPException) as exc:
            await interaction.response.send_message(embed=error_embed("Reopen Failed", str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(
            embed=success_embed("Ticket Reopened", f"Reopened by {interaction.user.mention}. Creator access restored.")
        )

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, custom_id="tsukina:ticket:delete")
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve(interaction, staff_only=True)
        if ticket is None or not isinstance(interaction.channel, discord.TextChannel):
            return
        try:
            await self.service.delete_ticket(ticket.guild_id, ticket.ticket_number)
        except TicketError as exc:
            await interaction.response.send_message(embed=error_embed("Delete Failed", str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(
            embed=error_embed("Deleting Ticket", "Channel will be deleted shortly."),
            ephemeral=True,
        )
        try:
            await interaction.channel.delete(reason=f"Ticket #{ticket.ticket_number} deleted by {interaction.user}")
        except discord.HTTPException as exc:
            logger.warning("Failed to delete ticket channel %s: %s", interaction.channel.id, exc)


class TicketConfigPanelView(discord.ui.View):
    """Administrator-only Ticket System Configuration Panel."""

    def __init__(self, author_id: int, guild: discord.Guild, service: TicketService) -> None:
        super().__init__(timeout=180.0)
        self.author_id = author_id
        self.guild = guild
        self.service = service

        self.role_select = discord.ui.RoleSelect(placeholder="Select support role...", min_values=1, max_values=1)
        self.role_select.callback = self._on_support_role  # type: ignore[method-assign]
        self.add_item(self.role_select)

        self.log_select = discord.ui.ChannelSelect(placeholder="Select ticket log channel...", min_values=1, max_values=1)
        self.log_select.callback = self._on_log_channel  # type: ignore[method-assign]
        self.add_item(self.log_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the administrator who opened this panel can control it.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        cfg = await self.service.get_config(self.guild.id)
        cnt, avg = await self.service.get_feedback_stats(self.guild.id)
        srole = f"<@&{cfg.support_role_id}>" if cfg.support_role_id else "Not set"
        lchan = f"<#{cfg.log_channel_id}>" if cfg.log_channel_id else "Not set"
        avg_txt = f"{avg}/5 ({cnt})" if avg is not None else "No ratings yet"
        return cyber_embed(
            f"🎫 Ticket Configuration — {self.guild.name}",
            f"- **Support Role:** {srole}\n"
            f"- **Log Channel:** {lchan}\n"
            f"- **Max Open / User:** `{cfg.max_open_per_user}`\n"
            f"- **Cooldown:** `{cfg.cooldown_seconds}s`\n"
            f"- **Feedback:** {avg_txt}",
            color=CYBER_VOID_PRIMARY,
        )

    async def _on_support_role(self, interaction: discord.Interaction) -> None:
        role = self.role_select.values[0]
        if getattr(role, "guild", None) is not None and role.guild.id != self.guild.id:
            await interaction.response.send_message(
                embed=error_embed("Invalid Role", "Selected role does not belong to this server."),
                ephemeral=True,
            )
            return
        try:
            await self.service.update_config(self.guild.id, support_role_id=role.id)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to update support_role_id for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to save support role. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    async def _on_log_channel(self, interaction: discord.Interaction) -> None:
        ch = self.log_select.values[0]
        if getattr(ch, "guild", None) is not None and ch.guild.id != self.guild.id:
            await interaction.response.send_message(
                embed=error_embed("Invalid Channel", "Selected channel does not belong to this server."),
                ephemeral=True,
            )
            return
        try:
            await self.service.update_config(self.guild.id, log_channel_id=ch.id)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to update log_channel_id for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to save log channel. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)


class TicketFeedbackModal(discord.ui.Modal, title="Ticket Feedback"):
    """Optional comment modal after selecting a 1-5 star rating."""

    comment_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Optional Comment",
        style=discord.TextStyle.paragraph,
        placeholder="Share any feedback about your support experience...",
        required=False,
        max_length=500,
    )

    def __init__(
        self,
        service: TicketService,
        guild_id: int,
        ticket_number: int,
        rating: int,
    ) -> None:
        super().__init__(title=f"Ticket #{ticket_number:04d} — {rating}★ Feedback")
        self.service = service
        self.guild_id = guild_id
        self.ticket_number = ticket_number
        self.rating = rating

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            await self.service.submit_feedback(
                self.guild_id,
                self.ticket_number,
                interaction.user.id,
                self.rating,
                comment=str(self.comment_input.value),
            )
        except TicketError as exc:
            await interaction.response.send_message(
                embed=error_embed("Feedback Not Saved", str(exc)),
                ephemeral=True,
            )
            return
        except Exception:
            logger.exception("Failed to save ticket feedback (guild=%s ticket=%s)", self.guild_id, self.ticket_number)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to save feedback. Please try again."),
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            embed=success_embed(
                "Thank You!",
                f"Your **{self.rating}★** feedback for Ticket **#{self.ticket_number:04d}** has been recorded.",
            ),
            ephemeral=True,
        )


class TicketFeedbackView(discord.ui.View):
    """1-5 star rating buttons sent to the ticket creator on close."""

    def __init__(
        self,
        service: TicketService,
        guild_id: int,
        ticket_number: int,
        creator_id: int,
    ) -> None:
        super().__init__(timeout=600.0)
        self.service = service
        self.guild_id = guild_id
        self.ticket_number = ticket_number
        self.creator_id = creator_id

        for stars in range(1, 6):
            btn = discord.ui.Button(label=f"⭐ {stars}", style=discord.ButtonStyle.secondary)
            btn.callback = self._make_callback(stars)  # type: ignore[method-assign]
            self.add_item(btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.creator_id:
            await interaction.response.send_message(
                "Only the ticket creator can submit feedback.",
                ephemeral=True,
            )
            return False
        return True

    def _make_callback(self, stars: int):
        async def _cb(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(
                TicketFeedbackModal(self.service, self.guild_id, self.ticket_number, stars)
            )
        return _cb

    async def on_timeout(self) -> None:
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True  # type: ignore[attr-defined]
