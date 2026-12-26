"""Tests for Phase 7 Interactive Automod Control Panel."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.automod.cog import Automod
from tsukina.database import Database
from tsukina.ui.automod_panel import (
    AutomodControlCenterView,
    EnforcementHistoryView,
    ExemptionsView,
    GeneralSettingsView,
    ThresholdValueModal,
    ViolationSettingsView,
)


def _make_interaction(user_id: int = 100) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.User)
    interaction.user.id = user_id
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    return interaction


def _make_guild(gid: int = 1) -> MagicMock:
    g = MagicMock(spec=discord.Guild)
    g.id = gid
    g.name = f"Guild-{gid}"
    return g


@pytest.mark.asyncio
async def test_control_center_ownership_refresh_close_and_timeout(tmp_path: Path) -> None:
    db = Database(tmp_path / "panel.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    guild = _make_guild(1)

    panel = AutomodControlCenterView(author_id=100, guild=guild, automod=cog)
    embed = await panel.build_embed()
    assert embed.title == "TSUKINA AUTOMOD CONTROL CENTER"

    # Unauthorized user rejected
    other = _make_interaction(user_id=999)
    assert await panel.interaction_check(other) is False
    other.response.send_message.assert_awaited_once()

    # Refresh & Close
    owner = _make_interaction(user_id=100)
    await panel.refresh_btn.callback(owner)
    owner.response.edit_message.assert_awaited_once()

    await panel.close_btn.callback(owner)
    assert panel.is_finished()

    await panel.on_timeout()
    assert panel.general_btn.disabled is True

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_general_settings_enable_disable_and_threshold_modal(tmp_path: Path) -> None:
    db = Database(tmp_path / "gen.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    guild = _make_guild(1)

    view = GeneralSettingsView(author_id=100, guild=guild, automod=cog)
    owner = _make_interaction(user_id=100)

    await view.enable_btn.callback(owner)
    assert (await cog.get_config(1)).enabled is True

    await view.disable_btn.callback(owner)
    assert (await cog.get_config(1)).enabled is False

    modal = ThresholdValueModal(view, "spam_threshold")
    modal.value_input._value = "999"  # out of bounds
    bad_inter = _make_interaction(user_id=100)
    await modal.on_submit(bad_inter)
    bad_inter.response.send_message.assert_awaited_once()

    modal.value_input._value = "8"
    good_inter = _make_interaction(user_id=100)
    await modal.on_submit(good_inter)
    assert (await cog.get_config(1)).spam_threshold == 8

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_violation_settings_exemptions_and_history_pagination(tmp_path: Path) -> None:
    db = Database(tmp_path / "subpanels.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    guild = _make_guild(1)

    # ViolationSettingsView
    vview = ViolationSettingsView(author_id=100, guild=guild, automod=cog)
    vembed = await vview.build_embed()
    assert len(vembed.fields) == len(cog.punishments.registry.all())

    # ExemptionsView guild-isolated toggle
    await cog.toggle_exempt_role(1, 555)
    await cog.toggle_exempt_channel(1, 666)
    eview = ExemptionsView(author_id=100, guild=guild, automod=cog)
    eembed = await eview.build_embed()
    assert "<@&555>" in (eembed.description or "")
    assert "<#666>" in (eembed.description or "")
    assert (await cog.get_config(2)).exempt_roles == ()

    # EnforcementHistoryView pagination
    for i in range(7):
        await db.execute(
            "INSERT INTO enforcement_events (guild_id, event_id, violation_type, status, lease_expires_at) "
            "VALUES (1, ?, 'spam', 'SUCCEEDED', datetime('now'))",
            (f"evt-{i}",),
        )
    hview = EnforcementHistoryView(author_id=100, guild=guild, automod=cog, page_size=5)
    hembed1 = await hview.build_embed()
    assert "Page 1 of 2" in (hembed1.description or "")
    await hview.next_btn.callback(_make_interaction(100))
    assert hview.page == 1

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_punishment_settings_back_navigation_and_db_failure_handling(tmp_path: Path) -> None:
    db = Database(tmp_path / "fail_nav.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    guild = _make_guild(1)

    panel = AutomodControlCenterView(author_id=100, guild=guild, automod=cog)
    owner = _make_interaction(user_id=100)
    await panel.punishments_btn.callback(owner)
    pun_view = owner.response.edit_message.call_args.kwargs["view"]
    assert pun_view._on_back is not None

    # Clicking Back returns to AutomodControlCenterView
    back_inter = _make_interaction(user_id=100)
    await pun_view._handle_back(back_inter)
    returned_view = back_inter.response.edit_message.call_args.kwargs["view"]
    assert isinstance(returned_view, AutomodControlCenterView)

    # DB failure during enable/disable sends error embed, never false success
    cog.set_enabled = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    gview = GeneralSettingsView(author_id=100, guild=guild, automod=cog)
    err_inter = _make_interaction(user_id=100)
    await gview.enable_btn.callback(err_inter)
    assert err_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    err_inter2 = _make_interaction(user_id=100)
    await gview.disable_btn.callback(err_inter2)
    assert err_inter2.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    # DB failure during exempt role/channel toggle sends error embed
    cog.toggle_exempt_role = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    cog.toggle_exempt_channel = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    eview = ExemptionsView(author_id=100, guild=guild, automod=cog)
    eview.role_select._values = [MagicMock(id=555, guild=guild)]
    r_inter = _make_interaction(user_id=100)
    await eview._on_role_select(r_inter)
    assert r_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    eview.channel_select._values = [MagicMock(id=666, guild=guild)]
    c_inter = _make_interaction(user_id=100)
    await eview._on_channel_select(c_inter)
    assert c_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    await db.close()
    await bot.close()
