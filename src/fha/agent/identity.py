"""
This is where we look up which customer a Telegram chat belongs to, and whether a job is theirs.
Only an admin (or the command line) links a chat, and every link is audited.
"""
from .. import db


def link_for(chat_id:str):
    return db.one("SELECT * FROM chat_links WHERE chat_id=? AND active=1", (str(chat_id),))


def link_chat(chat_id:str, party_id:str, user:dict | None, method:str = "admin"):
    if not db.one("SELECT 1 FROM jobs WHERE party_id=?", (party_id,)) and not party_id.startswith("P"):
        raise ValueError("unknown customer")
    db.get_conn().execute(
        "INSERT INTO chat_links(chat_id,party_id,customer_token,verified_by,verified_at,method,active) VALUES(?,?,?,?,?,?,1) "
        "ON CONFLICT(chat_id) DO UPDATE SET party_id=excluded.party_id, customer_token=excluded.customer_token, "
        "verified_by=excluded.verified_by, verified_at=excluded.verified_at, method=excluded.method, active=1",
        (str(chat_id), party_id, f"[CUSTOMER_{party_id}]", (user or {}).get("id"), db.now_iso(), method))
    db.audit("chat_link", f"chat:{chat_id}", f"linked to {party_id} ({method})", user)


def unlink_chat(chat_id:str, user:dict | None):
    db.get_conn().execute("UPDATE chat_links SET active=0 WHERE chat_id=?", (str(chat_id),))
    db.audit("chat_unlink", f"chat:{chat_id}", "", user)


def owns(party_id:str | None, job_no:str):
    if not party_id:
        return False
    return bool(db.one("SELECT 1 FROM jobs WHERE job_no=? AND party_id=?", (job_no, party_id)))
