"""
This is where the database sits: the tables, small query helpers, transactions and the audit log.
One SQLite file holds the app and the cleaned shipment data; the token vault is a separate file.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import get_settings

#CONSTANT CONFIG
SCHEMA = """
-- Cleaned shipment data, rebuilt by `ingest`. Personal data is replaced by tokens before it lands here.
CREATE TABLE IF NOT EXISTS jobs (
  job_no TEXT PRIMARY KEY, direction TEXT, party_id TEXT, customer_token TEXT, bl_no TEXT,
  carrier TEXT, vessel TEXT, eta TEXT, status TEXT, terminal TEXT, hs_code TEXT, goods TEXT
);
CREATE TABLE IF NOT EXISTS containers (
  job_no TEXT, cntr_no TEXT, size TEXT, type TEXT, seal TEXT, discharge TEXT, gate_out TEXT,
  gate_in TEXT, empty_return TEXT, raw TEXT, PRIMARY KEY (job_no, cntr_no)
);
CREATE INDEX IF NOT EXISTS ix_cntr ON containers(cntr_no);
CREATE TABLE IF NOT EXISTS charges (
  job_no TEXT, line INTEGER, code TEXT, description TEXT, currency TEXT, amount REAL,
  invoice TEXT, posted TEXT, PRIMARY KEY (job_no, line)
);
CREATE TABLE IF NOT EXISTS customs (
  job_no TEXT PRIMARY KEY, form_type TEXT, form_no TEXT, submitted TEXT, status TEXT,
  approved TEXT, hs_code TEXT, cif_myr REAL, duty_myr REAL
);
CREATE TABLE IF NOT EXISTS permits (
  job_no TEXT, permit_type TEXT, permit_no TEXT, applied TEXT, approved TEXT, status TEXT,
  PRIMARY KEY (job_no, permit_no)
);
CREATE TABLE IF NOT EXISTS tracker (
  id INTEGER PRIMARY KEY, sheet TEXT, row INTEGER, job_no TEXT, bl_no TEXT, containers TEXT,
  eta TEXT, status TEXT, remark TEXT, remark_masked TEXT, pic_token TEXT
);
CREATE TABLE IF NOT EXISTS emails (
  email_id TEXT PRIMARY KEY, file TEXT, sent_at TEXT, sender_role TEXT, sender_token TEXT,
  subject_masked TEXT, body_masked TEXT, refs_json TEXT, job_no TEXT, link_method TEXT,
  link_note TEXT, category TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, job_no TEXT, event_date TEXT, kind TEXT, cause TEXT, detail TEXT,
  source_type TEXT, source_id TEXT, source_label TEXT, data_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_job ON events(job_no);
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY, file TEXT, page_from INTEGER, page_to INTEGER, doc_type TEXT,
  method TEXT, ocr_quality REAL, readable INTEGER, rotated INTEGER, job_no TEXT, link_method TEXT,
  fields_json TEXT, text_masked TEXT, pii_flags TEXT, received_date TEXT
);
CREATE INDEX IF NOT EXISTS ix_docs_job ON documents(job_no);
CREATE TABLE IF NOT EXISTS mismatches (
  id INTEGER PRIMARY KEY, job_no TEXT, field TEXT, doc_a TEXT, value_a TEXT, doc_b TEXT,
  value_b TEXT, severity TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS ingest_meta (key TEXT PRIMARY KEY, value TEXT);

-- Application data.
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE, display_name TEXT, email TEXT, role TEXT,
  password_hash TEXT, active INTEGER DEFAULT 1, created_at TEXT, failed_logins INTEGER DEFAULT 0,
  locked_until TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
  sid TEXT PRIMARY KEY, user_id INTEGER, csrf TEXT, created_at TEXT, expires_at TEXT
);
CREATE TABLE IF NOT EXISTS chat_links (
  chat_id TEXT PRIMARY KEY, party_id TEXT, customer_token TEXT, verified_by INTEGER,
  verified_at TEXT, method TEXT, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS telegram_updates (
  update_id INTEGER PRIMARY KEY, chat_id TEXT, message_id INTEGER, received_at TEXT,
  ticket_id INTEGER
);
CREATE TABLE IF NOT EXISTS tickets (
  id INTEGER PRIMARY KEY, chat_id TEXT, party_id TEXT, linked INTEGER, message_masked TEXT, message_enc BLOB,
  language TEXT, status TEXT, intent TEXT, job_no TEXT, manual_reason TEXT, assigned_to INTEGER,
  created_at TEXT, updated_at TEXT, draft_ready_at TEXT, reminder_sent_at TEXT, closed_at TEXT,
  trace_id TEXT, analysis_json TEXT, injection INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_tickets_status ON tickets(status);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY, ticket_id INTEGER, version INTEGER, text TEXT, sources_json TEXT,
  created_by TEXT, created_at TEXT, prompt_version TEXT, model TEXT, validation_json TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, ticket_id INTEGER, user_id INTEGER, action TEXT, at TEXT,
  original_text TEXT, final_text TEXT, diff TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, ticket_id INTEGER UNIQUE, chat_id TEXT, text TEXT, status TEXT,
  attempts INTEGER DEFAULT 0, created_at TEXT, sent_at TEXT, telegram_message_id INTEGER,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS queue (
  id INTEGER PRIMARY KEY, kind TEXT, ref TEXT, status TEXT, attempts INTEGER DEFAULT 0,
  available_at TEXT, leased_until TEXT, last_error TEXT, created_at TEXT,
  UNIQUE (kind, ref)
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, at TEXT, user_id INTEGER, username TEXT, action TEXT, target TEXT,
  detail TEXT, ip TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS procedure_files (
  id INTEGER PRIMARY KEY, doc_code TEXT, version INTEGER, title TEXT, file TEXT, status TEXT,
  effective_date TEXT, uploaded_by INTEGER, uploaded_at TEXT, sha256 TEXT
);
CREATE TABLE IF NOT EXISTS email_log (
  id INTEGER PRIMARY KEY, ticket_id INTEGER, kind TEXT, recipients TEXT, sent_at TEXT, status TEXT
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialised: set[str] = set()


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path:Path | None = None):
    path = Path(path or get_settings().db_path)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    key = str(path.resolve())
    with _init_lock:
        if key not in _initialised:
            conn.executescript(SCHEMA)
            _migrate(conn)
            _initialised.add(key)
    return conn


MIGRATIONS = [("tickets", "message_enc", "BLOB"), ("tickets", "draft_mode", "TEXT"), ("tickets", "language_hint", "TEXT"),
              ("telegram_updates", "fingerprint", "TEXT")]


# ---------- helpers ----------
def _migrate(conn:sqlite3.Connection):
    # Adds columns introduced after a database was first created.
    for table, col, typ in MIGRATIONS:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def get_conn():
    # One connection per thread; SQLite handles the locking between them.
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect()
        _local.conn = conn
    return conn


def reset_thread_conn():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
    _initialised.clear()


@contextmanager
def tx(conn:sqlite3.Connection | None = None):
    # BEGIN IMMEDIATE takes the write lock up front, so two workers cannot claim the same row.
    conn = conn or get_conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def rows(sql:str, params=()):
    return [dict(row) for row in get_conn().execute(sql, params).fetchall()]


def one(sql:str, params=()):
    r = get_conn().execute(sql, params).fetchone()
    return dict(r) if r else None


def kv_get(key:str, default=None):
    saved = one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(saved["value"]) if saved else default


def kv_set(key:str, value):
    get_conn().execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value)))


def audit(action:str, target:str = "", detail:str = "", user:dict | None = None, ip:str = ""):
    get_conn().execute(
        "INSERT INTO audit_log(at,user_id,username,action,target,detail,ip) VALUES(?,?,?,?,?,?,?)",
        (now_iso(), (user or {}).get("id"), (user or {}).get("username", "system"), action, target, detail, ip))
