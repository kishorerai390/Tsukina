"""Tests for Phase 18.2 Games & Interactive Challenges."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.games.cog import (
    Games,
    HangmanGame,
    RPSView,
    c4_drop,
    c4_winner,
    rps_outcome,
    ttt_winner,
)


def test_pure_game_logic() -> None:
    assert rps_outcome("rock", "rock") == "draw"
    assert rps_outcome("rock", "scissors") == "win"
    assert rps_outcome("rock", "paper") == "loss"

    assert ttt_winner(["X", "X", "X", "", "", "", "", "", ""]) == "X"
    assert ttt_winner(["O", "", "", "", "O", "", "", "", "O"]) == "O"
    assert ttt_winner(["X", "O", "X", "X", "O", "O", "O", "X", "X"]) is None

    # Connect4 horizontal, vertical, diagonal, and full column
    g_h = [[""] * 7 for _ in range(6)]
    for c in range(4):
        c4_drop(g_h, c, "R")
    assert c4_winner(g_h) == "R"

    g_v = [[""] * 7 for _ in range(6)]
    for _ in range(4):
        c4_drop(g_v, 0, "Y")
    assert c4_winner(g_v) == "Y"
    c4_drop(g_v, 0, "Y")
    c4_drop(g_v, 0, "Y")
    assert c4_drop(g_v, 0, "Y") is None  # column full

    g_d = [[""] * 7 for _ in range(6)]
    for i in range(4):
        g_d[5 - i][i] = "R"
    assert c4_winner(g_d) == "R"

    # Hangman
    hm = HangmanGame("cat", max_wrong=2)
    assert hm.guess("c") == "hit"
    assert hm.guess("c") == "duplicate"
    assert hm.guess("z") == "miss"
    assert hm.guess("a") == "hit"
    assert hm.guess("t") == "hit"
    assert hm.won is True


@pytest.mark.asyncio
async def test_games_cog_registration_authorization_and_timeout() -> None:
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    await bot.load_extension("tsukina.cogs.games")
    cog = bot.get_cog("Games")
    assert isinstance(cog, Games)

    game_group = bot.get_command("game")
    assert isinstance(game_group, commands.HybridGroup)
    assert len(bot.tree.get_commands()) == 1  # only /game top-level slash command

    for name in (
        "rps", "tictactoe", "connect4", "hangman", "scramble",
        "quiz", "trivia", "wouldyourather", "neverhaveiever",
        "fasttype", "guessnumber",
    ):
        assert game_group.get_command(name) is not None
        assert bot.get_command(name) is not None
    assert bot.get_command("wyr") is not None

    view = RPSView(player_id=10)
    intr_other = MagicMock(spec=discord.Interaction, user=MagicMock(id=99))
    intr_other.response = MagicMock(send_message=AsyncMock())
    assert await view.interaction_check(intr_other) is False

    intr_ok = MagicMock(spec=discord.Interaction, user=MagicMock(id=10))
    intr_ok.response = MagicMock(edit_message=AsyncMock(), send_message=AsyncMock())
    assert await view.interaction_check(intr_ok) is True
    await view.rock_btn.callback(intr_ok)
    assert view.finished is True

    # Completed-game click rejected
    await view.paper_btn.callback(intr_ok)
    intr_ok.response.send_message.assert_awaited_once()

    # Timeout disables buttons
    view2 = RPSView(player_id=10)
    view2.message = MagicMock(edit=AsyncMock())
    await view2.on_timeout()
    assert view2.finished is True
    assert all(isinstance(c, discord.ui.Button) and c.disabled for c in view2.children)

    await bot.close()
