"""Regression tests for command-path performance optimisations."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tsukina.database import Database
from tsukina.services.leveling_service import LevelingConfig, LevelingService


@pytest.mark.asyncio
async def test_leveling_config_cache_and_update_invalidation(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_cache.db")
    await db.connect()
    await db.initialize()
    service = LevelingService(db)

    original_fetchone = db.fetchone
    fetch_count = 0

    async def counted_fetchone(query: str, parameters=()):
        nonlocal fetch_count
        fetch_count += 1
        return await original_fetchone(query, parameters)

    db.fetchone = counted_fetchone  # type: ignore[method-assign]

    first = await service.get_config(42)
    second = await service.get_config(42)
    assert first.enabled is False
    assert second is first
    assert fetch_count == 1

    updated = await service.update_config(42, enabled=True)
    assert updated.enabled is True
    assert fetch_count == 2

    refreshed = await service.get_config(42)
    assert refreshed.enabled is True
    assert fetch_count == 2

    await db.close()


@pytest.mark.asyncio
async def test_award_xp_reuses_supplied_config_without_extra_read(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_config_reuse.db")
    await db.connect()
    await db.initialize()
    service = LevelingService(db)
    service.get_config = AsyncMock(side_effect=AssertionError("unexpected config database read"))  # type: ignore[method-assign]

    config = LevelingConfig(
        guild_id=7,
        enabled=True,
        min_xp=10,
        max_xp=10,
        cooldown_seconds=0,
    )
    result = await service.award_xp(7, 99, content="fast command path", config=config)

    assert result.awarded is True
    assert result.xp_gained == 10
    service.get_config.assert_not_awaited()

    await db.close()


@pytest.mark.asyncio
async def test_config_cache_rejects_stale_in_flight_read(tmp_path: Path) -> None:
    import asyncio

    db = Database(tmp_path / "leveling_stale_read.db")
    await db.connect()
    await db.initialize()
    service = LevelingService(db)

    read_started = asyncio.Event()
    allow_read_finish = asyncio.Event()
    original_fetchone = db.fetchone
    intercepted = False

    async def delayed_fetchone(query: str, parameters=()):
        nonlocal intercepted
        if not intercepted and "FROM leveling_configs" in query:
            intercepted = True
            row = await original_fetchone(query, parameters)
            read_started.set()
            await allow_read_finish.wait()
            return row
        return await original_fetchone(query, parameters)

    db.fetchone = delayed_fetchone  # type: ignore[method-assign]

    in_flight = asyncio.create_task(service.get_config(55))
    await read_started.wait()

    # Commit a newer config while the old read is paused in flight
    await service.update_config(55, enabled=True)
    allow_read_finish.set()
    await in_flight

    # The stale in-flight read must NOT overwrite the cache with enabled=False
    fresh = await service.get_config(55)
    assert fresh.enabled is True

    await db.close()


@pytest.mark.asyncio
async def test_update_config_rejects_invalid_column(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_allowlist.db")
    await db.connect()
    await db.initialize()
    service = LevelingService(db)

    with pytest.raises(ValueError, match="Invalid leveling config field"):
        await service.update_config(1, nonexistent_col=123)

    with pytest.raises(ValueError, match="Invalid leveling config field"):
        await service.update_config(1, **{"enabled = 1; DROP TABLE member_xp; --": 1})

    await db.close()


@pytest.mark.asyncio
async def test_config_cache_version_is_bounded_o1(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_cache_bound.db")
    await db.connect()
    await db.initialize()
    service = LevelingService(db, max_cache_entries=5)

    for gid in range(1, 31):
        await service.update_config(gid, enabled=True)

    assert isinstance(service._config_cache_version, int)
    assert service._config_cache_version == 30
    assert len(service._config_cache) <= 5

    await db.close()
