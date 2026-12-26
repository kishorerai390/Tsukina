"""Suggestions & community feedback service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tsukina.database import Database

VALID_STATUSES: tuple[str, ...] = (
    "pending",
    "under_review",
    "approved",
    "rejected",
    "implemented",
)


@dataclass(frozen=True, slots=True)
class SuggestionConfig:
    guild_id: int
    suggestion_channel_id: int | None = None
    review_channel_id: int | None = None
    staff_role_id: int | None = None
    notify_author: bool = True
    allow_voting: bool = True
    allow_edit_pending: bool = True


@dataclass(frozen=True, slots=True)
class VoteSummary:
    upvotes: int = 0
    downvotes: int = 0

    @property
    def score(self) -> int:
        return self.upvotes - self.downvotes


@dataclass(frozen=True, slots=True)
class SuggestionRecord:
    id: int
    guild_id: int
    author_id: int
    content: str
    status: str
    staff_id: int | None = None
    staff_response: str | None = None
    channel_id: int | None = None
    message_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    upvotes: int = 0
    downvotes: int = 0

    @property
    def score(self) -> int:
        return self.upvotes - self.downvotes


@dataclass(frozen=True, slots=True)
class SuggestionHistoryEntry:
    id: int
    suggestion_id: int
    guild_id: int
    actor_id: int
    action: str
    details: str | None
    created_at: str | None


class SuggestionService:
    """Guild-scoped SQLite service for suggestions, votes, config, and history."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_config(self, guild_id: int) -> SuggestionConfig:
        row = await self.db.fetchone(
            "SELECT * FROM suggestion_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            return SuggestionConfig(guild_id=guild_id)
        return SuggestionConfig(
            guild_id=guild_id,
            suggestion_channel_id=row["suggestion_channel_id"],
            review_channel_id=row["review_channel_id"],
            staff_role_id=row["staff_role_id"],
            notify_author=bool(row["notify_author"]),
            allow_voting=bool(row["allow_voting"]),
            allow_edit_pending=bool(row["allow_edit_pending"]),
        )

    async def update_config(self, guild_id: int, **fields: Any) -> SuggestionConfig:
        cfg = await self.get_config(guild_id)
        suggestion_channel_id = fields.get("suggestion_channel_id", cfg.suggestion_channel_id)
        review_channel_id = fields.get("review_channel_id", cfg.review_channel_id)
        staff_role_id = fields.get("staff_role_id", cfg.staff_role_id)
        notify_author = bool(fields.get("notify_author", cfg.notify_author))
        allow_voting = bool(fields.get("allow_voting", cfg.allow_voting))
        allow_edit_pending = bool(fields.get("allow_edit_pending", cfg.allow_edit_pending))

        async with self.db._lock:
            assert self.db.connection is not None
            await self.db.connection.execute(
                """
                INSERT INTO suggestion_configs (
                    guild_id, suggestion_channel_id, review_channel_id, staff_role_id,
                    notify_author, allow_voting, allow_edit_pending, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(guild_id) DO UPDATE SET
                    suggestion_channel_id = excluded.suggestion_channel_id,
                    review_channel_id = excluded.review_channel_id,
                    staff_role_id = excluded.staff_role_id,
                    notify_author = excluded.notify_author,
                    allow_voting = excluded.allow_voting,
                    allow_edit_pending = excluded.allow_edit_pending,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    guild_id,
                    suggestion_channel_id,
                    review_channel_id,
                    staff_role_id,
                    int(notify_author),
                    int(allow_voting),
                    int(allow_edit_pending),
                ),
            )
            await self.db.connection.commit()
        return await self.get_config(guild_id)

    async def create_suggestion(
        self,
        guild_id: int,
        author_id: int,
        content: str,
        *,
        channel_id: int | None = None,
        message_id: int | None = None,
    ) -> SuggestionRecord:
        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Suggestion content cannot be empty.")
        if len(cleaned) > 2000:
            raise ValueError("Suggestion content cannot exceed 2000 characters.")

        async with self.db._lock:
            assert self.db.connection is not None
            cursor = await self.db.connection.execute(
                """
                INSERT INTO suggestions (
                    guild_id, author_id, content, status, channel_id, message_id
                ) VALUES (?, ?, ?, 'pending', ?, ?)
                """,
                (guild_id, author_id, cleaned, channel_id, message_id),
            )
            suggestion_id = int(cursor.lastrowid)
            await self.db.connection.execute(
                """
                INSERT INTO suggestion_history (suggestion_id, guild_id, actor_id, action, details)
                VALUES (?, ?, ?, 'created', NULL)
                """,
                (suggestion_id, guild_id, author_id),
            )
            await self.db.connection.commit()

        rec = await self.get_suggestion(guild_id, suggestion_id)
        assert rec is not None
        return rec

    async def set_message_location(
        self,
        guild_id: int,
        suggestion_id: int,
        channel_id: int,
        message_id: int,
    ) -> bool:
        async with self.db._lock:
            assert self.db.connection is not None
            cursor = await self.db.connection.execute(
                """
                UPDATE suggestions
                SET channel_id = ?, message_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND guild_id = ?
                """,
                (channel_id, message_id, suggestion_id, guild_id),
            )
            await self.db.connection.commit()
            return cursor.rowcount > 0

    async def get_suggestion(self, guild_id: int, suggestion_id: int) -> SuggestionRecord | None:
        if suggestion_id <= 0:
            return None
        row = await self.db.fetchone(
            """
            SELECT s.*,
                   COALESCE(SUM(CASE WHEN v.vote = 1 THEN 1 ELSE 0 END), 0) AS upvotes,
                   COALESCE(SUM(CASE WHEN v.vote = -1 THEN 1 ELSE 0 END), 0) AS downvotes
            FROM suggestions s
            LEFT JOIN suggestion_votes v
              ON v.suggestion_id = s.id AND v.guild_id = s.guild_id
            WHERE s.id = ? AND s.guild_id = ?
            GROUP BY s.id
            """,
            (suggestion_id, guild_id),
        )
        if row is None:
            return None
        return self._row_to_record(row)

    async def list_member_suggestions(
        self,
        guild_id: int,
        author_id: int,
        *,
        limit: int = 20,
    ) -> list[SuggestionRecord]:
        rows = await self.db.fetchall(
            """
            SELECT s.*,
                   COALESCE(SUM(CASE WHEN v.vote = 1 THEN 1 ELSE 0 END), 0) AS upvotes,
                   COALESCE(SUM(CASE WHEN v.vote = -1 THEN 1 ELSE 0 END), 0) AS downvotes
            FROM suggestions s
            LEFT JOIN suggestion_votes v
              ON v.suggestion_id = s.id AND v.guild_id = s.guild_id
            WHERE s.guild_id = ? AND s.author_id = ?
            GROUP BY s.id
            ORDER BY s.id DESC
            LIMIT ?
            """,
            (guild_id, author_id, max(1, min(limit, 50))),
        )
        return [self._row_to_record(r) for r in rows]

    async def list_pending_suggestions(
        self,
        guild_id: int,
        *,
        limit: int = 20,
    ) -> list[SuggestionRecord]:
        rows = await self.db.fetchall(
            """
            SELECT s.*,
                   COALESCE(SUM(CASE WHEN v.vote = 1 THEN 1 ELSE 0 END), 0) AS upvotes,
                   COALESCE(SUM(CASE WHEN v.vote = -1 THEN 1 ELSE 0 END), 0) AS downvotes
            FROM suggestions s
            LEFT JOIN suggestion_votes v
              ON v.suggestion_id = s.id AND v.guild_id = s.guild_id
            WHERE s.guild_id = ? AND s.status IN ('pending', 'under_review')
            GROUP BY s.id
            ORDER BY s.id ASC
            LIMIT ?
            """,
            (guild_id, max(1, min(limit, 50))),
        )
        return [self._row_to_record(r) for r in rows]

    async def cast_vote(
        self,
        guild_id: int,
        suggestion_id: int,
        user_id: int,
        vote: int,
    ) -> tuple[VoteSummary, str]:
        if vote not in (1, -1):
            raise ValueError("Vote must be 1 or -1.")
        cfg = await self.get_config(guild_id)
        if not cfg.allow_voting:
            raise PermissionError("Voting is disabled in this server.")

        async with self.db._lock:
            assert self.db.connection is not None
            exists = await (
                await self.db.connection.execute(
                    "SELECT id FROM suggestions WHERE id = ? AND guild_id = ?",
                    (suggestion_id, guild_id),
                )
            ).fetchone()
            if exists is None:
                raise LookupError(f"Suggestion #{suggestion_id} not found.")

            existing = await (
                await self.db.connection.execute(
                    "SELECT vote FROM suggestion_votes WHERE suggestion_id = ? AND user_id = ?",
                    (suggestion_id, user_id),
                )
            ).fetchone()

            if existing is None:
                await self.db.connection.execute(
                    """
                    INSERT INTO suggestion_votes (suggestion_id, guild_id, user_id, vote, updated_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (suggestion_id, guild_id, user_id, vote),
                )
                action = "added"
            elif int(existing["vote"]) == vote:
                await self.db.connection.execute(
                    "DELETE FROM suggestion_votes WHERE suggestion_id = ? AND user_id = ?",
                    (suggestion_id, user_id),
                )
                action = "removed"
            else:
                await self.db.connection.execute(
                    """
                    UPDATE suggestion_votes
                    SET vote = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE suggestion_id = ? AND user_id = ?
                    """,
                    (vote, suggestion_id, user_id),
                )
                action = "changed"

            await self.db.connection.commit()

        summary = await self.get_vote_summary(guild_id, suggestion_id)
        return summary, action

    async def get_vote_summary(self, guild_id: int, suggestion_id: int) -> VoteSummary:
        row = await self.db.fetchone(
            """
            SELECT
                COALESCE(SUM(CASE WHEN vote = 1 THEN 1 ELSE 0 END), 0) AS upvotes,
                COALESCE(SUM(CASE WHEN vote = -1 THEN 1 ELSE 0 END), 0) AS downvotes
            FROM suggestion_votes
            WHERE guild_id = ? AND suggestion_id = ?
            """,
            (guild_id, suggestion_id),
        )
        if row is None:
            return VoteSummary()
        return VoteSummary(upvotes=int(row["upvotes"]), downvotes=int(row["downvotes"]))

    async def update_status(
        self,
        guild_id: int,
        suggestion_id: int,
        *,
        status: str,
        staff_id: int,
        response: str | None = None,
    ) -> SuggestionRecord:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid suggestion status: {status!r}")
        if staff_id <= 0:
            raise PermissionError("Valid staff_id is required to change suggestion status.")

        cleaned_response = response.strip() if response else None

        async with self.db._lock:
            assert self.db.connection is not None
            row = await (
                await self.db.connection.execute(
                    "SELECT status FROM suggestions WHERE id = ? AND guild_id = ?",
                    (suggestion_id, guild_id),
                )
            ).fetchone()
            if row is None:
                raise LookupError(f"Suggestion #{suggestion_id} not found.")

            await self.db.connection.execute(
                """
                UPDATE suggestions
                SET status = ?, staff_id = ?, staff_response = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND guild_id = ?
                """,
                (status, staff_id, cleaned_response, suggestion_id, guild_id),
            )
            details = f"status={status}" + (f" | {cleaned_response}" if cleaned_response else "")
            await self.db.connection.execute(
                """
                INSERT INTO suggestion_history (suggestion_id, guild_id, actor_id, action, details)
                VALUES (?, ?, ?, 'status_changed', ?)
                """,
                (suggestion_id, guild_id, staff_id, details),
            )
            await self.db.connection.commit()

        rec = await self.get_suggestion(guild_id, suggestion_id)
        assert rec is not None
        return rec

    async def edit_pending_content(
        self,
        guild_id: int,
        suggestion_id: int,
        author_id: int,
        new_content: str,
    ) -> SuggestionRecord:
        cleaned = new_content.strip()
        if not cleaned:
            raise ValueError("Suggestion content cannot be empty.")
        if len(cleaned) > 2000:
            raise ValueError("Suggestion content cannot exceed 2000 characters.")
        cfg = await self.get_config(guild_id)
        if not cfg.allow_edit_pending:
            raise PermissionError("Editing pending suggestions is disabled in this server.")

        async with self.db._lock:
            assert self.db.connection is not None
            row = await (
                await self.db.connection.execute(
                    "SELECT author_id, status FROM suggestions WHERE id = ? AND guild_id = ?",
                    (suggestion_id, guild_id),
                )
            ).fetchone()
            if row is None:
                raise LookupError(f"Suggestion #{suggestion_id} not found.")
            if int(row["author_id"]) != author_id:
                raise PermissionError("Only the suggestion author can edit this suggestion.")
            if row["status"] != "pending":
                raise ValueError("Only pending suggestions can be edited.")

            await self.db.connection.execute(
                """
                UPDATE suggestions
                SET content = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND guild_id = ?
                """,
                (cleaned, suggestion_id, guild_id),
            )
            await self.db.connection.execute(
                """
                INSERT INTO suggestion_history (suggestion_id, guild_id, actor_id, action, details)
                VALUES (?, ?, ?, 'edited', NULL)
                """,
                (suggestion_id, guild_id, author_id),
            )
            await self.db.connection.commit()

        rec = await self.get_suggestion(guild_id, suggestion_id)
        assert rec is not None
        return rec

    async def get_history(self, guild_id: int, suggestion_id: int) -> list[SuggestionHistoryEntry]:
        rows = await self.db.fetchall(
            """
            SELECT * FROM suggestion_history
            WHERE guild_id = ? AND suggestion_id = ?
            ORDER BY id ASC
            """,
            (guild_id, suggestion_id),
        )
        return [
            SuggestionHistoryEntry(
                id=int(r["id"]),
                suggestion_id=int(r["suggestion_id"]),
                guild_id=int(r["guild_id"]),
                actor_id=int(r["actor_id"]),
                action=str(r["action"]),
                details=r["details"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_record(row: Any) -> SuggestionRecord:
        return SuggestionRecord(
            id=int(row["id"]),
            guild_id=int(row["guild_id"]),
            author_id=int(row["author_id"]),
            content=str(row["content"]),
            status=str(row["status"]),
            staff_id=row["staff_id"],
            staff_response=row["staff_response"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            upvotes=int(row["upvotes"]),
            downvotes=int(row["downvotes"]),
        )
