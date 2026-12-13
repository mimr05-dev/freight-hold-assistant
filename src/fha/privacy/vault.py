"""
This is the token vault: it maps a token to the real value, encrypted at rest.
Only server code that renders staff screens calls reveal. The model, the logs and the search index only see tokens.
Identity numbers are never stored here: they are removed, not tokenised.
"""
import base64
import hashlib
import hmac
import sqlite3
import threading
from pathlib import Path

from cryptography.fernet import Fernet

from ..config import get_settings

_lock = threading.Lock()
_vault = None

#CONSTANT CONFIG
VAULT_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
  token TEXT PRIMARY KEY, kind TEXT, value_hash TEXT UNIQUE, value_enc BLOB, party_id TEXT,
  source TEXT
);
CREATE TABLE IF NOT EXISTS gazetteer (
  id INTEGER PRIMARY KEY, kind TEXT, value_enc BLOB, value_hash TEXT UNIQUE, token TEXT, party_id TEXT
);
CREATE TABLE IF NOT EXISTS reveal_log (id INTEGER PRIMARY KEY, at TEXT, user_id INTEGER, token TEXT, purpose TEXT);
"""


def _norm(v:str):
    return " ".join(v.lower().replace(".", " ").replace(",", " ").split())


class Vault:
    def __init__(self, path:Path, key:str):
        if not key:
            raise RuntimeError("VAULT_KEY is not set. Run `python -m fha.cli init` to create one in .env")
        self.fernet = Fernet(key.encode())
        self.hmac_key = hashlib.sha256(b"vault-hmac:" + key.encode()).digest()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(VAULT_SCHEMA)
        self._cache: dict[str, str] = {}
        self.lock = threading.Lock()

    def _hash(self, kind:str, value:str):
        return hmac.new(self.hmac_key, f"{kind}|{_norm(value)}".encode(), hashlib.sha256).hexdigest()

    def tokenize(self, kind:str, value:str, party_id:str | None = None, source:str = ""):
        """Returns the same token for the same value every time, creating it if needed."""
        h = self._hash(kind, value)
        if h in self._cache:
            return self._cache[h]
        with self.lock:
            row = self.conn.execute("SELECT token FROM tokens WHERE value_hash=?", (h,)).fetchone()
            if row:
                self._cache[h] = row[0]
                return row[0]
            if kind == "CUSTOMER" and party_id:
                token = f"[CUSTOMER_{party_id}]"
            elif kind == "PARTY" and party_id:
                token = f"[PARTY_{party_id}]"
            else:
                n = self.conn.execute("SELECT COUNT(*) FROM tokens WHERE kind=?", (kind,)).fetchone()[0] + 1
                token = f"[{kind}_{n:04d}]"
            if self.conn.execute("SELECT 1 FROM tokens WHERE token=?", (token,)).fetchone():
                n = self.conn.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] + 1
                token = f"[{kind}_{n:04d}]"
            self.conn.execute("INSERT INTO tokens(token,kind,value_hash,value_enc,party_id,source) VALUES(?,?,?,?,?,?)",
                              (token, kind, h, self.fernet.encrypt(value.encode()), party_id, source))
            self._cache[h] = token
            return token

    def reveal(self, token:str):
        row = self.conn.execute("SELECT value_enc FROM tokens WHERE token=?", (token,)).fetchone()
        return self.fernet.decrypt(row[0]).decode() if row else None

    def reveal_many(self, tokens:list[str]):
        out = {}
        for t in set(tokens):
            v = self.reveal(t)
            if v is not None:
                out[t] = v
        return out

    def add_gazetteer(self, kind:str, value:str, token:str = "", party_id:str | None = None):
        value = value.strip()
        if len(value) < 3:
            return
        h = self._hash("G" + kind, value)
        with self.lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO gazetteer(kind,value_enc,value_hash,token,party_id) VALUES(?,?,?,?,?)",
                (kind, self.fernet.encrypt(value.encode()), h, token, party_id))

    def gazetteer(self):
        out = []
        for kind, enc, token, party in self.conn.execute("SELECT kind,value_enc,token,party_id FROM gazetteer"):
            out.append({"kind": kind, "value": self.fernet.decrypt(enc).decode(), "token": token, "party_id": party})
        return out

    def all_values(self):
        # Used only by the leak test, which needs the real values to search the logs for them.
        vals = [(k, self.fernet.decrypt(e).decode()) for k, e in self.conn.execute("SELECT kind,value_enc FROM tokens")]
        vals += [(g["kind"], g["value"]) for g in self.gazetteer()]
        return vals

    def log_reveal(self, at:str, user_id:int, token:str, purpose:str):
        self.conn.execute("INSERT INTO reveal_log(at,user_id,token,purpose) VALUES(?,?,?,?)", (at, user_id, token, purpose))

    def clear(self):
        with self.lock:
            self.conn.executescript("DELETE FROM tokens; DELETE FROM gazetteer;")
            self._cache.clear()


def new_key():
    return Fernet.generate_key().decode()


def get_vault():
    global _vault
    with _lock:
        if _vault is None:
            settings = get_settings()
            _vault = Vault(settings.vault_path, settings.vault_key)
        return _vault


def reset_vault():
    global _vault
    with _lock:
        _vault = None


def b64(s:str):
    return base64.urlsafe_b64encode(s.encode()).decode()
