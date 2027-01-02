"""Ticket system service: config, categories, atomic numbering, state machine, transcripts, and feedback."""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from typing import Any

import aiosqlite

from tsukina.database import Database

logger = logging.getLogger(__name__)


class TicketError(ValueError):
    """Raised when a ticket operation violates state, limit, or validation rules."""


@dataclass(frozen=True)
class TicketConfig:
    guild_id: int
    panel_channel_id: int | None = None
    category_id: int | None = None
    log_channel_id: int | None = None
    support_role_id: int | None = None
    max_open_per_user: int = 1
    cooldown_seconds: int = 60
    rating_enabled: bool = True


@dataclass(frozen=True)
class TicketCategory:
    id: int
    guild_id: int
    name: str
    description: str
    emoji: str


@dataclass(frozen=True)
class TicketRecord:
    id: int
    guild_id: int
    ticket_number: int
    channel_id: int | None
    creator_id: int
    claimed_by: int | None
    category_name: str
    status: str
    close_reason: str | None
    created_at: str | None
    closed_at: str | None


@dataclass(frozen=True)
class TranscriptMessage:
    author_name: str
    author_id: int | None
    content: str
    timestamp: str
    attachments: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class TicketFeedback:
    guild_id: int
    ticket_number: int
    user_id: int
    rating: int
    comment: str | None


def build_html_transcript(
    guild_name: str,
    ticket_number: int,
    messages: list[TranscriptMessage],
) -> str:
    """Build a sanitized, self-contained HTML transcript for a ticket."""
    safe_guild = html.escape(guild_name)
    rows: list[str] = []
    for msg in messages:
        safe_author = html.escape(msg.author_name or "Unknown User")
        safe_time = html.escape(msg.timestamp)
        safe_content = html.escape(msg.content or "").replace("\n", "<br>")
        att_html = ""
        if msg.attachments:
            links = []
            for fname, url in msg.attachments:
                safe_name = html.escape(fname or "attachment")
                if url.startswith(("https://", "http://")):
                    safe_url = html.escape(url, quote=True)
                    links.append(f'<a href="{safe_url}" rel="noopener noreferrer">{safe_name}</a>')
                else:
                    links.append(safe_name)
            att_html = '<div class="attachments">' + " | ".join(links) + "</div>"

        rows.append(
            f'<div class="msg">'
            f'<span class="author">{safe_author}</span> '
            f'<span class="time">{safe_time}</span>'
            f'<div class="content">{safe_content}</div>'
            f"{att_html}"
            f"</div>"
        )

    body = "\n".join(rows) if rows else "<p>No messages in this ticket.</p>"
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>Ticket #{ticket_number} - {safe_guild}</title>"
        "<style>body{font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:24px}"
        ".msg{margin-bottom:12px;padding:10px;background:#1e293b;border-radius:6px}"
        ".author{font-weight:bold;color:#22d3ee}.time{font-size:0.8em;color:#94a3b8}"
        ".attachments{margin-top:6px;font-size:0.85em}a{color:#8b5cf6}</style>"
        f"</head><body><h1>{safe_guild} — Ticket #{ticket_number}</h1>{body}</body></html>"
    )


def _row_to_ticket(row: Any) -> TicketRecord:
    return TicketRecord(
        id=int(row["id"]),
        guild_id=int(row["guild_id"]),
        ticket_number=int(row["ticket_number"]),
        channel_id=row["channel_id"],
        creator_id=int(row["creator_id"]),
        claimed_by=row["claimed_by"],
        category_name=str(row["category_name"]),
        status=str(row["status"]),
        close_reason=row["close_reason"],
        created_at=str(row["created_at"]) if row["created_at"] is not None else None,
        closed_at=str(row["closed_at"]) if row["closed_at"] is not None else None,
    )


