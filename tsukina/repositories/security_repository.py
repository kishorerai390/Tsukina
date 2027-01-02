"""SQLite repository for security configs, whitelist, incidents, and threat indicators."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tsukina.database import Database

logger = logging.getLogger(__name__)

SECURITY_MODULES: tuple[str, ...] = (
    "antinuke",
    "antiraid",
    "antispam",
    "antilink",
    "antiscam",
    "antiphishing",
    "antibot",
    "antimention",
    "antiwebhook",
    "permguard",
    "verification",
    "lockdown",
    "antialt",
)

MODULE_LABELS: dict[str, str] = {
    "antinuke": "Anti-Nuke",
    "antiraid": "Anti-Raid",
    "antispam": "Anti-Spam",
    "antilink": "Anti-Link",
    "antiscam": "Anti-Scam",
    "antiphishing": "Anti-Phishing",
    "antibot": "Anti-Bot",
    "antimention": "Anti-Mass Mention",
    "antiwebhook": "Anti-Webhook",
    "permguard": "Permission Guard",
    "verification": "Member Verification",
    "lockdown": "Emergency Lockdown",
    "antialt": "Anti-Alt Detection",
}

WHITELIST_TYPES: frozenset[str] = frozenset({"user", "role", "bot", "channel", "domain"})
SEVERITY_LEVELS: frozenset[str] = frozenset({"low", "medium", "high", "critical"})

_MODULE_COLS: dict[str, str] = {mod: f"{mod}_enabled" for mod in SECURITY_MODULES}
_ALLOWED_CONFIG_FIELDS: frozenset[str] = frozenset(
    {
        "enabled",
        "alert_channel_id",
        "options_json",
        *_MODULE_COLS.values(),
    }
)


def normalize_module(raw: str) -> str:
    """Normalize and validate a security module identifier."""
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "anti_nuke": "antinuke",
        "anti_raid": "antiraid",
        "anti_spam": "antispam",
        "anti_link": "antilink",
        "anti_scam": "antiscam",
        "anti_phishing": "antiphishing",
        "anti_bot": "antibot",
        "anti_mention": "antimention",
        "anti_mass_mention": "antimention",
        "anti_webhook": "antiwebhook",
        "perm_guard": "permguard",
        "anti_alt": "antialt",
    }
    key = aliases.get(key, key)
    if key not in SECURITY_MODULES:
        valid = ", ".join(SECURITY_MODULES)
        raise ValueError(f"Invalid security module `{raw}`. Valid modules: {valid}")
    return key


@dataclass(frozen=True)
class SecurityConfig:
    """Per-guild security configuration snapshot."""

    guild_id: int
    enabled: bool = False
    alert_channel_id: int | None = None
    modules: tuple[tuple[str, bool], ...] = tuple((m, False) for m in SECURITY_MODULES)
    options: dict[str, Any] = field(default_factory=dict)

    def is_module_enabled(self, module: str) -> bool:
        if not self.enabled:
            return False
        for key, state in self.modules:
            if key == module:
                return state
        return False

    def get_module_flag(self, module: str) -> bool:
        for key, state in self.modules:
            if key == module:
                return state
        return False


@dataclass(frozen=True)
class WhitelistEntry:
    guild_id: int
    target_type: str
    target_id: str
    added_by: int | None
    reason: str
    created_at: str | None = None


@dataclass(frozen=True)
class SecurityIncident:
    id: int
    guild_id: int
    module: str
    severity: str
    actor_id: int | None
    target_id: int | None
    confidence: float
    action_taken: str
    details: dict[str, Any]
    created_at: str | None = None


@dataclass(frozen=True)
class ThreatIndicator:
    guild_id: int
    indicator_type: str
    value: str
    severity: str
    source: str
    enabled: bool
    created_at: str | None = None


class SecurityRepository:
    """Guild-isolated SQLite repository with bounded LRU cache and safe rollback."""

    def __init__(
        self,
        db: Database,
        *,
        cache_ttl: float = 5.0,
        max_cache_entries: int = 4096,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self._cache_ttl = cache_ttl
        self._max_cache_entries = max(1, max_cache_entries)
        self._now_fn = now_fn
        self._config_cache: OrderedDict[int, tuple[float, SecurityConfig]] = OrderedDict()
        # O(1) monotonic epoch guard stops stale in-flight reads from repopulating cache.
        self._config_cache_version = 0

    def _invalidate_cache(self, guild_id: int) -> None:
        self._config_cache_version += 1
        self._config_cache.pop(guild_id, None)

    async def _rollback_quietly(self) -> None:
        """Roll back the shared SQLite connection without releasing db._lock early."""
        if self.db.connection is None:
            return
        rollback_task = asyncio.create_task(self.db.connection.rollback())
        cancelled = False
        logged = False
        while not rollback_task.done():
            try:
                await asyncio.shield(rollback_task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception as exc:
                logger.warning("SQLite rollback failed during security cleanup: %s", exc)
                logged = True
                break
        if rollback_task.done() and not logged:
            if rollback_task.cancelled():
                logger.warning("SQLite rollback task was cancelled directly during security cleanup.")
            else:
                exc = rollback_task.exception()
                if exc is not None:
                    logger.warning("SQLite rollback failed during security cleanup: %s", exc)
        if cancelled:
            raise asyncio.CancelledError

    @staticmethod
    def _parse_json_dict(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}

    # ------------------------------------------------------------------
    # Config CRUD
    # ------------------------------------------------------------------

    async def get_config(self, guild_id: int) -> SecurityConfig:
        now = self._now_fn()
        cached = self._config_cache.get(guild_id)
        if cached is not None:
            cached_at, cfg = cached
            if (now - cached_at) < self._cache_ttl:
                self._config_cache.move_to_end(guild_id)
                return cfg
            self._config_cache.pop(guild_id, None)

        version_before = self._config_cache_version
        row = await self.db.fetchone(
            "SELECT * FROM security_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            cfg = SecurityConfig(guild_id=guild_id)
        else:
            cfg = SecurityConfig(
                guild_id=int(row["guild_id"]),
                enabled=bool(row["enabled"]),
                alert_channel_id=int(row["alert_channel_id"]) if row["alert_channel_id"] is not None else None,
                modules=tuple((mod, bool(row[_MODULE_COLS[mod]])) for mod in SECURITY_MODULES),
                options=self._parse_json_dict(row["options_json"]),
            )

        if self._config_cache_version == version_before:
            self._config_cache[guild_id] = (self._now_fn(), cfg)
            self._config_cache.move_to_end(guild_id)
            while len(self._config_cache) > self._max_cache_entries:
                self._config_cache.popitem(last=False)
        return cfg

    async def update_config(self, guild_id: int, **fields: Any) -> SecurityConfig:
        if not fields:
            return await self.get_config(guild_id)
        invalid = sorted(set(fields.keys()) - _ALLOWED_CONFIG_FIELDS)
        if invalid:
            raise ValueError(f"Invalid security config field(s): {', '.join(invalid)}.")
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        cols = list(fields.keys())
        vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols)

        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    f"""
                    INSERT INTO security_configs (guild_id, {col_list})
                    VALUES (?, {placeholders})
                    ON CONFLICT(guild_id) DO UPDATE SET
                        {updates},
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (guild_id, *vals),
                )
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

        self._invalidate_cache(guild_id)
        return await self.get_config(guild_id)

    async def set_enabled(self, guild_id: int, enabled: bool) -> SecurityConfig:
        return await self.update_config(guild_id, enabled=enabled)

    async def set_module_enabled(self, guild_id: int, module: str, enabled: bool) -> SecurityConfig:
        norm = normalize_module(module)
        return await self.update_config(guild_id, **{_MODULE_COLS[norm]: enabled})

    async def toggle_module(self, guild_id: int, module: str) -> tuple[bool, SecurityConfig]:
        norm = normalize_module(module)
        cfg = await self.get_config(guild_id)
        new_state = not cfg.get_module_flag(norm)
        updated = await self.set_module_enabled(guild_id, norm, new_state)
        return new_state, updated

    async def reset_config(self, guild_id: int) -> None:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    "DELETE FROM security_configs WHERE guild_id = ?",
                    (guild_id,),
                )
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
        self._invalidate_cache(guild_id)

    # ------------------------------------------------------------------
    # Whitelist CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_whitelist_type(target_type: str) -> str:
        norm = target_type.strip().lower()
        if norm not in WHITELIST_TYPES:
            valid = ", ".join(sorted(WHITELIST_TYPES))
            raise ValueError(f"Invalid whitelist target type `{target_type}`. Valid: {valid}")
        return norm

    @classmethod
    def _normalize_whitelist_target(cls, target_type: str, target_id: str | int) -> tuple[str, str]:
        norm_type = cls._validate_whitelist_type(target_type)
        raw_id = str(target_id).strip().lower()
        if not raw_id:
            raise ValueError("Whitelist target_id cannot be empty.")
        if norm_type == "domain":
            norm_id = raw_id.strip(".")
            if not norm_id or len(norm_id) > 253 or not re.fullmatch(r"[a-z0-9.-]+", norm_id):
                raise ValueError(f"Invalid domain `{target_id}`.")
            if ".." in norm_id:
                raise ValueError(f"Invalid domain `{target_id}`.")
            return norm_type, norm_id
        if not raw_id.isdigit() or int(raw_id) <= 0:
            raise ValueError(f"Invalid `{norm_type}` ID `{target_id}`. Expected a positive integer ID.")
        return norm_type, raw_id

    async def add_whitelist(
        self,
        guild_id: int,
        target_type: str,
        target_id: str | int,
        *,
        added_by: int | None = None,
        reason: str = "",
    ) -> WhitelistEntry:
        norm_type, norm_id = self._normalize_whitelist_target(target_type, target_id)
        clean_reason = reason.strip()[:300]
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    INSERT INTO security_whitelist (guild_id, target_type, target_id, added_by, reason)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, target_type, target_id) DO UPDATE SET
                        added_by = excluded.added_by,
                        reason = excluded.reason
                    """,
                    (guild_id, norm_type, norm_id, added_by, clean_reason),
                )
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

        return WhitelistEntry(
            guild_id=guild_id,
            target_type=norm_type,
            target_id=norm_id,
            added_by=added_by,
            reason=clean_reason,
        )

    async def remove_whitelist(
        self,
        guild_id: int,
        target_type: str,
        target_id: str | int,
    ) -> bool:
        norm_type, norm_id = self._normalize_whitelist_target(target_type, target_id)
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    DELETE FROM security_whitelist
                    WHERE guild_id = ? AND target_type = ? AND target_id = ?
                    """,
                    (guild_id, norm_type, norm_id),
                )
                removed = cur.rowcount > 0
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
        return removed

    async def is_whitelisted(
        self,
        guild_id: int,
        target_type: str,
        target_id: str | int,
    ) -> bool:
        norm_type, norm_id = self._normalize_whitelist_target(target_type, target_id)
        row = await self.db.fetchone(
            """
            SELECT 1 FROM security_whitelist
            WHERE guild_id = ? AND target_type = ? AND target_id = ?
            """,
            (guild_id, norm_type, norm_id),
        )
        return row is not None

    async def list_whitelist(
        self,
        guild_id: int,
        *,
        target_type: str | None = None,
    ) -> list[WhitelistEntry]:
        if target_type is not None:
            norm_type = self._validate_whitelist_type(target_type)
            rows = await self.db.fetchall(
                """
                SELECT * FROM security_whitelist
                WHERE guild_id = ? AND target_type = ?
                ORDER BY target_type, target_id
                """,
                (guild_id, norm_type),
            )
        else:
            rows = await self.db.fetchall(
                """
                SELECT * FROM security_whitelist
                WHERE guild_id = ?
                ORDER BY target_type, target_id
                """,
                (guild_id,),
            )
        return [
            WhitelistEntry(
                guild_id=int(r["guild_id"]),
                target_type=str(r["target_type"]),
                target_id=str(r["target_id"]),
                added_by=int(r["added_by"]) if r["added_by"] is not None else None,
                reason=str(r["reason"] or ""),
                created_at=str(r["created_at"]) if r["created_at"] is not None else None,
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Incident CRUD
    # ------------------------------------------------------------------

    async def create_incident(
        self,
        guild_id: int,
        *,
        module: str,
        severity: str,
        actor_id: int | None = None,
        target_id: int | None = None,
        confidence: float = 0.0,
        action_taken: str = "log",
        details: dict[str, Any] | None = None,
    ) -> SecurityIncident:
        norm_mod = normalize_module(module)
        norm_sev = severity.strip().lower()
        if norm_sev not in SEVERITY_LEVELS:
            raise ValueError(f"Invalid severity `{severity}`. Valid: {', '.join(sorted(SEVERITY_LEVELS))}")
        raw_conf = float(confidence)
        clamped_conf = max(0.0, min(1.0, raw_conf)) if math.isfinite(raw_conf) else 0.0
        details_payload = json.dumps(details or {}, separators=(",", ":"), sort_keys=True)
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    INSERT INTO security_incidents (
                        guild_id, module, severity, actor_id, target_id,
                        confidence, action_taken, details_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        guild_id,
                        norm_mod,
                        norm_sev,
                        actor_id,
                        target_id,
                        clamped_conf,
                        action_taken[:64],
                        details_payload,
                    ),
                )
                incident_id = int(cur.lastrowid or 0)
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

        return SecurityIncident(
            id=incident_id,
            guild_id=guild_id,
            module=norm_mod,
            severity=norm_sev,
            actor_id=actor_id,
            target_id=target_id,
            confidence=clamped_conf,
            action_taken=action_taken[:64],
            details=dict(details or {}),
        )

    async def list_incidents(self, guild_id: int, *, limit: int = 20) -> list[SecurityIncident]:
        safe_limit = max(1, min(100, int(limit)))
        rows = await self.db.fetchall(
            """
            SELECT * FROM security_incidents
            WHERE guild_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (guild_id, safe_limit),
        )
        return [
            SecurityIncident(
                id=int(r["id"]),
                guild_id=int(r["guild_id"]),
                module=str(r["module"]),
                severity=str(r["severity"]),
                actor_id=int(r["actor_id"]) if r["actor_id"] is not None else None,
                target_id=int(r["target_id"]) if r["target_id"] is not None else None,
                confidence=float(r["confidence"]),
                action_taken=str(r["action_taken"]),
                details=self._parse_json_dict(r["details_json"]),
                created_at=str(r["created_at"]) if r["created_at"] is not None else None,
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Threat Indicator CRUD
    # ------------------------------------------------------------------

    async def add_indicator(
        self,
        guild_id: int,
        indicator_type: str,
        value: str,
        *,
        severity: str = "high",
        source: str = "manual",
    ) -> ThreatIndicator:
        norm_type = indicator_type.strip().lower()
        norm_val = value.strip().lower()
        norm_sev = severity.strip().lower()
        if guild_id < 0:
            raise ValueError("Indicator guild_id must be >= 0 (0 for global indicators).")
        if not norm_type or not norm_val:
            raise ValueError("Indicator type and value cannot be empty.")
        if norm_sev not in SEVERITY_LEVELS:
            raise ValueError(f"Invalid severity `{severity}`.")
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    INSERT INTO security_threat_indicators (
                        guild_id, indicator_type, value, severity, source, enabled
                    )
                    VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(guild_id, indicator_type, value) DO UPDATE SET
                        severity = excluded.severity,
                        source = excluded.source,
                        enabled = 1
                    """,
                    (guild_id, norm_type, norm_val, norm_sev, source[:64]),
                )
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

        return ThreatIndicator(
            guild_id=guild_id,
            indicator_type=norm_type,
            value=norm_val,
            severity=norm_sev,
            source=source[:64],
            enabled=True,
        )

    async def list_indicators(self, guild_id: int, *, indicator_type: str | None = None) -> list[ThreatIndicator]:
        if indicator_type is not None:
            rows = await self.db.fetchall(
                """
                SELECT * FROM security_threat_indicators
                WHERE (guild_id = ? OR guild_id = 0) AND indicator_type = ? AND enabled = 1
                ORDER BY guild_id DESC, value ASC
                """,
                (guild_id, indicator_type.strip().lower()),
            )
        else:
            rows = await self.db.fetchall(
                """
                SELECT * FROM security_threat_indicators
                WHERE (guild_id = ? OR guild_id = 0) AND enabled = 1
                ORDER BY guild_id DESC, indicator_type ASC, value ASC
                """,
                (guild_id,),
            )
        return [
            ThreatIndicator(
                guild_id=int(r["guild_id"]),
                indicator_type=str(r["indicator_type"]),
                value=str(r["value"]),
                severity=str(r["severity"]),
                source=str(r["source"]),
                enabled=bool(r["enabled"]),
                created_at=str(r["created_at"]) if r["created_at"] is not None else None,
            )
            for r in rows
        ]
