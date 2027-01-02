"""Tests for Render port binding, /health endpoint, voice deps, and encrypted B2 backup."""

from __future__ import annotations

import importlib.util
import io
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web
from cryptography.fernet import Fernet

from tsukina.config import Config
from tsukina.dashboard.app import Dashboard
from tsukina.services.backup_service import BackupConfig, BackupService


def test_render_port_host_and_voice_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "test-token")
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("DASHBOARD_PORT", raising=False)
    monkeypatch.delenv("DASHBOARD_HOST", raising=False)

    cfg_default = Config.load()
    assert cfg_default.dashboard_host == "0.0.0.0"
    assert cfg_default.dashboard_port == 10000

    monkeypatch.setenv("PORT", "12345")
    cfg_render = Config.load()
    assert cfg_render.dashboard_port == 12345

    assert importlib.util.find_spec("nacl") is not None
    assert importlib.util.find_spec("davey") is not None


def test_config_requires_bot_token_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.setenv("DISCORD_TOKEN", "wrong-env-var")

    with pytest.raises(RuntimeError, match="BOT_TOKEN is missing"):
        Config.load()


@pytest.mark.asyncio
async def test_health_endpoint_returns_200() -> None:
    bot = MagicMock()
    bot.is_ready.return_value = False
    bot.guilds = []
    bot.db = MagicMock(connection=None)
    dash = Dashboard(bot, "0.0.0.0", 10000)

    app = web.Application()
    app.router.add_get("/health", dash.health)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/health")
        assert resp.status == 200
        data = await resp.json()
        assert data["application"] == "Tsukina"
        assert data["status"] == "starting"


class FakeS3:
    def __init__(self, fail_put: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_put = fail_put

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        if self.fail_put:
            raise RuntimeError("upload failed")
        self.objects[Key] = Body

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        if Key not in self.objects:
            raise KeyError(Key)
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, *, Bucket: str, Prefix: str) -> dict:
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys]}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop(Key, None)


def _create_wal_db(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);")
    conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('test', ?);", (value,))
    conn.commit()
    conn.close()


@pytest.mark.asyncio
async def test_backup_restore_integrity_retention_and_protections(tmp_path: Path) -> None:
    key = Fernet.generate_key().decode("utf-8")
    cfg = BackupConfig(
        enabled=True,
        provider="b2",
        s3_endpoint="https://s3.us-west-004.backblazeb2.com",
        bucket="tsukina-test",
        access_key_id="ak",
        secret_access_key="sk",
        encryption_key=key,
        retention_count=2,
    )
    s3 = FakeS3()
    db_path = tmp_path / "data" / "tsukina.db"
    _create_wal_db(db_path, "hello-wal")

    svc = BackupService(db_path, config=cfg, s3_client=s3)

    # Missing remote backup when DB exists -> does not overwrite
    assert await svc.restore_if_needed() is False

    # Backup succeeds & updates manifest
    assert await svc.backup_now() is True
    assert svc.MANIFEST_KEY in s3.objects

    # Retention pruning keeps only 2
    s3.put_object(Bucket="tsukina-test", Key="tsukina/backups/tsukina_20200101T000000Z.db.enc", Body=b"old1")
    s3.put_object(Bucket="tsukina-test", Key="tsukina/backups/tsukina_20200102T000000Z.db.enc", Body=b"old2")
    assert await svc.backup_now() is True
    backup_keys = [k for k in s3.objects if k.startswith("tsukina/backups/")]
    assert len(backup_keys) == 2

    # Delete local DB and restore
    db_path.unlink()
    assert await svc.restore_if_needed() is True
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT v FROM kv WHERE k='test';").fetchone()[0] == "hello-wal"
    conn.close()

    # Corrupt backup rejected
    db_path.unlink()
    latest_key = next(k for k in s3.objects if k.startswith("tsukina/backups/"))
    s3.objects[latest_key] = b"corrupted-bytes"
    assert await svc.restore_if_needed() is False
    assert not db_path.exists()

    # Wrong encryption key rejected
    wrong_cfg = BackupConfig(
        enabled=True,
        provider="b2",
        s3_endpoint="https://s3.us-west-004.backblazeb2.com",
        bucket="tsukina-test",
        access_key_id="ak",
        secret_access_key="sk",
        encryption_key=Fernet.generate_key().decode("utf-8"),
    )
    assert await BackupService(db_path, config=wrong_cfg, s3_client=s3).restore_if_needed() is False

    # Failed upload does not crash
    _create_wal_db(db_path, "v2")
    assert await BackupService(db_path, config=cfg, s3_client=FakeS3(fail_put=True)).backup_now() is False


