"""Permission hierarchy checks and dangerous-permission diffing for security enforcement."""

from __future__ import annotations

import discord

DANGEROUS_PERMISSIONS: tuple[str, ...] = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
    "manage_webhooks",
)


class PermissionService:
    """Inspects bot capabilities, role hierarchy, and newly granted dangerous permissions."""

    @staticmethod
    def diff_dangerous_permissions(
        before: discord.Permissions,
        after: discord.Permissions,
    ) -> list[str]:
        """Return dangerous permission names granted in `after` that were not in `before`."""
        return [
            perm
            for perm in DANGEROUS_PERMISSIONS
            if not getattr(before, perm, False) and getattr(after, perm, False)
        ]

    @staticmethod
    def can_bot_act_on_member(guild: discord.Guild, target: discord.Member) -> tuple[bool, str]:
        """Verify the bot outranks the target and is not acting on itself or the guild owner."""
        bot_member = getattr(guild, "me", None)
        if bot_member is None:
            return False, "Bot member is unavailable in guild cache."
        if target.id == bot_member.id:
            return False, "Cannot act on the bot itself."
        if target.id == guild.owner_id:
            return False, "Cannot act on the server owner."
        if target.top_role >= bot_member.top_role:
            return False, "Target role is equal to or higher than the bot's highest role."
        return True, ""

    @staticmethod
    def missing_bot_permissions(guild: discord.Guild, required: tuple[str, ...]) -> list[str]:
        """Return required guild permission names missing from the bot member."""
        bot_member = getattr(guild, "me", None)
        if bot_member is None:
            return list(required)
        perms = bot_member.guild_permissions
        return [name for name in required if not getattr(perms, name, False)]
