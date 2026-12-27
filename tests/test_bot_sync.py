"""Tests for global and optional development-guild command sync."""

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


def _prepare_bot(bot: TsukinaBot) -> None:
    bot.db.connect = AsyncMock()
    bot.db.initialize = AsyncMock()
    bot.dashboard.start = AsyncMock()
    bot.load_extension = AsyncMock()


@pytest.mark.asyncio
async def test_setup_hook_syncs_globally_and_to_optional_dev_guild(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=123456789))
    _prepare_bot(bot)

    with (
        patch.object(bot.tree, "copy_global_to") as mock_copy,
        patch.object(
            bot.tree,
            "sync",
            new=AsyncMock(side_effect=[["global-ping", "global-about"], ["guild-ping", "guild-about"]]),
        ) as mock_sync,
        caplog.at_level(logging.INFO),
    ):
        await bot.setup_hook()

    assert mock_sync.await_count == 2
    assert mock_sync.await_args_list[0].kwargs == {}
    assert mock_sync.await_args_list[1].kwargs["guild"].id == 123456789
    mock_copy.assert_called_once()
    assert "Global slash-command sync completed: 2 commands" in caplog.text
    assert "Development guild sync completed: 2 commands" in caplog.text


@pytest.mark.asyncio
async def test_setup_hook_syncs_globally_without_dev_guild(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=None))
    _prepare_bot(bot)

    with (
        patch.object(bot.tree, "sync", new=AsyncMock(return_value=["global-ping"])) as mock_sync,
        caplog.at_level(logging.INFO),
    ):
        await bot.setup_hook()

    mock_sync.assert_awaited_once_with()
    assert "Global slash-command sync completed: 1 commands" in caplog.text
    assert "Slash command synchronization skipped" not in caplog.text


@pytest.mark.asyncio
async def test_global_sync_forbidden_does_not_prevent_dev_guild_sync(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = TsukinaBot(_make_config(tmp_path, dev_guild_id=123456789))
    _prepare_bot(bot)

    with (
        patch.object(
            bot.tree,
            "sync",
            new=AsyncMock(side_effect=[_make_forbidden(), ["guild-ping"]]),
        ) as mock_sync,
        patch.object(bot.tree, "copy_global_to"),
        caplog.at_level(logging.ERROR),
    ):
        await bot.setup_hook()

    assert mock_sync.await_count == 2
    assert "Global slash-command sync failed" in caplog.text
    assert "Development guild sync completed" not in caplog.text
