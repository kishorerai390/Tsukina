"""Tests for Phase 14.2 Per-Guild Custom Prefix System."""

from __future__ import annotations

from pathlib import Path

import pytest

from tsukina.database import Database
from tsukina.services.prefix_service import PrefixService, validate_prefix


def test_validate_prefix_rules() -> None:
    assert validate_prefix("!") == "!"
    assert validate_prefix("?") == "?"
    assert validate_prefix("ts!") == "ts!"
    assert validate_prefix("k!") == "k!"

    for bad in ("", "   ", "a b", "abcdef", "@everyone", "@here", "<@123>", "<#123>", "a\nb"):
        with pytest.raises(ValueError):
            validate_prefix(bad)


@pytest.mark.asyncio
async def test_prefix_persistence_isolation_and_reset(tmp_path: Path) -> None:
    db = Database(tmp_path / "prefix.db")
    await db.connect()
    await db.initialize()

    svc = PrefixService(db, default_prefix="!")
    assert await svc.get_prefix(None) == "!"
    assert await svc.get_prefix(1) == "!"
    assert await svc.get_prefix(2) == "!"

    old_p, new_p = await svc.set_prefix(1, "ts!", updated_by=42)
    assert (old_p, new_p) == ("!", "ts!")
    assert await svc.get_prefix(1) == "ts!"
    assert await svc.get_prefix(2) == "!"  # guild isolation

    # Persistence across fresh service instance
    svc2 = PrefixService(db, default_prefix="!")
    assert await svc2.get_prefix(1) == "ts!"

    # Reset
    prev = await svc2.reset_prefix(1)
    assert prev == "ts!"
    assert await svc2.get_prefix(1) == "!"

    await db.close()
