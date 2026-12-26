"""Reusable Cyber Void embeds for Tsukina."""

from __future__ import annotations

import discord

CYBER_VOID_PRIMARY = discord.Color.from_rgb(138, 43, 226)
CYBER_VOID_ACCENT = discord.Color.from_rgb(0, 212, 255)
CYBER_VOID_SUCCESS = discord.Color.from_rgb(46, 204, 113)
CYBER_VOID_WARNING = discord.Color.from_rgb(241, 196, 15)
CYBER_VOID_ERROR = discord.Color.from_rgb(231, 76, 60)


def cyber_embed(
    title: str,
    description: str = "",
    *,
    color: discord.Color = CYBER_VOID_PRIMARY,
) -> discord.Embed:
    """Create a standard Cyber Void themed embed."""
    return discord.Embed(title=title, description=description, color=color)


def error_embed(title: str, description: str) -> discord.Embed:
    """Create a Cyber Void error embed."""
    return discord.Embed(title=title, description=description, color=CYBER_VOID_ERROR)


def success_embed(title: str, description: str) -> discord.Embed:
    """Create a Cyber Void success embed."""
    return discord.Embed(title=title, description=description, color=CYBER_VOID_SUCCESS)


_DM_TITLES: dict[str, str] = {
    "warn": "You have received a warning",
    "timeout": "You have received a timeout",
    "kick": "You have been kicked",
    "ban": "You have been banned",
    "softban": "You have been softbanned",
}

_DM_COLORS: dict[str, discord.Color] = {
    "warn": CYBER_VOID_WARNING,
    "timeout": CYBER_VOID_WARNING,
    "kick": CYBER_VOID_ERROR,
    "ban": CYBER_VOID_ERROR,
    "softban": CYBER_VOID_ERROR,
}


def punishment_dm_embed(
    *,
    punishment_type: str,
    server_name: str,
    violation_display: str,
    reason: str,
    case_id: int | None,
    duration_seconds: int | None = None,
    duration_formatted: str | None = None,
) -> discord.Embed:
    """Build a Cyber Void embed for automated punishment DM notifications."""
    p = punishment_type.strip().lower()
    title = _DM_TITLES.get(p, "Automatic Moderation Action")
    color = _DM_COLORS.get(p, CYBER_VOID_PRIMARY)

    embed = discord.Embed(
        title=title,
        description=f"An automatic moderation action was applied in **{server_name}**.",
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Punishment", value=p.title(), inline=True)
    if duration_seconds is not None and duration_formatted:
        embed.add_field(name="Duration", value=duration_formatted, inline=True)
    embed.add_field(name="Violation", value=violation_display, inline=True)
    embed.add_field(name="Reason", value=reason, inline=False)
    embed.add_field(
        name="Case ID",
        value=f"#{case_id}" if case_id is not None else "Unavailable",
        inline=True,
    )
    embed.add_field(name="Server", value=server_name, inline=True)
    embed.set_footer(text="TSUKINA • AUTOMATED MODERATION")
    return embed
