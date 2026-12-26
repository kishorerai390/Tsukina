"""Tests for Phase 14.1 Social & Relationships."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.social.cog import ProposalView, Social
from tsukina.database import Database
from tsukina.services.social_service import SocialService, compute_ship


def test_compute_ship_deterministic_and_symmetric() -> None:
    s1, t1, b1 = compute_ship(100, 200)
    s2, t2, b2 = compute_ship(200, 100)
    assert (s1, t1, b1) == (s2, t2, b2)
    assert 0 <= s1 <= 100
    assert len(b1) == 10


@pytest.mark.asyncio
async def test_social_service_marriage_friendship_and_guild_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "social.db")
    await db.connect()
    await db.initialize()
    svc = SocialService(db)

    with pytest.raises(ValueError):
        await svc.marry(1, 10, 10)

    await svc.marry(1, 10, 20)
    assert await svc.get_partner(1, 10) == 20
    assert await svc.get_partner(1, 20) == 10
    assert await svc.get_partner(2, 10) is None  # guild isolation

    with pytest.raises(ValueError):
        await svc.marry(1, 10, 30)

    assert await svc.divorce(1, 10) == 20
    assert await svc.get_partner(1, 10) is None
    assert await svc.divorce(1, 10) is None

    assert await svc.add_friend(1, 10, 20) is True
    assert await svc.add_friend(1, 20, 10) is False
    assert await svc.list_friends(1, 10) == [20]
    assert await svc.remove_friend(1, 10, 20) is True
    assert await svc.list_friends(1, 10) == []

    await db.close()


@pytest.mark.asyncio
async def test_social_cog_commands_proposal_and_api_failure(tmp_path: Path) -> None:
    db = Database(tmp_path / "social_cog.db")
    await db.connect()
    await db.initialize()

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.db = db
    await bot.load_extension("tsukina.cogs.social")
    cog = bot.get_cog("Social")
    assert isinstance(cog, Social)

    for name in (
        "hug", "kiss", "pat", "pats", "slap", "cuddle",
        "ship", "shipp", "compatibility", "love", "lovemeter",
        "marry", "divorce", "couple", "friend", "friends", "mydog",
        "blush", "boop", "bonk", "bite", "cry", "dance", "deredere", "greet", "grin",
        "happy", "handholding", "hold", "lick", "nom", "pout", "punch", "smile",
        "smug", "stare", "thinking", "tickle", "wave", "highfive", "poke", "cheer",
    ):
        assert bot.get_command(name) is not None

    # Self-target & bot-target validation
    author = MagicMock(spec=discord.Member, id=10, bot=False, mention="<@10>")
    bot_target = MagicMock(spec=discord.Member, id=99, bot=True, mention="<@99>")
    valid_target = MagicMock(spec=discord.Member, id=20, bot=False, mention="<@20>", display_avatar=None)
    assert cog._validate_target(author, author) is not None
    assert cog._validate_target(author, bot_target) is not None
    assert cog._validate_target(author, valid_target) is None

    # ProposalView target-only authorization
    view = ProposalView(cog.service, 1, 10, 20)
    intr_other = MagicMock(spec=discord.Interaction, user=MagicMock(id=999))
    intr_other.response = MagicMock(send_message=AsyncMock())
    assert await view.interaction_check(intr_other) is False

    intr_target = MagicMock(spec=discord.Interaction, user=MagicMock(id=20))
    intr_target.response = MagicMock(edit_message=AsyncMock())
    assert await view.interaction_check(intr_target) is True
    await view.accept_btn.callback(intr_target)
    assert await cog.service.get_partner(1, 10) == 20

    # Graceful API/media failure handling
    with patch("tsukina.services.social_service.aiohttp.ClientSession", side_effect=RuntimeError("network down")):
        assert await cog.service.fetch_reaction_gif("hug") is None

    await bot.close()
    await db.close()
