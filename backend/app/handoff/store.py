"""诊断移交子系统的持久化仓库（SQLite，短连接 + 行工厂）。

状态跨请求、跨进程保留：授权收回、签收、领取仲裁与交付审计都落在库里，
因此“中断前的签收”无法在授权收回后恢复私有副本。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB = BACKEND_DIR / "runtime" / "handoff.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS h_releases (
  id TEXT PRIMARY KEY,
  release_no TEXT NOT NULL UNIQUE,
  version TEXT NOT NULL,
  formal_version TEXT,
  title TEXT,
  status TEXT NOT NULL DEFAULT 'released',
  source_digest TEXT,
  compatible_id TEXT,
  rollback_to TEXT,
  rollback_reason TEXT,
  rolled_back_at TEXT,
  created_at TEXT,
  updated_at TEXT,
  payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS h_sources (
  release_id TEXT NOT NULL,
  entry_id TEXT NOT NULL,
  ord INTEGER NOT NULL,
  path TEXT NOT NULL,
  kind TEXT,
  language TEXT,
  content TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  line_count INTEGER NOT NULL,
  ranges TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (release_id, entry_id)
);
CREATE TABLE IF NOT EXISTS h_builds (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  hidden_map INTEGER NOT NULL DEFAULT 0,
  source_digest TEXT,
  created_at TEXT,
  payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS h_artifacts (
  id TEXT PRIMARY KEY,
  build_id TEXT NOT NULL,
  release_id TEXT NOT NULL,
  path TEXT NOT NULL,
  role TEXT,
  size INTEGER,
  sha256 TEXT,
  data BLOB
);
CREATE TABLE IF NOT EXISTS h_tickets (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  flow TEXT NOT NULL,
  audience TEXT NOT NULL,
  party TEXT,
  title TEXT,
  purpose TEXT,
  status TEXT NOT NULL,
  service_state TEXT NOT NULL DEFAULT 'running',
  auth_id TEXT,
  continuation TEXT,
  continuation_note TEXT,
  obtained_ranges TEXT NOT NULL DEFAULT '[]',
  obtained_at TEXT,
  timeline TEXT NOT NULL DEFAULT '[]',
  created_at TEXT,
  updated_at TEXT,
  payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS h_authorizations (
  id TEXT PRIMARY KEY,
  ticket_id TEXT,
  subject TEXT,
  token TEXT NOT NULL UNIQUE,
  scopes TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'active',
  issued_at TEXT,
  revoked_at TEXT,
  revoke_reason TEXT,
  payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS h_rounds (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  approved_by TEXT,
  status TEXT NOT NULL DEFAULT 'approved',
  quota INTEGER NOT NULL DEFAULT 1,
  consumed INTEGER NOT NULL DEFAULT 0,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS h_claims (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  round_id TEXT,
  ticket_id TEXT NOT NULL,
  auth_id TEXT,
  seq INTEGER NOT NULL,
  status TEXT NOT NULL,
  decision TEXT,
  credential_id TEXT,
  detail TEXT NOT NULL DEFAULT '{}',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS h_credentials (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  round_id TEXT,
  ticket_id TEXT NOT NULL,
  claim_id TEXT,
  token TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'issued',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS h_deliveries (
  id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL,
  ticket_id TEXT,
  audience TEXT NOT NULL,
  package_kind TEXT NOT NULL,
  filename TEXT,
  sha256 TEXT,
  size INTEGER,
  zip BLOB NOT NULL,
  receipt_token TEXT UNIQUE,
  source_body_count INTEGER NOT NULL DEFAULT 0,
  file_count INTEGER DEFAULT 0,
  created_at TEXT,
  payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS h_support_items (
  id TEXT PRIMARY KEY,
  delivery_id TEXT,
  release_id TEXT NOT NULL,
  ticket_id TEXT,
  audience TEXT NOT NULL,
  title TEXT,
  version TEXT,
  package_kind TEXT,
  sha256 TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS h_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  action TEXT NOT NULL,
  release_id TEXT,
  ticket_id TEXT,
  audience TEXT,
  actor TEXT,
  detail TEXT NOT NULL DEFAULT '{}'
);
"""

TABLES = [
    "h_support_items", "h_deliveries", "h_credentials", "h_claims", "h_rounds",
    "h_authorizations", "h_tickets", "h_artifacts", "h_builds", "h_sources",
    "h_releases", "h_audit",
]


class HandoffStore:
    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path or os.environ.get("HANDOFF_DB") or DEFAULT_DB)
        if not self.path.is_absolute():
            self.path = Path.cwd() / self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def init_schema(self) -> None:
        with self.connect() as db:
            db.executescript(SCHEMA)

    def wipe(self) -> None:
        """清空全部移交数据（测试重置 / 场景重建用）。"""
        with self.connect() as db:
            for table in TABLES:
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM sqlite_sequence WHERE name='h_audit'")

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params).fetchall()]

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict | None:
        with self.connect() as db:
            row = db.execute(sql, params).fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with self.connect() as db:
            db.execute(sql, params)

    def insert(self, table: str, row: dict[str, Any]) -> None:
        columns = ", ".join(row.keys())
        placeholders = ", ".join("?" for _ in row)
        with self.connect() as db:
            db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(row.values()))
