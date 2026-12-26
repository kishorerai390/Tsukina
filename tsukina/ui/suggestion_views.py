"""Persistent Discord UI views and embeds for Tsukina Suggestions."""

from __future__ import annotations

import logging
import re

import discord

from tsukina.services.suggestion_service import SuggestionRecord, SuggestionService
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_ERROR,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_SUCCESS,
    cyber_embed,
    error_embed,
)

logger = logging.getLogger(__name__)

_STATUS_COLORS = {
    "pending": CYBER_VOID_PRIMARY,
    "under_review": CYBER_VOID_ACCENT,
    "approved": CYBER_VOID_SUCCESS,
    "rejected": CYBER_VOID_ERROR,
    "implemented": CYBER_VOID_SUCCESS,
}

_STATUS_LABELS = {
    "pending": "Pending",
    "under_review": "Under Review",
    "approved": "Approved",
    "rejected": "Rejected",
    "implemented": "Implemented",
}


def build_suggestion_embed(
    record: SuggestionRecord,
    *,
    author_name: str | None = None,
    author_avatar: str | None = None,
) -> discord.Embed:
    """Build a Cyber Void embed for a suggestion."""
    color = _STATUS_COLORS.get(record.status, CYBER_VOID_PRIMARY)
    status_label = _STATUS_LABELS.get(record.status, record.status.title())

    embed = cyber_embed(
        f"Suggestion #{record.id} — {status_label}",
        record.content,
        color=color,
    )
    if author_name:
        embed.set_author(name=author_name, icon_url=author_avatar or None)
    else:
        embed.add_field(name="Author", value=f"<@{record.author_id}>", inline=True)

    embed.add_field(
        name="Votes",
        value=f"👍 `{record.upvotes}`  •  👎 `{record.downvotes}`  •  Score: `{record.score:+d}`",
        inline=True,
    )
    if record.staff_response:
        embed.add_field(name="Staff Response", value=record.staff_response[:1024], inline=False)
    return embed


async def _handle_vote_interaction(
    interaction: discord.Interaction,
    suggestion_id: int,
    vote: int,
) -> None:
    if interaction.guild is None:
        await interaction.response.send_message(
            embed=error_embed("Server Only", "Votes can only be cast inside a server."),
            ephemeral=True,
        )
        return

    db = getattr(interaction.client, "db", None)
    if db is None:
        await interaction.response.send_message(
            embed=error_embed("Unavailable", "Database is not initialized."),
            ephemeral=True,
        )
        return

    svc = SuggestionService(db)
    try:
        summary, action = await svc.cast_vote(interaction.guild.id, suggestion_id, interaction.user.id, vote)
        record = await svc.get_suggestion(interaction.guild.id, suggestion_id)
    except PermissionError as exc:
        await interaction.response.send_message(
            embed=error_embed("Voting Disabled", str(exc)),
            ephemeral=True,
        )
        return
    except LookupError:
        await interaction.response.send_message(
            embed=error_embed("Not Found", f"Suggestion `#{suggestion_id}` no longer exists."),
            ephemeral=True,
        )
        return
    except Exception:
        logger.exception("Failed to process suggestion vote (guild=%s id=%s)", interaction.guild.id, suggestion_id)
        await interaction.response.send_message(
            embed=error_embed("Vote Failed", "Could not record your vote. Please try again."),
            ephemeral=True,
        )
        return

    if interaction.message is not None and record is not None:
        try:
            view = SuggestionVoteView(suggestion_id, summary.upvotes, summary.downvotes)
            await interaction.message.edit(embed=build_suggestion_embed(record), view=view)
        except discord.HTTPException:
            pass

    verb = {"added": "recorded", "changed": "updated", "removed": "removed"}.get(action, "recorded")
    await interaction.response.send_message(
        f"Your vote on Suggestion `#{suggestion_id}` was **{verb}** (👍 {summary.upvotes} / 👎 {summary.downvotes}).",
        ephemeral=True,
    )


class SuggestionVoteItem(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"tsukina:suggest:(?P<dir>up|down):(?P<sid>\d+)",
):
    """Persistent dynamic button for suggestion voting across restarts."""

    def __init__(self, direction: str, suggestion_id: int, count: int = 0) -> None:
        self.direction = direction
        self.suggestion_id = suggestion_id
        emoji = "👍" if direction == "up" else "👎"
        style = discord.ButtonStyle.success if direction == "up" else discord.ButtonStyle.danger
        super().__init__(
            discord.ui.Button(
                label=f"{emoji} {count}",
                style=style,
                custom_id=f"tsukina:suggest:{direction}:{suggestion_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> SuggestionVoteItem:
        return cls(match.group("dir"), int(match.group("sid")))

    async def callback(self, interaction: discord.Interaction) -> None:
        vote = 1 if self.direction == "up" else -1
        await _handle_vote_interaction(interaction, self.suggestion_id, vote)


class SuggestionVoteView(discord.ui.View):
    """View attaching persistent upvote/downvote buttons to a suggestion message."""

    def __init__(self, suggestion_id: int, upvotes: int = 0, downvotes: int = 0) -> None:
        super().__init__(timeout=None)
        self.add_item(SuggestionVoteItem("up", suggestion_id, upvotes))
        self.add_item(SuggestionVoteItem("down", suggestion_id, downvotes))
