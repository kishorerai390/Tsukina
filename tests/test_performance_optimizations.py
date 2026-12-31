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
