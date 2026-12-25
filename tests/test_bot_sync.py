"""Tests for development-guild slash-command sync in TsukinaBot.setup_hook."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from tsukina.bot import TsukinaBot
from tsukina.config import Config


def _make_config(tmp_path: Path, dev_guild_id: int | None) -> Config:
    return Config(
        discord_token="test-token",
        bot_name="Tsukina",
        default_prefix="!",
        dev_guild_id=dev_guild_id,
        database_path=tmp_path / "test.db",
        dashboard_host="127.0.0.1",
        dashboard_port=8081,
        log_level="INFO",
    )


def _make_forbidden() -> discord.Forbidden:
    response = MagicMock()
    response.status = 403
    response.reason = "Forbidden"
    return discord.Forbidden(response, {"code": 50001, "message": "Missing Access"})


@pytest.mark.asyncio
async def test_setup_hook_successful_guild_sync(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=123456789))
    bot.db.connect = AsyncMock()
    bot.db.initialize = AsyncMock()
    bot.dashboard.start = AsyncMock()
    bot.load_extension = AsyncMock()

    with (
        patch.object(bot.tree, "copy_global_to") as mock_copy,
        patch.object(bot.tree, "sync", new=AsyncMock(return_value=["ping", "about"])) as mock_sync,
        caplog.at_level(logging.INFO),
    ):
        await bot.setup_hook()

    mock_copy.assert_called_once()
    mock_sync.assert_awaited_once()
    assert "Development guild sync completed: 2 commands" in caplog.text


@pytest.mark.asyncio
async def test_setup_hook_missing_access_continues_startup(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=123456789))
    bot.db.connect = AsyncMock()
    bot.db.initialize = AsyncMock()
    bot.dashboard.start = AsyncMock()
    bot.load_extension = AsyncMock()

    with (
        patch.object(bot.tree, "copy_global_to"),
        patch.object(bot.tree, "sync", new=AsyncMock(side_effect=_make_forbidden())),
        caplog.at_level(logging.ERROR),
    ):
        await bot.setup_hook()

    bot.dashboard.start.assert_awaited_once()
    assert "Missing Access" in caplog.text
    assert "Development guild sync completed" not in caplog.text


@pytest.mark.asyncio
async def test_setup_hook_no_dev_guild_skips_sync(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=None))
    bot.db.connect = AsyncMock()
    bot.db.initialize = AsyncMock()
    bot.dashboard.start = AsyncMock()
    bot.load_extension = AsyncMock()

    with (
        patch.object(bot.tree, "sync", new=AsyncMock()) as mock_sync,
        caplog.at_level(logging.WARNING),
    ):
        await bot.setup_hook()

    mock_sync.assert_not_awaited()
    assert "Slash command synchronization skipped." in caplog.text
