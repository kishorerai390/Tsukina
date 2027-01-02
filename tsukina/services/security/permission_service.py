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

ACTION_REQUIRED_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "warn": (),
    "timeout": ("moderate_members",),
    "kick": ("kick_members",),
    "ban": ("ban_members",),
}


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
        """Verify guild match, bot outranks target, and target is not the bot or guild owner."""
        target_guild = getattr(target, "guild", None)
        if target_guild is not None and getattr(target_guild, "id", None) != guild.id:
            return False, "Target member does not belong to this guild."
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
        if getattr(perms, "administrator", False):
            return []
        return [name for name in required if not getattr(perms, name, False)]

    @classmethod
    def can_bot_execute_action(
        cls,
        guild: discord.Guild,
        target: discord.Member,
        action: str,
    ) -> tuple[bool, str]:
        """Verify both role hierarchy and required guild permissions for an enforcement action."""
        norm = action.strip().lower()
        if norm not in ACTION_REQUIRED_PERMISSIONS:
            return False, f"Unsupported enforcement action `{action}`."
        allowed, reason = cls.can_bot_act_on_member(guild, target)
        if not allowed:
            return False, reason
        required = ACTION_REQUIRED_PERMISSIONS[norm]
        if required:
            missing = cls.missing_bot_permissions(guild, required)
            if missing:
                return False, f"Bot is missing required permission(s): {', '.join(missing)}."
        return True, ""
