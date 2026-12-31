"""Regression tests for Automod configuration caching."""

from __future__ import annotations

from pathlib import Path

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.automod.cog import Automod
from tsukina.database import Database


@pytest.mark.asyncio
async def test_automod_config_cache_and_write_invalidation(tmp_path: Path) -> None:
    db = Database(tmp_path / "automod_cache.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)

    original_fetchone = db.fetchone
    fetch_count = 0

    async def counted_fetchone(query: str, parameters=()):
        nonlocal fetch_count
        fetch_count += 1
        return await original_fetchone(query, parameters)

    db.fetchone = counted_fetchone  # type: ignore[method-assign]

    first = await cog.get_config(123)
    second = await cog.get_config(123)
    assert first.enabled is False
    assert second is first
    assert fetch_count == 1

    await cog.set_enabled(123, True)
    updated = await cog.get_config(123)
    assert updated.enabled is True
    assert fetch_count == 2

    await cog.update_threshold(123, "mentions_threshold", 9)
    updated_threshold = await cog.get_config(123)
    assert updated_threshold.mentions_threshold == 9
    assert fetch_count == 3

    await cog.toggle_exempt_role(123, 456)
    updated_roles = await cog.get_config(123)
    assert updated_roles.exempt_roles == (456,)
    assert fetch_count == 4  # toggle uses the cached config, then refreshes after its write

    await db.close()
    await bot.close()
