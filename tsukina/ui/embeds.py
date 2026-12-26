"""Reusable Anime x Cyberpunk (Cyber Void) embeds and truncation helpers for Tsukina."""

from __future__ import annotations

import discord

# Anime x Cyberpunk Hybrid Palette
CYBER_VOID_PRIMARY = discord.Color(0xA78BFA)
CYBER_VOID_ACCENT = discord.Color(0x22D3EE)
CYBER_VOID_SUCCESS = discord.Color(0x34D399)
CYBER_VOID_WARNING = discord.Color(0xFBBF24)
CYBER_VOID_ERROR = discord.Color(0xFB4565)
CYBER_VOID_NEUTRAL = discord.Color(0x11111B)

TSUKINA_PRIMARY = CYBER_VOID_PRIMARY
TSUKINA_ACCENT = CYBER_VOID_ACCENT
TSUKINA_SUCCESS = CYBER_VOID_SUCCESS
TSUKINA_WARNING = CYBER_VOID_WARNING
TSUKINA_ERROR = CYBER_VOID_ERROR
TSUKINA_NEUTRAL = CYBER_VOID_NEUTRAL

MAX_TITLE_LENGTH = 256
MAX_DESCRIPTION_LENGTH = 4096
MAX_FIELD_NAME_LENGTH = 256
MAX_FIELD_VALUE_LENGTH = 1024
MAX_EMBED_FIELDS = 25


def truncate_text(text: str | None, limit: int, *, suffix: str = "…") -> str:
    """Safely truncate text to `limit` characters, appending `suffix` when shortened."""
    if not text:
        return ""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(suffix):
        return text[:limit]
    return text[: limit - len(suffix)] + suffix


def truncate_title(title: str | None) -> str:
    return truncate_text(title, MAX_TITLE_LENGTH)


def truncate_description(description: str | None) -> str:
    return truncate_text(description, MAX_DESCRIPTION_LENGTH)


def truncate_field_name(name: str | None) -> str:
    return truncate_text(name, MAX_FIELD_NAME_LENGTH) or "\u200b"


def truncate_field_value(value: str | None) -> str:
    return truncate_text(value, MAX_FIELD_VALUE_LENGTH) or "\u200b"


def add_safe_field(
    embed: discord.Embed,
    name: str,
    value: str,
    *,
    inline: bool = False,
) -> bool:
    """Add a field to `embed` if under Discord's 25-field limit, truncating safely."""
    if len(embed.fields) >= MAX_EMBED_FIELDS:
        return False
    embed.add_field(
        name=truncate_field_name(name),
        value=truncate_field_value(value),
        inline=inline,
    )
    return True


def cyber_embed(
    title: str,
    description: str = "",
    *,
    color: discord.Color = CYBER_VOID_PRIMARY,
    footer: str | None = "TSUKINA",
    include_timestamp: bool = True,
) -> discord.Embed:
    """Create a standard Anime x Cyberpunk themed embed."""
    embed = discord.Embed(
        title=truncate_title(title),
        description=truncate_description(description),
        color=color,
        timestamp=discord.utils.utcnow() if include_timestamp else None,
    )
    if footer:
        embed.set_footer(text=footer)
    return embed


def error_embed(
    title: str,
    description: str = "",
    *,
    footer: str | None = "TSUKINA • ERROR",
    include_timestamp: bool = True,
) -> discord.Embed:
    """Create a Cyber Void error embed."""
    return cyber_embed(
        title,
        description,
        color=CYBER_VOID_ERROR,
        footer=footer,
        include_timestamp=include_timestamp,
    )


def success_embed(
    title: str,
    description: str = "",
    *,
    footer: str | None = "TSUKINA • SUCCESS",
    include_timestamp: bool = True,
) -> discord.Embed:
    """Create a Cyber Void success embed."""
    return cyber_embed(
        title,
        description,
        color=CYBER_VOID_SUCCESS,
        footer=footer,
        include_timestamp=include_timestamp,
    )


def warning_embed(
    title: str,
    description: str = "",
    *,
    footer: str | None = "TSUKINA • WARNING",
    include_timestamp: bool = True,
) -> discord.Embed:
    """Create a Cyber Void warning embed."""
    return cyber_embed(
        title,
        description,
        color=CYBER_VOID_WARNING,
        footer=footer,
        include_timestamp=include_timestamp,
    )


def info_embed(
    title: str,
    description: str = "",
    *,
    footer: str | None = "TSUKINA • INFO",
    include_timestamp: bool = True,
) -> discord.Embed:
    """Create a Cyber Void informational embed."""
    return cyber_embed(
        title,
        description,
        color=CYBER_VOID_ACCENT,
        footer=footer,
        include_timestamp=include_timestamp,
    )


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

    embed = cyber_embed(
        title,
        f"An automatic moderation action was applied in **{server_name}**.",
        color=color,
        footer="TSUKINA • AUTOMATED MODERATION",
        include_timestamp=True,
    )
    add_safe_field(embed, "Punishment", p.title(), inline=True)
    if duration_seconds is not None and duration_formatted:
        add_safe_field(embed, "Duration", duration_formatted, inline=True)
    add_safe_field(embed, "Violation", violation_display, inline=True)
    add_safe_field(embed, "Reason", reason, inline=False)
    add_safe_field(
        embed,
        "Case ID",
        f"#{case_id}" if case_id is not None else "Unavailable",
        inline=True,
    )
    add_safe_field(embed, "Server", server_name, inline=True)
    return embed
