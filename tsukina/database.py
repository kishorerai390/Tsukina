
import asyncio
import logging
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    prefix TEXT NOT NULL DEFAULT '!',
    language TEXT NOT NULL DEFAULT 'en',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY,
    language TEXT NOT NULL DEFAULT 'en',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    actor_id INTEGER,
    action TEXT NOT NULL,
    details TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_audit_guild
ON audit_logs(guild_id);

CREATE INDEX IF NOT EXISTS idx_audit_actor
ON audit_logs(actor_id);
"""

class Database:
    def __init__(self, database_path: Path):
        self.path = Path(database_path)
        self.connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self.connection is not None:
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)

        connection = await aiosqlite.connect(
            self.path,
            timeout=10,
        )

        connection.row_factory = aiosqlite.Row

        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.execute("PRAGMA busy_timeout=10000")

        self.connection = connection

        logger.info("SQLite database connected: %s", self.path)

    async def initialize(self) -> None:
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            await self.connection.executescript(SCHEMA)
            await self.connection.commit()

        logger.info("Database schema initialized.")

    async def execute(self, query: str, parameters=()) -> int:
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            await self.connection.commit()

            last_id = cursor.lastrowid or 0

            await cursor.close()

            return last_id

    async def fetchone(self, query: str, parameters=()):
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            result = await cursor.fetchone()

            await cursor.close()

            return result

    async def fetchall(self, query: str, parameters=()):
        if self.connection is None:
            raise RuntimeError("Database is not connected.")

        async with self._lock:
            cursor = await self.connection.execute(
                query, parameters
            )

            result = await cursor.fetchall()

            await cursor.close()

            return result

    async def close(self) -> None:
        if self.connection is None:
            return

        async with self._lock:
            await self.connection.close()
            self.connection = None

        logger.info("SQLite database connection closed.")