@pytest.mark.asyncio
async def test_manifest_authentication_tampering_and_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import aiohttp
    import json
    import socket
    from unittest.mock import AsyncMock

    key = Fernet.generate_key().decode("utf-8")
    cfg = BackupConfig(
        enabled=True,
        provider="b2",
        s3_endpoint="https://s3.us-west-004.backblazeb2.com",
        bucket="tsukina-test",
        access_key_id="ak",
        secret_access_key="sk",
        encryption_key=key,
        retention_count=2,
    )
    s3 = FakeS3()
    db_path = tmp_path / "data" / "tsukina.db"
    _create_wal_db(db_path, "auth-test")
    svc = BackupService(db_path, config=cfg, s3_client=s3)
    assert await svc.backup_now() is True

    # 1. Tampered signature rejected
    db_path.unlink()
    m = json.loads(s3.objects[svc.MANIFEST_KEY].decode("utf-8"))
    bad_sig = dict(m, hmac="0" * 64)
    s3.objects[svc.MANIFEST_KEY] = json.dumps(bad_sig).encode("utf-8")
    assert await svc.restore_if_needed() is False

    # 2. Missing signature rejected
    no_sig = {k: v for k, v in m.items() if k != "hmac"}
    s3.objects[svc.MANIFEST_KEY] = json.dumps(no_sig).encode("utf-8")
    assert await svc.restore_if_needed() is False

    # 3. Unsupported version rejected
    bad_ver = dict(m, version=99)
    s3.objects[svc.MANIFEST_KEY] = json.dumps(bad_ver).encode("utf-8")
    assert await svc.restore_if_needed() is False

    # 4. Invalid JSON rejected
    s3.objects[svc.MANIFEST_KEY] = b"{not-json"
    assert await svc.restore_if_needed() is False

    # 5. Actual Dashboard.start() on dynamic local port -> /health -> cleanup
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]

    bot = MagicMock()
    bot.is_ready.return_value = True
    bot.guilds = [MagicMock()]
    bot.latency = 0.05
    bot.db = MagicMock(connection=object())

    dash = Dashboard(bot, "0.0.0.0", free_port)
    await dash.start()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{free_port}/health") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert body["status"] == "online"
    finally:
        if dash.runner is not None:
            await dash.runner.cleanup()


@pytest.mark.asyncio
async def test_manifest_strict_fields_and_size_mismatch(tmp_path: Path) -> None:
    import json

    key = Fernet.generate_key().decode("utf-8")
    cfg = BackupConfig(
        enabled=True,
        provider="b2",
        s3_endpoint="https://s3.us-west-004.backblazeb2.com",
        bucket="tsukina-test",
        access_key_id="ak",
        secret_access_key="sk",
        encryption_key=key,
    )
    s3 = FakeS3()
    db_path = tmp_path / "data" / "tsukina.db"
    _create_wal_db(db_path, "strict-test")
    svc = BackupService(db_path, config=cfg, s3_client=s3)
    assert await svc.backup_now() is True

    db_path.unlink()
    m = json.loads(s3.objects[svc.MANIFEST_KEY].decode("utf-8"))

    # Unexpected extra field rejected
    extra = dict(m, unexpected="x")
    s3.objects[svc.MANIFEST_KEY] = json.dumps(extra).encode("utf-8")
    assert await svc.restore_if_needed() is False

    # Encrypted size mismatch rejected
    s3.objects[svc.MANIFEST_KEY] = json.dumps(m).encode("utf-8")
    s3.objects[m["key"]] = s3.objects[m["key"]] + b"extra"
    assert await svc.restore_if_needed() is False


@pytest.mark.asyncio
async def test_concurrent_backup_and_truncated_backup_rejection(tmp_path: Path) -> None:
    key = Fernet.generate_key().decode("utf-8")
    cfg = BackupConfig(
        enabled=True,
        provider="b2",
        s3_endpoint="https://s3.us-west-004.backblazeb2.com",
        bucket="tsukina-test",
        access_key_id="ak",
        secret_access_key="sk",
        encryption_key=key,
    )
    s3 = FakeS3()
    db_path = tmp_path / "data" / "tsukina.db"
    _create_wal_db(db_path, "adv-test")
    svc = BackupService(db_path, config=cfg, s3_client=s3)

    # Concurrent backup prevention
    await svc._lock.acquire()
    try:
        assert await svc.backup_now() is False
    finally:
        svc._lock.release()

    assert await svc.backup_now() is True
    db_path.unlink()

    # Truncated encrypted backup rejected
    import json
    m = json.loads(s3.objects[svc.MANIFEST_KEY].decode("utf-8"))
    s3.objects[m["key"]] = s3.objects[m["key"]][:16]
    assert await svc.restore_if_needed() is False
    assert not db_path.exists()
