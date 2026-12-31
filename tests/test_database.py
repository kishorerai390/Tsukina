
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


@pytest.mark.asyncio
async def test_database_wal_foreign_keys_and_busy_timeout(tmp_path):
    db = Database(tmp_path / "wal_check.db")
    await db.connect()
    await db.initialize()

    journal = await db.fetchone("PRAGMA journal_mode")
    assert journal is not None and str(journal[0]).lower() == "wal"

    fk = await db.fetchone("PRAGMA foreign_keys")
    assert fk is not None and int(fk[0]) == 1

    timeout = await db.fetchone("PRAGMA busy_timeout")
    assert timeout is not None and int(timeout[0]) == 10000

    # Re-calling connect() must be idempotent
    original_conn = db.connection
    await db.connect()
    assert db.connection is original_conn

    await db.close()


@pytest.mark.asyncio
async def test_database_concurrent_reads_and_writes(tmp_path):
    import asyncio

    db = Database(tmp_path / "concurrent_rw.db")
    await db.connect()
    await db.initialize()

    # Seed settings for 5 guilds
    await asyncio.gather(
        *(
            db.execute(
                "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?)",
                (gid, f"!{gid}"),
            )
            for gid in range(1, 6)
        )
    )

    async def _write(i: int) -> int:
        gid = (i % 5) + 1
        return await db.log_audit(gid, 100 + i, "concurrent_write", f"entry-{i}")

    async def _read(i: int):
        gid = (i % 5) + 1
        row = await db.fetchone(
            "SELECT prefix FROM guild_settings WHERE guild_id = ?",
            (gid,),
        )
        return gid, row

    write_tasks = [_write(i) for i in range(40)]
    read_tasks = [_read(i) for i in range(60)]
    results = await asyncio.gather(*write_tasks, *read_tasks)

    assert len(results) == 100
    for gid, row in results[40:]:
        assert row is not None and row["prefix"] == f"!{gid}"

    count_row = await db.fetchone("SELECT COUNT(*) AS cnt FROM audit_logs")
    assert count_row is not None and count_row["cnt"] == 40

    await db.close()


@pytest.mark.asyncio
async def test_database_same_guild_simultaneous_operations(tmp_path):
    import asyncio

    db = Database(tmp_path / "same_guild.db")
    await db.connect()
    await db.initialize()

    guild_id = 424242

    async def _upsert_and_audit(i: int) -> None:
        await db.execute(
            "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET prefix = excluded.prefix",
            (guild_id, f"p{i}"),
        )
        await db.log_audit(guild_id, i, "prefix_update", f"p{i}")

    await asyncio.gather(*(_upsert_and_audit(i) for i in range(25)))

    settings_count = await db.fetchone(
        "SELECT COUNT(*) AS cnt FROM guild_settings WHERE guild_id = ?",
        (guild_id,),
    )
    settings_row = await db.fetchone(
        "SELECT prefix FROM guild_settings WHERE guild_id = ?",
        (guild_id,),
    )
    audit_count = await db.fetchone(
        "SELECT COUNT(*) AS cnt FROM audit_logs WHERE guild_id = ?",
        (guild_id,),
    )
    assert settings_count is not None and settings_count["cnt"] == 1
    assert settings_row is not None and settings_row["prefix"] in {f"p{i}" for i in range(25)}
    assert audit_count is not None and audit_count["cnt"] == 25

    await db.close()


@pytest.mark.asyncio
async def test_database_transaction_atomicity_and_rollback(tmp_path):
    import sqlite3

    db = Database(tmp_path / "tx_rollback.db")
    await db.connect()
    await db.initialize()

    assert db.connection is not None
    # Seed a guild row so the second statement triggers a real IntegrityError
    await db.execute(
        "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?)",
        (1, "!"),
    )

    # Multi-statement transaction: first statement succeeds, second fails.
    # Rollback MUST occur inside the same lock hold before releasing db._lock.
    with pytest.raises(sqlite3.IntegrityError):
        async with db._lock:
            try:
                await db.connection.execute(
                    "INSERT INTO audit_logs (guild_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
                    (1, 10, "tx_step_1", "should_rollback"),
                )
                await db.connection.execute(
                    "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?)",
                    (1, "?"),
                )
                await db.connection.commit()
            except Exception:
                await db.connection.rollback()
                raise

    # Lock must be released and neither partial nor failed change may persist
    assert not db._lock.locked()
    settings_row = await db.fetchone("SELECT prefix FROM guild_settings WHERE guild_id = ?", (1,))
    assert settings_row is not None and settings_row["prefix"] == "!"

    # Subsequent valid transaction must succeed cleanly without leaking partial state
    await db.log_audit(1, 20, "tx_after_rollback", "should_persist")

    rows = await db.fetchall("SELECT action FROM audit_logs ORDER BY id ASC")
    actions = [r["action"] for r in rows]
    assert actions == ["tx_after_rollback"]

    await db.close()


@pytest.mark.asyncio
async def test_database_lock_released_after_exceptions(tmp_path):
    import sqlite3

    db = Database(tmp_path / "lock_release.db")
    await db.connect()
    await db.initialize()

    await db.execute(
        "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?)",
        (777, "!"),
    )

    # 1. IntegrityError (duplicate primary key)
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute(
            "INSERT INTO guild_settings (guild_id, prefix) VALUES (?, ?)",
            (777, "?"),
        )

    # 2. OperationalError (invalid SQL syntax)
    with pytest.raises(sqlite3.OperationalError):
        await db.execute("INVALID SQL STATEMENT")

    # 3. Foreign-key constraint violation
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute(
            "INSERT INTO moderation_warnings (guild_id, case_id, target_id, moderator_id, reason) "
            "VALUES (?, ?, ?, ?, ?)",
            (777, 999999, 1, 2, "orphan warning"),
        )

    # Lock must remain unlocked and database must stay usable and consistent
    assert not db._lock.locked()
    await db.log_audit(777, 1, "post_error_write", "ok")
    row = await db.fetchone("SELECT prefix FROM guild_settings WHERE guild_id = ?", (777,))
    assert row is not None and row["prefix"] == "!"
    audit = await db.fetchone("SELECT action FROM audit_logs WHERE guild_id = ?", (777,))
    assert audit is not None and audit["action"] == "post_error_write"

    await db.close()


@pytest.mark.asyncio
async def test_database_closed_connection_raises_runtime_error(tmp_path):
    db = Database(tmp_path / "closed.db")
    await db.connect()
    await db.initialize()
    await db.close()

    # Double close is safe
    await db.close()

    with pytest.raises(RuntimeError, match="not connected"):
        await db.execute("SELECT 1")
    with pytest.raises(RuntimeError, match="not connected"):
        await db.fetchone("SELECT 1")
    with pytest.raises(RuntimeError, match="not connected"):
        await db.fetchall("SELECT 1")
    with pytest.raises(RuntimeError, match="not connected"):
        await db.initialize()