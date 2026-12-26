"""Social & Relationships service: marriages, friendships, compatibility, and reaction media."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import aiohttp

from tsukina.database import Database

logger = logging.getLogger(__name__)

_SHIP_TIERS: tuple[tuple[int, str], ...] = (
    (90, "Soulmates"),
    (75, "Perfect Match"),
    (55, "Strong Spark"),
    (35, "Warm Potential"),
    (15, "Awkward Vibes"),
    (0, "Chaotic Rivals"),
)


def compute_ship(user1_id: int, user2_id: int) -> tuple[int, str, str]:
    """Deterministically compute compatibility score (0-100), tier, and 10-segment bar."""
    low, high = sorted((int(user1_id), int(user2_id)))
    digest = hashlib.sha256(f"{low}:{high}".encode("utf-8")).digest()
    score = int.from_bytes(digest[:2], "big") % 101
    tier = next(label for threshold, label in _SHIP_TIERS if score >= threshold)
    filled = round(score / 10)
    bar = "🟪" * filled + "⬛" * (10 - filled)
    return score, tier, bar


class SocialService:
    """Guild-scoped SQLite service for marriages, friendships, and reaction GIFs."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_partner(self, guild_id: int, user_id: int) -> int | None:
        row = await self.db.fetchone(
            """
            SELECT user_a, user_b FROM marriages
            WHERE guild_id = ? AND (user_a = ? OR user_b = ?)
            """,
            (guild_id, user_id, user_id),
        )
        if row is None:
            return None
        return int(row["user_b"]) if int(row["user_a"]) == user_id else int(row["user_a"])

    async def marry(self, guild_id: int, user1_id: int, user2_id: int) -> None:
        if user1_id == user2_id:
            raise ValueError("You cannot marry yourself.")
        low, high = sorted((user1_id, user2_id))
        async with self.db._lock:
            assert self.db.connection is not None
            existing = await (
                await self.db.connection.execute(
                    """
                    SELECT 1 FROM marriages
                    WHERE guild_id = ? AND (user_a IN (?, ?) OR user_b IN (?, ?))
                    """,
                    (guild_id, low, high, low, high),
                )
            ).fetchone()
            if existing is not None:
                raise ValueError("One of you is already married in this server.")
            await self.db.connection.execute(
                "INSERT INTO marriages (guild_id, user_a, user_b) VALUES (?, ?, ?)",
                (guild_id, low, high),
            )
            await self.db.connection.commit()

    async def divorce(self, guild_id: int, user_id: int) -> int | None:
        async with self.db._lock:
            assert self.db.connection is not None
            row = await (
                await self.db.connection.execute(
                    "SELECT user_a, user_b FROM marriages WHERE guild_id = ? AND (user_a = ? OR user_b = ?)",
                    (guild_id, user_id, user_id),
                )
            ).fetchone()
            if row is None:
                return None
            partner_id = int(row["user_b"]) if int(row["user_a"]) == user_id else int(row["user_a"])
            await self.db.connection.execute(
                "DELETE FROM marriages WHERE guild_id = ? AND user_a = ? AND user_b = ?",
                (guild_id, int(row["user_a"]), int(row["user_b"])),
            )
            await self.db.connection.commit()
            return partner_id

    async def add_friend(self, guild_id: int, user1_id: int, user2_id: int) -> bool:
        if user1_id == user2_id:
            raise ValueError("You cannot add yourself as a friend.")
        low, high = sorted((user1_id, user2_id))
        async with self.db._lock:
            assert self.db.connection is not None
            existing = await (
                await self.db.connection.execute(
                    "SELECT 1 FROM friendships WHERE guild_id = ? AND user_a = ? AND user_b = ?",
                    (guild_id, low, high),
                )
            ).fetchone()
            if existing is not None:
                return False
            await self.db.connection.execute(
                "INSERT INTO friendships (guild_id, user_a, user_b) VALUES (?, ?, ?)",
                (guild_id, low, high),
            )
            await self.db.connection.commit()
            return True

    async def remove_friend(self, guild_id: int, user1_id: int, user2_id: int) -> bool:
        low, high = sorted((user1_id, user2_id))
        async with self.db._lock:
            assert self.db.connection is not None
            cur = await self.db.connection.execute(
                "DELETE FROM friendships WHERE guild_id = ? AND user_a = ? AND user_b = ?",
                (guild_id, low, high),
            )
            await self.db.connection.commit()
            return cur.rowcount > 0

    async def list_friends(self, guild_id: int, user_id: int) -> list[int]:
        rows = await self.db.fetchall(
            """
            SELECT user_a, user_b FROM friendships
            WHERE guild_id = ? AND (user_a = ? OR user_b = ?)
            ORDER BY created_at DESC
            """,
            (guild_id, user_id, user_id),
        )
        return [
            int(r["user_b"]) if int(r["user_a"]) == user_id else int(r["user_a"])
            for r in rows
        ]

    async def fetch_reaction_gif(self, action: str) -> str | None:
        """Fetch an SFW anime reaction GIF from nekos.best (with waifu.pics fallback)."""
        act = action.lower()
        endpoints = (
            (f"https://nekos.best/api/v2/{act}", lambda d: d["results"][0]["url"]),
            (f"https://api.waifu.pics/sfw/{act}", lambda d: d["url"]),
        )
        timeout = aiohttp.ClientTimeout(total=4.0)
        for url, extractor in endpoints:
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            continue
                        data: Any = await resp.json()
                        gif_url = extractor(data)
                        if isinstance(gif_url, str) and gif_url.startswith("https://"):
                            return gif_url
            except Exception as exc:
                logger.debug("Reaction GIF fetch failed for %s (%s): %s", act, url, exc)
        return None
