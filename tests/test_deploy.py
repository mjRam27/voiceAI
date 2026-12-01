"""Cloud Run support: env conversion, database backup/restore, admin minutes."""

from __future__ import annotations

import io
import sqlite3
import sys
import urllib.error
from pathlib import Path

import pytest

from app import backup as backup_mod
from app.backup import Backup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
import env_to_yaml  # noqa: E402


def test_env_to_yaml_overrides_drops_and_quotes(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# comment\nOPENAI_API_KEY=sk-abc"def\nWEB_PORT=8080\nEMPTY=\nQUOTED="hello world"\n', encoding="utf-8")
    out = tmp_path / "out.yaml"
    env_to_yaml.main([str(env), str(out), "--set", "HEADLESS=true", "--drop", "WEB_PORT"])
    text = out.read_text(encoding="utf-8")
    assert 'OPENAI_API_KEY: "sk-abc\\"def"' in text  # special characters survive
    assert 'HEADLESS: "true"' in text and 'QUOTED: "hello world"' in text
    assert "WEB_PORT" not in text and "EMPTY" not in text


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_backup_uploads_consistent_snapshot_and_restores(tmp_path, monkeypatch):
    db = tmp_path / "data" / "app.db"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (42)")
    con.commit()

    uploaded: dict[str, bytes] = {}

    def fake_urlopen(req, timeout=0):
        if req.get_method() == "POST":
            uploaded["body"] = req.data
            return _Resp(b"{}")
        if "body" in uploaded:
            return _Resp(uploaded["body"])
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(backup_mod, "_token", lambda: "tok")
    monkeypatch.setattr(backup_mod.urllib.request, "urlopen", fake_urlopen)
    b = Backup(db, "bucket")
    assert b.upload() is True
    assert b.upload() is False  # unchanged -> nothing uploaded
    con.close()

    # A fresh container (empty disk) restores the snapshot, including the WAL-only row.
    fresh = tmp_path / "fresh" / "app.db"
    assert Backup(fresh, "bucket").restore() is True
    assert sqlite3.connect(fresh).execute("SELECT x FROM t").fetchone() == (42,)
    assert Backup(fresh, "bucket").restore() is False  # never overwrites an existing database


def test_restore_with_no_backup_starts_fresh(tmp_path, monkeypatch):
    def not_found(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(backup_mod, "_token", lambda: "tok")
    monkeypatch.setattr(backup_mod.urllib.request, "urlopen", not_found)
    assert Backup(tmp_path / "app.db", "bucket").restore() is False


async def test_admin_can_grant_minutes_others_cannot(monkeypatch, temp_store):
    from tests.test_accounts import H, _settings, _signed_in
    from aiohttp.test_utils import TestClient, TestServer
    from app.web.auth import Auth
    from app.web.server import create_app
    from tests.scripted_llm import ScriptedLLM

    # Non-admin
    client = await _signed_in(monkeypatch, "ann@example.com")
    try:
        assert (await client.get("/api/admin/usage")).status == 403
        assert (await client.post("/api/admin/grant", json={"email": "x@y.co", "minutes": 5}, headers=H)).status == 403
    finally:
        await client.close()

    # Admin
    codes: dict[str, str] = {}

    async def fake_send(self, to, code):
        codes[to] = code
        return True

    monkeypatch.setattr(Auth, "_send_code", fake_send)
    app = create_app(_settings(admin_emails=("boss@example.com",)), llm_factory=ScriptedLLM, warm_browser=False)
    admin = TestClient(TestServer(app))
    await admin.start_server()
    try:
        await admin.post("/auth/email/start", json={"email": "boss@example.com"}, headers=H)
        await admin.post("/auth/email/verify", json={"email": "boss@example.com", "code": codes["boss@example.com"]}, headers=H)
        assert (await (await admin.get("/api/account")).json())["is_admin"] is True
        r = await admin.post("/api/admin/grant", json={"email": "ann@example.com", "minutes": 15}, headers=H)
        assert r.status == 200 and (await r.json())["quota"]["limit_s"] == 600 + 15 * 60
        bad = await admin.post("/api/admin/grant", json={"email": "nope", "minutes": 5}, headers=H)
        assert bad.status == 400
        users = (await (await admin.get("/api/admin/usage")).json())["users"]
        assert any(u["email"] == "ann@example.com" for u in users)
    finally:
        await admin.close()
