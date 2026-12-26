"""Personal reminder service with atomic SQLite claiming, retries, and lease recovery."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tsukina.database import Database

MIN_REMINDER_SECONDS = 10
MAX_REMINDER_SECONDS = 365 * 86400  # 1 year
_DURATION_RE = re.compile(r"^\s*(?:(\d+)w)?\s*(?:(\d+)d)?\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?\s*$", re.IGNORECASE)


def parse_duration(raw: str) -> int:
    """Parse durations like '10m', '2h', '1d', '1w', or '1h30m' into seconds."""
    text = raw.strip()
    if not text:
        raise ValueError("Duration cannot be empty. Examples: `10m`, `2h`, `1d`, `1w`.")
    m = _DURATION_RE.match(text)
    if not m or not any(m.groups()):
        raise ValueError(f"Invalid duration `{raw}`. Use formats like `10m`, `2h`, `1d`, or `1w`.")

    weeks, days, hours, minutes, seconds = (int(g or 0) for g in m.groups())
    total = weeks * 604800 + days * 86400 + hours * 3600 + minutes * 60 + seconds
    if total < MIN_REMINDER_SECONDS:
        raise ValueError(f"Minimum reminder duration is {MIN_REMINDER_SECONDS} seconds.")
    if total > MAX_REMINDER_SECONDS:
        raise ValueError("Maximum reminder duration is 365 days.")
    return total


@dataclass(frozen=True, slots=True)
class ReminderRecord:
    id: int
    guild_id: int
    user_id: int
    channel_id: int | None
    message: str
    due_at: float
    status: str
    attempts: int
    next_attempt_at: float
    last_error: str | None = None
    claimed_at: float | None = None
    delivered_at: float | None = None


class ReminderService:
    """User-owned SQLite reminder service with lease-based recovery."""

    def __init__(
        self,
        db: Database,
        *,
        now_fn: Callable[[], float] = time.time,
        max_pending_per_user: int = 25,
        max_attempts: int = 3,
        lease_seconds: float = 60.0,
    ) -> None:
        self.db = db
        self._now_fn = now_fn
        self._max_pending_per_user = max_pending_per_user
        self._max_attempts = max_attempts
        self._lease_seconds = lease_seconds

    async def create_reminder(
        self,
        guild_id: int,
        user_id: int,
        duration_seconds: int,
        message: str,
        *,
        channel_id: int | None = None,
    ) -> ReminderRecord:
        cleaned = message.strip()
        if not cleaned:
            raise ValueError("Reminder message cannot be empty.")
        if len(cleaned) > 1000:
            raise ValueError("Reminder message cannot exceed 1000 characters.")
        if duration_seconds < MIN_REMINDER_SECONDS or duration_seconds > MAX_REMINDER_SECONDS:
            raise ValueError("Reminder duration is out of allowed bounds.")

        now = float(self._now_fn())
        due_at = now + duration_seconds

        async with self.db._lock:
            assert self.db.connection is not None
            cnt_row = await (
                await self.db.connection.execute(
                    "SELECT COUNT(*) AS cnt FROM reminders WHERE user_id = ? AND status IN ('PENDING', 'PROCESSING')",
                    (user_id,),
                )
            ).fetchone()
            if cnt_row is not None and int(cnt_row["cnt"]) >= self._max_pending_per_user:
                raise ValueError(f"You can have at most {self._max_pending_per_user} pending reminders.")

            cursor = await self.db.connection.execute(
                """
                INSERT INTO reminders (guild_id, user_id, channel_id, message, due_at, status, attempts, next_attempt_at)
                VALUES (?, ?, ?, ?, ?, 'PENDING', 0, 0)
                """,
                (guild_id, user_id, channel_id, cleaned, due_at),
            )
            rid = int(cursor.lastrowid)
            await self.db.connection.commit()

            row = await (
                await self.db.connection.execute("SELECT * FROM reminders WHERE id = ?", (rid,))
            ).fetchone()
            assert row is not None
            return self._row_to_record(row)

    async def list_user_reminders(self, user_id: int, *, guild_id: int | None = None) -> list[ReminderRecord]:
        if guild_id is not None:
            rows = await self.db.fetchall(
                """
                SELECT * FROM reminders
                WHERE user_id = ? AND guild_id = ? AND status IN ('PENDING', 'PROCESSING')
                ORDER BY due_at ASC
                """,
                (user_id, guild_id),
            )
        else:
            rows = await self.db.fetchall(
                """
                SELECT * FROM reminders
                WHERE user_id = ? AND status IN ('PENDING', 'PROCESSING')
                ORDER BY due_at ASC
                """,
                (user_id,),
            )
        return [self._row_to_record(r) for r in rows]

    async def cancel_reminder(self, user_id: int, reminder_id: int) -> bool:
        if reminder_id <= 0:
            return False
        async with self.db._lock:
            assert self.db.connection is not None
            cursor = await self.db.connection.execute(
                """
                DELETE FROM reminders
                WHERE id = ? AND user_id = ? AND status IN ('PENDING', 'PROCESSING')
                """,
                (reminder_id, user_id),
            )
            await self.db.connection.commit()
            return cursor.rowcount > 0

    async def claim_due_reminders(self, *, limit: int = 20) -> list[ReminderRecord]:
        now = float(self._now_fn())
        stale_before = now - self._lease_seconds
        async with self.db._lock:
            assert self.db.connection is not None
            rows = await (
                await self.db.connection.execute(
                    """
                    SELECT * FROM reminders
                    WHERE (status = 'PENDING' AND due_at <= ? AND next_attempt_at <= ?)
                       OR (status = 'PROCESSING' AND claimed_at IS NOT NULL AND claimed_at <= ?)
                    ORDER BY due_at ASC
                    LIMIT ?
                    """,
                    (now, now, stale_before, limit),
                )
            ).fetchall()
            if not rows:
                return []

            ids = [int(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            await self.db.connection.execute(
                f"UPDATE reminders SET status = 'PROCESSING', claimed_at = ? WHERE id IN ({placeholders})",
                (now, *ids),
            )
            await self.db.connection.commit()

            claimed = await (
                await self.db.connection.execute(
                    f"SELECT * FROM reminders WHERE id IN ({placeholders}) ORDER BY due_at ASC",
                    tuple(ids),
                )
            ).fetchall()
            return [self._row_to_record(r) for r in claimed]

    async def mark_delivered(self, reminder_id: int) -> None:
        now = float(self._now_fn())
        async with self.db._lock:
            assert self.db.connection is not None
            await self.db.connection.execute(
                "UPDATE reminders SET status = 'DELIVERED', delivered_at = ?, last_error = NULL WHERE id = ?",
                (now, reminder_id),
            )
            await self.db.connection.commit()

    async def mark_retry_or_failed(self, reminder_id: int, error: str) -> str:
        now = float(self._now_fn())
        async with self.db._lock:
            assert self.db.connection is not None
            row = await (
                await self.db.connection.execute("SELECT attempts FROM reminders WHERE id = ?", (reminder_id,))
            ).fetchone()
            if row is None:
                return "MISSING"
            attempts = int(row["attempts"]) + 1
            if attempts >= self._max_attempts:
                status = "FAILED"
                next_at = now
            else:
                status = "PENDING"
                next_at = now + 30.0 * (2 ** (attempts - 1))

            await self.db.connection.execute(
                """
                UPDATE reminders
                SET status = ?, attempts = ?, next_attempt_at = ?, last_error = ?, claimed_at = NULL
                WHERE id = ?
                """,
                (status, attempts, next_at, error[:500], reminder_id),
            )
            await self.db.connection.commit()
            return status

    @staticmethod
    def _row_to_record(row: Any) -> ReminderRecord:
        return ReminderRecord(
            id=int(row["id"]),
            guild_id=int(row["guild_id"]),
            user_id=int(row["user_id"]),
            channel_id=row["channel_id"],
            message=str(row["message"]),
            due_at=float(row["due_at"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            next_attempt_at=float(row["next_attempt_at"]),
            last_error=row["last_error"],
            claimed_at=row["claimed_at"],
            delivered_at=row["delivered_at"],
        )
