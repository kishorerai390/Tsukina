"""Tests for Phase 4 Security Foundation: schema, repository, services, and /security cog."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.bot import TsukinaBot
from tsukina.config import Config
from tsukina.database import Database
from tsukina.repositories.security_repository import (
    SECURITY_MODULES,
    SecurityRepository,
    normalize_module,
)
from tsukina.services.moderation_service import ModerationService
from tsukina.services.security import (
    IncidentService,
    PermissionService,
    ResponseEngine,
    SecurityAuditService,
    SecurityNotificationService,
    ThreatAnalyzer,
    WhitelistService,
)


def _make_guild(guild_id: int = 1, owner_id: int = 999) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.name = f"Guild-{guild_id}"
    guild.owner_id = owner_id
    guild.me = MagicMock(spec=discord.Member, id=555)
    guild.me.top_role = 100
    guild.me.guild_permissions = discord.Permissions(administrator=True)
    guild.get_channel = MagicMock(return_value=None)
    return guild


def _make_member(member_id: int, *, bot: bool = False, top_role: int = 10, role_ids: tuple[int, ...] = ()) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id = member_id
    member.bot = bot
    member.top_role = top_role
    member.roles = [MagicMock(id=rid) for rid in role_ids]
    member.guild_permissions = discord.Permissions(administrator=False)
    member.timeout = AsyncMock()
    member.kick = AsyncMock()
    member.ban = AsyncMock()
    return member


@pytest.mark.asyncio
async def test_security_schema_migration_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "sec_migration.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE guild_settings (
            guild_id INTEGER PRIMARY KEY,
            prefix TEXT NOT NULL DEFAULT '!',
            language TEXT NOT NULL DEFAULT 'en',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO guild_settings (guild_id, prefix) VALUES (42, '?');
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    await db.connect()
    await db.initialize()

    row = await db.fetchone("SELECT prefix FROM guild_settings WHERE guild_id = 42")
    assert row is not None and row["prefix"] == "?"

    expected_tables = {
        "security_configs",
        "security_whitelist",
        "security_incidents",
        "security_lockdowns",
        "security_backups",
        "security_threat_indicators",
        "security_verification_configs",
    }
    found = {
        r["name"]
        for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert expected_tables.issubset(found)
    await db.close()


@pytest.mark.asyncio
async def test_security_repository_crud_allowlist_cache_and_guild_isolation(tmp_path: Path) -> None:
    clock = [100.0]
    db = Database(tmp_path / "sec_repo.db")
    await db.connect()
    await db.initialize()
    repo = SecurityRepository(db, cache_ttl=5.0, max_cache_entries=2, now_fn=lambda: clock[0])

    # Default config is disabled across all modules
    cfg = await repo.get_config(1)
    assert cfg.enabled is False
    assert all(not cfg.is_module_enabled(m) for m in SECURITY_MODULES)

    # SQL column allowlist rejects arbitrary keys
    with pytest.raises(ValueError, match="Invalid security config field"):
        await repo.update_config(1, **{"enabled = 1; DROP TABLE security_configs; --": 1})

    # Normalize aliases
    assert normalize_module("anti-nuke") == "antinuke"
    assert normalize_module("anti_mass_mention") == "antimention"
    with pytest.raises(ValueError, match="Invalid security module"):
        normalize_module("unknown_module")

    # Enable master + toggle module; guild 2 stays isolated
    await repo.set_enabled(1, True)
    new_state, updated = await repo.toggle_module(1, "antinuke")
    assert new_state is True
    assert updated.is_module_enabled("antinuke") is True
    assert (await repo.get_config(2)).enabled is False

    # Stale in-flight read must not overwrite newer invalidation
    real_fetchone = db.fetchone
    intercepted = False

    async def _stale_fetchone(query: str, params=()):
        nonlocal intercepted
        if not intercepted and "FROM security_configs" in query and params == (99,):
            intercepted = True
            row = await real_fetchone(query, params)
            await repo.set_enabled(99, True)
            return row
        return await real_fetchone(query, params)

    db.fetchone = _stale_fetchone  # type: ignore[method-assign]
    stale = await repo.get_config(99)
    db.fetchone = real_fetchone  # type: ignore[method-assign]
    assert stale.enabled is False
    assert (await repo.get_config(99)).enabled is True

    # Reset guild 1 leaves guild 99 untouched
    await repo.reset_config(1)
    assert (await repo.get_config(1)).enabled is False
    assert (await repo.get_config(99)).enabled is True

    await db.close()


@pytest.mark.asyncio
async def test_security_repository_rollback_holds_lock_across_double_cancel(tmp_path: Path) -> None:
    db = Database(tmp_path / "sec_cancel.db")
    await db.connect()
    await db.initialize()
    repo = SecurityRepository(db)

    assert db.connection is not None
    real_commit = db.connection.commit
    real_rollback = db.connection.rollback
    entered_commit = asyncio.Event()
    entered_rollback = asyncio.Event()
    allow_finish = asyncio.Event()

    async def _slow_commit() -> None:
        entered_commit.set()
        await asyncio.sleep(10)

    async def _gated_rollback() -> None:
        entered_rollback.set()
        await allow_finish.wait()
        await real_rollback()

    db.connection.commit = _slow_commit  # type: ignore[method-assign]
    db.connection.rollback = _gated_rollback  # type: ignore[method-assign]

    task = asyncio.create_task(repo.set_enabled(7, True))
    await asyncio.wait_for(entered_commit.wait(), timeout=5.0)
    task.cancel()
    await asyncio.wait_for(entered_rollback.wait(), timeout=5.0)
    task.cancel()
    await asyncio.sleep(0.02)

    assert db._lock.locked() is True
    assert not task.done()

    allow_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    db.connection.commit = real_commit  # type: ignore[method-assign]
    db.connection.rollback = real_rollback  # type: ignore[method-assign]
    assert not db._lock.locked()
    assert (await repo.get_config(7)).enabled is False
    await db.close()


@pytest.mark.asyncio
async def test_whitelist_permissions_threat_analyzer_and_response_engine(tmp_path: Path) -> None:
    db = Database(tmp_path / "sec_services.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]

    repo = SecurityRepository(db)
    whitelist = WhitelistService(repo)
    incidents = IncidentService(repo)
    notifications = SecurityNotificationService(bot, repo)
    audit = SecurityAuditService(db, incidents, notifications)
    analyzer = ThreatAnalyzer()
    mod = ModerationService(db)
    engine = ResponseEngine(mod, whitelist, audit)

    guild = _make_guild(10, owner_id=999)
    alert_ch = MagicMock(spec=discord.TextChannel, id=777)
    alert_ch.send = AsyncMock()
    alert_ch.permissions_for = MagicMock(return_value=discord.Permissions(send_messages=True, embed_links=True))
    guild.get_channel.return_value = alert_ch
    await repo.update_config(10, enabled=True, alert_channel_id=777)

    # Whitelist checks
    owner = _make_member(999, top_role=200)
    owner.guild = guild
    assert await whitelist.is_member_trusted(owner) is True

    trusted_user = _make_member(20, top_role=10, role_ids=(300,))
    trusted_user.guild = guild
    assert await whitelist.is_member_trusted(trusted_user) is False
    await whitelist.add(10, "role", 300, added_by=999, reason="Staff")
    assert await whitelist.is_member_trusted(trusted_user) is True

    await whitelist.add(10, "domain", "example.com", added_by=999)
    assert await whitelist.is_domain_whitelisted(10, "EXAMPLE.COM") is True
    assert await whitelist.is_domain_whitelisted(20, "example.com") is False

    # PermissionService dangerous perm diff
    diff = PermissionService.diff_dangerous_permissions(
        discord.Permissions(send_messages=True),
        discord.Permissions(send_messages=True, administrator=True, manage_roles=True),
    )
    assert diff == ["administrator", "manage_roles"]

    # ThreatAnalyzer low confidence downgrades to log
    low_conf = analyzer.assess(
        module="antinuke",
        base_severity="critical",
        confidence=0.3,
        burst_count=5,
        threshold=2,
        reasons=("stale audit log",),
    )
    assert low_conf.recommended_action == "log"

    # Trusted member is logged, not punished
    high_threat = analyzer.assess(
        module="antinuke",
        base_severity="high",
        confidence=0.95,
        burst_count=4,
        threshold=2,
        reasons=("channel delete burst",),
    )
    assert await engine.respond(guild, high_threat, actor=trusted_user) == "log_trusted"
    trusted_user.kick.assert_not_awaited()

    # Untrusted outranked actor gets banned (high 75 + burst bonus 10 = 85 -> critical -> ban)
    attacker = _make_member(40, top_role=5)
    attacker.guild = guild
    taken = await engine.respond(guild, high_threat, actor=attacker, target_id=888)
    assert taken == "ban"
    attacker.ban.assert_awaited_once()
    assert alert_ch.send.await_count >= 1
    am = alert_ch.send.call_args.kwargs["allowed_mentions"]
    assert not am.everyone and not am.users and not am.roles

    # Higher-role actor downgraded safely to log
    senior = _make_member(50, top_role=150)
    senior.guild = guild
    assert await engine.respond(guild, high_threat, actor=senior) == "log"
    senior.ban.assert_not_awaited()

    # Threat indicators scoped by guild + global (0)
    await repo.add_indicator(0, "domain", "evil.example", severity="critical", source="seed")
    await repo.add_indicator(10, "domain", "guild-evil.example", severity="high", source="admin")
    ind_g10 = {i.value for i in await repo.list_indicators(10, indicator_type="domain")}
    ind_g20 = {i.value for i in await repo.list_indicators(20, indicator_type="domain")}
    assert ind_g10 == {"evil.example", "guild-evil.example"}
    assert ind_g20 == {"evil.example"}

    # Incidents persisted
    recent = await incidents.list_recent(10, limit=10)
    assert len(recent) == 3

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_security_cog_loads_with_all_extensions_and_stays_under_slash_limit(tmp_path: Path) -> None:
    import sys

    saved_modules = dict(sys.modules)
    cfg = Config(
        discord_token="dummy",
        bot_name="Tsukina",
        default_prefix="!",
        dev_guild_id=None,
        database_path=tmp_path / "all_cogs.db",
        dashboard_host="127.0.0.1",
        dashboard_port=0,
        log_level="INFO",
    )
    bot = TsukinaBot(cfg)
    await bot.db.connect()
    await bot.db.initialize()
    extensions = [
        "tsukina.cogs.general",
        "tsukina.cogs.moderation",
        "tsukina.cogs.automod",
        "tsukina.cogs.logging",
        "tsukina.cogs.security",
        "tsukina.cogs.welcome",
        "tsukina.cogs.tickets",
        "tsukina.cogs.leveling",
        "tsukina.cogs.suggestions",
        "tsukina.cogs.utility",
        "tsukina.cogs.social",
        "tsukina.cogs.fun",
        "tsukina.cogs.games",
        "tsukina.cogs.music",
    ]
    try:
        for ext in extensions:
            await bot.load_extension(ext)

        app_cmds = bot.tree.get_commands()
        assert len(app_cmds) <= 100
        assert len([c for c in app_cmds if c.name == "security"]) == 1
        sec_app = next(c for c in app_cmds if c.name == "security")
        sub_names = {c.name for c in sec_app.commands}
        assert sub_names == {"status", "enable", "disable", "toggle", "whitelist", "incidents", "reset"}
    finally:
        await bot.close()
        for key in list(sys.modules):
            if key not in saved_modules:
                del sys.modules[key]
        sys.modules.update(saved_modules)


@pytest.mark.asyncio
async def test_threat_analyzer_nan_inf_and_unknown_severity_fail_safe() -> None:
    analyzer = ThreatAnalyzer()

    for bad_conf in (float("nan"), float("inf"), float("-inf"), -5.0, "not-a-number"):
        res = analyzer.assess(
            module="antinuke",
            base_severity="critical",
            confidence=bad_conf,  # type: ignore[arg-type]
            burst_count=10,
            threshold=2,
        )
        assert res.confidence == 0.0
        assert res.recommended_action == "log"

    unknown = analyzer.assess(
        module="antinuke",
        base_severity="apocalyptic",
        confidence=0.99,
        burst_count=10,
        threshold=1,
    )
    assert unknown.score == 0
    assert unknown.severity == "low"
    assert unknown.recommended_action == "log"
    assert any("unknown_severity" in r for r in unknown.reasons)

    assert analyzer.attribution_confidence(audit_entry_age_seconds=float("nan"), exact_target_match=True) == 0.0
    assert analyzer.attribution_confidence(audit_entry_age_seconds=-1.0, exact_target_match=True) == 0.0


@pytest.mark.asyncio
async def test_response_engine_hardening_scenarios(tmp_path: Path) -> None:
    clock = [10.0]
    db = Database(tmp_path / "sec_resp_hard.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]

    repo = SecurityRepository(db)
    whitelist = WhitelistService(repo)
    incidents = IncidentService(repo)
    notifications = SecurityNotificationService(bot, repo)
    audit = SecurityAuditService(db, incidents, notifications)
    analyzer = ThreatAnalyzer()
    mod = ModerationService(db)
    engine = ResponseEngine(mod, whitelist, audit, dedup_ttl=10.0, now_fn=lambda: clock[0])

    guild = _make_guild(1, owner_id=999)
    await repo.update_config(1, enabled=True)

    critical = analyzer.assess(module="antinuke", base_severity="critical", confidence=0.95, burst_count=3, threshold=2)
    warn_threat = analyzer.assess(module="antispam", base_severity="low", confidence=0.9, burst_count=1, threshold=1)
    assert warn_threat.recommended_action == "warn"

    # 1. Missing actor attribution must never record an executed punishment
    assert await engine.respond(guild, critical, actor=None, target_id=111) == "log"
    recent = await incidents.list_recent(1, limit=1)
    assert recent[0].action_taken == "log"
    assert "missing_actor_attribution" in recent[0].details["reasons"]

    # 2. Bot missing required permission downgrades to log (no ban, no case)
    guild.me.guild_permissions = discord.Permissions(send_messages=True)
    attacker = _make_member(42, top_role=5)
    attacker.guild = guild
    assert await engine.respond(guild, critical, actor=attacker) == "log"
    attacker.ban.assert_not_awaited()
    assert await db.fetchone("SELECT 1 FROM moderation_cases WHERE guild_id = 1 AND target_id = 42") is None

    # 3. Cross-guild member rejected
    guild.me.guild_permissions = discord.Permissions(administrator=True)
    foreign_member = _make_member(43, top_role=5)
    foreign_member.guild = _make_guild(2)
    assert await engine.respond(guild, critical, actor=foreign_member) == "log"
    foreign_member.ban.assert_not_awaited()

    # 4. Discord Forbidden during enforcement records fallback "log" and creates no case
    attacker.ban = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Perms"))
    assert await engine.respond(guild, critical, actor=attacker) == "log"
    assert await db.fetchone("SELECT 1 FROM moderation_cases WHERE guild_id = 1 AND target_id = 42") is None

    # 5. Successful enforcement + duplicate suppression within dedup_ttl
    attacker.ban = AsyncMock()
    assert await engine.respond(guild, critical, actor=attacker, target_id=777) == "ban"
    assert attacker.ban.await_count == 1
    assert await engine.respond(guild, critical, actor=attacker, target_id=777) == "log_duplicate"
    assert attacker.ban.await_count == 1

    # 6. Warn action persists moderation case when succeeding
    warned = _make_member(44, top_role=5)
    warned.guild = guild
    assert await engine.respond(guild, warn_threat, actor=warned) == "warn"
    case_row = await db.fetchone("SELECT action FROM moderation_cases WHERE guild_id = 1 AND target_id = 44")
    assert case_row is not None and case_row["action"] == "warn"

    # 7. Audit persistence failure does NOT mask an already-executed enforcement
    real_log_incident = audit.log_incident
    audit.log_incident = AsyncMock(side_effect=RuntimeError("audit DB down"))  # type: ignore[method-assign]
    attacker2 = _make_member(45, top_role=5)
    attacker2.guild = guild
    assert await engine.respond(guild, critical, actor=attacker2) == "ban"
    attacker2.ban.assert_awaited_once()
    audit.log_incident = real_log_incident  # type: ignore[method-assign]

    # 8. Cancellation during enforcement propagates CancelledError cleanly
    attacker3 = _make_member(46, top_role=5)
    attacker3.guild = guild
    attacker3.ban = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await engine.respond(guild, critical, actor=attacker3)

    # 9. Notification failure does not crash audit/security operations
    bad_ch = MagicMock(spec=discord.TextChannel, id=888)
    bad_ch.permissions_for = MagicMock(return_value=discord.Permissions(send_messages=True, embed_links=True))
    bad_ch.send = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500, reason="Error"), "Boom"))
    guild.get_channel.return_value = bad_ch
    await repo.update_config(1, alert_channel_id=888)
    assert await notifications.notify_incident(guild, (await incidents.list_recent(1, limit=1))[0]) is False

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_security_repository_validation_malformed_json_and_concurrency(tmp_path: Path) -> None:
    db = Database(tmp_path / "sec_val.db")
    await db.connect()
    await db.initialize()
    repo = SecurityRepository(db)

    # Invalid whitelist IDs and domains rejected
    with pytest.raises(ValueError, match="positive integer ID"):
        await repo.add_whitelist(1, "user", "not-an-id")
    with pytest.raises(ValueError, match="Invalid domain"):
        await repo.add_whitelist(1, "domain", "https://evil.com/path")
    with pytest.raises(ValueError, match="Invalid domain"):
        await repo.add_whitelist(1, "domain", "bad..example.com")
    with pytest.raises(ValueError, match="Invalid severity"):
        await repo.create_incident(1, module="antinuke", severity="extreme")
    with pytest.raises(ValueError, match="guild_id must be >= 0"):
        await repo.add_indicator(-1, "domain", "evil.example")

    # Non-finite confidence clamped to 0.0 (never 1.0)
    inc = await repo.create_incident(1, module="antinuke", severity="high", confidence=float("nan"))
    assert inc.confidence == 0.0

    # Malformed options_json fails safely to {}
    await db.execute(
        "INSERT INTO security_configs (guild_id, enabled, options_json) VALUES (?, 1, ?)",
        (55, "{not valid json"),
    )
    cfg = await repo.get_config(55)
    assert cfg.enabled is True
    assert cfg.options == {}

    # Concurrent updates across guilds preserve isolation and cache coherence
    await asyncio.gather(*(repo.set_module_enabled(g, "antiraid", True) for g in range(10, 20)))
    for g in range(10, 20):
        assert (await repo.get_config(g)).get_module_flag("antiraid") is True
    assert (await repo.get_config(999)).get_module_flag("antiraid") is False

    await db.close()
