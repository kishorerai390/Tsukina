"""Per-guild custom command prefix service."""

from __future__ import annotations

from collections import OrderedDict

from tsukina.database import Database

MAX_PREFIX_LENGTH = 5


def validate_prefix(raw: str) -> str:
    """Validate and return a safe custom command prefix (1-5 chars, no whitespace/mentions/control)."""
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("Prefix cannot be empty or contain whitespace.")
    if len(raw) > MAX_PREFIX_LENGTH:
        raise ValueError(f"Prefix cannot exceed {MAX_PREFIX_LENGTH} characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("Prefix cannot contain control characters.")
    lowered = raw.lower()
    if "@everyone" in lowered or "@here" in lowered or "<@" in raw or "<#" in raw:
        raise ValueError("Prefix cannot contain mentions.")
    return raw


class PrefixService:
    """Guild-scoped SQLite prefix service with in-memory read cache."""

    def __init__(
        self,
        db: Database,
        *,
        default_prefix: str = "!",
        max_cache_size: int = 4096,
    ) -> None:
        if max_cache_size < 1:
            raise ValueError("max_cache_size must be at least 1.")
        self.db = db
        self.default_prefix = default_prefix
        self.max_cache_size = max_cache_size
        self._cache: OrderedDict[int, str] = OrderedDict()

    def _cache_prefix(self, guild_id: int, prefix: str) -> None:
        """Store a prefix and evict the least-recently-used guild if full."""
        self._cache[guild_id] = prefix
        self._cache.move_to_end(guild_id)
        while len(self._cache) > self.max_cache_size:
            self._cache.popitem(last=False)

    async def get_prefix(self, guild_id: int | None) -> str:
        if guild_id is None:
            return self.default_prefix
        if guild_id in self._cache:
            self._cache.move_to_end(guild_id)
            return self._cache[guild_id]
        if self.db.connection is None:
            return self.default_prefix
        row = await self.db.fetchone(
            "SELECT prefix FROM guild_prefixes WHERE guild_id = ?",
            (guild_id,),
        )
        prefix = str(row["prefix"]) if row is not None else self.default_prefix
        self._cache_prefix(guild_id, prefix)
        return prefix

    async def set_prefix(self, guild_id: int, raw_prefix: str, updated_by: int) -> tuple[str, str]:
        cleaned = validate_prefix(raw_prefix)
        old_prefix = await self.get_prefix(guild_id)
        async with self.db._lock:
            assert self.db.connection is not None
            await self.db.connection.execute(
                """
                INSERT INTO guild_prefixes (guild_id, prefix, updated_by, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(guild_id) DO UPDATE SET
                    prefix = excluded.prefix,
                    updated_by = excluded.updated_by,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (guild_id, cleaned, updated_by),
            )
            await self.db.connection.commit()
        self._cache_prefix(guild_id, cleaned)
        return old_prefix, cleaned

    async def reset_prefix(self, guild_id: int) -> str:
        old_prefix = await self.get_prefix(guild_id)
        async with self.db._lock:
            assert self.db.connection is not None
            await self.db.connection.execute(
                "DELETE FROM guild_prefixes WHERE guild_id = ?",
                (guild_id,),
            )
            await self.db.connection.commit()
        self._cache_prefix(guild_id, self.default_prefix)
        return old_prefix
