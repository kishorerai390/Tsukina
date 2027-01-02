"""Server event logging service: config persistence, LRU cache, dedup, and safe embed dispatch."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import discord

from tsukina.database import Database

logger = logging.getLogger(__name__)

LOG_CATEGORIES: tuple[str, ...] = (
    "message_edit",
    "message_delete",
    "member_join",
    "member_leave",
    "member_ban",
    "role",
    "channel",
    "voice",
    "moderation",
)

CATEGORY_LABELS: dict[str, str] = {
    "message_edit": "Message Edits",
    "message_delete": "Message Deletions",
    "member_join": "Member Joins",
    "member_leave": "Member Leaves",
    "member_ban": "Member Bans / Unbans",
    "role": "Role Changes",
    "channel": "Channel Changes",
    "voice": "Voice State Changes",
    "moderation": "Moderation Actions",
}

_CATEGORY_CHANNEL_COLS: dict[str, str] = {cat: f"{cat}_channel_id" for cat in LOG_CATEGORIES}
_CATEGORY_TOGGLE_COLS: dict[str, str] = {cat: f"log_{cat}" for cat in LOG_CATEGORIES}

_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "enabled",
        "default_channel_id",
        *_CATEGORY_CHANNEL_COLS.values(),
        *_CATEGORY_TOGGLE_COLS.values(),
    }
)


def normalize_category(raw: str, *, allow_default: bool = False) -> str:
    """Normalize and validate a logging category key."""
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if allow_default and key in {"default", "all"}:
        return "default"
    if key not in LOG_CATEGORIES:
        valid = ", ".join((("default",) if allow_default else ()) + LOG_CATEGORIES)
        raise ValueError(f"Invalid logging category `{raw}`. Valid categories: {valid}")
    return key


@dataclass(frozen=True)
class LoggingConfig:
    """Per-guild server logging configuration."""

    guild_id: int
    enabled: bool = False
    default_channel_id: int | None = None
    category_channels: tuple[tuple[str, int | None], ...] = tuple((c, None) for c in LOG_CATEGORIES)
    category_toggles: tuple[tuple[str, bool], ...] = tuple((c, True) for c in LOG_CATEGORIES)

    def is_category_enabled(self, category: str) -> bool:
        if not self.enabled:
            return False
        for key, state in self.category_toggles:
            if key == category:
                return state
        return False

    def get_channel_id(self, category: str) -> int | None:
        for key, chan_id in self.category_channels:
            if key == category and chan_id is not None:
                return chan_id
        return self.default_channel_id

    def get_explicit_channel_id(self, category: str) -> int | None:
        for key, chan_id in self.category_channels:
            if key == category:
                return chan_id
        return None


class LoggingService:
    """Guild-scoped SQLite logging service with bounded LRU cache, epoch guard, and event dedup."""

    def __init__(
        self,
        db: Database,
        *,
        cache_ttl: float = 5.0,
        max_cache_entries: int = 4096,
        dedup_ttl: float = 10.0,
        max_dedup_entries: int = 2048,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self._cache_ttl = cache_ttl
        self._max_cache_entries = max(1, max_cache_entries)
        self._dedup_ttl = dedup_ttl
        self._max_dedup_entries = max(1, max_dedup_entries)
        self._now_fn = now_fn
        self._config_cache: OrderedDict[int, tuple[float, LoggingConfig]] = OrderedDict()
        # Single monotonic epoch prevents stale in-flight reads from repopulating
        # the cache after an invalidation while keeping memory usage strictly O(1).
        self._config_cache_version = 0
        self._recent_events: OrderedDict[tuple[int, str, str], float] = OrderedDict()

    def _invalidate_cache(self, guild_id: int) -> None:
        self._config_cache_version += 1
        self._config_cache.pop(guild_id, None)

    async def _rollback_quietly(self) -> None:
        """Roll back the shared SQLite connection without masking an active error or cancellation."""
        if self.db.connection is None:
            return
        try:
            await asyncio.shield(self.db.connection.rollback())
        except Exception as exc:
            logger.warning("SQLite rollback failed during logging cleanup: %s", exc)

    def _is_duplicate(self, guild_id: int, category: str, dedup_key: str) -> bool:
        """Return True if this event key was already logged within `dedup_ttl` seconds."""
        now = self._now_fn()
        key = (guild_id, category, dedup_key)
        ts = self._recent_events.get(key)
        if ts is not None and (now - ts) < self._dedup_ttl:
            self._recent_events.move_to_end(key)
            return True
        self._recent_events[key] = now
        self._recent_events.move_to_end(key)
        while len(self._recent_events) > self._max_dedup_entries:
            self._recent_events.popitem(last=False)
        return False

    async def get_config(self, guild_id: int) -> LoggingConfig:
        now = self._now_fn()
        cached = self._config_cache.get(guild_id)
        if cached is not None:
            cached_at, config = cached
            if (now - cached_at) < self._cache_ttl:
                self._config_cache.move_to_end(guild_id)
                return config
            self._config_cache.pop(guild_id, None)

        version_before = self._config_cache_version
        row = await self.db.fetchone(
            "SELECT * FROM logging_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            config = LoggingConfig(guild_id=guild_id)
        else:
            config = LoggingConfig(
                guild_id=int(row["guild_id"]),
                enabled=bool(row["enabled"]),
                default_channel_id=int(row["default_channel_id"]) if row["default_channel_id"] is not None else None,
                category_channels=tuple(
                    (
                        cat,
                        int(row[_CATEGORY_CHANNEL_COLS[cat]])
                        if row[_CATEGORY_CHANNEL_COLS[cat]] is not None
                        else None,
                    )
                    for cat in LOG_CATEGORIES
                ),
                category_toggles=tuple(
                    (cat, bool(row[_CATEGORY_TOGGLE_COLS[cat]]))
                    for cat in LOG_CATEGORIES
                ),
            )

        if self._config_cache_version == version_before:
            self._config_cache[guild_id] = (self._now_fn(), config)
            self._config_cache.move_to_end(guild_id)
            while len(self._config_cache) > self._max_cache_entries:
                self._config_cache.popitem(last=False)
        return config

    async def update_config(self, guild_id: int, **fields: Any) -> LoggingConfig:
        if not fields:
            return await self.get_config(guild_id)
        invalid = sorted(set(fields.keys()) - _ALLOWED_FIELDS)
        if invalid:
            raise ValueError(f"Invalid logging config field(s): {', '.join(invalid)}.")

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
                    INSERT INTO logging_configs (guild_id, {col_list})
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

    async def set_enabled(self, guild_id: int, enabled: bool) -> LoggingConfig:
        return await self.update_config(guild_id, enabled=enabled)

    async def set_channel(self, guild_id: int, category: str, channel_id: int | None) -> LoggingConfig:
        norm = normalize_category(category, allow_default=True)
        col = "default_channel_id" if norm == "default" else _CATEGORY_CHANNEL_COLS[norm]
        return await self.update_config(guild_id, **{col: channel_id})

    async def toggle_category(self, guild_id: int, category: str) -> tuple[bool, LoggingConfig]:
        norm = normalize_category(category, allow_default=False)
        cfg = await self.get_config(guild_id)
        current = True
        for key, state in cfg.category_toggles:
            if key == norm:
                current = state
                break
        new_state = not current
        updated = await self.update_config(guild_id, **{_CATEGORY_TOGGLE_COLS[norm]: new_state})
        return new_state, updated

    async def reset_config(self, guild_id: int) -> None:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    "DELETE FROM logging_configs WHERE guild_id = ?",
                    (guild_id,),
                )
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
        self._invalidate_cache(guild_id)
        for key in [k for k in self._recent_events if k[0] == guild_id]:
            self._recent_events.pop(key, None)

    async def dispatch_log(
        self,
        guild: discord.Guild,
        category: str,
        embed: discord.Embed,
        *,
        dedup_key: str | None = None,
    ) -> bool:
        """Safely dispatch a log embed to the configured guild channel. Returns True if sent."""
        if category not in LOG_CATEGORIES:
            return False
        try:
            cfg = await self.get_config(guild.id)
            if not cfg.is_category_enabled(category):
                return False

            channel_id = cfg.get_channel_id(category)
            if channel_id is None:
                return False

            if dedup_key is not None and self._is_duplicate(guild.id, category, dedup_key):
                return False

            channel = guild.get_channel(channel_id)
            if channel is None:
                logger.debug(
                    "Logging channel %s not found in guild %s for category %s",
                    channel_id,
                    guild.id,
                    category,
                )
                return False

            send = getattr(channel, "send", None)
            if not callable(send):
                return False

            bot_member = getattr(guild, "me", None)
            perms_for = getattr(channel, "permissions_for", None)
            if bot_member is not None and callable(perms_for):
                perms = perms_for(bot_member)
                if not getattr(perms, "send_messages", True) or not getattr(perms, "embed_links", True):
                    logger.warning(
                        "Missing Send Messages or Embed Links in log channel %s (guild=%s category=%s)",
                        channel_id,
                        guild.id,
                        category,
                    )
                    return False

            await send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except discord.NotFound:
            logger.debug("Logging channel was deleted in guild %s (category=%s)", guild.id, category)
            return False
        except discord.Forbidden as exc:
            logger.warning(
                "Missing permissions to send %s log in guild %s: %s",
                category,
                guild.id,
                exc,
            )
            return False
        except discord.HTTPException as exc:
            logger.warning(
                "Discord API error while sending %s log in guild %s: %s",
                category,
                guild.id,
                exc,
            )
            return False
        except Exception as exc:
            logger.exception(
                "Unexpected error dispatching %s log in guild %s: %s",
                category,
                guild.id,
                exc,
            )
            return False
