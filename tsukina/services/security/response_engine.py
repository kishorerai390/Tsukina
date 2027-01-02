"""Fail-safe automated security response engine bridging ModerationService."""

from __future__ import annotations

import logging
from datetime import timedelta

import discord

from tsukina.services.moderation_service import ModerationService
from tsukina.services.security.audit_service import SecurityAuditService
from tsukina.services.security.permission_service import PermissionService
from tsukina.services.security.threat_analyzer import ThreatAssessment
from tsukina.services.security.whitelist_service import WhitelistService

logger = logging.getLogger(__name__)


class ResponseEngine:
    """Executes conservative, hierarchy-checked enforcement actions and records incidents."""

    def __init__(
        self,
        moderation: ModerationService,
        whitelist: WhitelistService,
        audit: SecurityAuditService,
    ) -> None:
        self.moderation = moderation
        self.whitelist = whitelist
        self.audit = audit

    async def respond(
        self,
        guild: discord.Guild,
        assessment: ThreatAssessment,
        *,
        actor: discord.Member | None = None,
        target_id: int | None = None,
        reason: str = "Automated security response",
        timeout_seconds: int = 600,
    ) -> str:
        """Apply the recommended action if safe and permitted; always returns the action actually taken."""
        action = assessment.recommended_action
        actor_id = actor.id if actor is not None else None

        if actor is not None and await self.whitelist.is_member_trusted(actor):
            action = "log_trusted"
        elif actor is not None and action in {"timeout", "kick", "ban"}:
            allowed, deny_reason = PermissionService.can_bot_act_on_member(guild, actor)
            if not allowed:
                logger.warning(
                    "Security response downgraded to log in guild %s (module=%s): %s",
                    guild.id,
                    assessment.module,
                    deny_reason,
                )
                action = "log"
            else:
                try:
                    if action == "timeout":
                        await actor.timeout(timedelta(seconds=timeout_seconds), reason=reason)
                    elif action == "kick":
                        await actor.kick(reason=reason)
                    elif action == "ban":
                        await actor.ban(reason=reason, delete_message_seconds=0)
                    bot_id = guild.me.id if getattr(guild, "me", None) is not None else 0
                    try:
                        await self.moderation.create_case(
                            guild_id=guild.id,
                            target_id=actor.id,
                            moderator_id=bot_id,
                            action=action,
                            reason=reason,
                            duration_seconds=timeout_seconds if action == "timeout" else None,
                        )
                    except Exception as exc:
                        logger.warning("Failed to persist moderation case for security action: %s", exc)
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning(
                        "Discord denied security action `%s` in guild %s: %s",
                        action,
                        guild.id,
                        exc,
                    )
                    action = "log"

        await self.audit.log_incident(
            guild,
            module=assessment.module,
            severity=assessment.severity,
            actor_id=actor_id,
            target_id=target_id,
            confidence=assessment.confidence,
            action_taken=action,
            details={"score": assessment.score, "reasons": list(assessment.reasons)},
        )
        return action
