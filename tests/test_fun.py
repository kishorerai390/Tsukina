"""Tests for Phase 17.2 Fun, Personality & Rating commands."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.fun.cog import Fun


@pytest.mark.asyncio
async def test_fun_cog_registration_and_commands() -> None:
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    await bot.load_extension("tsukina.cogs.fun")
    cog = bot.get_cog("Fun")
    assert isinstance(cog, Fun)

    expected = (
        "8ball", "coinflip", "dice", "truth", "dare", "nitro",
        "roast", "iq", "dumb", "simprate", "toxic", "genius",
        "brainrate", "howhot", "cute", "intelligence", "gaymeter",
    )
    for name in expected:
        cmd = bot.get_command(name)
        assert cmd is not None, f"Missing command: {name}"

    ctx = MagicMock(spec=commands.Context)
    ctx.author = MagicMock(spec=discord.Member, id=1, mention="<@1>")
    ctx.send = AsyncMock()

    # Dice bounds
    await cog.dice.callback(cog, ctx, sides=1)
    assert "Invalid Sides" in (ctx.send.call_args.kwargs["embed"].title or "")
    ctx.send.reset_mock()

    await cog.dice.callback(cog, ctx, sides=20)
    embed = ctx.send.call_args.kwargs["embed"]
    assert "TSUKINA • FUN" in (embed.footer.text or "")
    ctx.send.reset_mock()

    # Nitro disclaimer
    await cog.nitro.callback(cog, ctx)
    nitro_embed = ctx.send.call_args.kwargs["embed"]
    assert "not a real Discord Nitro gift" in (nitro_embed.description or "")
    ctx.send.reset_mock()

    # Gaymeter identity-safety
    await cog.gaymeter.callback(cog, ctx)
    gm_embed = ctx.send.call_args.kwargs["embed"]
    assert "says nothing about anyone's identity" in (gm_embed.description or "")

    await bot.close()
