"""Leveling & XP progression service."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from tsukina.database import Database

logger = logging.getLogger(__name__)

DEFAULT_ANNOUNCEMENT_TEMPLATE = "Congratulations {mention}! You reached **Level {level}**!"


def xp_for_level(level: int) -> int:
    """XP required to advance from `level` to `level + 1`."""
    if level < 0:
        raise ValueError("Level cannot be negative.")
    return 5 * (level ** 2) + 50 * level + 100


def total_xp_for_level(level: int) -> int:
    """Cumulative XP required to reach `level`."""
    if level <= 0:
        return 0
    return sum(xp_for_level(lvl) for lvl in range(level))


def level_from_xp(xp: int) -> int:
    """Calculate the level corresponding to a cumulative XP total."""
    if xp <= 0:
        return 0
    level = 0
    remaining = xp
    while remaining >= xp_for_level(level):
        remaining -= xp_for_level(level)
        level += 1
    return level


@dataclass(frozen=True)
class LevelingConfig:
    guild_id: int
    enabled: bool = False
    min_xp: int = 15
    max_xp: int = 25
    cooldown_seconds: int = 60
    announcement_channel_id: int | None = None
    announcement_template: str = DEFAULT_ANNOUNCEMENT_TEMPLATE
    ignored_channels: tuple[int, ...] = ()


@dataclass(frozen=True)
class MemberRank:
    guild_id: int
    user_id: int
    xp: int
    level: int
    rank: int


@dataclass(frozen=True)
class AwardResult:
    awarded: bool
    xp_gained: int = 0
    total_xp: int = 0
    old_level: int = 0
    new_level: int = 0
    leveled_up: bool = False


def _parse_ids(raw: str) -> tuple[int, ...]:
    if not raw.strip():
        return ()
    return tuple(int(p) for p in raw.split(",") if p.strip().isdigit())


def _parse_timestamp(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


_ALLOWED_CONFIG_FIELDS: frozenset[str] = frozenset(
    {
        "enabled",
        "min_xp",
        "max_xp",
        "cooldown_seconds",
        "announcement_channel_id",
        "announcement_template",
        "ignored_channels",
    }
)


class LevelingService:
    """Guild-scoped SQLite leveling and XP service."""

    def __init__(
        self,
        db: Database,
        *,
        max_cache_entries: int = 4096,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.db = db
        self._max_cache_entries = max(1, max_cache_entries)
        self._now_fn = now_fn
        self._recent_messages: OrderedDict[tuple[int, int], deque[str]] = OrderedDict()
        # Guild settings are read on every eligible message; keep a short-lived,
        # bounded cache so message listeners do not serialize SQLite reads.
        self._config_cache: OrderedDict[int, tuple[float, LevelingConfig]] = OrderedDict()
        # Single monotonic epoch prevents stale in-flight reads from repopulating
        # the cache after an invalidation while keeping memory usage strictly O(1).
        self._config_cache_version = 0
        self._config_cache_ttl = 5.0

    def _invalidate_config_cache(self, guild_id: int) -> None:
        self._config_cache_version += 1
        self._config_cache.pop(guild_id, None)

    async def _rollback_quietly(self) -> None:
        """Roll back the shared SQLite connection without masking an active error or cancellation."""
        if self.db.connection is None:
            return
        try:
            await asyncio.shield(self.db.connection.rollback())
        except Exception as exc:
            logger.warning("SQLite rollback failed during cleanup: %s", exc)

    async def get_config(self, guild_id: int) -> LevelingConfig:
        now = time.monotonic()
        cached = self._config_cache.get(guild_id)
        if cached is not None:
            cached_at, config = cached
            if now - cached_at < self._config_cache_ttl:
                self._config_cache.move_to_end(guild_id)
                return config
            self._config_cache.pop(guild_id, None)

        version_before = self._config_cache_version
        row = await self.db.fetchone(
            "SELECT * FROM leveling_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            config = LevelingConfig(guild_id=guild_id)
        else:
            config = LevelingConfig(
                guild_id=int(row["guild_id"]),
                enabled=bool(row["enabled"]),
                min_xp=int(row["min_xp"]),
                max_xp=int(row["max_xp"]),
                cooldown_seconds=int(row["cooldown_seconds"]),
                announcement_channel_id=row["announcement_channel_id"],
                announcement_template=str(row["announcement_template"]),
                ignored_channels=_parse_ids(str(row["ignored_channels"])),
            )

        # Skip populating the cache if update_config() invalidated while this read was in flight.
        if self._config_cache_version == version_before:
            self._config_cache[guild_id] = (time.monotonic(), config)
            self._config_cache.move_to_end(guild_id)
            while len(self._config_cache) > self._max_cache_entries:
                self._config_cache.popitem(last=False)
        return config

    async def update_config(self, guild_id: int, **fields: Any) -> LevelingConfig:
        if not fields:
            return await self.get_config(guild_id)
        invalid = sorted(set(fields.keys()) - _ALLOWED_CONFIG_FIELDS)
        if invalid:
            raise ValueError(f"Invalid leveling config field(s): {', '.join(invalid)}.")

        cfg = await self.get_config(guild_id)
        min_xp = int(fields.get("min_xp", cfg.min_xp))
        max_xp = int(fields.get("max_xp", cfg.max_xp))
        if min_xp < 1 or max_xp < min_xp or max_xp > 1000:
            raise ValueError("XP range must satisfy 1 <= min_xp <= max_xp <= 1000.")
        if "cooldown_seconds" in fields:
            cd = int(fields["cooldown_seconds"])
            if cd < 0 or cd > 3600:
                raise ValueError("cooldown_seconds must be between 0 and 3600.")

        cols = list(fields.keys())
        vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols)
        await self.db.execute(
            f"""
            INSERT INTO leveling_configs (guild_id, {col_list})
            VALUES (?, {placeholders})
            ON CONFLICT(guild_id) DO UPDATE SET
                {updates},
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, *vals),
        )
        self._invalidate_config_cache(guild_id)
        return await self.get_config(guild_id)

    async def award_xp(
        self,
        guild_id: int,
        user_id: int,
        *,
        content: str = "",
        config: LevelingConfig | None = None,
    ) -> AwardResult:
        """Atomically award XP if enabled, not duplicate-content spam, and not on cooldown."""
        cfg = config if config is not None else await self.get_config(guild_id)
        if cfg.guild_id != guild_id:
            raise ValueError("Leveling config guild_id does not match the award guild_id.")
        if not cfg.enabled or self.db.connection is None:
            return AwardResult(awarded=False)

        norm = " ".join(content.strip().lower().split())
        key = (guild_id, user_id)

        async with self.db._lock:
            try:
                if norm:
                    hist = self._recent_messages.get(key)
                    if hist is not None:
                        self._recent_messages.move_to_end(key)
                        if norm in hist:
                            return AwardResult(awarded=False)

                row = await (
                    await self.db.connection.execute(
                        """
                        SELECT xp, level, last_xp_at
                        FROM member_xp
                        WHERE guild_id = ? AND user_id = ?
                        """,
                        (guild_id, user_id),
                    )
                ).fetchone()

                now = float(self._now_fn())
                last_ts = _parse_timestamp(row["last_xp_at"]) if row is not None else None
                if row is not None and last_ts is not None and (now - last_ts) < cfg.cooldown_seconds:
                    return AwardResult(
                        awarded=False,
                        total_xp=int(row["xp"]),
                        old_level=int(row["level"]),
                        new_level=int(row["level"]),
                    )

                gain = random.randint(cfg.min_xp, cfg.max_xp)
                old_xp = int(row["xp"]) if row is not None else 0
                old_level = int(row["level"]) if row is not None else 0
                new_xp = old_xp + gain
                new_level = level_from_xp(new_xp)

                await self.db.connection.execute(
                    """
                    INSERT INTO member_xp (guild_id, user_id, xp, level, last_xp_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id) DO UPDATE SET
                        xp = excluded.xp,
                        level = excluded.level,
                        last_xp_at = excluded.last_xp_at
                    """,
                    (guild_id, user_id, new_xp, new_level, f"{now:.6f}"),
                )
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise

            if norm:
                hist = self._recent_messages.get(key)
                if hist is None:
                    if len(self._recent_messages) >= self._max_cache_entries:
                        self._recent_messages.popitem(last=False)
                    hist = deque(maxlen=5)
                    self._recent_messages[key] = hist
                else:
                    self._recent_messages.move_to_end(key)
                hist.append(norm)

        return AwardResult(
            awarded=True,
            xp_gained=gain,
            total_xp=new_xp,
            old_level=old_level,
            new_level=new_level,
            leveled_up=new_level > old_level,
        )

    async def _fetch_rank_locked(self, guild_id: int, user_id: int) -> MemberRank:
        """Fetch a member's XP, level, and rank while `self.db._lock` is already held."""
        assert self.db.connection is not None
        cur = await self.db.connection.execute(
            """
            SELECT member.xp, member.level,
                   (SELECT COUNT(*) + 1
                    FROM member_xp AS higher
                    WHERE higher.guild_id = member.guild_id
                      AND higher.xp > member.xp) AS pos
            FROM member_xp AS member
            WHERE member.guild_id = ? AND member.user_id = ?
            """,
            (guild_id, user_id),
        )
        try:
            row = await cur.fetchone()
        finally:
            await cur.close()
        if row is None:
            return MemberRank(guild_id=guild_id, user_id=user_id, xp=0, level=0, rank=0)
        return MemberRank(
            guild_id=guild_id,
            user_id=user_id,
            xp=int(row["xp"]),
            level=int(row["level"]),
            rank=int(row["pos"]),
        )

    async def get_rank(self, guild_id: int, user_id: int) -> MemberRank:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        # Keep rank and XP in one SQLite round trip; the correlated count uses
        # the guild/XP leaderboard index and avoids reacquiring the DB lock.
        async with self.db._lock:
            return await self._fetch_rank_locked(guild_id, user_id)

    async def get_leaderboard(
        self,
        guild_id: int,
        *,
        limit: int = 10,
        offset: int = 0,
    ) -> list[MemberRank]:
        if limit < 1:
            raise ValueError("limit must be at least 1.")
        if offset < 0:
            raise ValueError("offset cannot be negative.")
        rows = await self.db.fetchall(
            """
            SELECT user_id, xp, level FROM member_xp
            WHERE guild_id = ?
            ORDER BY xp DESC, user_id ASC
            LIMIT ? OFFSET ?
            """,
            (guild_id, limit, offset),
        )
        return [
            MemberRank(
                guild_id=guild_id,
                user_id=int(r["user_id"]),
                xp=int(r["xp"]),
                level=int(r["level"]),
                rank=idx,
            )
            for idx, r in enumerate(rows, start=offset + 1)
        ]

    async def _adjust_xp_atomic(
        self,
        guild_id: int,
        user_id: int,
        delta: int,
    ) -> tuple[int, MemberRank]:
        """Atomically adjust XP, commit, and compute old level + updated rank in one lock hold."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    "SELECT xp, level FROM member_xp WHERE guild_id = ? AND user_id = ?",
                    (guild_id, user_id),
                )
                try:
                    row = await cur.fetchone()
                finally:
                    await cur.close()
                old_xp = int(row["xp"]) if row else 0
                old_level = int(row["level"]) if row else 0
                new_xp = max(0, old_xp + delta)
                new_level = level_from_xp(new_xp)
                await self.db.connection.execute(
                    """
                    INSERT INTO member_xp (guild_id, user_id, xp, level)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id) DO UPDATE SET
                        xp = excluded.xp,
                        level = excluded.level
                    """,
                    (guild_id, user_id, new_xp, new_level),
                )
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
            updated_rank = await self._fetch_rank_locked(guild_id, user_id)
        return old_level, updated_rank

    async def add_xp_with_previous(
        self,
        guild_id: int,
        user_id: int,
        amount: int,
    ) -> tuple[int, MemberRank]:
        """Atomically add XP and return `(old_level, updated_rank)`."""
        if amount < 0:
            raise ValueError("Amount must be non-negative.")
        return await self._adjust_xp_atomic(guild_id, user_id, amount)

    async def add_xp(self, guild_id: int, user_id: int, amount: int) -> MemberRank:
        if amount < 0:
            raise ValueError("Amount must be non-negative.")
        _, rank = await self._adjust_xp_atomic(guild_id, user_id, amount)
        return rank

    async def remove_xp(self, guild_id: int, user_id: int, amount: int) -> MemberRank:
        if amount < 0:
            raise ValueError("Amount must be non-negative.")
        _, rank = await self._adjust_xp_atomic(guild_id, user_id, -amount)
        return rank

    async def reset_xp(self, guild_id: int, user_id: int | None = None) -> None:
        if user_id is not None:
            await self.db.execute(
                "DELETE FROM member_xp WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            self._recent_messages.pop((guild_id, user_id), None)
        else:
            await self.db.execute(
                "DELETE FROM member_xp WHERE guild_id = ?",
                (guild_id,),
            )
            for key in [k for k in self._recent_messages if k[0] == guild_id]:
                self._recent_messages.pop(key, None)

    async def set_reward(self, guild_id: int, level: int, role_id: int) -> None:
        if level < 1:
            raise ValueError("Reward level must be at least 1.")
        await self.db.execute(
            """
            INSERT INTO level_rewards (guild_id, level, role_id)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, level) DO UPDATE SET role_id = excluded.role_id
            """,
            (guild_id, level, role_id),
        )

    async def remove_reward(self, guild_id: int, level: int) -> bool:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    "DELETE FROM level_rewards WHERE guild_id = ? AND level = ?",
                    (guild_id, level),
                )
                try:
                    deleted = cur.rowcount > 0
                finally:
                    await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
        return deleted

    async def list_rewards(self, guild_id: int) -> list[tuple[int, int]]:
        rows = await self.db.fetchall(
            "SELECT level, role_id FROM level_rewards WHERE guild_id = ? ORDER BY level ASC",
            (guild_id,),
        )
        return [(int(r["level"]), int(r["role_id"])) for r in rows]
