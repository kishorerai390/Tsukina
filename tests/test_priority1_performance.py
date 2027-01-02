"""Regression tests for Phase 2 Priority 1: Automod config cache & Ticket open-channel fast path."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.automod.cog import Automod
from tsukina.cogs.tickets.cog import Tickets
from tsukina.database import Database
from tsukina.services.ticket_service import TicketService


@pytest.mark.asyncio
async def test_automod_config_cache_invalidation_and_lru(tmp_path: Path) -> None:
    db = Database(tmp_path / "automod_cache.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)
    cog._config_cache_max_entries = 2

    original_fetchone = db.fetchone
    fetch_count = 0

    async def counted_fetchone(query: str, parameters=()):
        nonlocal fetch_count
        fetch_count += 1
        return await original_fetchone(query, parameters)

    db.fetchone = counted_fetchone  # type: ignore[method-assign]

    # Cache hit & miss
    first = await cog.get_config(1)
    second = await cog.get_config(1)
    assert first.enabled is False
    assert second is first
    assert fetch_count == 1

    # Write invalidation for all mutators
    await cog.set_enabled(1, True)
    assert (await cog.get_config(1)).enabled is True
    assert fetch_count == 2

    await cog.update_threshold(1, "mentions_threshold", 9)
    assert (await cog.get_config(1)).mentions_threshold == 9
    assert fetch_count == 3

    await cog.toggle_exempt_role(1, 456)
    assert (await cog.get_config(1)).exempt_roles == (456,)
    assert fetch_count == 4

    await cog.toggle_exempt_channel(1, 789)
    assert (await cog.get_config(1)).exempt_channels == (789,)
    assert fetch_count == 5

    # Multi-guild isolation & bounded LRU eviction
    await cog.get_config(2)
    await cog.get_config(3)
    assert len(cog._config_cache) == 2
    assert 1 not in cog._config_cache
    assert 2 in cog._config_cache and 3 in cog._config_cache

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_automod_config_cache_rejects_stale_in_flight_read(tmp_path: Path) -> None:
    db = Database(tmp_path / "automod_stale.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)

    read_started = asyncio.Event()
    allow_finish = asyncio.Event()
    original_fetchone = db.fetchone
    intercepted = False

    async def delayed_fetchone(query: str, parameters=()):
        nonlocal intercepted
        if not intercepted and "FROM automod_configs" in query:
            intercepted = True
            row = await original_fetchone(query, parameters)
            read_started.set()
            await allow_finish.wait()
            return row
        return await original_fetchone(query, parameters)

    db.fetchone = delayed_fetchone  # type: ignore[method-assign]

    in_flight = asyncio.create_task(cog.get_config(42))
    await read_started.wait()
    await cog.set_enabled(42, True)
    allow_finish.set()
    await in_flight

    # Stale read must NOT repopulate cache with enabled=False
    assert (await cog.get_config(42)).enabled is True
    assert isinstance(cog._config_cache_version, int)

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_automod_concurrent_config_updates_multi_guild(tmp_path: Path) -> None:
    db = Database(tmp_path / "automod_concurrent.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Automod(bot)

    await asyncio.gather(*(cog.set_enabled(gid, gid % 2 == 0) for gid in range(1, 11)))
    results = await asyncio.gather(*(cog.get_config(gid) for gid in range(1, 11)))
    for gid, cfg in zip(range(1, 11), results):
        assert cfg.guild_id == gid
        assert cfg.enabled is (gid % 2 == 0)

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_ticket_open_channel_fast_path_lifecycle_and_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "tickets_fastpath.db"
    db = Database(db_path)
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)
    svc = cog.service

    await svc.hydrate_open_channels()
    assert svc.is_open_ticket_channel(9001) is False

    # Open ticket -> added immediately
    reserved = await svc.reserve_ticket(1, 100, "support")
    opened = await svc.finalize_ticket(1, reserved.ticket_number, 9001)
    assert opened.status == "OPEN"
    assert svc.is_open_ticket_channel(9001) is True

    # Non-ticket message makes ZERO SQLite reads
    svc.get_ticket_by_channel = AsyncMock(side_effect=AssertionError("unexpected DB query"))  # type: ignore[method-assign]
    non_ticket_msg = MagicMock(
        spec=discord.Message,
        guild=MagicMock(spec=discord.Guild, id=1),
        author=MagicMock(spec=discord.Member, bot=False, id=500),
        channel=MagicMock(spec=discord.TextChannel, id=123456),
    )
    await cog.on_message(non_ticket_msg)
    svc.get_ticket_by_channel.assert_not_awaited()

    # Restore real lookup for stale-entry self-healing test
    del svc.get_ticket_by_channel

    # Close -> removed; reopen -> re-added; delete -> removed
    await svc.close_ticket(1, opened.ticket_number, "done")
    assert svc.is_open_ticket_channel(9001) is False
    await svc.reopen_ticket(1, opened.ticket_number)
    assert svc.is_open_ticket_channel(9001) is True
    await svc.delete_ticket(1, opened.ticket_number)
    assert svc.is_open_ticket_channel(9001) is False

    # Seed another OPEN ticket and test restart recovery
    r2 = await svc.reserve_ticket(2, 200, "billing")
    t2 = await svc.finalize_ticket(2, r2.ticket_number, 9002)
    await db.close()

    # Restart simulation with fresh Database + TicketService
    db2 = Database(db_path)
    await db2.connect()
    svc2 = TicketService(db2)
    count = await svc2.hydrate_open_channels()
    assert count == 1
    assert svc2.is_open_ticket_channel(9002) is True
    assert svc2.is_open_ticket_channel(9001) is False

    # External close in SQLite leaves stale entry -> on_message prunes it
    await db2.execute("UPDATE tickets SET status = 'CLOSED' WHERE guild_id = 2 AND ticket_number = ?", (t2.ticket_number,))
    bot.db = db2  # type: ignore[attr-defined]
    cog2 = Tickets(bot)
    cog2.service = svc2
    stale_msg = MagicMock(
        spec=discord.Message,
        guild=MagicMock(spec=discord.Guild, id=2),
        author=MagicMock(spec=discord.Member, bot=False, id=501),
        channel=MagicMock(spec=discord.TextChannel, id=9002),
    )
    await cog2.on_message(stale_msg)
    assert svc2.is_open_ticket_channel(9002) is False

    await db2.close()
    await bot.close()


@pytest.mark.asyncio
async def test_ticket_hydration_failure_fallback_and_concurrency(tmp_path: Path) -> None:
    # 1. Unconnected DB failure falls back safely to SQLite lookups (returns True)
    closed_db = Database(tmp_path / "unconnected.db")
    svc_fail = TicketService(closed_db)
    assert await svc_fail.hydrate_open_channels() == 0
    assert svc_fail.is_open_ticket_channel(123) is True

    # 2. Concurrent open/close across multiple guilds keeps set exact
    db = Database(tmp_path / "tickets_concurrent.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    async def _open_one(idx: int) -> tuple[int, int, int]:
        gid = (idx % 3) + 1
        res = await svc.reserve_ticket(gid, 1000 + idx, "general")
        t = await svc.finalize_ticket(gid, res.ticket_number, 5000 + idx)
        return gid, t.ticket_number, 5000 + idx

    opened = await asyncio.gather(*(_open_one(i) for i in range(9)))
    assert len(svc._open_ticket_channels) == 9

    # Close even-indexed tickets concurrently
    to_close = opened[::2]
    await asyncio.gather(*(svc.close_ticket(g, num, "closed") for g, num, _ in to_close))
    expected_open = {ch for _, _, ch in opened[1::2]}
    assert svc._open_ticket_channels == expected_open

    await db.close()


@pytest.mark.asyncio
async def test_ticket_hydrate_assigns_state_under_lock(tmp_path: Path) -> None:
    db = Database(tmp_path / "tickets_hydrate_lock.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    r1 = await svc.reserve_ticket(1, 100, "general")
    await svc.finalize_ticket(1, r1.ticket_number, 7001)
    r2 = await svc.reserve_ticket(1, 101, "general")

    original_lock = db._lock

    class _TrackingLock:
        def __init__(self) -> None:
            self.held = False
            self.release_events: list[tuple[bool, set[int]]] = []

        async def __aenter__(self):
            await original_lock.__aenter__()
            self.held = True
            return self

        async def __aexit__(self, exc_type, exc, tb):
            self.held = False
            self.release_events.append((svc._open_channels_hydrated, set(svc._open_ticket_channels)))
            return await original_lock.__aexit__(exc_type, exc, tb)

    tracker = _TrackingLock()
    db._lock = tracker  # type: ignore[assignment]

    # Reset cache state and run hydrate concurrently with finalize
    svc._open_ticket_channels = set()
    svc._open_channels_hydrated = False
    await asyncio.gather(
        svc.hydrate_open_channels(),
        svc.finalize_ticket(1, r2.ticket_number, 7002),
    )

    # First lock release by hydrate_open_channels must already reflect hydrated state
    assert tracker.release_events[0][0] is True
    assert svc._open_channels_hydrated is True
    assert svc._open_ticket_channels == {7001, 7002}

    db._lock = original_lock
    await db.close()


@pytest.mark.asyncio
async def test_ticket_transitions_read_channel_before_commit(tmp_path: Path) -> None:
    db = Database(tmp_path / "tickets_precommit.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    res = await svc.reserve_ticket(1, 500, "support")
    opened = await svc.finalize_ticket(1, res.ticket_number, 8001)
    assert svc.is_open_ticket_channel(8001) is True

    # Simulate failure on SELECT channel_id in close/reopen/delete and verify DB status stays unchanged
    assert db.connection is not None
    real_execute = db.connection.execute

    async def _fail_select(query: str, parameters=()):
        if "SELECT channel_id FROM tickets" in query:
            raise RuntimeError("simulated pre-commit read failure")
        return await real_execute(query, parameters)

    # 1. close_ticket aborts before UPDATE/commit
    db.connection.execute = _fail_select  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated pre-commit read failure"):
        await svc.close_ticket(1, opened.ticket_number, "nope")
    db.connection.execute = real_execute  # type: ignore[method-assign]
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "OPEN"  # type: ignore[union-attr]
    assert svc.is_open_ticket_channel(8001) is True

    # Now close normally, then fail reopen_ticket before UPDATE/commit
    await svc.close_ticket(1, opened.ticket_number, "ok")
    assert svc.is_open_ticket_channel(8001) is False
    db.connection.execute = _fail_select  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated pre-commit read failure"):
        await svc.reopen_ticket(1, opened.ticket_number)
    db.connection.execute = real_execute  # type: ignore[method-assign]
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "CLOSED"  # type: ignore[union-attr]
    assert svc.is_open_ticket_channel(8001) is False

    # Reopen normally, then fail delete_ticket before UPDATE/commit
    await svc.reopen_ticket(1, opened.ticket_number)
    assert svc.is_open_ticket_channel(8001) is True
    db.connection.execute = _fail_select  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated pre-commit read failure"):
        await svc.delete_ticket(1, opened.ticket_number)
    db.connection.execute = real_execute  # type: ignore[method-assign]
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "OPEN"  # type: ignore[union-attr]
    assert svc.is_open_ticket_channel(8001) is True

    # Delete normally succeeds and removes from set
    await svc.delete_ticket(1, opened.ticket_number)
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "DELETED"  # type: ignore[union-attr]
    assert svc.is_open_ticket_channel(8001) is False

    await db.close()


@pytest.mark.asyncio
async def test_ticket_transitions_commit_failure_preserves_cache_and_db_status(tmp_path: Path) -> None:
    """Simulated SQLite commit failure must not change _open_ticket_channels or persisted ticket status."""
    db = Database(tmp_path / "tickets_commit_fail.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    assert db.connection is not None
    real_commit = db.connection.commit

    async def _fail_commit() -> None:
        raise RuntimeError("simulated sqlite commit failure")

    async def _read_persisted_status(guild_id: int, ticket_number: int) -> str:
        # Read from a separate read-only connection to verify true persisted state on disk
        reader = Database(tmp_path / "tickets_commit_fail.db")
        await reader.connect()
        try:
            row = await reader.fetchone(
                "SELECT status FROM tickets WHERE guild_id = ? AND ticket_number = ?",
                (guild_id, ticket_number),
            )
            assert row is not None
            return str(row["status"])
        finally:
            await reader.close()

    # 1. finalize_ticket commit failure (RESERVED -> OPEN must not take effect)
    reserved = await svc.reserve_ticket(1, 1001, "support")
    db.connection.commit = _fail_commit  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated sqlite commit failure"):
        await svc.finalize_ticket(1, reserved.ticket_number, 9101)
    db.connection.commit = real_commit  # type: ignore[method-assign]
    assert 9101 not in svc._open_ticket_channels
    assert await _read_persisted_status(1, reserved.ticket_number) == "RESERVED"
    assert (await svc.get_ticket(1, reserved.ticket_number)).status == "RESERVED"  # type: ignore[union-attr]

    # Now finalize succeeds
    opened = await svc.finalize_ticket(1, reserved.ticket_number, 9101)
    assert opened.status == "OPEN"
    assert 9101 in svc._open_ticket_channels

    # 2. close_ticket commit failure (OPEN -> CLOSED must not take effect)
    db.connection.commit = _fail_commit  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated sqlite commit failure"):
        await svc.close_ticket(1, opened.ticket_number, "nope")
    db.connection.commit = real_commit  # type: ignore[method-assign]
    assert 9101 in svc._open_ticket_channels
    assert await _read_persisted_status(1, opened.ticket_number) == "OPEN"
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "OPEN"  # type: ignore[union-attr]

    # Now close succeeds
    await svc.close_ticket(1, opened.ticket_number, "ok")
    assert 9101 not in svc._open_ticket_channels

    # 3. reopen_ticket commit failure (CLOSED -> OPEN must not take effect)
    db.connection.commit = _fail_commit  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated sqlite commit failure"):
        await svc.reopen_ticket(1, opened.ticket_number)
    db.connection.commit = real_commit  # type: ignore[method-assign]
    assert 9101 not in svc._open_ticket_channels
    assert await _read_persisted_status(1, opened.ticket_number) == "CLOSED"
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "CLOSED"  # type: ignore[union-attr]

    # Now reopen succeeds
    await svc.reopen_ticket(1, opened.ticket_number)
    assert 9101 in svc._open_ticket_channels

    # 4. delete_ticket commit failure (OPEN -> DELETED must not take effect)
    db.connection.commit = _fail_commit  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="simulated sqlite commit failure"):
        await svc.delete_ticket(1, opened.ticket_number)
    db.connection.commit = real_commit  # type: ignore[method-assign]
    assert 9101 in svc._open_ticket_channels
    assert await _read_persisted_status(1, opened.ticket_number) == "OPEN"
    assert (await svc.get_ticket(1, opened.ticket_number)).status == "OPEN"  # type: ignore[union-attr]

    # Unrelated commit afterwards must NOT accidentally persist the rolled-back delete
    await db.execute("INSERT INTO guild_settings (guild_id, prefix) VALUES (1, '!')")
    assert await _read_persisted_status(1, opened.ticket_number) == "OPEN"
    assert 9101 in svc._open_ticket_channels

    await db.close()


@pytest.mark.asyncio
async def test_ticket_hydrate_event_coordinated_race_with_transitions(tmp_path: Path) -> None:
    """Deterministic event-coordinated test for hydrate_open_channels racing with finalize/close."""
    db = Database(tmp_path / "tickets_hydrate_events.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    r1 = await svc.reserve_ticket(1, 2001, "general")
    await svc.finalize_ticket(1, r1.ticket_number, 6101)
    r2 = await svc.reserve_ticket(1, 2002, "general")
    r3 = await svc.reserve_ticket(1, 2003, "general")
    await svc.finalize_ticket(1, r3.ticket_number, 6103)

    # Clear in-memory cache to simulate startup before cog_load finishes
    svc._open_ticket_channels = set()
    svc._open_channels_hydrated = False

    assert db.connection is not None
    real_execute = db.connection.execute
    hydrate_in_lock = asyncio.Event()
    release_hydrate = asyncio.Event()

    async def _gated_execute(query: str, parameters=()):
        cur = await real_execute(query, parameters)
        if "SELECT channel_id FROM tickets WHERE status = 'OPEN'" in query:
            hydrate_in_lock.set()
            await release_hydrate.wait()
        return cur

    db.connection.execute = _gated_execute  # type: ignore[method-assign]

    hydrate_task = asyncio.create_task(svc.hydrate_open_channels())
    await asyncio.wait_for(hydrate_in_lock.wait(), timeout=5.0)

    # Start finalize(r2 -> 6102) and close(r3 / 6103) while hydrate holds db._lock
    finalize_task = asyncio.create_task(svc.finalize_ticket(1, r2.ticket_number, 6102))
    close_task = asyncio.create_task(svc.close_ticket(1, r3.ticket_number, "done"))

    # Give event loop ticks so both transition tasks block waiting on db._lock
    await asyncio.sleep(0.02)
    assert not finalize_task.done()
    assert not close_task.done()
    assert svc._open_channels_hydrated is False

    # Release hydrate; transitions must serialize after hydrate finishes assigning state
    release_hydrate.set()
    hydrated_count, _, _ = await asyncio.gather(hydrate_task, finalize_task, close_task)
    db.connection.execute = real_execute  # type: ignore[method-assign]

    # Hydrate saw {6101, 6103}, then finalize added 6102 and close removed 6103 -> {6101, 6102}
    assert hydrated_count == 2
    assert svc._open_channels_hydrated is True
    assert svc._open_ticket_channels == {6101, 6102}

    await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [1, 2, 5])
async def test_ticket_rollback_holds_lock_across_repeated_cancellations(
    tmp_path: Path,
    cancel_count: int,
) -> None:
    """Single, double, or repeated cancels must not release db._lock before rollback completes."""
    db = Database(tmp_path / f"tickets_cancel_{cancel_count}.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    r1 = await svc.reserve_ticket(1, 3001, "support")
    assert db.connection is not None
    real_commit = db.connection.commit
    real_rollback = db.connection.rollback

    entered_commit = asyncio.Event()
    entered_rollback = asyncio.Event()
    allow_rollback_finish = asyncio.Event()
    rollback_finished = asyncio.Event()
    waiter_acquired_lock = asyncio.Event()
    timeline: list[str] = []

    async def _slow_commit() -> None:
        timeline.append("commit_enter")
        entered_commit.set()
        await asyncio.sleep(10)

    async def _gated_rollback() -> None:
        timeline.append("rollback_start")
        entered_rollback.set()
        await allow_rollback_finish.wait()
        await real_rollback()
        timeline.append("rollback_done")
        rollback_finished.set()

    async def _concurrent_waiter() -> str:
        status = (await svc.get_ticket(1, r1.ticket_number)).status  # type: ignore[union-attr]
        waiter_acquired_lock.set()
        timeline.append(f"waiter_read:{status}")
        return status

    db.connection.commit = _slow_commit  # type: ignore[method-assign]
    db.connection.rollback = _gated_rollback  # type: ignore[method-assign]

    task = asyncio.create_task(svc.finalize_ticket(1, r1.ticket_number, 9501))
    await asyncio.wait_for(entered_commit.wait(), timeout=5.0)

    # First cancel triggers _rollback_quietly()
    task.cancel()
    await asyncio.wait_for(entered_rollback.wait(), timeout=5.0)

    # Spawn a concurrent waiter while rollback is in progress
    waiter = asyncio.create_task(_concurrent_waiter())

    # Send any remaining cancellations while awaiting rollback completion
    for _ in range(cancel_count - 1):
        task.cancel()
        await asyncio.sleep(0)

    # Neither the cancelled task nor the waiter may proceed while rollback is blocked
    await asyncio.sleep(0.02)
    assert not rollback_finished.is_set()
    assert not task.done()
    assert db._lock.locked() is True
    assert not waiter_acquired_lock.is_set()

    # Release rollback; task propagates CancelledError and waiter sees clean RESERVED state
    allow_rollback_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    seen_status = await asyncio.wait_for(waiter, timeout=5.0)

    db.connection.commit = real_commit  # type: ignore[method-assign]
    db.connection.rollback = real_rollback  # type: ignore[method-assign]

    assert seen_status == "RESERVED"
    assert 9501 not in svc._open_ticket_channels
    assert not db._lock.locked()
    assert timeline.index("rollback_done") < timeline.index("waiter_read:RESERVED")

    # A subsequent transaction must commit cleanly without being rolled back
    opened = await svc.finalize_ticket(1, r1.ticket_number, 9501)
    assert opened.status == "OPEN"
    assert 9501 in svc._open_ticket_channels

    await db.close()


@pytest.mark.asyncio
async def test_ticket_rollback_failure_preserves_original_exception_and_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If both commit and rollback fail, log rollback error once and preserve original exception."""
    import logging

    db = Database(tmp_path / "tickets_rb_fail.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    r = await svc.reserve_ticket(1, 4001, "billing")
    assert db.connection is not None
    real_commit = db.connection.commit
    real_rollback = db.connection.rollback

    async def _fail_commit() -> None:
        raise ValueError("ORIGINAL_COMMIT_ERROR")

    async def _fail_rollback() -> None:
        raise RuntimeError("SECONDARY_ROLLBACK_ERROR")

    db.connection.commit = _fail_commit  # type: ignore[method-assign]
    db.connection.rollback = _fail_rollback  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING), pytest.raises(ValueError, match="ORIGINAL_COMMIT_ERROR"):
        await svc.finalize_ticket(1, r.ticket_number, 9601)

    db.connection.commit = real_commit  # type: ignore[method-assign]
    db.connection.rollback = real_rollback  # type: ignore[method-assign]
    await real_rollback()

    assert not db._lock.locked()
    assert 9601 not in svc._open_ticket_channels
    matching = [rec for rec in caplog.records if "SECONDARY_ROLLBACK_ERROR" in rec.message]
    assert len(matching) == 1

    await db.close()


