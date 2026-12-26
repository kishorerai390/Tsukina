"""Configurable punishment rules, violation registry, and persistent enforcement engine."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import timedelta

import aiosqlite
import discord

from tsukina.database import Database
from tsukina.services.moderation_service import (
    ModerationPermissionError,
    ModerationService,
    normalize_reason,
    validate_bot_permissions,
)
from tsukina.ui.embeds import punishment_dm_embed
from tsukina.utils.time import MAX_TIMEOUT_SECONDS, format_duration

logger = logging.getLogger(__name__)

PUNISHMENT_TYPES: tuple[str, ...] = (
    "warn",
    "timeout",
    "kick",
    "ban",
    "softban",
)

_PUNISHMENT_PERMS: dict[str, tuple[str, ...]] = {
    "warn": (),
    "timeout": ("moderate_members",),
    "kick": ("kick_members",),
    "ban": ("ban_members",),
    "softban": ("ban_members",),
}

_VIOLATION_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


@dataclass(frozen=True)
class ViolationDefinition:
    """Contract describing a registered moderation violation."""

    id: str
    display_name: str
    allowed_punishments: tuple[str, ...] = PUNISHMENT_TYPES
    requires_duration_for_timeout: bool = True


class ViolationRegistry:
    """Centralized, validated registry of moderation violation definitions."""

    def __init__(self) -> None:
        self._definitions: dict[str, ViolationDefinition] = {}

    def register(self, definition: ViolationDefinition) -> None:
        vid = definition.id.strip().lower()
        if not _VIOLATION_ID_RE.match(vid):
            raise ValueError(
                f"Invalid violation identifier '{definition.id}'. "
                "Must be 2-32 lowercase alphanumeric/underscore characters starting with a letter."
            )
        if vid in self._definitions:
            raise ValueError(f"Duplicate violation identifier '{vid}'.")
        if not definition.allowed_punishments:
            raise ValueError(f"Violation '{vid}' must allow at least one punishment type.")
        for p in definition.allowed_punishments:
            if p not in PUNISHMENT_TYPES:
                raise ValueError(f"Unsupported punishment type '{p}' in violation '{vid}'.")

        self._definitions[vid] = ViolationDefinition(
            id=vid,
            display_name=definition.display_name.strip() or vid,
            allowed_punishments=tuple(definition.allowed_punishments),
            requires_duration_for_timeout=definition.requires_duration_for_timeout,
        )

    def get(self, violation_id: str) -> ViolationDefinition:
        vid = violation_id.strip().lower()
        if vid not in self._definitions:
            valid = ", ".join(sorted(self._definitions))
            raise ValueError(f"Unknown violation type '{violation_id}'. Valid: {valid}.")
        return self._definitions[vid]

    def all(self) -> list[ViolationDefinition]:
        return [self._definitions[k] for k in sorted(self._definitions)]

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))


def create_default_violation_registry() -> ViolationRegistry:
    """Create the default violation registry for Tsukina."""
    reg = ViolationRegistry()
    for vid, name in (
        ("spam", "Spam"),
        ("links", "Disallowed Links"),
        ("caps", "Excessive Caps"),
        ("mentions", "Mass Mentions"),
        ("profanity", "Profanity"),
        ("warning_threshold", "Warning Threshold"),
    ):
        reg.register(ViolationDefinition(id=vid, display_name=name))
    return reg


DEFAULT_VIOLATION_REGISTRY = create_default_violation_registry()
VIOLATION_TYPES: tuple[str, ...] = DEFAULT_VIOLATION_REGISTRY.ids()


def build_message_event_id(
    guild_id: int,
    channel_id: int,
    message_id: int,
    violation_type: str,
) -> str:
    """Build a deterministic event ID for message-based violations."""
    return f"msg:{guild_id}:{channel_id}:{message_id}:{violation_type.strip().lower()}"


def build_event_id(
    guild_id: int,
    target_id: int,
    violation_type: str,
    source_event_id: str | int,
) -> str:
    """Build a deterministic event ID for non-message violations."""
    return f"evt:{guild_id}:{target_id}:{violation_type.strip().lower()}:{source_event_id}"


@dataclass(frozen=True)
class PunishmentConfig:
    """Per-guild punishment configuration for a violation type."""

    guild_id: int
    violation_type: str
    punishment_type: str
    duration_seconds: int | None
    updated_by: int
    trigger_count: int = 1
    updated_at: str | None = None


@dataclass(frozen=True)
class PunishmentResult:
    """Outcome of an automatic punishment enforcement attempt."""

    executed: bool
    punishment_type: str | None = None
    case_id: int | None = None
    dm_sent: bool = False
    error: str | None = None


class PunishmentService:
    """Manages punishment configurations and executes persistent, deduplicated enforcement."""

    def __init__(
        self,
        db: Database,
        mod_service: ModerationService | None = None,
        registry: ViolationRegistry | None = None,
    ) -> None:
        self.db = db
        self.mod_service = mod_service or ModerationService(db)
        self.registry = registry or DEFAULT_VIOLATION_REGISTRY

    def validate_config_inputs(
        self,
        violation_type: str,
        punishment_type: str,
        duration_seconds: int | None = None,
        trigger_count: int = 1,
    ) -> tuple[str, str, int | None, int]:
        vdef = self.registry.get(violation_type)
        p = punishment_type.strip().lower()
        if p not in PUNISHMENT_TYPES:
            raise ValueError(
                f"Invalid punishment type '{punishment_type}'. Valid: {', '.join(PUNISHMENT_TYPES)}."
            )
        if p not in vdef.allowed_punishments:
            raise ValueError(
                f"Punishment '{p}' is not allowed for violation '{vdef.id}'. "
                f"Allowed: {', '.join(vdef.allowed_punishments)}."
            )
        if trigger_count < 1 or trigger_count > 100:
            raise ValueError("Trigger count must be between 1 and 100.")
        if p == "timeout":
            if vdef.requires_duration_for_timeout and (duration_seconds is None or duration_seconds <= 0):
                raise ValueError("Timeout punishment requires a positive duration.")
            if duration_seconds is not None and duration_seconds > MAX_TIMEOUT_SECONDS:
                raise ValueError(
                    f"Timeout duration cannot exceed {format_duration(MAX_TIMEOUT_SECONDS)}."
                )
        else:
            duration_seconds = None
        return vdef.id, p, duration_seconds, trigger_count

    async def set_config(
        self,
        *,
        guild_id: int,
        violation_type: str,
        punishment_type: str,
        updated_by: int,
        duration_seconds: int | None = None,
        trigger_count: int = 1,
    ) -> PunishmentConfig:
        v, p, dur, trig = self.validate_config_inputs(
            violation_type, punishment_type, duration_seconds, trigger_count
        )
        await self.db.execute(
            """
            INSERT INTO punishment_configs
                (guild_id, violation_type, punishment_type, duration_seconds, trigger_count, updated_by)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, violation_type) DO UPDATE SET
                punishment_type = excluded.punishment_type,
                duration_seconds = excluded.duration_seconds,
                trigger_count = excluded.trigger_count,
                updated_by = excluded.updated_by,
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, v, p, dur, trig, updated_by),
        )
        await self.db.log_audit(
            guild_id=guild_id,
            actor_id=updated_by,
            action="PUNISHMENT_CONFIG_SET",
            details=f"violation={v} punishment={p} duration={dur} trigger_count={trig}",
        )
        return PunishmentConfig(
            guild_id=guild_id,
            violation_type=v,
            punishment_type=p,
            duration_seconds=dur,
            updated_by=updated_by,
            trigger_count=trig,
        )

    async def set_all_configs(
        self,
        *,
        guild_id: int,
        punishment_type: str,
        updated_by: int,
        duration_seconds: int | None = None,
        trigger_count: int = 1,
    ) -> list[PunishmentConfig]:
        """Atomically apply a punishment configuration to all registered violations for a guild."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        definitions = self.registry.all()
        validated = [
            self.validate_config_inputs(vdef.id, punishment_type, duration_seconds, trigger_count)
            for vdef in definitions
        ]

        async with self.db._lock:
            try:
                for v, p, dur, trig in validated:
                    await self.db.connection.execute(
                        """
                        INSERT INTO punishment_configs
                            (guild_id, violation_type, punishment_type, duration_seconds, trigger_count, updated_by)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(guild_id, violation_type) DO UPDATE SET
                            punishment_type = excluded.punishment_type,
                            duration_seconds = excluded.duration_seconds,
                            trigger_count = excluded.trigger_count,
                            updated_by = excluded.updated_by,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (guild_id, v, p, dur, trig, updated_by),
                    )
                await self.db.connection.execute(
                    "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                    (
                        guild_id,
                        updated_by,
                        "PUNISHMENT_CONFIG_SET_ALL",
                        f"count={len(validated)} punishment={punishment_type} duration={duration_seconds} trigger_count={trigger_count}",
                    ),
                )
                await self.db.connection.commit()
            except Exception:
                await self.db.connection.rollback()
                raise

        return [
            PunishmentConfig(
                guild_id=guild_id,
                violation_type=v,
                punishment_type=p,
                duration_seconds=dur,
                updated_by=updated_by,
                trigger_count=trig,
            )
            for v, p, dur, trig in validated
        ]

    async def get_config(self, guild_id: int, violation_type: str) -> PunishmentConfig | None:
        vdef = self.registry.get(violation_type)
        row = await self.db.fetchone(
            "SELECT * FROM punishment_configs WHERE guild_id = ? AND violation_type = ?",
            (guild_id, vdef.id),
        )
        if row is None:
            return None
        return PunishmentConfig(
            guild_id=int(row["guild_id"]),
            violation_type=str(row["violation_type"]),
            punishment_type=str(row["punishment_type"]),
            duration_seconds=row["duration_seconds"],
            updated_by=int(row["updated_by"]),
            trigger_count=int(row["trigger_count"]) if "trigger_count" in row.keys() else 1,
            updated_at=str(row["updated_at"]) if row["updated_at"] is not None else None,
        )

    async def list_configs(self, guild_id: int) -> list[PunishmentConfig]:
        rows = await self.db.fetchall(
            "SELECT * FROM punishment_configs WHERE guild_id = ? ORDER BY violation_type ASC",
            (guild_id,),
        )
        return [
            PunishmentConfig(
                guild_id=int(r["guild_id"]),
                violation_type=str(r["violation_type"]),
                punishment_type=str(r["punishment_type"]),
                duration_seconds=r["duration_seconds"],
                updated_by=int(r["updated_by"]),
                trigger_count=int(r["trigger_count"]) if "trigger_count" in r.keys() else 1,
                updated_at=str(r["updated_at"]) if r["updated_at"] is not None else None,
            )
            for r in rows
        ]

    async def reset_config(self, guild_id: int, violation_type: str, *, actor_id: int) -> bool:
        vdef = self.registry.get(violation_type)
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            cursor = await self.db.connection.execute(
                "DELETE FROM punishment_configs WHERE guild_id = ? AND violation_type = ?",
                (guild_id, vdef.id),
            )
            deleted = cursor.rowcount > 0
            await cursor.close()
            if deleted:
                await self.db.connection.execute(
                    "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                    (guild_id, actor_id, "PUNISHMENT_CONFIG_RESET", f"violation={vdef.id}"),
                )
            await self.db.connection.commit()
        return deleted

    async def _claim_event(
        self,
        guild_id: int,
        event_id: str,
        violation_type: str,
        *,
        lease_seconds: int = 30,
    ) -> bool:
        """Atomically claim an event for processing; returns False if already succeeded or active."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        lease_expr = f"+{int(lease_seconds)} seconds"
        async with self.db._lock:
            try:
                await self.db.connection.execute(
                    """
                    INSERT INTO enforcement_events
                        (guild_id, event_id, violation_type, status, lease_expires_at)
                    VALUES (?, ?, ?, 'PENDING', datetime('now', ?))
                    """,
                    (guild_id, event_id, violation_type, lease_expr),
                )
                await self.db.connection.commit()
                return True
            except aiosqlite.IntegrityError:
                cursor = await self.db.connection.execute(
                    """
                    UPDATE enforcement_events
                    SET status = 'PENDING',
                        lease_expires_at = datetime('now', ?),
                        error = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ?
                      AND event_id = ?
                      AND (
                          status = 'FAILED'
                          OR (status = 'PENDING' AND lease_expires_at <= datetime('now'))
                      )
                    """,
                    (lease_expr, guild_id, event_id),
                )
                claimed = cursor.rowcount > 0
                await cursor.close()
                await self.db.connection.commit()
                return claimed

    async def _complete_event(
        self,
        guild_id: int,
        event_id: str,
        *,
        status: str,
        case_id: int | None = None,
        error: str | None = None,
    ) -> None:
        await self.db.execute(
            """
            UPDATE enforcement_events
            SET status = ?, case_id = ?, error = ?, updated_at = CURRENT_TIMESTAMP
            WHERE guild_id = ? AND event_id = ?
            """,
            (status, case_id, error, guild_id, event_id),
        )

    async def cleanup_expired_events(self, *, retention_hours: int = 24) -> int:
        """Delete completed/failed enforcement events older than `retention_hours`."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        cutoff = f"-{int(retention_hours)} hours"
        async with self.db._lock:
            cursor = await self.db.connection.execute(
                """
                DELETE FROM enforcement_events
                WHERE status IN ('SUCCEEDED', 'FAILED')
                  AND updated_at <= datetime('now', ?)
                """,
                (cutoff,),
            )
            deleted = cursor.rowcount
            await cursor.close()
            await self.db.connection.commit()
        return deleted

    async def _increment_and_check_trigger(
        self,
        guild_id: int,
        user_id: int,
        violation_type: str,
        trigger_count: int,
        *,
        window_hours: int = 24,
    ) -> tuple[int, bool]:
        """Increment per-(guild, user, violation) counter; reset to 0 when trigger_count is reached."""
        if trigger_count <= 1:
            return 1, True
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        cutoff = f"-{int(window_hours)} hours"
        async with self.db._lock:
            row = await (
                await self.db.connection.execute(
                    """
                    SELECT count, window_started_at <= datetime('now', ?) AS expired
                    FROM violation_counters
                    WHERE guild_id = ? AND user_id = ? AND violation_type = ?
                    """,
                    (cutoff, guild_id, user_id, violation_type),
                )
            ).fetchone()

            if row is None or row["expired"]:
                new_count = 1
                await self.db.connection.execute(
                    """
                    INSERT INTO violation_counters (guild_id, user_id, violation_type, count, window_started_at)
                    VALUES (?, ?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(guild_id, user_id, violation_type) DO UPDATE SET
                        count = 1,
                        window_started_at = CURRENT_TIMESTAMP
                    """,
                    (guild_id, user_id, violation_type),
                )
            else:
                new_count = int(row["count"]) + 1
                await self.db.connection.execute(
                    """
                    UPDATE violation_counters SET count = ?
                    WHERE guild_id = ? AND user_id = ? AND violation_type = ?
                    """,
                    (new_count, guild_id, user_id, violation_type),
                )

            reached = new_count >= trigger_count
            if reached:
                await self.db.connection.execute(
                    """
                    UPDATE violation_counters SET count = 0, window_started_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ? AND user_id = ? AND violation_type = ?
                    """,
                    (guild_id, user_id, violation_type),
                )
            await self.db.connection.commit()
        return new_count, reached

    async def enforce_punishment(
        self,
        guild: discord.Guild,
        target: discord.Member,
        violation_type: str,
        reason: str,
        *,
        event_id: str | None = None,
    ) -> PunishmentResult:
        """Automatically enforce the configured punishment for a violation."""
        try:
            vdef = self.registry.get(violation_type)
        except ValueError as exc:
            return PunishmentResult(executed=False, error=str(exc))

        config = await self.get_config(guild.id, vdef.id)
        if config is None:
            return PunishmentResult(
                executed=False,
                error=f"No punishment configured for '{vdef.id}'.",
            )

        if event_id is not None:
            claimed = await self._claim_event(guild.id, event_id, vdef.id)
            if not claimed:
                return PunishmentResult(executed=False, error="Duplicate or in-flight event skipped.")

        async def _fail(msg: str) -> PunishmentResult:
            if event_id is not None:
                await self._complete_event(guild.id, event_id, status="FAILED", error=msg)
            return PunishmentResult(
                executed=False,
                punishment_type=config.punishment_type,
                error=msg,
            )

        bot_member = guild.me
        if target.id == bot_member.id or target.id == guild.owner_id:
            return await _fail("Cannot enforce punishment against the bot or server owner.")

        if config.punishment_type != "warn" and bot_member.top_role <= target.top_role:
            return await _fail("Bot role hierarchy is too low to punish this member.")

        required_perms = _PUNISHMENT_PERMS[config.punishment_type]
        try:
            if required_perms:
                validate_bot_permissions(bot_member, *required_perms)
        except ModerationPermissionError as exc:
            return await _fail(str(exc))

        count, reached = await self._increment_and_check_trigger(
            guild.id, target.id, vdef.id, config.trigger_count
        )
        if not reached:
            if event_id is not None:
                await self._complete_event(guild.id, event_id, status="SUCCEEDED")
            return PunishmentResult(
                executed=False,
                punishment_type=config.punishment_type,
                error=f"Violation recorded ({count}/{config.trigger_count}); threshold not reached.",
            )

        clean_reason = normalize_reason(reason)
        audit_reason = f"[AutoMod:{config.violation_type}] {clean_reason}"

        try:
            if config.punishment_type == "warn":
                case_id = await self.mod_service.create_warning(
                    guild_id=guild.id,
                    target_id=target.id,
                    moderator_id=bot_member.id,
                    reason=audit_reason,
                )
            elif config.punishment_type == "timeout":
                seconds = config.duration_seconds or 0
                await target.timeout(timedelta(seconds=seconds), reason=audit_reason)
                case_id = await self.mod_service.create_case(
                    guild_id=guild.id,
                    target_id=target.id,
                    moderator_id=bot_member.id,
                    action="timeout",
                    reason=audit_reason,
                    duration_seconds=seconds,
                )
            elif config.punishment_type == "kick":
                await target.kick(reason=audit_reason)
                case_id = await self.mod_service.create_case(
                    guild_id=guild.id,
                    target_id=target.id,
                    moderator_id=bot_member.id,
                    action="kick",
                    reason=audit_reason,
                )
            elif config.punishment_type == "ban":
                await target.ban(reason=audit_reason)
                case_id = await self.mod_service.create_case(
                    guild_id=guild.id,
                    target_id=target.id,
                    moderator_id=bot_member.id,
                    action="ban",
                    reason=audit_reason,
                )
            elif config.punishment_type == "softban":
                await target.ban(reason=audit_reason, delete_message_seconds=86400)
                await guild.unban(discord.Object(id=target.id), reason=f"{audit_reason} (softban unban)")
                case_id = await self.mod_service.create_case(
                    guild_id=guild.id,
                    target_id=target.id,
                    moderator_id=bot_member.id,
                    action="softban",
                    reason=audit_reason,
                )
            else:
                return await _fail("Unsupported punishment type.")
        except asyncio.TimeoutError:
            msg = "Discord API request timed out; outcome is UNKNOWN."
            logger.warning(
                "Auto-punishment %s timed out for user %s in guild %s",
                config.punishment_type,
                target.id,
                guild.id,
            )
            if event_id is not None:
                await self._complete_event(guild.id, event_id, status="UNKNOWN", error=msg)
            return PunishmentResult(
                executed=False,
                punishment_type=config.punishment_type,
                error=msg,
            )
        except discord.HTTPException as exc:
            logger.warning(
                "Auto-punishment %s failed for user %s in guild %s: %s",
                config.punishment_type,
                target.id,
                guild.id,
                exc,
            )
            return await _fail(f"Discord API error: {exc}")

        if event_id is not None:
            await self._complete_event(guild.id, event_id, status="SUCCEEDED", case_id=case_id)

        dm_sent = False
        dur_secs = config.duration_seconds if config.punishment_type == "timeout" else None
        dm_embed = punishment_dm_embed(
            punishment_type=config.punishment_type,
            server_name=guild.name,
            violation_display=vdef.display_name,
            reason=clean_reason,
            case_id=case_id,
            duration_seconds=dur_secs,
            duration_formatted=format_duration(dur_secs) if dur_secs else None,
        )
        try:
            await target.send(embed=dm_embed)
            dm_sent = True
            logger.info(
                "Punishment DM delivered (guild=%s user=%s case=%s action=%s)",
                guild.id,
                target.id,
                case_id,
                config.punishment_type,
            )
        except discord.HTTPException as exc:
            dm_sent = False
            logger.warning(
                "Punishment DM failed (guild=%s user=%s case=%s): %s",
                guild.id,
                target.id,
                case_id,
                exc,
            )

        return PunishmentResult(
            executed=True,
            punishment_type=config.punishment_type,
            case_id=case_id,
            dm_sent=dm_sent,
        )
