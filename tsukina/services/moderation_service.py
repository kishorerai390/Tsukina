"""Moderation service: permission/hierarchy validation and SQLite case/warning persistence."""

from __future__ import annotations

import logging
from typing import Any

import discord

from tsukina.core.errors import TsukinaError
from tsukina.database import Database

logger = logging.getLogger(__name__)

DEFAULT_REASON = "No reason provided."


class ModerationPermissionError(TsukinaError):
    """Raised when a moderator or the bot lacks required Discord permissions or hierarchy."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


def normalize_reason(reason: str | None) -> str:
    """Return a trimmed reason or a safe default."""
    if reason is None or not reason.strip():
        return DEFAULT_REASON
    return reason.strip()[:500]


def validate_moderator_permissions(moderator: discord.Member, *required_perms: str) -> None:
    """Ensure the moderator has all required Discord guild permissions."""
    perms = moderator.guild_permissions
    missing = [p for p in required_perms if not getattr(perms, p, False)]
    if missing:
        formatted = ", ".join(m.replace("_", " ").title() for m in missing)
        raise ModerationPermissionError(
            f"You lack the required Discord permission(s): `{formatted}`."
        )


def validate_bot_permissions(bot_member: discord.Member, *required_perms: str) -> None:
    """Ensure the bot has all required Discord guild permissions."""
    perms = bot_member.guild_permissions
    missing = [p for p in required_perms if not getattr(perms, p, False)]
    if missing:
        formatted = ", ".join(m.replace("_", " ").title() for m in missing)
        raise ModerationPermissionError(
            f"I lack the required Discord permission(s): `{formatted}`."
        )


def validate_target_hierarchy(
    guild: discord.Guild,
    moderator: discord.Member,
    bot_member: discord.Member,
    target: discord.Member,
) -> None:
    """Validate target safety and Discord role hierarchy for both moderator and bot."""
    if target.id == bot_member.id:
        raise ModerationPermissionError("I cannot moderate myself.")
    if target.id == moderator.id:
        raise ModerationPermissionError("You cannot moderate yourself.")
    if target.id == guild.owner_id:
        raise ModerationPermissionError("You cannot moderate the server owner.")

    if moderator.id != guild.owner_id and moderator.top_role <= target.top_role:
        raise ModerationPermissionError(
            "You cannot moderate a member with an equal or higher role than yours."
        )
    if bot_member.top_role <= target.top_role:
        raise ModerationPermissionError(
            "I cannot moderate a member with an equal or higher role than mine."
        )


def validate_role_hierarchy(
    guild: discord.Guild,
    moderator: discord.Member,
    bot_member: discord.Member,
    role: discord.Role,
) -> None:
    """Validate role assignment/removal hierarchy for both moderator and bot."""
    if role.is_default():
        raise ModerationPermissionError("Cannot assign or remove the @everyone role.")
    if role.managed:
        raise ModerationPermissionError("Cannot assign or remove a managed integration role.")

    if moderator.id != guild.owner_id and moderator.top_role <= role:
        raise ModerationPermissionError(
            "You cannot manage a role equal to or higher than your highest role."
        )
    if bot_member.top_role <= role:
        raise ModerationPermissionError(
            "I cannot manage a role equal to or higher than my highest role."
        )


class ModerationService:
    """Persistent SQLite storage for moderation cases, warnings, and audit logs."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_case(
        self,
        *,
        guild_id: int,
        target_id: int,
        moderator_id: int,
        action: str,
        reason: str | None = None,
        duration_seconds: int | None = None,
        active: bool = True,
    ) -> int:
        """Atomically allocate the next per-guild case_id and insert a moderation case."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        clean_reason = normalize_reason(reason)
        async with self.db._lock:
            cursor = await self.db.connection.execute(
                "SELECT COALESCE(MAX(case_id), 0) + 1 AS next_id FROM moderation_cases WHERE guild_id = ?",
                (guild_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            case_id = int(row["next_id"]) if row is not None else 1

            await self.db.connection.execute(
                """
                INSERT INTO moderation_cases
                    (guild_id, case_id, target_id, moderator_id, action, reason, duration_seconds, active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    case_id,
                    target_id,
                    moderator_id,
                    action,
                    clean_reason,
                    duration_seconds,
                    1 if active else 0,
                ),
            )
            await self.db.connection.execute(
                "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                (
                    guild_id,
                    moderator_id,
                    f"MOD_{action.upper()}",
                    f"case_id={case_id} target_id={target_id} reason={clean_reason}",
                ),
            )
            await self.db.connection.commit()

        return case_id

    async def create_warning(
        self,
        *,
        guild_id: int,
        target_id: int,
        moderator_id: int,
        reason: str | None = None,
    ) -> int:
        """Atomically create a moderation case, warning record, and audit log in one transaction."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        clean_reason = normalize_reason(reason)
        async with self.db._lock:
            try:
                cursor = await self.db.connection.execute(
                    "SELECT COALESCE(MAX(case_id), 0) + 1 AS next_id FROM moderation_cases WHERE guild_id = ?",
                    (guild_id,),
                )
                row = await cursor.fetchone()
                await cursor.close()
                case_id = int(row["next_id"]) if row is not None else 1

                await self.db.connection.execute(
                    """
                    INSERT INTO moderation_cases
                        (guild_id, case_id, target_id, moderator_id, action, reason, duration_seconds, active)
                    VALUES (?, ?, ?, ?, 'warn', ?, NULL, 1)
                    """,
                    (guild_id, case_id, target_id, moderator_id, clean_reason),
                )
                await self.db.connection.execute(
                    """
                    INSERT INTO moderation_warnings
                        (guild_id, case_id, target_id, moderator_id, reason, active)
                    VALUES (?, ?, ?, ?, ?, 1)
                    """,
                    (guild_id, case_id, target_id, moderator_id, clean_reason),
                )
                await self.db.connection.execute(
                    "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                    (
                        guild_id,
                        moderator_id,
                        "MOD_WARN",
                        f"case_id={case_id} target_id={target_id} reason={clean_reason}",
                    ),
                )
                await self.db.connection.commit()
            except Exception:
                await self.db.connection.rollback()
                raise

        return case_id

    async def get_warnings(
        self,
        guild_id: int,
        target_id: int,
        *,
        active_only: bool = True,
    ) -> list[Any]:
        """Fetch warnings for a target user in a guild."""
        if active_only:
            return await self.db.fetchall(
                """
                SELECT * FROM moderation_warnings
                WHERE guild_id = ? AND target_id = ? AND active = 1
                ORDER BY case_id DESC
                """,
                (guild_id, target_id),
            )
        return await self.db.fetchall(
            """
            SELECT * FROM moderation_warnings
            WHERE guild_id = ? AND target_id = ?
            ORDER BY case_id DESC
            """,
            (guild_id, target_id),
        )

    async def clear_warnings(
        self,
        guild_id: int,
        target_id: int,
        moderator_id: int,
    ) -> int:
        """Revoke all active warnings for a user while preserving history."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self.db._lock:
            cursor = await self.db.connection.execute(
                """
                UPDATE moderation_warnings
                SET active = 0, revoked_at = CURRENT_TIMESTAMP, revoked_by = ?
                WHERE guild_id = ? AND target_id = ? AND active = 1
                """,
                (moderator_id, guild_id, target_id),
            )
            revoked_count = cursor.rowcount
            await cursor.close()
            await self.db.connection.execute(
                "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                (
                    guild_id,
                    moderator_id,
                    "MOD_CLEARWARNINGS",
                    f"target_id={target_id} revoked={revoked_count}",
                ),
            )
            await self.db.connection.commit()

        return revoked_count

    async def get_modlogs(
        self,
        guild_id: int,
        target_id: int | None = None,
        *,
        limit: int = 15,
    ) -> list[Any]:
        """Fetch recent moderation cases for a guild or specific target."""
        if target_id is not None:
            return await self.db.fetchall(
                """
                SELECT * FROM moderation_cases
                WHERE guild_id = ? AND target_id = ?
                ORDER BY case_id DESC
                LIMIT ?
                """,
                (guild_id, target_id, limit),
            )
        return await self.db.fetchall(
            """
            SELECT * FROM moderation_cases
            WHERE guild_id = ?
            ORDER BY case_id DESC
            LIMIT ?
            """,
            (guild_id, limit),
        )

    async def get_case(self, guild_id: int, case_id: int) -> Any:
        """Fetch a single moderation case by guild_id and case_id."""
        return await self.db.fetchone(
            "SELECT * FROM moderation_cases WHERE guild_id = ? AND case_id = ?",
            (guild_id, case_id),
        )