@pytest.mark.asyncio
async def test_all_four_ticket_transitions_safe_under_double_cancel(tmp_path: Path) -> None:
    """Verify finalize, close, reopen, and delete all hold db._lock and stay clean under double cancel."""
    db = Database(tmp_path / "tickets_four_double_cancel.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.hydrate_open_channels()

    assert db.connection is not None
    real_commit = db.connection.commit
    real_rollback = db.connection.rollback

    async def _run_double_cancel(coro, expected_status: str, expected_in_cache: bool, channel_id: int, ticket_num: int):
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

        task = asyncio.create_task(coro)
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
        assert (await svc.get_ticket(1, ticket_num)).status == expected_status  # type: ignore[union-attr]
        assert (channel_id in svc._open_ticket_channels) is expected_in_cache

    res = await svc.reserve_ticket(1, 5001, "general")
    await _run_double_cancel(svc.finalize_ticket(1, res.ticket_number, 9701), "RESERVED", False, 9701, res.ticket_number)
    await svc.finalize_ticket(1, res.ticket_number, 9701)

    await _run_double_cancel(svc.close_ticket(1, res.ticket_number, "nope"), "OPEN", True, 9701, res.ticket_number)
    await svc.close_ticket(1, res.ticket_number, "ok")

    await _run_double_cancel(svc.reopen_ticket(1, res.ticket_number), "CLOSED", False, 9701, res.ticket_number)
    await svc.reopen_ticket(1, res.ticket_number)

    await _run_double_cancel(svc.delete_ticket(1, res.ticket_number), "OPEN", True, 9701, res.ticket_number)
    await svc.delete_ticket(1, res.ticket_number)
    assert (await svc.get_ticket(1, res.ticket_number)).status == "DELETED"  # type: ignore[union-attr]
    assert 9701 not in svc._open_ticket_channels

    await db.close()
