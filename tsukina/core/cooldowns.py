"""Per-user and per-guild cooldown management."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Literal

from discord.ext import commands

from tsukina.core.errors import CommandCooldownError


class CooldownManager:
    """In-memory sliding-window cooldown tracker for user and guild scopes."""

    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str, int], deque[float]] = defaultdict(deque)

    def check_and_trigger(
        self,
        command_name: str,
        scope: Literal["user", "guild"],
        scope_id: int,
        rate: int,
        per: float,
    ) -> float:
        """Record a usage if allowed; raise CommandCooldownError if rate-limited."""
        now = time.monotonic()
        key = (command_name, scope, scope_id)
        bucket = self._buckets[key]

        while bucket and now - bucket[0] >= per:
            bucket.popleft()

        if len(bucket) >= rate:
            retry_after = max(0.0, per - (now - bucket[0]))
            raise CommandCooldownError(retry_after=retry_after, scope=scope)

        bucket.append(now)
        return 0.0

    def reset(self, command_name: str | None = None) -> None:
        """Reset all cooldowns or those for a specific command."""
        if command_name is None:
            self._buckets.clear()
            return
        keys = [k for k in self._buckets if k[0] == command_name]
        for k in keys:
            del self._buckets[k]


def scoped_cooldown(
    rate: int,
    per: float,
    scope: Literal["user", "guild"] = "user",
):
    """Command check applying per-user or per-guild cooldowns via bot.cooldowns."""

    async def predicate(ctx: commands.Context) -> bool:
        manager: CooldownManager | None = getattr(ctx.bot, "cooldowns", None)
        if manager is None:
            return True
        if scope == "guild":
            scope_id = ctx.guild.id if ctx.guild is not None else ctx.author.id
        else:
            scope_id = ctx.author.id
        cmd_name = ctx.command.qualified_name if ctx.command else "unknown"
        manager.check_and_trigger(cmd_name, scope, scope_id, rate, per)
        return True

    return commands.check(predicate)
