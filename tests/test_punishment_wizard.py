"""Tests for the interactive /punishment set wizard."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tsukina.database import Database
from tsukina.services.punishment_service import PunishmentService
from tsukina.ui.punishment_wizard import (
    PunishmentConfirmView,
    PunishmentEntryView,
    TimeoutDurationModal,
)


def _make_interaction(user_id: int = 100) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.User)
    interaction.user.id = user_id
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_wizard_authorization_and_save_warn(tmp_path: Path) -> None:
    db = Database(tmp_path / "wiz.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    entry = PunishmentEntryView(author_id=100, guild_id=1, service=svc)
    other = _make_interaction(user_id=999)
    assert await entry.interaction_check(other) is False
    other.response.send_message.assert_awaited_once()

    owner = _make_interaction(user_id=100)
    await entry.configure_button.callback(owner)
    owner.response.edit_message.assert_awaited_once()

    confirm = PunishmentConfirmView(
        author_id=100,
        guild_id=1,
        service=svc,
        violation_id="spam",
        punishment_type="warn",
        duration_seconds=None,
    )
    embed = confirm.build_embed()
    assert embed.title == "Configure Spam Punishment"
    assert "Not required" in (embed.description or "")

    owner2 = _make_interaction(user_id=100)
    await confirm.save_button.callback(owner2)
    cfg = await svc.get_config(1, "spam")
    assert cfg is not None and cfg.punishment_type == "warn" and cfg.duration_seconds is None

    await db.close()


@pytest.mark.asyncio
async def test_wizard_timeout_modal_and_cancel(tmp_path: Path) -> None:
    db = Database(tmp_path / "wiz_timeout.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    modal = TimeoutDurationModal(author_id=100, guild_id=1, service=svc, violation_id="links")
    modal.duration_input._value = "invalid"
    owner = _make_interaction(user_id=100)
    await modal.on_submit(owner)
    owner.response.send_message.assert_awaited_once()

    modal.duration_input._value = "10m"
    owner2 = _make_interaction(user_id=100)
    await modal.on_submit(owner2)
    owner2.response.edit_message.assert_awaited_once()

    confirm = PunishmentConfirmView(
        author_id=100,
        guild_id=1,
        service=svc,
        violation_id="links",
        punishment_type="timeout",
        duration_seconds=600,
    )
    await confirm.cancel_button.callback(_make_interaction(user_id=100))
    assert await svc.get_config(1, "links") is None

    await db.close()


@pytest.mark.asyncio
async def test_all_violations_wizard_option_bulk_save_override_and_isolation(tmp_path: Path) -> None:
    from tsukina.services.punishment_service import (
        ViolationDefinition,
        create_default_violation_registry,
    )
    from tsukina.ui.punishment_wizard import ALL_VIOLATIONS_VALUE, PunishmentSelectView

    db = Database(tmp_path / "bulk.db")
    await db.connect()
    await db.initialize()

    # Dynamic registry expansion
    reg = create_default_violation_registry()
    reg.register(ViolationDefinition(id="raid_pattern", display_name="Raid Pattern"))
    svc = PunishmentService(db, registry=reg)

    select_view = PunishmentSelectView(author_id=100, guild_id=1, service=svc)
    first_opt = select_view.violation_select.options[0]
    assert first_opt.label == "🌐 All Violations"
    assert first_opt.value == ALL_VIOLATIONS_VALUE

    confirm = PunishmentConfirmView(
        author_id=100,
        guild_id=1,
        service=svc,
        violation_id=ALL_VIOLATIONS_VALUE,
        punishment_type="warn",
        duration_seconds=None,
    )
    assert confirm.save_button.label == "✅ Apply to All"
    embed = confirm.build_embed()
    assert embed.title == "Configure All Violations"
    assert f"Affected configurations:** {len(reg.all())}" in (embed.description or "")

    await confirm.save_button.callback(_make_interaction(user_id=100))

    # Every registered violation in guild 1 received 'warn', guild 2 untouched
    g1_configs = await svc.list_configs(1)
    assert len(g1_configs) == len(reg.all())
    assert all(c.punishment_type == "warn" for c in g1_configs)
    assert await svc.list_configs(2) == []

    # Individual override works
    await svc.set_config(guild_id=1, violation_type="spam", punishment_type="kick", updated_by=100)
    spam_cfg = await svc.get_config(1, "spam")
    assert spam_cfg is not None and spam_cfg.punishment_type == "kick"

    # Invalid duration/punishment rejected
    with pytest.raises(ValueError):
        await svc.set_all_configs(guild_id=1, punishment_type="timeout", duration_seconds=0, updated_by=100)

    await db.close()
