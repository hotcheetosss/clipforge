"""Tiny SQLite layer."""
import json
import sqlite3
import threading
import time

from .config import DB_PATH

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT, source_url TEXT, source_path TEXT,
  mode TEXT, options TEXT,
  status TEXT DEFAULT 'queued', progress REAL DEFAULT 0, stage TEXT DEFAULT '',
  error TEXT, duration REAL, transcript TEXT,
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS clips(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER, path TEXT, thumb TEXT,
  start REAL, end REAL, title TEXT, description TEXT, hashtags TEXT,
  score REAL, created_at REAL
);
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, name TEXT, credentials TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  clip_id INTEGER, account_id INTEGER,
  caption TEXT, scheduled_at REAL,
  status TEXT DEFAULT 'scheduled', result TEXT, error TEXT,
  created_at REAL, updated_at REAL
);
"""


def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


_c = conn()
_c.executescript(SCHEMA)
_c.commit()


def q(sql, params=()):
    with _lock:
        cur = _c.execute(sql, params)
        _c.commit()
        return cur


def all_(sql, params=()):
    with _lock:
        return [dict(r) for r in _c.execute(sql, params).fetchall()]


def one(sql, params=()):
    with _lock:
        r = _c.execute(sql, params).fetchone()
        return dict(r) if r else None


def insert(table, **fields):
    now = time.time()
    fields.setdefault("created_at", now)
    if table in ("jobs", "posts"):
        fields.setdefault("updated_at", now)
    for k, v in list(fields.items()):
        if isinstance(v, (dict, list)):
            fields[k] = json.dumps(v, ensure_ascii=False)
    cols = ",".join(fields)
    qs = ",".join("?" * len(fields))
    return q(f"INSERT INTO {table}({cols}) VALUES({qs})", tuple(fields.values())).lastrowid


def update(table, id_, **fields):
    if table in ("jobs", "posts"):
        fields["updated_at"] = time.time()
    for k, v in list(fields.items()):
        if isinstance(v, (dict, list)):
            fields[k] = json.dumps(v, ensure_ascii=False)
    sets = ",".join(f"{k}=?" for k in fields)
    q(f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), id_))
