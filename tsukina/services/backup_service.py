"""Encrypted SQLite backup and startup recovery via Backblaze B2 S3-compatible API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BackupConfig:
    enabled: bool
    provider: str
    s3_endpoint: str
    bucket: str
    access_key_id: str
    secret_access_key: str
    encryption_key: str
    interval_minutes: int = 30
    retention_count: int = 5

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> BackupConfig:
        src = env if env is not None else os.environ
        enabled = src.get("BACKUP_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        provider = src.get("BACKUP_PROVIDER", "b2").strip().lower()
        endpoint = src.get("BACKUP_S3_ENDPOINT", "").strip()
        bucket = src.get("BACKUP_BUCKET", "").strip()
        access_key = src.get("BACKUP_ACCESS_KEY_ID", "").strip()
        secret_key = src.get("BACKUP_SECRET_ACCESS_KEY", "").strip()
        enc_key = src.get("BACKUP_ENCRYPTION_KEY", "").strip()
        interval = max(1, int(src.get("BACKUP_INTERVAL_MINUTES", "30") or "30"))
        retention = max(1, int(src.get("BACKUP_RETENTION_COUNT", "5") or "5"))
        return cls(
            enabled=enabled,
            provider=provider,
            s3_endpoint=endpoint,
            bucket=bucket,
            access_key_id=access_key,
            secret_access_key=secret_key,
            encryption_key=enc_key,
            interval_minutes=interval,
            retention_count=retention,
        )

    def is_valid(self) -> bool:
        if not self.enabled:
            return False
        return all(
            [
                self.s3_endpoint.startswith("https://"),
                bool(self.bucket),
                bool(self.access_key_id),
                bool(self.secret_access_key),
                bool(self.encryption_key),
            ]
        )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_integrity_ok(path: Path) -> bool:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("PRAGMA integrity_check;").fetchone()
        return bool(row and str(row[0]).lower() == "ok")
    finally:
        conn.close()


class BackupService:
    """Manages encrypted SQLite snapshots and startup recovery."""

    MANIFEST_KEY = "tsukina/latest.json"

    def __init__(
        self,
        db_path: str | Path,
        config: BackupConfig | None = None,
        s3_client: Any | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.config = config or BackupConfig.from_env()
        self._s3_client = s3_client
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    def _get_s3(self) -> Any:
        if self._s3_client is not None:
            return self._s3_client
        import boto3  # type: ignore[import-not-found]

        return boto3.client(
            "s3",
            endpoint_url=self.config.s3_endpoint,
            aws_access_key_id=self.config.access_key_id,
            aws_secret_access_key=self.config.secret_access_key,
        )

    def _fernet(self) -> Fernet:
        return Fernet(self.config.encryption_key.encode("utf-8"))

    def _manifest_hmac_key(self) -> bytes:
        return hmac.new(
            self.config.encryption_key.encode("utf-8"),
            b"tsukina-backup-manifest-v1",
            hashlib.sha256,
        ).digest()

    def _sign_manifest(self, payload: dict[str, Any]) -> dict[str, Any]:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig = hmac.new(self._manifest_hmac_key(), canonical, hashlib.sha256).hexdigest()
        return {**payload, "hmac": sig}

    def _verify_manifest(self, data: Any) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        expected_keys = {"version", "key", "created_at", "size", "sha256", "hmac"}
        if set(data.keys()) != expected_keys:
            return None
        if data.get("version") != 1:
            return None
        sig = data.get("hmac")
        key = data.get("key")
        sha = data.get("sha256")
        size = data.get("size")
        created_at = data.get("created_at")
        if not (
            isinstance(sig, str)
            and isinstance(key, str)
            and key.startswith("tsukina/backups/")
            and isinstance(sha, str)
            and isinstance(size, int)
            and isinstance(created_at, str)
        ):
            return None
        payload = {
            "version": 1,
            "key": key,
            "created_at": created_at,
            "size": size,
            "sha256": sha,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        expected = hmac.new(self._manifest_hmac_key(), canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        return payload

    async def restore_if_needed(self) -> bool:
        """Restore latest encrypted backup if local DB is missing or empty."""
        if not self.config.is_valid():
            return False
        if self.db_path.exists() and self.db_path.stat().st_size > 0:
            return False

        async with self._lock:
            if self.db_path.exists() and self.db_path.stat().st_size > 0:
                return False
            return await asyncio.to_thread(self._restore_sync)

    def _restore_sync(self) -> bool:
        s3 = self._get_s3()
        try:
            manifest_obj = s3.get_object(Bucket=self.config.bucket, Key=self.MANIFEST_KEY)
            raw_manifest = json.loads(manifest_obj["Body"].read().decode("utf-8"))
        except Exception as exc:
            logger.warning("No remote backup manifest available: %s", type(exc).__name__)
            return False

        manifest = self._verify_manifest(raw_manifest)
        if manifest is None:
            logger.error("Backup manifest failed authentication or validation; aborting restore.")
            return False

        key = manifest["key"]
        expected_sha = manifest["sha256"]
        expected_size = manifest["size"]

        with tempfile.TemporaryDirectory(prefix="tsukina_restore_") as tmpdir:
            tmp_db = Path(tmpdir) / "restored.db"
            try:
                enc_obj = s3.get_object(Bucket=self.config.bucket, Key=key)
                encrypted = enc_obj["Body"].read()
                if len(encrypted) != expected_size:
                    logger.error("Backup encrypted size mismatch; aborting restore.")
                    return False
                plaintext = self._fernet().decrypt(encrypted)
            except (InvalidToken, Exception) as exc:
                logger.error("Failed to download or decrypt backup: %s", type(exc).__name__)
                return False

            tmp_db.write_bytes(plaintext)
            if _sha256_file(tmp_db) != expected_sha:
                logger.error("Backup SHA-256 checksum mismatch; aborting restore.")
                return False
            if not _sqlite_integrity_ok(tmp_db):
                logger.error("Restored SQLite failed integrity_check; aborting restore.")
                return False

            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_db), str(self.db_path))
            logger.info("Database restored successfully from %s", key)
            return True

    async def backup_now(self) -> bool:
        """Create, encrypt, upload, and verify a SQLite snapshot."""
        if not self.config.is_valid():
            return False
        if not self.db_path.exists() or self.db_path.stat().st_size == 0:
            return False
        if self._lock.locked():
            return False

        async with self._lock:
            return await asyncio.to_thread(self._backup_sync)

    def _backup_sync(self) -> bool:
        s3 = self._get_s3()
        with tempfile.TemporaryDirectory(prefix="tsukina_backup_") as tmpdir:
            snap_path = Path(tmpdir) / "snapshot.db"
            src_conn = sqlite3.connect(str(self.db_path))
            dst_conn = sqlite3.connect(str(snap_path))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

            if not _sqlite_integrity_ok(snap_path):
                logger.error("SQLite snapshot failed integrity_check; skipping upload.")
                return False

            sha256 = _sha256_file(snap_path)
            encrypted = self._fernet().encrypt(snap_path.read_bytes())
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            key = f"tsukina/backups/tsukina_{ts}.db.enc"

            try:
                s3.put_object(Bucket=self.config.bucket, Key=key, Body=encrypted)
                s3.head_object(Bucket=self.config.bucket, Key=key)
                manifest_payload = {
                    "version": 1,
                    "key": key,
                    "created_at": ts,
                    "size": len(encrypted),
                    "sha256": sha256,
                }
                manifest = json.dumps(self._sign_manifest(manifest_payload)).encode("utf-8")
                s3.put_object(Bucket=self.config.bucket, Key=self.MANIFEST_KEY, Body=manifest)
            except Exception as exc:
                logger.error("Remote backup upload failed: %s", type(exc).__name__)
                return False

            self._prune_old_backups(s3, keep_key=key)
            logger.info("Encrypted backup uploaded and verified: %s", key)
            return True

    def _prune_old_backups(self, s3: Any, keep_key: str | None = None) -> None:
        try:
            resp = s3.list_objects_v2(Bucket=self.config.bucket, Prefix="tsukina/backups/")
            objs = sorted(resp.get("Contents", []), key=lambda o: o["Key"])
            excess = len(objs) - self.config.retention_count
            for obj in objs[: max(0, excess)]:
                if keep_key and obj["Key"] == keep_key:
                    continue
                s3.delete_object(Bucket=self.config.bucket, Key=obj["Key"])
        except Exception as exc:
            logger.warning("Backup retention pruning failed: %s", type(exc).__name__)

    def start_periodic_backups(self) -> None:
        if not self.config.is_valid() or self._task is not None:
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(self.config.interval_minutes * 60)
                try:
                    await self.backup_now()
                except Exception as exc:
                    logger.warning("Periodic backup failed: %s", type(exc).__name__)

        self._task = asyncio.create_task(_loop())

    async def stop(self, timeout: float = 10.0) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self.config.is_valid():
            try:
                await asyncio.wait_for(self.backup_now(), timeout=timeout)
            except Exception as exc:
                logger.warning("Shutdown backup skipped/failed: %s", type(exc).__name__)
