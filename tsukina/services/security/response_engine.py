"""Fail-safe automated security response engine bridging ModerationService."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import timedelta

import discord

from tsukina.services.moderation_service import ModerationService
from tsukina.services.security.audit_service import SecurityAuditService
from tsukina.services.security.permission_service import PermissionService
from tsukina.services.security.threat_analyzer import ThreatAssessment
from tsukina.services.security.whitelist_service import WhitelistService
from tsukina.utils.time import MAX_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

_PUNISH_ACTIONS: frozenset[str] = frozenset({"warn", "timeout", "kick", "ban"})


class ResponseEngine:
    """Executes conservative, permission-verified enforcement actions and records actual outcomes."""

    def __init__(
        self,
        moderation: ModerationService,
        whitelist: WhitelistService,
        audit: SecurityAuditService,
        *,
        dedup_ttl: float = 10.0,
        max_dedup_entries: int = 2048,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.moderation = moderation
        self.whitelist = whitelist
        self.audit = audit
        self._dedup_ttl = dedup_ttl
        self._max_dedup_entries = max(1, max_dedup_entries)
        self._now_fn = now_fn
        self._recent_actions: OrderedDict[tuple[int, str, int, int | None, str], float] = OrderedDict()

    def _is_duplicate(
        self,
        guild_id: int,
        module: str,
        actor_id: int,
        target_id: int | None,
        action: str,
    ) -> bool:
        now = self._now_fn()
        key = (guild_id, module, actor_id, target_id, action)
        ts = self._recent_actions.get(key)
        if ts is not None and (now - ts) < self._dedup_ttl:
            self._recent_actions.move_to_end(key)
            return True
        return False

    def _mark_executed(
        self,
        guild_id: int,
        module: str,
        actor_id: int,
        target_id: int | None,
        action: str,
    ) -> None:
        key = (guild_id, module, actor_id, target_id, action)
        self._recent_actions[key] = self._now_fn()
        self._recent_actions.move_to_end(key)
        while len(self._recent_actions) > self._max_dedup_entries:
            self._recent_actions.popitem(last=False)

    async def _log_incident_safe(
        self,
        guild: discord.Guild,
        *,
        assessment: ThreatAssessment,
        actor_id: int | None,
        target_id: int | None,
        action_taken: str,
        extra_reasons: tuple[str, ...] = (),
    ) -> None:
        details = {
            "score": assessment.score,
            "recommended_action": assessment.recommended_action,
            "reasons": list((*assessment.reasons, *extra_reasons)),
        }
        try:
            await self.audit.log_incident(
                guild,
                module=assessment.module,
                severity=assessment.severity,
                actor_id=actor_id,
                target_id=target_id,
                confidence=assessment.confidence,
                action_taken=action_taken,
                details=details,
            )
        except Exception as exc:
            logger.warning(
                "Failed to persist security incident in guild %s (module=%s action=%s): %s",
                guild.id,
                assessment.module,
                action_taken,
                exc,
            )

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
        """Execute the recommended action only when verified, permitted, and non-duplicate.

        Always returns the action that was actually executed (never claims an unexecuted
        punishment succeeded).
        """
        requested = (assessment.recommended_action or "log").strip().lower()
        actor_id = actor.id if actor is not None else None
        extra_reasons: list[str] = []
        action_taken = "log"

        if requested not in _PUNISH_ACTIONS:
            action_taken = "log"
        elif actor is None:
            # Missing actor attribution must never result in or record an unverified punishment.
            extra_reasons.append("missing_actor_attribution")
            action_taken = "log"
        elif await self.whitelist.is_member_trusted(actor):
            action_taken = "log_trusted"
        elif self._is_duplicate(guild.id, assessment.module, actor.id, target_id, requested):
            extra_reasons.append("duplicate_suppressed")
            action_taken = "log_duplicate"
        else:
            allowed, deny_reason = PermissionService.can_bot_execute_action(guild, actor, requested)
            if not allowed:
                logger.warning(
                    "Security response downgraded to log in guild %s (module=%s requested=%s): %s",
                    guild.id,
                    assessment.module,
                    requested,
                    deny_reason,
                )
                extra_reasons.append(f"downgraded:{deny_reason}")
                action_taken = "log"
            else:
                safe_timeout = max(1, min(MAX_TIMEOUT_SECONDS, int(timeout_seconds)))
                safe_reason = (reason or "Automated security response").strip()[:450]
                bot_id = guild.me.id if getattr(guild, "me", None) is not None else 0
                executed = False
                try:
                    if requested == "warn":
                        # Warnings are persisted directly in moderation_cases; only mark executed if DB write succeeds.
                        await self.moderation.create_case(
                            guild_id=guild.id,
                            target_id=actor.id,
                            moderator_id=bot_id,
                            action="warn",
                            reason=safe_reason,
                            duration_seconds=None,
                        )
                        executed = True
                    elif requested == "timeout":
                        await actor.timeout(timedelta(seconds=safe_timeout), reason=safe_reason)
                        executed = True
                    elif requested == "kick":
                        await actor.kick(reason=safe_reason)
                        executed = True
                    elif requested == "ban":
                        await actor.ban(reason=safe_reason, delete_message_seconds=0)
                        executed = True
                except asyncio.CancelledError:
                    if executed:
                        self._mark_executed(guild.id, assessment.module, actor.id, target_id, requested)
                    raise
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning(
                        "Discord denied security action `%s` in guild %s: %s",
                        requested,
                        guild.id,
                        exc,
                    )
                    extra_reasons.append(f"discord_error:{type(exc).__name__}")
                    action_taken = "log"
                except Exception as exc:
                    logger.warning(
                        "Failed to execute security action `%s` in guild %s: %s",
                        requested,
                        guild.id,
                        exc,
                    )
                    extra_reasons.append(f"execution_error:{type(exc).__name__}")
                    action_taken = "log"
                else:
                    action_taken = requested
                    self._mark_executed(guild.id, assessment.module, actor.id, target_id, requested)
                    if requested in {"timeout", "kick", "ban"}:
                        try:
                            await self.moderation.create_case(
                                guild_id=guild.id,
                                target_id=actor.id,
                                moderator_id=bot_id,
                                action=requested,
                                reason=safe_reason,
                                duration_seconds=safe_timeout if requested == "timeout" else None,
                            )
                        except Exception as exc:
                            logger.warning(
                                "Security action `%s` executed but moderation case failed in guild %s: %s",
                                requested,
                                guild.id,
                                exc,
                            )

        await self._log_incident_safe(
            guild,
            assessment=assessment,
            actor_id=actor_id,
            target_id=target_id,
            action_taken=action_taken,
            extra_reasons=tuple(extra_reasons),
        )
        return action_taken
