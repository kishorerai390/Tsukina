"""Hardening tests for Phase 2.1: slash errors, DM permissions, and help pagination."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands
from discord.ext import commands

from tsukina.core.errors import handle_app_command_error
from tsukina.core.permissions import AccessLevel, get_user_access_level
from tsukina.ui.views import PaginatedHelpView


def _make_interaction(*, user_id: int = 1, done: bool = False) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.User)
    interaction.user.id = user_id
    interaction.command = MagicMock()
    interaction.command.qualified_name = "ping"
    interaction.response = MagicMock()
    interaction.response.is_done = MagicMock(return_value=done)
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_app_command_error_missing_permissions() -> None:
    interaction = _make_interaction(done=False)
    err = app_commands.MissingPermissions(["manage_messages"])
    await handle_app_command_error(interaction, err)
    interaction.response.send_message.assert_awaited_once()
    assert interaction.response.send_message.call_args.kwargs["ephemeral"] is True


@pytest.mark.asyncio
async def test_app_command_error_uses_followup_when_done() -> None:
    interaction = _make_interaction(done=True)
    err = app_commands.CommandOnCooldown(app_commands.Cooldown(1, 5.0), 3.2)
    await handle_app_command_error(interaction, err)
    interaction.followup.send.assert_awaited_once()
    interaction.response.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_permission_dm_isolation() -> None:
    bot = MagicMock(spec=commands.Bot)
    user = MagicMock(spec=discord.User)
    user.id = 42

    bot.is_owner = AsyncMock(return_value=False)
    assert await get_user_access_level(bot, user, guild=None) == AccessLevel.MEMBER

    bot.is_owner = AsyncMock(return_value=True)
    assert await get_user_access_level(bot, user, guild=None) == AccessLevel.BOT_OWNER


@pytest.mark.asyncio
async def test_paginated_help_view_navigation_auth_and_timeout() -> None:
    pages = [
        discord.Embed(title="Page 1"),
        discord.Embed(title="Page 2"),
    ]
    view = PaginatedHelpView(pages=pages, author_id=100)

    assert view.index == 0
    assert view.prev_button.disabled is True
    assert view.next_button.disabled is False

    # Unauthorized user rejected
    other = _make_interaction(user_id=999)
    assert await view.interaction_check(other) is False
    other.response.send_message.assert_awaited_once()

    # Authorized next
    owner = _make_interaction(user_id=100)
    await view.next_button.callback(owner)
    assert view.index == 1
    assert view.prev_button.disabled is False
    assert view.next_button.disabled is True

    # Timeout disables buttons
    await view.on_timeout()
    assert view.prev_button.disabled is True
    assert view.next_button.disabled is True
    assert view.close_button.disabled is True
