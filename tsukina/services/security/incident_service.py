"""Structured security incident lifecycle service."""

from __future__ import annotations

from typing import Any

from tsukina.repositories.security_repository import SecurityIncident, SecurityRepository


class IncidentService:
    """Persists and queries guild-scoped security incidents."""

    def __init__(self, repo: SecurityRepository) -> None:
        self.repo = repo

    async def record(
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
        return await self.repo.create_incident(
            guild_id,
            module=module,
            severity=severity,
            actor_id=actor_id,
            target_id=target_id,
            confidence=confidence,
            action_taken=action_taken,
            details=details,
        )

    async def list_recent(self, guild_id: int, *, limit: int = 10) -> list[SecurityIncident]:
        return await self.repo.list_incidents(guild_id, limit=limit)