class TicketService:
    """Asynchronous SQLite-backed ticket service."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._open_ticket_channels: set[int] = set()
        self._open_channels_hydrated = False

    async def hydrate_open_channels(self) -> int:
        """Load all OPEN ticket channel IDs from SQLite into memory for O(1) message filtering."""
        if self.db.connection is None:
            self._open_channels_hydrated = False
            logger.warning("Cannot hydrate open ticket channels: database is not connected.")
            return 0
        try:
            async with self.db._lock:
                cur = await self.db.connection.execute(
                    "SELECT channel_id FROM tickets WHERE status = 'OPEN' AND channel_id IS NOT NULL"
                )
                try:
                    rows = await cur.fetchall()
                finally:
                    await cur.close()
                open_ids = {int(row["channel_id"]) for row in rows if row["channel_id"] is not None}
                self._open_ticket_channels = open_ids
                self._open_channels_hydrated = True
            return len(open_ids)
        except Exception as exc:
            self._open_channels_hydrated = False
            logger.warning("Failed to hydrate open ticket channels; falling back to SQLite lookups: %s", exc)
            return 0

    def is_open_ticket_channel(self, channel_id: int) -> bool:
        """Return True if `channel_id` is a known OPEN ticket channel (or True when unhydrated)."""
        if not self._open_channels_hydrated:
            return True
        return channel_id in self._open_ticket_channels

    def discard_open_channel(self, channel_id: int) -> None:
        """Remove a stale channel ID from the in-memory open-ticket set."""
        self._open_ticket_channels.discard(channel_id)

    async def _rollback_quietly(self) -> None:
        """Roll back the shared SQLite connection without releasing db._lock early.

        A single ``asyncio.shield()`` does not stop a subsequent cancellation from
        unwinding the waiter and releasing ``db._lock`` while the inner rollback task
        is still running. Wait until the rollback task actually finishes, log any
        rollback failure once, and propagate cancellation only after cleanup completes.
        """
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
                logger.warning("SQLite rollback failed during ticket cleanup: %s", exc)
                logged = True
                break
        if rollback_task.done() and not logged:
            if rollback_task.cancelled():
                logger.warning("SQLite rollback task was cancelled directly during ticket cleanup.")
            else:
                exc = rollback_task.exception()
                if exc is not None:
                    logger.warning("SQLite rollback failed during ticket cleanup: %s", exc)
        if cancelled:
            raise asyncio.CancelledError

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    async def get_config(self, guild_id: int) -> TicketConfig:
        row = await self.db.fetchone(
            "SELECT * FROM ticket_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            return TicketConfig(guild_id=guild_id)
        return TicketConfig(
            guild_id=int(row["guild_id"]),
            panel_channel_id=row["panel_channel_id"],
            category_id=row["category_id"],
            log_channel_id=row["log_channel_id"],
            support_role_id=row["support_role_id"],
            max_open_per_user=int(row["max_open_per_user"]),
            cooldown_seconds=int(row["cooldown_seconds"]),
            rating_enabled=bool(row["rating_enabled"]),
        )

    async def update_config(self, guild_id: int, **fields: Any) -> TicketConfig:
        if not fields:
            return await self.get_config(guild_id)
        if "max_open_per_user" in fields:
            val = int(fields["max_open_per_user"])
            if val < 1 or val > 25:
                raise TicketError("max_open_per_user must be between 1 and 25.")
        if "cooldown_seconds" in fields:
            cd = int(fields["cooldown_seconds"])
            if cd < 0 or cd > 3600:
                raise TicketError("cooldown_seconds must be between 0 and 3600.")

        cols = list(fields.keys())
        vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols)
        await self.db.execute(
            f"""
            INSERT INTO ticket_configs (guild_id, {col_list})
            VALUES (?, {placeholders})
            ON CONFLICT(guild_id) DO UPDATE SET
                {updates},
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, *vals),
        )
        return await self.get_config(guild_id)

    # ------------------------------------------------------------------
    # Categories
    # ------------------------------------------------------------------

    async def create_category(
        self,
        guild_id: int,
        name: str,
        description: str = "",
        emoji: str = "🎫",
    ) -> TicketCategory:
        clean_name = name.strip()[:50]
        if not clean_name:
            raise TicketError("Category name cannot be empty.")
        try:
            row_id = await self.db.execute(
                "INSERT INTO ticket_categories (guild_id, name, description, emoji) VALUES (?, ?, ?, ?)",
                (guild_id, clean_name, description.strip()[:100], emoji.strip()[:16] or "🎫"),
            )
        except aiosqlite.IntegrityError as exc:
            raise TicketError(f"Category '{clean_name}' already exists.") from exc
        return TicketCategory(
            id=row_id,
            guild_id=guild_id,
            name=clean_name,
            description=description.strip()[:100],
            emoji=emoji.strip()[:16] or "🎫",
        )

    async def list_categories(self, guild_id: int) -> list[TicketCategory]:
        rows = await self.db.fetchall(
            "SELECT * FROM ticket_categories WHERE guild_id = ? ORDER BY name ASC",
            (guild_id,),
        )
        return [
            TicketCategory(
                id=int(r["id"]),
                guild_id=int(r["guild_id"]),
                name=str(r["name"]),
                description=str(r["description"]),
                emoji=str(r["emoji"]),
            )
            for r in rows
        ]

    async def delete_category(self, guild_id: int, name: str) -> bool:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            cursor = await self.db.connection.execute(
                "DELETE FROM ticket_categories WHERE guild_id = ? AND name = ?",
                (guild_id, name.strip()),
            )
            deleted = cursor.rowcount > 0
            await cursor.close()
            await self.db.connection.commit()
        return deleted

    # ------------------------------------------------------------------
    # Atomic Ticket Reservation & Lifecycle
    # ------------------------------------------------------------------

    async def reserve_ticket(
        self,
        guild_id: int,
        creator_id: int,
        category_name: str = "General",
    ) -> TicketRecord:
        """Atomically check max_open_per_user, allocate ticket_number, and insert RESERVED row."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")

        cfg = await self.get_config(guild_id)
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    SELECT COUNT(*) AS open_cnt FROM tickets
                    WHERE guild_id = ? AND creator_id = ? AND status IN ('RESERVED', 'OPEN')
                    """,
                    (guild_id, creator_id),
                )
                cnt_row = await cur.fetchone()
                await cur.close()
                if cnt_row is not None and int(cnt_row["open_cnt"]) >= cfg.max_open_per_user:
                    raise TicketError(
                        f"You already have {cfg.max_open_per_user} open ticket(s) in this server."
                    )

                if cfg.cooldown_seconds > 0:
                    cd_expr = f"-{int(cfg.cooldown_seconds)} seconds"
                    cd_cur = await self.db.connection.execute(
                        """
                        SELECT 1 FROM tickets
                        WHERE guild_id = ? AND creator_id = ?
                          AND created_at > datetime('now', ?)
                        LIMIT 1
                        """,
                        (guild_id, creator_id, cd_expr),
                    )
                    cd_row = await cd_cur.fetchone()
                    await cd_cur.close()
                    if cd_row is not None:
                        raise TicketError(
                            f"Please wait {cfg.cooldown_seconds}s before creating another ticket."
                        )

                cur2 = await self.db.connection.execute(
                    "SELECT COALESCE(MAX(ticket_number), 0) + 1 AS next_num FROM tickets WHERE guild_id = ?",
                    (guild_id,),
                )
                num_row = await cur2.fetchone()
                await cur2.close()
                ticket_number = int(num_row["next_num"]) if num_row is not None else 1

                cur3 = await self.db.connection.execute(
                    """
                    INSERT INTO tickets (guild_id, ticket_number, creator_id, category_name, status)
                    VALUES (?, ?, ?, ?, 'RESERVED')
                    """,
                    (guild_id, ticket_number, creator_id, category_name.strip() or "General"),
                )
                await cur3.close()
                await self.db.connection.commit()

                cur4 = await self.db.connection.execute(
                    "SELECT * FROM tickets WHERE guild_id = ? AND ticket_number = ?",
                    (guild_id, ticket_number),
                )
                row = await cur4.fetchone()
                await cur4.close()
            except Exception:
                await self.db.connection.rollback()
                raise
        return _row_to_ticket(row)

    async def cleanup_stale_reservations(
        self,
        guild_id: int | None = None,
        *,
        expiry_minutes: int = 5,
    ) -> int:
        """Delete expired RESERVED tickets older than `expiry_minutes`."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        cutoff = f"-{int(expiry_minutes)} minutes"
        async with self.db._lock:
            if guild_id is not None:
                cur = await self.db.connection.execute(
                    "DELETE FROM tickets WHERE guild_id = ? AND status = 'RESERVED' AND created_at <= datetime('now', ?)",
                    (guild_id, cutoff),
                )
            else:
                cur = await self.db.connection.execute(
                    "DELETE FROM tickets WHERE status = 'RESERVED' AND created_at <= datetime('now', ?)",
                    (cutoff,),
                )
            deleted = cur.rowcount
            await cur.close()
            await self.db.connection.commit()
        return deleted

    async def finalize_ticket(self, guild_id: int, ticket_number: int, channel_id: int) -> TicketRecord:
        """Transition a RESERVED ticket to OPEN with its Discord channel_id."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            try:
                cur = await self.db.connection.execute(
                    """
                    UPDATE tickets SET channel_id = ?, status = 'OPEN'
                    WHERE guild_id = ? AND ticket_number = ? AND status = 'RESERVED'
                    """,
                    (channel_id, guild_id, ticket_number),
                )
                updated = cur.rowcount > 0
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
            if updated:
                self._open_ticket_channels.add(int(channel_id))
        if not updated:
            raise TicketError(f"Ticket #{ticket_number} is not in RESERVED state.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    async def release_reservation(self, guild_id: int, ticket_number: int) -> bool:
        """Release a RESERVED ticket if Discord channel creation failed."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            cur = await self.db.connection.execute(
                "DELETE FROM tickets WHERE guild_id = ? AND ticket_number = ? AND status = 'RESERVED'",
                (guild_id, ticket_number),
            )
            deleted = cur.rowcount > 0
            await cur.close()
            await self.db.connection.commit()
        return deleted

    async def get_ticket(self, guild_id: int, ticket_number: int) -> TicketRecord | None:
        row = await self.db.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND ticket_number = ?",
            (guild_id, ticket_number),
        )
        return _row_to_ticket(row) if row is not None else None

    async def get_ticket_by_channel(self, guild_id: int, channel_id: int) -> TicketRecord | None:
        row = await self.db.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND channel_id = ?",
            (guild_id, channel_id),
        )
        return _row_to_ticket(row) if row is not None else None

    async def claim_ticket(self, guild_id: int, ticket_number: int, staff_id: int) -> TicketRecord:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            cur = await self.db.connection.execute(
                """
                UPDATE tickets SET claimed_by = ?
                WHERE guild_id = ? AND ticket_number = ? AND status = 'OPEN' AND claimed_by IS NULL
                """,
                (staff_id, guild_id, ticket_number),
            )
            ok = cur.rowcount > 0
            await cur.close()
            await self.db.connection.commit()
        if not ok:
            raise TicketError(f"Ticket #{ticket_number} cannot be claimed (not OPEN or already claimed).")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    async def unclaim_ticket(self, guild_id: int, ticket_number: int) -> TicketRecord:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            cur = await self.db.connection.execute(
                """
                UPDATE tickets SET claimed_by = NULL
                WHERE guild_id = ? AND ticket_number = ? AND status = 'OPEN' AND claimed_by IS NOT NULL
                """,
                (guild_id, ticket_number),
            )
            ok = cur.rowcount > 0
            await cur.close()
            await self.db.connection.commit()
        if not ok:
            raise TicketError(f"Ticket #{ticket_number} is not currently claimed.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    async def close_ticket(
        self,
        guild_id: int,
        ticket_number: int,
        reason: str | None = None,
    ) -> TicketRecord:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        clean_reason = (reason or "No reason provided.").strip()[:500]
        async with self.db._lock:
            ch_cur = await self.db.connection.execute(
                "SELECT channel_id FROM tickets WHERE guild_id = ? AND ticket_number = ?",
                (guild_id, ticket_number),
            )
            try:
                ch_row = await ch_cur.fetchone()
            finally:
                await ch_cur.close()
            channel_id = int(ch_row["channel_id"]) if ch_row is not None and ch_row["channel_id"] is not None else None
            try:
                cur = await self.db.connection.execute(
                    """
                    UPDATE tickets
                    SET status = 'CLOSED', close_reason = ?, closed_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ? AND ticket_number = ? AND status = 'OPEN'
                    """,
                    (clean_reason, guild_id, ticket_number),
                )
                ok = cur.rowcount > 0
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
            if ok and channel_id is not None:
                self._open_ticket_channels.discard(channel_id)
        if not ok:
            raise TicketError(f"Ticket #{ticket_number} is not OPEN.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    async def reopen_ticket(self, guild_id: int, ticket_number: int) -> TicketRecord:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            ch_cur = await self.db.connection.execute(
                "SELECT channel_id FROM tickets WHERE guild_id = ? AND ticket_number = ?",
                (guild_id, ticket_number),
            )
            try:
                ch_row = await ch_cur.fetchone()
            finally:
                await ch_cur.close()
            channel_id = int(ch_row["channel_id"]) if ch_row is not None and ch_row["channel_id"] is not None else None
            try:
                cur = await self.db.connection.execute(
                    """
                    UPDATE tickets
                    SET status = 'OPEN', close_reason = NULL, closed_at = NULL
                    WHERE guild_id = ? AND ticket_number = ? AND status = 'CLOSED'
                    """,
                    (guild_id, ticket_number),
                )
                ok = cur.rowcount > 0
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
            if ok and channel_id is not None:
                self._open_ticket_channels.add(channel_id)
        if not ok:
            raise TicketError(f"Ticket #{ticket_number} is not CLOSED.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    async def delete_ticket(self, guild_id: int, ticket_number: int) -> TicketRecord:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            ch_cur = await self.db.connection.execute(
                "SELECT channel_id FROM tickets WHERE guild_id = ? AND ticket_number = ?",
                (guild_id, ticket_number),
            )
            try:
                ch_row = await ch_cur.fetchone()
            finally:
                await ch_cur.close()
            channel_id = int(ch_row["channel_id"]) if ch_row is not None and ch_row["channel_id"] is not None else None
            try:
                cur = await self.db.connection.execute(
                    """
                    UPDATE tickets SET status = 'DELETED'
                    WHERE guild_id = ? AND ticket_number = ? AND status IN ('OPEN', 'CLOSED')
                    """,
                    (guild_id, ticket_number),
                )
                ok = cur.rowcount > 0
                await cur.close()
                await self.db.connection.commit()
            except BaseException:
                await self._rollback_quietly()
                raise
            if ok and channel_id is not None:
                self._open_ticket_channels.discard(channel_id)
        if not ok:
            raise TicketError(f"Ticket #{ticket_number} cannot be deleted.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        assert ticket is not None
        return ticket

    # ------------------------------------------------------------------
    # Transcripts & Feedback
    # ------------------------------------------------------------------

    async def record_transcript(
        self,
        guild_id: int,
        ticket_number: int,
        message_count: int,
        generated_by: int,
        *,
        transcript_html: str = "",
        status: str = "GENERATED",
    ) -> int:
        return await self.db.execute(
            """
            INSERT INTO ticket_transcripts
                (guild_id, ticket_number, message_count, generated_by, transcript_html, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, ticket_number, message_count, generated_by, transcript_html, status),
        )

    async def get_latest_transcript(self, guild_id: int, ticket_number: int) -> Any:
        return await self.db.fetchone(
            """
            SELECT * FROM ticket_transcripts
            WHERE guild_id = ? AND ticket_number = ?
            ORDER BY id DESC LIMIT 1
            """,
            (guild_id, ticket_number),
        )

    async def list_transcripts(self, guild_id: int, ticket_number: int) -> list[Any]:
        return await self.db.fetchall(
            """
            SELECT * FROM ticket_transcripts
            WHERE guild_id = ? AND ticket_number = ?
            ORDER BY id ASC
            """,
            (guild_id, ticket_number),
        )

    async def submit_feedback(
        self,
        guild_id: int,
        ticket_number: int,
        user_id: int,
        rating: int,
        comment: str | None = None,
    ) -> TicketFeedback:
        if rating < 1 or rating > 5:
            raise TicketError("Rating must be between 1 and 5.")
        ticket = await self.get_ticket(guild_id, ticket_number)
        if ticket is None:
            raise TicketError(f"Ticket #{ticket_number} not found.")
        if ticket.status not in {"OPEN", "CLOSED"}:
            raise TicketError(f"Feedback cannot be submitted for a {ticket.status} ticket.")
        if ticket.creator_id != user_id:
            raise TicketError("Only the ticket creator can submit feedback.")

        clean_comment = comment.strip()[:500] if comment and comment.strip() else None
        try:
            await self.db.execute(
                """
                INSERT INTO ticket_feedback (guild_id, ticket_number, user_id, rating, comment)
                VALUES (?, ?, ?, ?, ?)
                """,
                (guild_id, ticket_number, user_id, rating, clean_comment),
            )
        except aiosqlite.IntegrityError as exc:
            raise TicketError("Feedback has already been submitted for this ticket.") from exc

        return TicketFeedback(
            guild_id=guild_id,
            ticket_number=ticket_number,
            user_id=user_id,
            rating=rating,
            comment=clean_comment,
        )

    async def get_feedback_stats(self, guild_id: int) -> tuple[int, float | None]:
        row = await self.db.fetchone(
            "SELECT COUNT(*) AS cnt, AVG(rating) AS avg_rating FROM ticket_feedback WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None or int(row["cnt"]) == 0:
            return 0, None
        return int(row["cnt"]), round(float(row["avg_rating"]), 2)

    async def list_feedback(
        self,
        guild_id: int,
        *,
        rating: int | None = None,
        limit: int = 10,
    ) -> list[TicketFeedback]:
        if rating is not None:
            if rating < 1 or rating > 5:
                raise TicketError("Rating filter must be between 1 and 5.")
            rows = await self.db.fetchall(
                """
                SELECT * FROM ticket_feedback
                WHERE guild_id = ? AND rating = ?
                ORDER BY id DESC LIMIT ?
                """,
                (guild_id, rating, limit),
            )
        else:
            rows = await self.db.fetchall(
                """
                SELECT * FROM ticket_feedback
                WHERE guild_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (guild_id, limit),
            )
        return [
            TicketFeedback(
                guild_id=int(r["guild_id"]),
                ticket_number=int(r["ticket_number"]),
                user_id=int(r["user_id"]),
                rating=int(r["rating"]),
                comment=r["comment"],
            )
            for r in rows
        ]
