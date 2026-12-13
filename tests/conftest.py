"""
This is the test setup. Unit tests need nothing; data tests copy the ingested database to a temporary folder first.
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def data_env(tmp_path_factory):
    """A private copy of the ingested data, so tests never touch the real database."""
    from fha.config import get_settings, reset_settings
    reset_settings()
    real = get_settings().data_dir
    if not (real / "app.sqlite").exists() or not (real / "index" / "chunks.json").exists():
        pytest.skip("run `python -m fha.cli ingest` and `python -m fha.cli index` first")
    tmp = tmp_path_factory.mktemp("data")
    for name in ("app.sqlite", "vault.sqlite"):
        src = real / name
        dst = tmp / name
        import sqlite3
        s = sqlite3.connect(str(src))
        d = sqlite3.connect(str(dst))
        s.backup(d)
        s.close()
        d.close()
    shutil.copytree(real / "index", tmp / "index")
    os.environ.update({"DATA_DIR": str(tmp), "LOG_DIR": str(tmp / "logs"), "LLM_PROVIDER": "offline", "EMBED_PROVIDER": "offline",
                       "TELEGRAM_ENABLED": "false"})
    reset_settings()
    from fha import db
    from fha.privacy.gateway import reset_gateway
    from fha.privacy.vault import reset_vault
    from fha.rag.index import reset_index
    db.reset_thread_conn()
    reset_vault()
    reset_gateway()
    reset_index()
    c = db.get_conn()
    for t in ("tickets", "drafts", "approvals", "outbox", "queue", "telegram_updates", "email_log", "cache"):
        c.execute(f"DELETE FROM {t}")
    yield tmp
