"""Coordinates persistent incident logging, audit trail writes, and alert notifications."""

from __future__ import annotations

import logging
from typing import Any

import discord

from tsukina.database import Database
from tsukina.repositories.security_repository import SecurityIncident
from tsukina.services.security.incident_service import IncidentService
from tsukina.services.security.notification_service import SecurityNotificationService

logger = logging.getLogger(__name__)


class SecurityAuditService:
    """Single entry point to record security incidents and emit audit/alert trails."""

    def __init__(
        self,
        db: Database,
        incidents: IncidentService,
        notifications: SecurityNotificationService,
    ) -> None:
        self.db = db
        self.incidents = incidents
        self.notifications = notifications

    async def log_incident(
        self,
        guild: discord.Guild,
        *,
        module: str,
        severity: str,
        actor_id: int | None = None,
        target_id: int | None = None,
        confidence: float = 0.0,
        action_taken: str = "log",
        details: dict[str, Any] | None = None,
        notify: bool = True,
    ) -> SecurityIncident:
        incident = await self.incidents.record(
            guild.id,
            module=module,
            severity=severity,
            actor_id=actor_id,
            target_id=target_id,
            confidence=confidence,
            action_taken=action_taken,
            details=details,
        )
        try:
            await self.db.log_audit(
                guild.id,
                actor_id,
                f"security.{incident.module}",
                f"incident={incident.id} severity={incident.severity} action={incident.action_taken}",
            )
        except Exception as exc:
            logger.warning("Failed to record security audit log for incident #%s: %s", incident.id, exc)

        if notify:
            await self.notifications.notify_incident(guild, incident)
        return incident
