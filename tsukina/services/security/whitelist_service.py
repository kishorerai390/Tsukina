"""Guild-isolated whitelist management for trusted users, roles, bots, channels, and domains."""

from __future__ import annotations

import discord

from tsukina.repositories.security_repository import SecurityRepository, WhitelistEntry


class WhitelistService:
    """Checks and manages per-guild trusted entities."""

    def __init__(self, repo: SecurityRepository) -> None:
        self.repo = repo

    async def add(
        self,
        guild_id: int,
        target_type: str,
        target_id: str | int,
        *,
        added_by: int | None = None,
        reason: str = "",
    ) -> WhitelistEntry:
        return await self.repo.add_whitelist(
            guild_id,
            target_type,
            target_id,
            added_by=added_by,
            reason=reason,
        )

    async def remove(self, guild_id: int, target_type: str, target_id: str | int) -> bool:
        return await self.repo.remove_whitelist(guild_id, target_type, target_id)

    async def list_entries(self, guild_id: int, *, target_type: str | None = None) -> list[WhitelistEntry]:
        return await self.repo.list_whitelist(guild_id, target_type=target_type)

    async def is_domain_whitelisted(self, guild_id: int, domain: str) -> bool:
        return await self.repo.is_whitelisted(guild_id, "domain", domain.strip().lower())

    async def is_channel_whitelisted(self, guild_id: int, channel_id: int) -> bool:
        return await self.repo.is_whitelisted(guild_id, "channel", channel_id)

    async def is_member_trusted(self, member: discord.Member) -> bool:
        """Return True if the member is guild owner, directly whitelisted, or holds a whitelisted role."""
        guild = member.guild
        if guild.owner_id == member.id:
            return True
        target_type = "bot" if member.bot else "user"
        if await self.repo.is_whitelisted(guild.id, target_type, member.id):
            return True
        if member.bot and await self.repo.is_whitelisted(guild.id, "user", member.id):
            return True
        for role in getattr(member, "roles", ()):
            if await self.repo.is_whitelisted(guild.id, "role", role.id):
                return True
        return False
