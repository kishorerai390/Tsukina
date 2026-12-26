"""Ticket SLA monitoring, response/resolution tracking, and atomic escalation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tsukina.database import Database


@dataclass(frozen=True)
class SLAConfig:
    guild_id: int
    enabled: bool = False
    first_response_minutes: int = 30
    resolution_minutes: int = 240
    warning_percent: int = 80
    escalation_channel_id: int | None = None


class SLAService:
    """Persistent SQLite-backed SLA configuration and tracking service."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_config(self, guild_id: int) -> SLAConfig:
        row = await self.db.fetchone(
            "SELECT * FROM ticket_sla_configs WHERE guild_id = ?",
            (guild_id,),
        )
        if row is None:
            return SLAConfig(guild_id=guild_id)
        return SLAConfig(
            guild_id=int(row["guild_id"]),
            enabled=bool(row["enabled"]),
            first_response_minutes=int(row["first_response_minutes"]),
            resolution_minutes=int(row["resolution_minutes"]),
            warning_percent=int(row["warning_percent"]),
            escalation_channel_id=row["escalation_channel_id"],
        )

    async def update_config(self, guild_id: int, **fields: Any) -> SLAConfig:
        if not fields:
            return await self.get_config(guild_id)
        if "first_response_minutes" in fields:
            v = int(fields["first_response_minutes"])
            if v < 1 or v > 10080:
                raise ValueError("first_response_minutes must be between 1 and 10080.")
        if "resolution_minutes" in fields:
            v = int(fields["resolution_minutes"])
            if v < 1 or v > 43200:
                raise ValueError("resolution_minutes must be between 1 and 43200.")
        if "warning_percent" in fields:
            v = int(fields["warning_percent"])
            if v < 1 or v > 99:
                raise ValueError("warning_percent must be between 1 and 99.")

        cols = list(fields.keys())
        vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols)
        await self.db.execute(
            f"""
            INSERT INTO ticket_sla_configs (guild_id, {col_list})
            VALUES (?, {placeholders})
            ON CONFLICT(guild_id) DO UPDATE SET
                {updates},
                updated_at = CURRENT_TIMESTAMP
            """,
            (guild_id, *vals),
        )
        return await self.get_config(guild_id)

    async def record_staff_response(self, guild_id: int, ticket_number: int) -> bool:
        """Idempotently record the first staff response timestamp and duration."""
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            await self.db.connection.execute(
                "INSERT OR IGNORE INTO ticket_sla_tracking (guild_id, ticket_number) VALUES (?, ?)",
                (guild_id, ticket_number),
            )
            cur = await self.db.connection.execute(
                """
                UPDATE ticket_sla_tracking
                SET first_response_at = CURRENT_TIMESTAMP,
                    response_seconds = CAST(
                        (julianday(CURRENT_TIMESTAMP) - julianday(
                            (SELECT created_at FROM tickets WHERE guild_id = ? AND ticket_number = ?)
                        )) * 86400 AS INTEGER
                    )
                WHERE guild_id = ? AND ticket_number = ? AND first_response_at IS NULL
                """,
                (guild_id, ticket_number, guild_id, ticket_number),
            )
            updated = cur.rowcount > 0
            await cur.close()
            await self.db.connection.commit()
        return updated

    async def pause_sla(self, guild_id: int, ticket_number: int) -> None:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            await self.db.connection.execute(
                "INSERT OR IGNORE INTO ticket_sla_tracking (guild_id, ticket_number) VALUES (?, ?)",
                (guild_id, ticket_number),
            )
            await self.db.connection.execute(
                """
                UPDATE ticket_sla_tracking
                SET paused_at = CURRENT_TIMESTAMP
                WHERE guild_id = ? AND ticket_number = ? AND paused_at IS NULL
                """,
                (guild_id, ticket_number),
            )
            await self.db.connection.commit()

    async def resume_sla(self, guild_id: int, ticket_number: int) -> None:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            await self.db.connection.execute(
                """
                UPDATE ticket_sla_tracking
                SET total_paused_seconds = total_paused_seconds + MAX(
                        0,
                        CAST((julianday(CURRENT_TIMESTAMP) - julianday(paused_at)) * 86400 AS INTEGER)
                    ),
                    paused_at = NULL
                WHERE guild_id = ? AND ticket_number = ? AND paused_at IS NOT NULL
                """,
                (guild_id, ticket_number),
            )
            await self.db.connection.commit()

    async def claim_due_escalations(
        self,
        guild_id: int,
        *,
        lease_seconds: int = 30,
        max_attempts: int = 5,
    ) -> tuple[list[int], list[int]]:
        """Atomically claim open tickets due for SLA warning or escalation."""
        cfg = await self.get_config(guild_id)
        if not cfg.enabled or self.db.connection is None:
            return [], []

        warn_secs = int(cfg.first_response_minutes * 60 * (cfg.warning_percent / 100.0))
        esc_secs = cfg.first_response_minutes * 60
        lease_expr = f"+{int(lease_seconds)} seconds"

        async with self.db._lock:
            rows = await (
                await self.db.connection.execute(
                    """
                    SELECT t.ticket_number,
                           CAST((julianday(CURRENT_TIMESTAMP) - julianday(t.created_at)) * 86400 AS INTEGER)
                               - COALESCE(s.total_paused_seconds, 0) AS elapsed
                    FROM tickets t
                    LEFT JOIN ticket_sla_tracking s
                      ON t.guild_id = s.guild_id AND t.ticket_number = s.ticket_number
                    WHERE t.guild_id = ?
                      AND t.status = 'OPEN'
                      AND s.first_response_at IS NULL
                    """,
                    (guild_id,),
                )
            ).fetchall()

            to_warn: list[int] = []
            to_escalate: list[int] = []

            for r in rows:
                tnum = int(r["ticket_number"])
                elapsed = int(r["elapsed"] or 0)
                kind: str | None = None
                if elapsed >= esc_secs:
                    kind = "escalate"
                elif elapsed >= warn_secs:
                    kind = "warn"
                if kind is None:
                    continue

                notif = await (
                    await self.db.connection.execute(
                        "SELECT status, attempts, next_retry_at, lease_expires_at FROM ticket_sla_notifications "
                        "WHERE guild_id = ? AND ticket_number = ? AND kind = ?",
                        (guild_id, tnum, kind),
                    )
                ).fetchone()

                if notif is None:
                    await self.db.connection.execute(
                        """
                        INSERT INTO ticket_sla_notifications
                            (guild_id, ticket_number, kind, status, attempts, lease_expires_at)
                        VALUES (?, ?, ?, 'PROCESSING', 0, datetime('now', ?))
                        """,
                        (guild_id, tnum, kind, lease_expr),
                    )
                    claimed = True
                else:
                    cur_status = str(notif["status"])
                    if cur_status in {"DELIVERED", "PERMANENT_FAILURE"}:
                        claimed = False
                    elif cur_status == "PROCESSING":
                        cur = await self.db.connection.execute(
                            """
                            UPDATE ticket_sla_notifications
                            SET lease_expires_at = datetime('now', ?), updated_at = CURRENT_TIMESTAMP
                            WHERE guild_id = ? AND ticket_number = ? AND kind = ?
                              AND status = 'PROCESSING' AND lease_expires_at <= datetime('now')
                            """,
                            (lease_expr, guild_id, tnum, kind),
                        )
                        claimed = cur.rowcount > 0
                        await cur.close()
                    else:  # RETRYABLE_FAILURE
                        cur = await self.db.connection.execute(
                            """
                            UPDATE ticket_sla_notifications
                            SET status = 'PROCESSING', lease_expires_at = datetime('now', ?), updated_at = CURRENT_TIMESTAMP
                            WHERE guild_id = ? AND ticket_number = ? AND kind = ?
                              AND status = 'RETRYABLE_FAILURE'
                              AND attempts < ?
                              AND (next_retry_at IS NULL OR next_retry_at <= datetime('now'))
                            """,
                            (lease_expr, guild_id, tnum, kind, max_attempts),
                        )
                        claimed = cur.rowcount > 0
                        await cur.close()

                if claimed:
                    if kind == "escalate":
                        to_escalate.append(tnum)
                    else:
                        to_warn.append(tnum)

            await self.db.connection.commit()
        return to_warn, to_escalate

    async def mark_notification_delivered(
        self,
        guild_id: int,
        ticket_number: int,
        kind: str,
    ) -> None:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            await self.db.connection.execute(
                """
                UPDATE ticket_sla_notifications
                SET status = 'DELIVERED', last_error = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE guild_id = ? AND ticket_number = ? AND kind = ?
                """,
                (guild_id, ticket_number, kind),
            )
            await self.db.connection.execute(
                "INSERT OR IGNORE INTO ticket_sla_tracking (guild_id, ticket_number) VALUES (?, ?)",
                (guild_id, ticket_number),
            )
            if kind == "escalate":
                await self.db.connection.execute(
                    "UPDATE ticket_sla_tracking SET escalated = 1, warned = 1 WHERE guild_id = ? AND ticket_number = ?",
                    (guild_id, ticket_number),
                )
            else:
                await self.db.connection.execute(
                    "UPDATE ticket_sla_tracking SET warned = 1 WHERE guild_id = ? AND ticket_number = ?",
                    (guild_id, ticket_number),
                )
            await self.db.connection.commit()

    async def mark_notification_failed(
        self,
        guild_id: int,
        ticket_number: int,
        kind: str,
        error: str,
        *,
        max_attempts: int = 5,
    ) -> str:
        if self.db.connection is None:
            raise RuntimeError("Database is not connected.")
        async with self.db._lock:
            row = await (
                await self.db.connection.execute(
                    "SELECT attempts FROM ticket_sla_notifications WHERE guild_id = ? AND ticket_number = ? AND kind = ?",
                    (guild_id, ticket_number, kind),
                )
            ).fetchone()
            attempts = (int(row["attempts"]) if row is not None else 0) + 1
            if attempts >= max_attempts:
                new_status = "PERMANENT_FAILURE"
                await self.db.connection.execute(
                    """
                    UPDATE ticket_sla_notifications
                    SET status = ?, attempts = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ? AND ticket_number = ? AND kind = ?
                    """,
                    (new_status, attempts, error[:500], guild_id, ticket_number, kind),
                )
            else:
                new_status = "RETRYABLE_FAILURE"
                backoff = min(300, 15 * (2 ** (attempts - 1)))
                await self.db.connection.execute(
                    """
                    UPDATE ticket_sla_notifications
                    SET status = ?, attempts = ?, next_retry_at = datetime('now', ?),
                        last_error = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ? AND ticket_number = ? AND kind = ?
                    """,
                    (new_status, attempts, f"+{backoff} seconds", error[:500], guild_id, ticket_number, kind),
                )
            await self.db.connection.commit()
        return new_status

    async def list_enabled_guilds(self) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT guild_id FROM ticket_sla_configs WHERE enabled = 1"
        )
        return [int(r["guild_id"]) for r in rows]

    async def get_sla_report(self, guild_id: int) -> dict[str, Any]:
        row = await self.db.fetchone(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN escalated = 1 THEN 1 ELSE 0 END) AS breached,
                   AVG(response_seconds) AS avg_resp
            FROM ticket_sla_tracking
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        total = int(row["total"]) if row and row["total"] else 0
        breached = int(row["breached"]) if row and row["breached"] else 0
        avg_resp = round(float(row["avg_resp"]), 1) if row and row["avg_resp"] is not None else None
        return {"total": total, "breached": breached, "avg_response_seconds": avg_resp}
