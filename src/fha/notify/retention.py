"""
This is where old data is deleted when it is no longer needed (docs/privacy_design_note.md, section 8).
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import db
from ..config import get_settings


def purge():
    settings = get_settings()
    now = datetime.now(timezone.utc)
    log_cut = (now - timedelta(days=settings.log_retention_days)).isoformat()
    tkt_cut = (now - timedelta(days=settings.ticket_retention_days)).isoformat()
    conn = db.get_conn()
    out = {}
    # Closed tickets: the encrypted original message is deleted, the masked copy and the audit trail stay.
    out["ticket_messages_erased"] = conn.execute(
        "UPDATE tickets SET message_enc=NULL WHERE status IN ('Closed','Sent','Rejected') AND updated_at<? AND message_enc IS NOT NULL",
        (tkt_cut,)).rowcount
    out["cache_rows_deleted"] = conn.execute("DELETE FROM cache WHERE created_at<?", (log_cut,)).rowcount
    out["queue_rows_deleted"] = conn.execute("DELETE FROM queue WHERE status IN ('done','failed') AND created_at<?", (log_cut,)).rowcount
    out["sessions_deleted"] = conn.execute("DELETE FROM sessions WHERE expires_at<?", (now.isoformat(),)).rowcount
    trace = Path(settings.log_dir) / "llm_trace.jsonl"
    if trace.exists():
        keep = []
        for line in trace.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(line).get("ts", "") >= log_cut:
                    keep.append(line)
            except ValueError:
                pass
        trace.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        out["trace_lines_kept"] = len(keep)
    db.audit("retention_purge", "system", json.dumps(out))
    return out
