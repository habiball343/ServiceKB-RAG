"""SQLite 存储。所有业务数据（组织、知识、问答日志、FAQ、缺口）都在一个库文件里。"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent_id INTEGER);
CREATE TABLE IF NOT EXISTS roles (id INTEGER PRIMARY KEY, code TEXT UNIQUE, name TEXT, permissions TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT, password_hash TEXT NOT NULL,
  dept_id INTEGER, title TEXT, status TEXT DEFAULT 'active', created_at TEXT);
CREATE TABLE IF NOT EXISTS user_roles (user_id INTEGER, role_id INTEGER, PRIMARY KEY (user_id, role_id));
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY, title TEXT, filename TEXT, fmt TEXT, category TEXT, doc_no TEXT, version TEXT,
  effective_date TEXT, owner_dept TEXT, status TEXT DEFAULT '有效', enabled INTEGER DEFAULT 1,
  chunk_count INTEGER DEFAULT 0, import_status TEXT DEFAULT 'pending', error TEXT, file_path TEXT,
  created_by INTEGER, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS doc_acl (doc_id INTEGER, kind TEXT, ref_id INTEGER);
CREATE INDEX IF NOT EXISTS idx_acl_doc ON doc_acl(doc_id);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, doc_id INTEGER, seq INTEGER, section TEXT, kind TEXT, page INTEGER,
  text TEXT, enabled INTEGER DEFAULT 1, vec BLOB);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, user_id INTEGER, title TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, meta TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id);
CREATE TABLE IF NOT EXISTS qa_logs (
  id INTEGER PRIMARY KEY, session_id TEXT, user_id INTEGER, dept_id INTEGER, question TEXT, rewritten TEXT,
  recalled TEXT, allowed TEXT, denied TEXT, cited TEXT, answer TEXT, outcome TEXT,
  prompt_tokens INTEGER DEFAULT 0, completion_tokens INTEGER DEFAULT 0, latency_ms INTEGER, ttft_ms INTEGER,
  cache_hit INTEGER DEFAULT 0, faq_id INTEGER, gap INTEGER DEFAULT 0, top_score REAL, citations TEXT, feedback INTEGER, qvec BLOB, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_qa_time ON qa_logs(created_at);
CREATE TABLE IF NOT EXISTS faq_candidates (
  id INTEGER PRIMARY KEY, question TEXT, variants TEXT, count INTEGER, answer TEXT, doc_ids TEXT, citations TEXT, log_ids TEXT, vec BLOB,
  confidence REAL, status TEXT DEFAULT 'pending', created_at TEXT, reviewed_by INTEGER, reviewed_at TEXT);
CREATE TABLE IF NOT EXISTS faqs (
  id INTEGER PRIMARY KEY, question TEXT, answer TEXT, doc_ids TEXT, citations TEXT, variants TEXT, vecs BLOB, enabled INTEGER DEFAULT 1, hits INTEGER DEFAULT 0,
  candidate_id INTEGER, vec BLOB, created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS gaps (
  id INTEGER PRIMARY KEY, question TEXT, variants TEXT, count INTEGER DEFAULT 1, dept_ids TEXT, max_score REAL,
  suggested_category TEXT, status TEXT DEFAULT 'open', task_note TEXT, assignee_dept INTEGER, handled_by INTEGER, vec BLOB, first_asked TEXT, last_asked TEXT);
CREATE TABLE IF NOT EXISTS import_jobs (id TEXT PRIMARY KEY, total INTEGER, done INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
  status TEXT, items TEXT, created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY, user_id INTEGER, action TEXT, target TEXT, detail TEXT, created_at TEXT);
"""

_lock = threading.RLock()
_conn = None


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conn():
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=OFF")
        _conn.executescript(SCHEMA)
    return _conn


def q(sql, params=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def q1(sql, params=()):
    rows = q(sql, params)
    return rows[0] if rows else None


def x(sql, params=()):
    with _lock:
        cur = conn().execute(sql, params)
        return cur.lastrowid


@contextmanager
def tx():
    with _lock:
        c = conn()
        c.execute("BEGIN")
        try:
            yield c
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise


def dumps(v):
    return json.dumps(v, ensure_ascii=False)


def loads(v, default=None):
    if v in (None, ""):
        return default
    try:
        return json.loads(v)
    except Exception:
        return default


def audit(user_id, action, target="", detail=""):
    x("INSERT INTO audit_logs (user_id, action, target, detail, created_at) VALUES (?,?,?,?,?)",
      (user_id, action, str(target), detail if isinstance(detail, str) else dumps(detail), now()))
