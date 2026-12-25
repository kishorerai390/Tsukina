
import pytest

from tsukina.database import Database

@pytest.mark.asyncio
async def test_database_initialization(tmp_path):
    db = Database(tmp_path / "test.db")

    await db.connect()
    await db.initialize()

    row = await db.fetchone(
        "SELECT name FROM sqlite_master "
        "WHERE type = ? AND name = ?",
        ("table", "guild_settings"),
    )

    assert row is not None
    assert row["name"] == "guild_settings"

    await db.close()

@pytest.mark.asyncio
async def test_database_guild_settings(tmp_path):
    db = Database(tmp_path / "test.db")

    await db.connect()
    await db.initialize()

    await db.execute(
        "INSERT INTO guild_settings (guild_id, prefix) "
        "VALUES (?, ?)",
        (123456789, "?"),
    )

    row = await db.fetchone(
        "SELECT * FROM guild_settings WHERE guild_id = ?",
        (123456789,),
    )

    assert row["prefix"] == "?"

    await db.close()