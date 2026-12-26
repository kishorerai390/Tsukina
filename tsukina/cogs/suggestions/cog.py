"""Suggestions cog: community feedback submission, voting, and staff review."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from tsukina.services.suggestion_service import SuggestionRecord, SuggestionService
from tsukina.ui.embeds import CYBER_VOID_PRIMARY, cyber_embed, error_embed, success_embed
from tsukina.ui.suggestion_views import SuggestionVoteView, build_suggestion_embed
from tsukina.core.cooldowns import scoped_cooldown

logger = logging.getLogger(__name__)


class Suggestions(commands.Cog):
    """Community suggestions and staff review workflow."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = SuggestionService(bot.db)  # type: ignore[attr-defined]

    async def _update_suggestion_message(self, guild: discord.Guild, record: SuggestionRecord) -> None:
        if not record.channel_id or not record.message_id:
            return
        channel = guild.get_channel(record.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            msg = await channel.fetch_message(record.message_id)
            view = SuggestionVoteView(record.id, record.upvotes, record.downvotes)
            await msg.edit(embed=build_suggestion_embed(record), view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Could not update suggestion #%s message in guild %s: %s", record.id, guild.id, exc)

    async def _notify_author(self, guild: discord.Guild, record: SuggestionRecord) -> None:
        cfg = await self.service.get_config(guild.id)
        if not cfg.notify_author:
            return
        member = guild.get_member(record.author_id)
        if member is None:
            return
        embed = build_suggestion_embed(record)
        embed.set_footer(text=f"Server: {guild.name}")
        try:
            await member.send(
                f"Your suggestion `#{record.id}` in **{guild.name}** was updated to **{record.status.replace('_', ' ').title()}**.",
                embed=embed,
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Failed to DM suggestion author %s in guild %s: %s", record.author_id, guild.id, exc)

    async def _is_staff(self, ctx: commands.Context) -> bool:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return False
        if ctx.author.guild_permissions.administrator:
            return True
        cfg = await self.service.get_config(ctx.guild.id)
        if cfg.staff_role_id is not None:
            return any(r.id == cfg.staff_role_id for r in ctx.author.roles)
        return ctx.author.guild_permissions.manage_messages

    async def _apply_staff_status(
        self,
        ctx: commands.Context,
        suggestion_id: int,
        status: str,
        response: str | None = None,
    ) -> None:
        assert ctx.guild is not None
        if not await self._is_staff(ctx):
            await ctx.send(
                embed=error_embed("Permission Denied", "You do not have permission to review suggestions."),
                ephemeral=True,
            )
            return
        try:
            record = await self.service.update_status(
                ctx.guild.id,
                suggestion_id,
                status=status,
                staff_id=ctx.author.id,
                response=response,
            )
        except LookupError:
            await ctx.send(embed=error_embed("Not Found", f"Suggestion `#{suggestion_id}` was not found."), ephemeral=True)
            return
        except (ValueError, PermissionError) as exc:
            await ctx.send(embed=error_embed("Invalid Action", str(exc)), ephemeral=True)
            return

        await self._update_suggestion_message(ctx.guild, record)
        await self._notify_author(ctx.guild, record)
        await ctx.send(
            embed=success_embed(
                f"Suggestion #{record.id} Updated",
                f"Status set to **{record.status.replace('_', ' ').title()}**.",
            ),
            ephemeral=True,
        )

    @commands.hybrid_command(name="suggest", description="Submit a suggestion to the server.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def suggest(self, ctx: commands.Context, *, content: str) -> None:
        assert ctx.guild is not None
        cfg = await self.service.get_config(ctx.guild.id)

        target_channel: discord.abc.Messageable = ctx.channel
        if cfg.suggestion_channel_id:
            ch = ctx.guild.get_channel(cfg.suggestion_channel_id)
            if isinstance(ch, discord.TextChannel):
                target_channel = ch

        try:
            record = await self.service.create_suggestion(
                ctx.guild.id,
                ctx.author.id,
                content,
            )
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Suggestion", str(exc)), ephemeral=True)
            return

        embed = build_suggestion_embed(
            record,
            author_name=ctx.author.display_name,
            author_avatar=ctx.author.display_avatar.url if ctx.author.display_avatar else None,
        )
        view = SuggestionVoteView(record.id, 0, 0)

        try:
            posted = await target_channel.send(
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await self.service.set_message_location(ctx.guild.id, record.id, posted.channel.id, posted.id)
        except discord.HTTPException as exc:
            logger.warning("Failed to post suggestion #%s in guild %s: %s", record.id, ctx.guild.id, exc)
            await ctx.send(
                embed=error_embed("Post Failed", "Suggestion saved, but could not be posted to the target channel."),
                ephemeral=True,
            )
            return

        if cfg.review_channel_id and cfg.review_channel_id != posted.channel.id:
            rev = ctx.guild.get_channel(cfg.review_channel_id)
            if isinstance(rev, discord.TextChannel):
                try:
                    await rev.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass

        await ctx.send(
            embed=success_embed("Suggestion Submitted", f"Your suggestion `#{record.id}` has been posted."),
            ephemeral=True,
        )

    @commands.hybrid_group(name="suggestion", description="View and manage server suggestions.", fallback="view")
    @commands.guild_only()
    async def suggestion(self, ctx: commands.Context, suggestion_id: int) -> None:
        assert ctx.guild is not None
        record = await self.service.get_suggestion(ctx.guild.id, suggestion_id)
        if record is None:
            await ctx.send(embed=error_embed("Not Found", f"Suggestion `#{suggestion_id}` was not found."), ephemeral=True)
            return
        await ctx.send(embed=build_suggestion_embed(record), ephemeral=True)

    @suggestion.command(name="mine", description="List your submitted suggestions.")
    @commands.guild_only()
    async def suggestion_mine(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        rows = await self.service.list_member_suggestions(ctx.guild.id, ctx.author.id, limit=10)
        if not rows:
            await ctx.send(embed=cyber_embed("Your Suggestions", "You haven't submitted any suggestions yet.", color=CYBER_VOID_PRIMARY), ephemeral=True)
            return
        lines = [
            f"`#{r.id}` **{r.status.replace('_', ' ').title()}** (👍 {r.upvotes} / 👎 {r.downvotes}) — {r.content[:60]}"
            for r in rows
        ]
        await ctx.send(embed=cyber_embed("Your Suggestions", "\n".join(lines), color=CYBER_VOID_PRIMARY), ephemeral=True)

    @suggestion.command(name="edit", description="Edit your own pending suggestion.")
    @commands.guild_only()
    async def suggestion_edit(self, ctx: commands.Context, suggestion_id: int, *, content: str) -> None:
        assert ctx.guild is not None
        try:
            updated = await self.service.edit_pending_content(
                ctx.guild.id,
                suggestion_id,
                ctx.author.id,
                content,
            )
        except LookupError:
            await ctx.send(embed=error_embed("Not Found", f"Suggestion `#{suggestion_id}` was not found."), ephemeral=True)
            return
        except (ValueError, PermissionError) as exc:
            await ctx.send(embed=error_embed("Cannot Edit", str(exc)), ephemeral=True)
            return

        await self._update_suggestion_message(ctx.guild, updated)
        await ctx.send(
            embed=success_embed(f"Suggestion #{updated.id} Updated", "Your pending suggestion has been updated."),
            ephemeral=True,
        )

    @suggestion.command(name="approve", description="Approve a suggestion.")
    @commands.guild_only()
    async def suggestion_approve(self, ctx: commands.Context, suggestion_id: int, *, response: str | None = None) -> None:
        await self._apply_staff_status(ctx, suggestion_id, "approved", response)

    @suggestion.command(name="reject", description="Reject a suggestion.")
    @commands.guild_only()
    async def suggestion_reject(self, ctx: commands.Context, suggestion_id: int, *, reason: str | None = None) -> None:
        await self._apply_staff_status(ctx, suggestion_id, "rejected", reason)

    @suggestion.command(name="implement", description="Mark a suggestion as implemented.")
    @commands.guild_only()
    async def suggestion_implement(self, ctx: commands.Context, suggestion_id: int, *, response: str | None = None) -> None:
        await self._apply_staff_status(ctx, suggestion_id, "implemented", response)

    @suggestion.command(name="review", description="Mark a suggestion as under review.")
    @commands.guild_only()
    async def suggestion_review(self, ctx: commands.Context, suggestion_id: int, *, response: str | None = None) -> None:
        await self._apply_staff_status(ctx, suggestion_id, "under_review", response)

    @suggestion.command(name="settings", description="Configure suggestion channels and options.")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def suggestion_settings(
        self,
        ctx: commands.Context,
        suggestion_channel: discord.TextChannel | None = None,
        review_channel: discord.TextChannel | None = None,
        staff_role: discord.Role | None = None,
        clear_staff_role: bool = False,
        notify_author: bool | None = None,
        allow_voting: bool | None = None,
        allow_edit_pending: bool | None = None,
    ) -> None:
        assert ctx.guild is not None
        updates: dict[str, object] = {}
        if suggestion_channel is not None:
            updates["suggestion_channel_id"] = suggestion_channel.id
        if review_channel is not None:
            updates["review_channel_id"] = review_channel.id
        if clear_staff_role:
            updates["staff_role_id"] = None
        elif staff_role is not None:
            if staff_role.guild.id != ctx.guild.id or staff_role.is_default() or staff_role.managed:
                await ctx.send(
                    embed=error_embed("Invalid Role", "Staff role must be a non-managed role in this server (not @everyone)."),
                    ephemeral=True,
                )
                return
            updates["staff_role_id"] = staff_role.id
        if notify_author is not None:
            updates["notify_author"] = notify_author
        if allow_voting is not None:
            updates["allow_voting"] = allow_voting
        if allow_edit_pending is not None:
            updates["allow_edit_pending"] = allow_edit_pending

        cfg = await self.service.update_config(ctx.guild.id, **updates) if updates else await self.service.get_config(ctx.guild.id)
        desc = (
            f"**Suggestion Channel:** {f'<#{cfg.suggestion_channel_id}>' if cfg.suggestion_channel_id else 'Current channel'}\n"
            f"**Review Channel:** {f'<#{cfg.review_channel_id}>' if cfg.review_channel_id else 'None'}\n"
            f"**Staff Role:** {f'<@&{cfg.staff_role_id}>' if cfg.staff_role_id else 'Manage Messages fallback'}\n"
            f"**Notify Author:** `{cfg.notify_author}`\n"
            f"**Allow Voting:** `{cfg.allow_voting}`\n"
            f"**Allow Edit Pending:** `{cfg.allow_edit_pending}`"
        )
        await ctx.send(embed=cyber_embed(f"Suggestion Settings — {ctx.guild.name}", desc, color=CYBER_VOID_PRIMARY), ephemeral=True)
