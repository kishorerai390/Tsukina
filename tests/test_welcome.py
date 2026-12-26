"""Comprehensive tests for Phase 9 Welcome & Member Onboarding System."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.database import Database
from tsukina.services.welcome_service import WelcomeService, render_template, validate_template
from tsukina.ui.welcome_panel import OnboardingRulesView, WelcomeControlPanelView


def test_template_validation_and_rendering() -> None:
    validate_template("Welcome {mention} ({username}) to {server} #{member_count} [{user}]")
    with pytest.raises(ValueError):
        validate_template("Hello {unknown_var}")
    with pytest.raises(ValueError):
        validate_template("   ")

    guild = MagicMock(spec=discord.Guild)
    guild.name = "Tsukina"
    guild.member_count = 42
    member = MagicMock(spec=discord.Member)
    member.name = "Alice"
    member.mention = "<@123>"
    member.__str__ = lambda self: "Alice#0001"

    rendered = render_template("Hi {username} in {server} #{member_count}", member, guild)
    assert rendered == "Hi Alice in Tsukina #42"


@pytest.mark.asyncio
async def test_autorole_hierarchy_deleted_roles_and_bot_filter(tmp_path: Path) -> None:
    db = Database(tmp_path / "welcome.db")
    await db.connect()
    await db.initialize()
    svc = WelcomeService(db)

    await svc.update_fields(1, autorole_ids="10,20,999", autorole_ignore_bots=True)
    cfg = await svc.get_config(1)

    bot_role = MagicMock(spec=discord.Role, position=5)
    low_role = MagicMock(spec=discord.Role, id=10, position=2)
    low_role.is_default = lambda: False
    low_role.managed = False
    low_role.__ge__ = lambda self, other: 2 >= other.position

    high_role = MagicMock(spec=discord.Role, id=20, position=8)
    high_role.is_default = lambda: False
    high_role.managed = False
    high_role.__ge__ = lambda self, other: 8 >= other.position

    guild = MagicMock(spec=discord.Guild, id=1)
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    guild.me.top_role = bot_role
    guild.get_role = lambda rid: {10: low_role, 20: high_role}.get(rid)

    # Bot filtered
    bot_member = MagicMock(spec=discord.Member, id=2, bot=True, guild=guild, roles=[])
    assert await svc.assign_autoroles(bot_member, cfg) == []

    # Human member gets low_role only (high_role skipped, 999 deleted skipped)
    human = MagicMock(spec=discord.Member, id=3, bot=False, guild=guild, roles=[])
    human.add_roles = AsyncMock()
    added = await svc.assign_autoroles(human, cfg)
    assert added == [10]
    human.add_roles.assert_awaited_once()

    await db.close()


@pytest.mark.asyncio
async def test_onboarding_acceptance_and_panel_ownership(tmp_path: Path) -> None:
    db = Database(tmp_path / "onboard.db")
    await db.connect()
    await db.initialize()
    svc = WelcomeService(db)

    guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    guild.get_role = lambda rid: None

    # OnboardingRulesView rejects other users
    rules_view = OnboardingRulesView(target_user_id=50, guild=guild, service=svc)
    other = MagicMock(spec=discord.Interaction)
    other.user = MagicMock(id=999)
    other.response = MagicMock(send_message=AsyncMock())
    assert await rules_view.interaction_check(other) is False

    owner = MagicMock(spec=discord.Interaction)
    owner.user = MagicMock(id=50)
    owner.response = MagicMock(edit_message=AsyncMock())
    await rules_view.accept_btn.callback(owner)
    owner.response.edit_message.assert_awaited_once()

    # Panel ownership & persistence
    panel = WelcomeControlPanelView(author_id=100, guild=guild, service=svc)
    assert await panel.interaction_check(other) is False
    await panel.onboarding_btn.callback(MagicMock(user=MagicMock(id=100), response=MagicMock(edit_message=AsyncMock())))
    assert (await svc.get_config(1)).onboarding_enabled is True
    assert (await svc.get_config(2)).onboarding_enabled is False

    await db.close()


@pytest.mark.asyncio
async def test_welcome_extension_loads(tmp_path: Path) -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = Database(tmp_path / "ext_w.db")  # type: ignore[attr-defined]
    await bot.load_extension("tsukina.cogs.welcome")
    assert "welcome" in {c.name for c in bot.commands}
    await bot.close()


@pytest.mark.asyncio
async def test_welcome_db_failures_double_click_and_reset_confirm(tmp_path: Path) -> None:
    from tsukina.ui.welcome_panel import (
        AutoRolesView,
        WelcomeResetConfirmView,
        WelcomeSettingsView,
    )

    db = Database(tmp_path / "rel.db")
    await db.connect()
    await db.initialize()
    svc = WelcomeService(db)

    guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    guild.get_role = lambda rid: None

    # 1. Onboarding double-click protection
    rules_view = OnboardingRulesView(target_user_id=50, guild=guild, service=svc)
    owner = MagicMock(spec=discord.Interaction)
    owner.user = MagicMock(id=50)
    owner.response = MagicMock(edit_message=AsyncMock(), defer=AsyncMock())

    await rules_view.accept_btn.callback(owner)
    await rules_view.accept_btn.callback(owner)
    owner.response.edit_message.assert_awaited_once()
    owner.response.defer.assert_awaited_once()

    # 2. Reset confirmation & cancellation + guild isolation
    await svc.update_fields(1, welcome_enabled=True)
    await svc.update_fields(2, welcome_enabled=True)

    panel = WelcomeControlPanelView(author_id=100, guild=guild, service=svc)
    admin = MagicMock(spec=discord.Interaction, user=MagicMock(id=100))
    admin.response = MagicMock(edit_message=AsyncMock(), send_message=AsyncMock())
    await panel.reset_btn.callback(admin)
    confirm_view = admin.response.edit_message.call_args.kwargs["view"]
    assert isinstance(confirm_view, WelcomeResetConfirmView)

    # Cancel preserves settings
    await confirm_view.cancel_btn.callback(admin)
    assert (await svc.get_config(1)).welcome_enabled is True

    # Confirm resets only guild 1
    await confirm_view.confirm_btn.callback(admin)
    assert (await svc.get_config(1)).welcome_enabled is False
    assert (await svc.get_config(2)).welcome_enabled is True

    # 3. DB failures return error_embed without false success
    svc.update_fields = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    svc.toggle_autorole = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    svc.reset_config = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]

    wview = WelcomeSettingsView(author_id=100, guild=guild, service=svc)
    err_inter = MagicMock(spec=discord.Interaction, user=MagicMock(id=100))
    err_inter.response = MagicMock(send_message=AsyncMock(), edit_message=AsyncMock())
    await wview.toggle_btn.callback(err_inter)
    assert err_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    aview = AutoRolesView(author_id=100, guild=guild, service=svc)
    aview.role_select._values = [MagicMock(id=10)]
    await aview._on_role(err_inter)
    assert err_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    fresh_confirm = WelcomeResetConfirmView(author_id=100, guild=guild, service=svc)
    await fresh_confirm.confirm_btn.callback(err_inter)
    assert err_inter.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    await db.close()


@pytest.mark.asyncio
async def test_onboarding_role_retry_concurrent_accept_and_channel_failures(tmp_path: Path) -> None:
    import asyncio
    from tsukina.ui.welcome_panel import (
        GoodbyeSettingsView,
        WelcomeResetConfirmView,
        WelcomeSettingsView,
    )

    db = Database(tmp_path / "retry.db")
    await db.connect()
    await db.initialize()
    svc = WelcomeService(db)
    await svc.update_fields(1, onboarding_enabled=True, onboarding_role_id=10, welcome_channel_id=111)

    role = MagicMock(spec=discord.Role, id=10, position=2)
    role.__lt__ = lambda self, other: 2 < other.position
    guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    guild.me.top_role = MagicMock(spec=discord.Role, position=10)
    guild.get_role = lambda rid: role if rid == 10 else None

    member = MagicMock(spec=discord.Member, id=50)
    resp = MagicMock(status=500, reason="Error")
    member.add_roles = AsyncMock(side_effect=discord.HTTPException(resp, "fail"))

    rules_view = OnboardingRulesView(target_user_id=50, guild=guild, service=svc)
    inter1 = MagicMock(spec=discord.Interaction, user=member)
    inter1.response = MagicMock(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock())

    # 1. Failed add_roles -> error embed, _accepted remains False
    await rules_view.accept_btn.callback(inter1)
    assert rules_view._accepted is False
    assert inter1.response.send_message.call_args.kwargs["embed"].title == "Role Assignment Failed"

    # 2. Retry succeeds and concurrent gather only assigns once
    member.add_roles = AsyncMock()
    await asyncio.gather(
        rules_view.accept_btn.callback(inter1),
        rules_view.accept_btn.callback(inter1),
    )
    assert rules_view._accepted is True
    assert member.add_roles.await_count == 1

    # 3. Concurrent reset_confirm executes once
    svc.reset_config = AsyncMock(wraps=svc.reset_config)  # type: ignore[method-assign]
    rview = WelcomeResetConfirmView(author_id=100, guild=guild, service=svc)
    admin = MagicMock(spec=discord.Interaction, user=MagicMock(id=100))
    admin.response = MagicMock(edit_message=AsyncMock(), defer=AsyncMock(), send_message=AsyncMock())
    await asyncio.gather(
        rview.confirm_btn.callback(admin),
        rview.confirm_btn.callback(admin),
    )
    assert svc.reset_config.await_count == 1

    # 4. Channel update DB failures preserve old config
    svc.update_fields = AsyncMock(side_effect=RuntimeError("db down"))  # type: ignore[method-assign]
    wview = WelcomeSettingsView(author_id=100, guild=guild, service=svc)
    wview.chan_select._values = [MagicMock(id=222)]
    await wview._on_channel(admin)
    assert admin.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    gview = GoodbyeSettingsView(author_id=100, guild=guild, service=svc)
    gview.chan_select._values = [MagicMock(id=333)]
    await gview._on_channel(admin)
    assert admin.response.send_message.call_args.kwargs["embed"].title == "Database Error"

    await db.close()


@pytest.mark.asyncio
async def test_goodbye_mention_rendering_and_allowed_mentions(tmp_path: Path) -> None:
    from tsukina.cogs.welcome.cog import Welcome

    db = Database(tmp_path / "goodbye.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Welcome(bot)

    await cog.service.update_fields(1, goodbye_enabled=True, goodbye_channel_id=200)

    channel = MagicMock(spec=discord.TextChannel, id=200)
    channel.send = AsyncMock()
    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina", member_count=10)
    guild.get_channel = lambda cid: channel if cid == 200 else None

    member = MagicMock(spec=discord.Member, id=777, guild=guild)
    member.name = "Bob"
    member.mention = "<@777>"
    member.__str__ = lambda self: "Bob#0001"

    await cog.on_member_remove(member)
    channel.send.assert_awaited_once()
    kwargs = channel.send.call_args.kwargs
    assert "<@777>" in (kwargs["embed"].description or "")
    assert kwargs["allowed_mentions"].users is True
    assert kwargs["allowed_mentions"].roles is False
    assert kwargs["allowed_mentions"].everyone is False

    # {username} remains plain text
    assert render_template("Bye {username}", member, guild) == "Bye Bob"

    await db.close()
    await bot.close()
