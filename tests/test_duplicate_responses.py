"""Regression tests for duplicate command responses and extension reloading."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.general import General
from tsukina.core.cooldowns import CooldownManager


def _make_ctx(bot: commands.Bot, *, user_id: int = 1) -> MagicMock:
    ctx = MagicMock(spec=commands.Context)
    ctx.bot = bot
    ctx.author = MagicMock(spec=discord.User)
    ctx.author.id = user_id
    ctx.guild = None
    sent_msg = MagicMock()
    sent_msg.edit = AsyncMock()
    ctx.send = AsyncMock(return_value=sent_msg)
    return ctx


@pytest.mark.asyncio
async def test_ping_produces_single_response() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.cooldowns = CooldownManager()
    cog = General(bot)

    ctx = _make_ctx(bot)
    await cog.ping.callback(cog, ctx)

    assert ctx.send.await_count == 1
    assert ctx.send.return_value.edit.await_count == 1
    await bot.close()


@pytest.mark.asyncio
async def test_about_produces_single_response() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.cooldowns = CooldownManager()
    cog = General(bot)

    ctx = _make_ctx(bot)
    await cog.about.callback(cog, ctx)

    assert ctx.send.await_count == 1
    await bot.close()


@pytest.mark.asyncio
async def test_extension_reload_does_not_duplicate_commands() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    await bot.load_extension("tsukina.cogs.general")
    initial_names = sorted(c.name for c in bot.commands)

    await bot.reload_extension("tsukina.cogs.general")
    reloaded_names = sorted(c.name for c in bot.commands)

    assert initial_names == reloaded_names == ["about", "help", "ping"]
    await bot.close()


@pytest.mark.asyncio
async def test_separate_user_invocations_work() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.cooldowns = CooldownManager()
    cog = General(bot)

    ctx1 = _make_ctx(bot, user_id=101)
    ctx2 = _make_ctx(bot, user_id=202)
    await cog.about.callback(cog, ctx1)
    await cog.about.callback(cog, ctx2)

    assert ctx1.send.await_count == 1
    assert ctx2.send.await_count == 1
    await bot.close()
