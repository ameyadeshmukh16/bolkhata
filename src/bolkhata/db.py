"""SQLite store (Postgres-compatible schema; swap to Cloud SQL via the same SQL)."""
import json
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT, role TEXT);
CREATE TABLE IF NOT EXISTS retailers(
  id TEXT PRIMARY KEY, name TEXT, aliases TEXT, area TEXT,
  credit_limit INTEGER, outstanding INTEGER, overdue INTEGER DEFAULT 0, pay_note TEXT);
CREATE TABLE IF NOT EXISTS skus(
  id TEXT PRIMARY KEY, name TEXT, aliases TEXT, unit TEXT, price INTEGER, substitute_of TEXT);
CREATE TABLE IF NOT EXISTS stock(sku_id TEXT PRIMARY KEY, on_hand INTEGER, reserved INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS workflows(
  id TEXT PRIMARY KEY, state TEXT, salesman_id TEXT, retailer_id TEXT,
  draft TEXT, history TEXT, resolutions TEXT, version INTEGER DEFAULT 0,
  created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, workflow_id TEXT UNIQUE, retailer_id TEXT, lines TEXT,
  total INTEGER, status TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS reservations(workflow_id TEXT, sku_id TEXT, qty INTEGER, PRIMARY KEY(workflow_id, sku_id));
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, retailer_id TEXT,
  amount INTEGER, kind TEXT, UNIQUE(workflow_id, kind));
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, ts REAL, actor TEXT, event TEXT, detail TEXT);
"""


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path):
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.close()


@contextmanager
def tx(conn):
    """Atomic write block."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def jl(s):
    return json.loads(s) if s else None


def jd(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False)
