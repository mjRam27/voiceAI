"""Keeps the SQLite database safe on hosts with a temporary disk (Cloud Run).

When DATA_BACKUP_BUCKET is set:
  * at startup, before the database opens, the latest snapshot is restored from
    gs://<bucket>/<object> if there's no local database yet;
  * every BACKUP_INTERVAL_SECONDS (default 60), if anything changed, a consistent
    snapshot (SQLite's online backup API) is uploaded;
  * at exit (Cloud Run sends SIGTERM before stopping), one last snapshot is uploaded.

Credentials come from the metadata server (the service account the container runs
as), so no key files are needed. With max-instances=1 there's a single writer.
On a VM with a real disk, leave DATA_BACKUP_BUCKET empty (or keep it as an extra backup).
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("crm.backup")

TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
GCS = "https://storage.googleapis.com"


def _token() -> str:
    req = urllib.request.Request(TOKEN_URL, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)["access_token"]


class Backup:
    def __init__(self, db_path: Path, bucket: str, obj: str = "voiceai/app.db", interval: float = 60.0):
        self.db_path = db_path
        self.bucket = bucket
        self.obj = obj
        self.interval = interval
        self._last_signature: tuple[int, int] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------- restore
    def restore(self) -> bool:
        if self.db_path.exists():
            return False
        url = f"{GCS}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(self.obj, safe='')}?alt=media"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_token()}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                log.info("no backup yet in gs://%s/%s; starting fresh", self.bucket, self.obj)
                return False
            raise
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.write_bytes(data)
        log.info("restored database from gs://%s/%s (%d bytes)", self.bucket, self.obj, len(data))
        return True

    # -------------------------------------------------------------- upload
    def _signature(self) -> tuple[int, int] | None:
        files = [self.db_path, self.db_path.with_name(self.db_path.name + "-wal")]
        if not self.db_path.exists():
            return None
        return (sum(int(f.stat().st_mtime_ns) for f in files if f.exists()),
                sum(f.stat().st_size for f in files if f.exists()))

    def upload(self, force: bool = False) -> bool:
        with self._lock:
            sig = self._signature()
            if sig is None or (not force and sig == self._last_signature):
                return False
            with tempfile.TemporaryDirectory() as tmp:
                snap = Path(tmp) / "snapshot.db"
                src = sqlite3.connect(str(self.db_path))
                dst = sqlite3.connect(str(snap))
                try:
                    src.backup(dst)  # consistent copy, even while the app is writing
                finally:
                    dst.close()
                    src.close()
                body = snap.read_bytes()
            url = (f"{GCS}/upload/storage/v1/b/{self.bucket}/o?uploadType=media&name="
                   f"{urllib.parse.quote(self.obj, safe='')}")
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Authorization": f"Bearer {_token()}", "Content-Type": "application/octet-stream"})
            with urllib.request.urlopen(req, timeout=60):
                pass
            self._last_signature = sig
            log.info("backed up database to gs://%s/%s (%d bytes)", self.bucket, self.obj, len(body))
            return True

    def _loop(self) -> None:
        while True:
            time.sleep(self.interval)
            try:
                self.upload()
            except Exception as exc:  # never crash the app over a backup
                log.warning("backup failed: %s", exc)

    def start(self) -> None:
        threading.Thread(target=self._loop, name="db-backup", daemon=True).start()
        atexit.register(self._final)

    def _final(self) -> None:
        try:
            self.upload(force=True)
        except Exception as exc:
            log.warning("final backup failed: %s", exc)


def setup_from_env(data_dir: str) -> Backup | None:
    """Restore (if needed) and start periodic backups when DATA_BACKUP_BUCKET is set."""
    bucket = os.getenv("DATA_BACKUP_BUCKET", "").strip()
    if not bucket:
        return None
    backup = Backup(Path(data_dir) / "app.db", bucket,
                    interval=float(os.getenv("BACKUP_INTERVAL_SECONDS", "60") or 60))
    try:
        backup.restore()
    except Exception as exc:
        log.error("restore from gs://%s failed: %s (starting with an empty database)", bucket, exc)
    backup.start()
    return backup
