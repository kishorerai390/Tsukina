"""Comprehensive tests for Phase 6 Automod Detection Engine."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.automod.cog import Automod
from tsukina.cogs.automod.detectors import (
    CapsDetector,
    LinkDetector,
    MentionDetector,
    RepeatDetector,
    SpamDetector,
    WarningThresholdDetector,
)
from tsukina.database import Database


def test_all_six_detectors_positive_and_negative() -> None:
    # 1. SpamDetector
    spam = SpamDetector()
    assert spam.check(1, 10, threshold=3, window_seconds=10, now=1.0) is False
    assert spam.check(1, 10, threshold=3, window_seconds=10, now=2.0) is False
    assert spam.check(1, 10, threshold=3, window_seconds=10, now=3.0) is True
    # Guild isolation
    assert spam.check(2, 10, threshold=3, window_seconds=10, now=3.0) is False

    # 2. RepeatDetector
    rep = RepeatDetector()
    assert rep.check(1, 10, "Hello   World!", threshold=3) is False
    assert rep.check(1, 10, "hello world!", threshold=3) is False
    assert rep.check(1, 10, "  HELLO WORLD! ", threshold=3) is True

    # 3. LinkDetector
    assert LinkDetector.check("check https://example.com") is True
    assert LinkDetector.check("join discord.gg/abc123") is True
    assert LinkDetector.check("normal conversation without links") is False

    # 4. CapsDetector
    assert CapsDetector.check("THIS IS ALL CAPS TEXT", ratio=0.7, min_length=10) is True
    assert CapsDetector.check("HI", ratio=0.7, min_length=10) is False
    assert CapsDetector.check("This is a normal sentence.", ratio=0.7, min_length=10) is False

    # 5. MentionDetector
    assert MentionDetector.check(5, threshold=5) is True
    assert MentionDetector.check(2, threshold=5) is False

    # 6. WarningThresholdDetector
    assert WarningThresholdDetector.check(3, threshold=3) is True
    assert WarningThresholdDetector.check(2, threshold=3) is False


@pytest.mark.asyncio
async def test_automod_cog_integration_exemptions_and_dedup(tmp_path: Path) -> None:
    db = Database(tmp_path / "automod.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    bot.is_owner = AsyncMock(return_value=False)  # type: ignore[method-assign]
    cog = Automod(bot)

    await cog.set_enabled(1, True)
    await cog.punishments.set_config(
        guild_id=1, violation_type="links", punishment_type="warn", updated_by=99
    )

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "DevGuild"
    guild.owner_id = 999
    guild.me = MagicMock(spec=discord.Member)
    guild.me.id = 1

    member = MagicMock(spec=discord.Member)
    member.id = 50
    member.bot = False
    member.roles = []
    member.guild_permissions = discord.Permissions.none()
    member.send = AsyncMock()

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 200

    msg = MagicMock(spec=discord.Message)
    msg.id = 300
    msg.guild = guild
    msg.author = member
    msg.channel = channel
    msg.webhook_id = None
    msg.content = "visit https://example.com"
    msg.mentions = []
    msg.role_mentions = []

    enforced = await cog.process_message(msg)
    assert enforced == ["links"]

    # Duplicate message event does not re-punish
    enforced_dup = await cog.process_message(msg)
    assert enforced_dup == []

    # Bot messages are ignored
    member.bot = True
    msg.id = 301
    assert await cog.process_message(msg) == []

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_automod_extension_loads(tmp_path: Path) -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = Database(tmp_path / "ext_automod.db")  # type: ignore[attr-defined]
    await bot.load_extension("tsukina.cogs.automod")
    assert "automod" in {c.name for c in bot.commands}
    await bot.close()


def test_detector_memory_cleanup_and_bounds() -> None:
    spam = SpamDetector(max_keys=2)
    spam.check(1, 10, threshold=3, window_seconds=10, now=1.0)
    spam.check(1, 11, threshold=3, window_seconds=10, now=9.0)
    # At now=15.0, user 10 (1.0) is expired, user 11 (9.0) is still active
    pruned = spam.prune_expired(window_seconds=10, now=15.0)
    assert pruned == 1
    assert (1, 10) not in spam._windows
    assert (1, 11) in spam._windows

    rep = RepeatDetector(max_keys=2)
    rep.check(1, 10, "a", threshold=3)
    rep.check(1, 11, "b", threshold=3)
    rep.check(1, 12, "c", threshold=3)
    assert len(rep._history) == 2
    assert (1, 10) not in rep._history


@pytest.mark.asyncio
async def test_edited_message_does_not_double_count_spam_and_exemptions(tmp_path: Path) -> None:
    db = Database(tmp_path / "edit_exempt.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    bot.is_owner = AsyncMock(return_value=False)  # type: ignore[method-assign]
    cog = Automod(bot)

    await cog.set_enabled(1, True)
    await cog.update_threshold(1, "spam_threshold", 2)
    await cog.punishments.set_config(guild_id=1, violation_type="spam", punishment_type="warn", updated_by=99)
    await cog.punishments.set_config(guild_id=1, violation_type="links", punishment_type="warn", updated_by=99)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "DevGuild"
    guild.owner_id = 999
    guild.me = MagicMock(spec=discord.Member)
    guild.me.id = 1

    member = MagicMock(spec=discord.Member)
    member.id = 50
    member.bot = False
    member.roles = []
    member.guild_permissions = discord.Permissions.none()
    member.send = AsyncMock()

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 200

    before = MagicMock(spec=discord.Message, id=300, guild=guild, author=member, channel=channel, webhook_id=None, content="hello", mentions=[], role_mentions=[])
    after = MagicMock(spec=discord.Message, id=300, guild=guild, author=member, channel=channel, webhook_id=None, content="https://bad.example", mentions=[], role_mentions=[])

    # New message increments spam count to 1
    assert await cog.process_message(before) == []
    # Edit does NOT increment spam count (would be 2 if it did), but DOES detect newly added link
    await cog.on_message_edit(before, after)
    warnings = await cog.mod_service.get_warnings(1, 50)
    assert len(warnings) == 1
    assert "Disallowed link" in warnings[0]["reason"]

    # Exempt channel bypass
    await db.execute("UPDATE automod_configs SET exempt_channels = '200' WHERE guild_id = 1")
    msg_exempt = MagicMock(spec=discord.Message, id=301, guild=guild, author=member, channel=channel, webhook_id=None, content="https://bad.example", mentions=[], role_mentions=[])
    assert await cog.process_message(msg_exempt) == []

    # Exempt role bypass
    await db.execute("UPDATE automod_configs SET exempt_channels = '', exempt_roles = '777' WHERE guild_id = 1")
    role = MagicMock(id=777)
    member.roles = [role]
    msg_role_exempt = MagicMock(spec=discord.Message, id=302, guild=guild, author=member, channel=channel, webhook_id=None, content="https://bad.example", mentions=[], role_mentions=[])
    assert await cog.process_message(msg_role_exempt) == []

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_repeated_single_user_mentions_and_delete(tmp_path: Path) -> None:
    from tsukina.cogs.automod.cog import Automod
    from tsukina.cogs.automod.detectors import MentionDetector

    # Pure detector check: repeated <@123>, <@!123>, <@&456>
    assert MentionDetector.count_mentions("hi <@123> <@123> <@!123> <@123> <@123>", unique_user_mentions=1, unique_role_mentions=0) == 5
    assert MentionDetector.count_mentions("ping <@&456> <@&456> <@&456> <@&456> <@&456> <@&456>", unique_user_mentions=0, unique_role_mentions=1) == 6
    assert MentionDetector.count_mentions("hi <@123> <@123>", unique_user_mentions=1, unique_role_mentions=0) == 2

    db = Database(tmp_path / "automod_mentions.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.is_owner = AsyncMock(return_value=False)  # type: ignore[method-assign]
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    await db.execute(
        "INSERT INTO automod_configs (guild_id, enabled, mentions_threshold) VALUES (1, 1, 5)"
    )
    await db.execute(
        "INSERT INTO punishment_configs (guild_id, violation_type, punishment_type, duration_seconds, trigger_count, updated_by) "
        "VALUES (1, 'mentions', 'timeout', 600, 1, 999)"
    )

    def _role(pos: int) -> MagicMock:
        r = MagicMock(position=pos)
        r.__gt__ = lambda self, other: self.position > other.position
        r.__ge__ = lambda self, other: self.position >= other.position
        r.__lt__ = lambda self, other: self.position < other.position
        r.__le__ = lambda self, other: self.position <= other.position
        return r

    guild = MagicMock(spec=discord.Guild, id=1, owner_id=999)
    bot_member = MagicMock(spec=discord.Member, id=2, top_role=_role(10))
    bot_member.guild_permissions = discord.Permissions(moderate_members=True, manage_messages=True)
    guild.me = bot_member

    member = MagicMock(spec=discord.Member, id=50, bot=False, roles=[], top_role=_role(1))
    member.guild_permissions = discord.Permissions.none()
    member.timeout = AsyncMock()
    member.send = AsyncMock()

    channel = MagicMock(spec=discord.TextChannel, id=200)
    channel.send = AsyncMock()

    # 1. Below threshold (3 mentions) -> NOT triggered, NOT deleted
    ok_msg = MagicMock(
        spec=discord.Message,
        id=400,
        guild=guild,
        author=member,
        channel=channel,
        webhook_id=None,
        content="hi <@111> <@111> <@111>",
        mentions=[MagicMock(id=111)],
        role_mentions=[],
        delete=AsyncMock(),
    )
    assert await cog.process_message(ok_msg) == []
    ok_msg.delete.assert_not_awaited()

    # 2. Repeated same-user mention spam (10x @Leon, unique len == 1) -> triggered & deleted
    spam_msg = MagicMock(
        spec=discord.Message,
        id=401,
        guild=guild,
        author=member,
        channel=channel,
        webhook_id=None,
        content="Echa bro <@111> " * 10,
        mentions=[MagicMock(id=111)],
        role_mentions=[],
        delete=AsyncMock(),
    )
    enforced = await cog.process_message(spam_msg)
    assert "mentions" in enforced
    spam_msg.delete.assert_awaited_once()

    # 3. Delete failure (HTTPException) must NOT block enforcement
    resp = MagicMock(status=403, reason="Forbidden")
    spam_msg_fail_del = MagicMock(
        spec=discord.Message,
        id=402,
        guild=guild,
        author=member,
        channel=channel,
        webhook_id=None,
        content="ping <@&456> " * 6,
        mentions=[],
        role_mentions=[MagicMock(id=456)],
        delete=AsyncMock(side_effect=discord.HTTPException(resp, "Missing Permissions")),
    )
    enforced2 = await cog.process_message(spam_msg_fail_del)
    assert "mentions" in enforced2
    spam_msg_fail_del.delete.assert_awaited_once()

    await db.close()
    await bot.close()
