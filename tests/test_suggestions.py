"""Tests for Phase 12.1 Suggestions database & service."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tsukina.database import Database
from tsukina.services.suggestion_service import SuggestionService


@pytest.mark.asyncio
async def test_suggestion_migrations_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "sugg_mig.db")
    await db.connect()
    await db.initialize()
    await db.initialize()  # idempotent

    tables = await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
    names = {r["name"] for r in tables}
    assert {"suggestion_configs", "suggestions", "suggestion_votes", "suggestion_history"} <= names
    await db.close()


@pytest.mark.asyncio
async def test_suggestion_crud_isolation_and_listing(tmp_path: Path) -> None:
    db = Database(tmp_path / "sugg_crud.db")
    await db.connect()
    await db.initialize()
    svc = SuggestionService(db)

    s1 = await svc.create_suggestion(1, 100, "Add dark mode")
    s2 = await svc.create_suggestion(1, 200, "Add polls")
    s3 = await svc.create_suggestion(2, 100, "Other guild suggestion")

    assert s1.status == "pending"
    assert await svc.get_suggestion(1, s1.id) is not None
    assert await svc.get_suggestion(2, s1.id) is None  # guild isolation
    assert await svc.get_suggestion(1, 99999) is None  # missing ID
    assert await svc.get_suggestion(1, 0) is None

    mine_g1_u100 = await svc.list_member_suggestions(1, 100)
    assert [s.id for s in mine_g1_u100] == [s1.id]

    pending_g1 = await svc.list_pending_suggestions(1)
    assert [s.id for s in pending_g1] == [s1.id, s2.id]
    assert s3.id not in [s.id for s in pending_g1]

    await db.close()


@pytest.mark.asyncio
async def test_voting_changes_toggles_and_concurrency(tmp_path: Path) -> None:
    db = Database(tmp_path / "sugg_votes.db")
    await db.connect()
    await db.initialize()
    svc = SuggestionService(db)

    s = await svc.create_suggestion(1, 100, "Add starboard")

    # Add upvote
    summary, action = await svc.cast_vote(1, s.id, 200, 1)
    assert action == "added"
    assert (summary.upvotes, summary.downvotes, summary.score) == (1, 0, 1)

    # Change to downvote
    summary, action = await svc.cast_vote(1, s.id, 200, -1)
    assert action == "changed"
    assert (summary.upvotes, summary.downvotes, summary.score) == (0, 1, -1)

    # Same vote toggles off
    summary, action = await svc.cast_vote(1, s.id, 200, -1)
    assert action == "removed"
    assert (summary.upvotes, summary.downvotes, summary.score) == (0, 0, 0)

    # Concurrent votes from multiple users
    await asyncio.gather(
        svc.cast_vote(1, s.id, 301, 1),
        svc.cast_vote(1, s.id, 302, 1),
        svc.cast_vote(1, s.id, 303, -1),
    )
    final = await svc.get_vote_summary(1, s.id)
    assert (final.upvotes, final.downvotes, final.score) == (2, 1, 1)

    with pytest.raises(ValueError):
        await svc.cast_vote(1, s.id, 304, 2)

    await db.close()


@pytest.mark.asyncio
async def test_status_transitions_config_and_history(tmp_path: Path) -> None:
    db = Database(tmp_path / "sugg_status.db")
    await db.connect()
    await db.initialize()
    svc = SuggestionService(db)

    cfg = await svc.update_config(
        1,
        suggestion_channel_id=111,
        review_channel_id=222,
        notify_author=False,
        allow_voting=True,
        allow_edit_pending=True,
    )
    assert (cfg.suggestion_channel_id, cfg.review_channel_id, cfg.notify_author) == (111, 222, False)

    s = await svc.create_suggestion(1, 100, "Initial idea")
    edited = await svc.edit_pending_content(1, s.id, 100, "Updated idea")
    assert edited.content == "Updated idea"

    with pytest.raises(PermissionError):
        await svc.edit_pending_content(1, s.id, 999, "Hijack")

    approved = await svc.update_status(1, s.id, status="approved", staff_id=500, response="Great idea!")
    assert approved.status == "approved"
    assert approved.staff_id == 500
    assert approved.staff_response == "Great idea!"

    with pytest.raises(ValueError):
        await svc.update_status(1, s.id, status="bogus", staff_id=500)

    with pytest.raises(PermissionError):
        await svc.update_status(1, s.id, status="rejected", staff_id=0)

    history = await svc.get_history(1, s.id)
    assert [h.action for h in history] == ["created", "edited", "status_changed"]

    await db.close()


@pytest.mark.asyncio
async def test_suggestions_extension_persistent_view_and_error_handling(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    import re
    import discord
    from discord.ext import commands
    from tsukina.cogs.suggestions.cog import Suggestions
    from tsukina.ui.suggestion_views import SuggestionVoteItem, SuggestionVoteView, _handle_vote_interaction

    db = Database(tmp_path / "sugg_cog.db")
    await db.connect()
    await db.initialize()

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.db = db
    await bot.load_extension("tsukina.cogs.suggestions")
    assert bot.get_cog("Suggestions") is not None

    # DynamicItem custom_id parsing
    m = re.match(r"tsukina:suggest:(?P<dir>up|down):(?P<sid>\d+)", "tsukina:suggest:up:42")
    assert m is not None
    item = await SuggestionVoteItem.from_custom_id(MagicMock(), MagicMock(), m)
    assert (item.direction, item.suggestion_id) == ("up", 42)

    view = SuggestionVoteView(42, 3, 1)
    assert len(view.children) == 2

    # Voting disabled permission check
    svc = SuggestionService(db)
    s = await svc.create_suggestion(1, 100, "Test idea", channel_id=10, message_id=20)
    await svc.update_config(1, allow_voting=False)

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = MagicMock(id=1)
    interaction.user = MagicMock(id=200)
    interaction.client = bot
    interaction.response = MagicMock(send_message=AsyncMock())
    await _handle_vote_interaction(interaction, s.id, 1)
    interaction.response.send_message.assert_awaited_once()

    # Missing channel/message & DM failure do not roll back status
    cog = bot.get_cog("Suggestions")
    assert isinstance(cog, Suggestions)
    guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    guild.get_channel.return_value = None
    member = MagicMock(spec=discord.Member)
    member.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "DMs closed"))
    guild.get_member.return_value = member

    updated = await svc.update_status(1, s.id, status="approved", staff_id=500, response="Approved")
    await cog._update_suggestion_message(guild, updated)
    await cog._notify_author(guild, updated)
    persisted = await svc.get_suggestion(1, s.id)
    assert persisted is not None and persisted.status == "approved"

    await bot.close()
    await db.close()


@pytest.mark.asyncio
async def test_suggestion_edit_and_staff_role_authorization(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.suggestions.cog import Suggestions

    db = Database(tmp_path / "sugg_edit_role.db")
    await db.connect()
    await db.initialize()

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.db = db
    await bot.load_extension("tsukina.cogs.suggestions")
    cog = bot.get_cog("Suggestions")
    assert isinstance(cog, Suggestions)

    svc = cog.service
    s = await svc.create_suggestion(1, 100, "Original idea", channel_id=10, message_id=20)

    # Empty & over-limit content rejected
    with pytest.raises(ValueError):
        await svc.edit_pending_content(1, s.id, 100, "   ")
    with pytest.raises(ValueError):
        await svc.edit_pending_content(1, s.id, 100, "x" * 2001)

    # Disabled edit config
    await svc.update_config(1, allow_edit_pending=False)
    with pytest.raises(PermissionError):
        await svc.edit_pending_content(1, s.id, 100, "Blocked edit")

    # Re-enable and test cog.suggestion_edit
    await svc.update_config(1, allow_edit_pending=True)
    ctx = MagicMock(spec=commands.Context)
    ctx.guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    ctx.guild.get_channel.return_value = None
    ctx.author = MagicMock(spec=discord.Member, id=100)
    ctx.send = AsyncMock()
    await cog.suggestion_edit.callback(cog, ctx, s.id, content="Edited via command")
    edited = await svc.get_suggestion(1, s.id)
    assert edited is not None and edited.content == "Edited via command"

    # Staff role validation in settings: wrong-guild, @everyone, managed
    admin_ctx = MagicMock(spec=commands.Context)
    admin_ctx.guild = MagicMock(spec=discord.Guild, id=1, name="Dev")
    admin_ctx.send = AsyncMock()

    wrong_guild_role = MagicMock(spec=discord.Role, id=99, guild=MagicMock(id=2), managed=False)
    wrong_guild_role.is_default.return_value = False
    await cog.suggestion_settings.callback(cog, admin_ctx, staff_role=wrong_guild_role)
    assert (await svc.get_config(1)).staff_role_id is None

    default_role = MagicMock(spec=discord.Role, id=1, guild=MagicMock(id=1), managed=False)
    default_role.is_default.return_value = True
    await cog.suggestion_settings.callback(cog, admin_ctx, staff_role=default_role)
    assert (await svc.get_config(1)).staff_role_id is None

    managed_role = MagicMock(spec=discord.Role, id=55, guild=MagicMock(id=1), managed=True)
    managed_role.is_default.return_value = False
    await cog.suggestion_settings.callback(cog, admin_ctx, staff_role=managed_role)
    assert (await svc.get_config(1)).staff_role_id is None

    # Valid staff role authorization vs fallback
    staff_role = MagicMock(spec=discord.Role, id=777, guild=MagicMock(id=1), managed=False)
    staff_role.is_default.return_value = False
    await cog.suggestion_settings.callback(cog, admin_ctx, staff_role=staff_role)
    assert (await svc.get_config(1)).staff_role_id == 777

    # Member with staff_role (no manage_messages) is authorized
    staff_member = MagicMock(spec=discord.Member, id=300, roles=[staff_role])
    staff_member.guild_permissions = discord.Permissions(manage_messages=False, administrator=False)
    staff_ctx = MagicMock(spec=commands.Context, guild=admin_ctx.guild, author=staff_member)
    assert await cog._is_staff(staff_ctx) is True

    # Member with manage_messages but WITHOUT staff_role is NOT authorized when staff_role is set
    mod_without_role = MagicMock(spec=discord.Member, id=301, roles=[])
    mod_without_role.guild_permissions = discord.Permissions(manage_messages=True, administrator=False)
    mod_ctx = MagicMock(spec=commands.Context, guild=admin_ctx.guild, author=mod_without_role)
    assert await cog._is_staff(mod_ctx) is False

    # Clear staff role -> falls back to manage_messages
    await cog.suggestion_settings.callback(cog, admin_ctx, clear_staff_role=True)
    assert (await svc.get_config(1)).staff_role_id is None
    assert await cog._is_staff(mod_ctx) is True

    await bot.close()
    await db.close()


@pytest.mark.asyncio
async def test_suggestion_configs_legacy_migration_and_idempotency(tmp_path: Path) -> None:
    db = Database(tmp_path / "sugg_legacy.db")
    await db.connect()
    assert db.connection is not None

    # Create legacy suggestion_configs without staff_role_id and insert existing row
    await db.connection.execute(
        """
        CREATE TABLE suggestion_configs (
            guild_id INTEGER PRIMARY KEY,
            suggestion_channel_id INTEGER,
            review_channel_id INTEGER,
            notify_author INTEGER NOT NULL DEFAULT 1,
            allow_voting INTEGER NOT NULL DEFAULT 1,
            allow_edit_pending INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    await db.connection.execute(
        """
        INSERT INTO suggestion_configs (guild_id, suggestion_channel_id, review_channel_id, notify_author, allow_voting, allow_edit_pending)
        VALUES (123, 456, 789, 0, 1, 0)
        """
    )
    await db.connection.commit()

    # Run initialize() twice to verify upgrade + idempotency
    await db.initialize()
    await db.initialize()

    svc = SuggestionService(db)
    cfg = await svc.get_config(123)
    assert cfg.suggestion_channel_id == 456
    assert cfg.review_channel_id == 789
    assert cfg.notify_author is False
    assert cfg.allow_voting is True
    assert cfg.allow_edit_pending is False
    assert cfg.staff_role_id is None

    await db.close()
