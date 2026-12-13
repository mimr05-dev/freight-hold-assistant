"""
This is what staff can do with a ticket: approve, edit, reject, reply manually, reassign and close.
Nothing is sent before a person approves it.

1. approve / manual reply : checks the role, the chat link and the job owner, records the edit, queues the reply
2. send_outbox            : sends once; an interrupted send is marked for a person to check, never sent twice
3. reject, reassign, close, reopen : recorded in the approvals table and the audit log
"""
import difflib
import json

from .. import db
from ..privacy.gateway import get_gateway
from .agent import APPROVED, CLOSED, MANUAL, PENDING, REJECTED, SENT
from ..shipment.ids import find_refs
from .identity import link_for, owns


class WorkflowError(Exception):
    pass


def _ticket(tid:int):
    ticket = db.one("SELECT * FROM tickets WHERE id=?", (tid,))
    if not ticket:
        raise WorkflowError("ticket not found")
    return ticket


def can_act(user:dict, ticket:dict):
    if user["role"] == "supervisor":
        return True
    if user["role"] == "ops":
        return ticket["assigned_to"] in (None, user["id"])
    return False


def latest_draft(tid:int):
    return db.one("SELECT * FROM drafts WHERE ticket_id=? ORDER BY version DESC LIMIT 1", (tid,))


def check_outgoing(text:str):
    """Blocks personal-data tokens and obvious personal data in what a person is about to send."""
    problems = []
    if get_gateway().TOKEN_RE.search(text):
        problems.append("the text still contains a [TOKEN]; replace it before sending")
    found = get_gateway().mask(text).found
    for k in ("NRIC", "IDNO", "BANK"):
        if found.get(k):
            problems.append(f"the text contains {k.lower()} data, which must never be sent")
    return problems


def approve(tid:int, user:dict, final_text:str, note:str = ""):
    """Approves the draft (as is or edited) and puts it in the outbox. Returns the outbox id."""
    if user["role"] not in ("ops", "supervisor"):
        raise WorkflowError("only operations executives and supervisors may approve replies")
    conn = db.get_conn()
    with db.tx(conn):
        ticket = _ticket(tid)
        if ticket["status"] not in (PENDING, MANUAL):
            raise WorkflowError(f"ticket is {ticket['status']}, not waiting for approval")
        if not can_act(user, ticket):
            raise WorkflowError("this ticket is assigned to someone else")
        link = link_for(ticket["chat_id"]) if ticket["linked"] else None
        if not link and ticket["job_no"]:
            raise WorkflowError("the chat is not linked to a customer; send no shipment details")
        if link and ticket["job_no"] and not owns(link["party_id"], ticket["job_no"]):
            raise WorkflowError("the shipment does not belong to the customer linked to this chat")
        final_text = (final_text or "").strip()
        if not final_text:
            raise WorkflowError("reply text is empty")
        # an unlinked chat may only get a reply without any job, B/L or container number
        if not link and any(find_refs(final_text).values()):
            raise WorkflowError("the chat is not linked to a customer; remove the job, B/L or container number")
        problems = check_outgoing(final_text)
        if problems:
            raise WorkflowError("; ".join(problems))
        draft = latest_draft(tid)
        original = draft["text"] if draft else ""
        action = "approved" if draft and final_text == original.strip() else ("approved_with_edits" if draft else "manual_reply")
        diff = "\n".join(difflib.unified_diff(original.splitlines(), final_text.splitlines(), "draft", "sent", lineterm=""))
        conn.execute("INSERT INTO approvals(ticket_id,user_id,action,at,original_text,final_text,diff,note) VALUES(?,?,?,?,?,?,?,?)",
                     (tid, user["id"], action, db.now_iso(), original, final_text, diff, note))
        cur = conn.execute("INSERT OR IGNORE INTO outbox(ticket_id,chat_id,text,status,created_at) VALUES(?,?,?,?,?)",
                           (tid, ticket["chat_id"], final_text, "queued", db.now_iso()))
        if cur.rowcount == 0:
            raise WorkflowError("a reply for this ticket is already queued or sent")
        oid = cur.lastrowid
        conn.execute("UPDATE tickets SET status=?, updated_at=? WHERE id=?", (APPROVED, db.now_iso(), tid))
        conn.execute("INSERT OR IGNORE INTO queue(kind,ref,status,available_at,created_at) VALUES('send_outbox',?,'queued',?,?)",
                     (str(oid), db.now_iso(), db.now_iso()))
    db.audit(action, f"ticket:{tid}", f"outbox {oid}" + (f"; {len(diff.splitlines())} diff lines" if diff else ""), user)
    return oid


def reject(tid:int, user:dict, reason:str):
    if user["role"] not in ("ops", "supervisor"):
        raise WorkflowError("only operations executives and supervisors may reject drafts")
    conn = db.get_conn()
    with db.tx(conn):
        ticket = _ticket(tid)
        if ticket["status"] != PENDING:
            raise WorkflowError("only a pending draft can be rejected")
        if not can_act(user, ticket):
            raise WorkflowError("this ticket is assigned to someone else")
        draft = latest_draft(tid)
        conn.execute("INSERT INTO approvals(ticket_id,user_id,action,at,original_text,final_text,diff,note) VALUES(?,?,?,?,?,?,?,?)",
                     (tid, user["id"], "rejected", db.now_iso(), draft["text"] if draft else "", "", "", reason))
        conn.execute("UPDATE tickets SET status=?, manual_reason=?, updated_at=? WHERE id=?",
                     (REJECTED, f"Draft rejected: {reason}", db.now_iso(), tid))
    db.audit("rejected", f"ticket:{tid}", reason, user)


def reopen_for_manual(tid:int, user:dict):
    # A rejected draft can be answered by hand: it goes back to "Manual reply needed".
    ticket = _ticket(tid)
    if ticket["status"] != REJECTED or not can_act(user, ticket):
        raise WorkflowError("not allowed")
    db.get_conn().execute("UPDATE tickets SET status=?, updated_at=? WHERE id=?", (MANUAL, db.now_iso(), tid))
    db.audit("reopened", f"ticket:{tid}", "", user)


def reassign(tid:int, user:dict, to_user:int):
    if user["role"] != "supervisor":
        raise WorkflowError("only a supervisor may reassign")
    u = db.one("SELECT * FROM users WHERE id=? AND role IN ('ops','supervisor') AND active=1", (to_user,))
    if not u:
        raise WorkflowError("unknown user")
    _ticket(tid)
    db.get_conn().execute("UPDATE tickets SET assigned_to=?, updated_at=? WHERE id=?", (to_user, db.now_iso(), tid))
    db.audit("reassigned", f"ticket:{tid}", f"to {u['username']}", user)


def close(tid:int, user:dict):
    ticket = _ticket(tid)
    if user["role"] not in ("ops", "supervisor") or not can_act(user, ticket):
        raise WorkflowError("not allowed")
    if ticket["status"] in (PENDING, APPROVED):
        raise WorkflowError("approve or reject the draft first")
    db.get_conn().execute("UPDATE tickets SET status=?, closed_at=?, updated_at=? WHERE id=?", (CLOSED, db.now_iso(), db.now_iso(), tid))
    db.audit("closed", f"ticket:{tid}", "", user)


def send_outbox(oid:int, bot=None):
    """Sends one approved reply. Marked 'sending' first, so a crash never sends it twice without a trace."""
    from ..telegram.client import Bot
    conn = db.get_conn()
    with db.tx(conn):
        outgoing = db.one("SELECT * FROM outbox WHERE id=?", (oid,))
        if not outgoing or outgoing["status"] in ("sent",):
            return "already sent"
        appr = db.one("SELECT 1 FROM approvals WHERE ticket_id=? AND action IN ('approved','approved_with_edits','manual_reply')", (outgoing["ticket_id"],))
        if not appr:
            conn.execute("UPDATE outbox SET status='blocked', last_error='no approval' WHERE id=?", (oid,))
            return "blocked"
        ticket = db.one("SELECT job_no FROM tickets WHERE id=?", (outgoing["ticket_id"],))
        link = link_for(outgoing["chat_id"])
        has_refs = any(find_refs(outgoing["text"]).values())
        if (not link and ((ticket and ticket["job_no"]) or has_refs)) or (link and ticket and ticket["job_no"] and not owns(link["party_id"], ticket["job_no"])):
            # The chat was unlinked or relinked after approval: shipment details must not go out.
            conn.execute("UPDATE outbox SET status='blocked', last_error='chat no longer linked to the shipment owner' WHERE id=?", (oid,))
            return "blocked"
        if outgoing["status"] == "sending" and outgoing["attempts"] >= 1:
            # The previous attempt may have reached Telegram; a person must check before it is sent again.
            conn.execute("UPDATE outbox SET status='check', last_error='previous attempt interrupted' WHERE id=?", (oid,))
            return "needs check"
        conn.execute("UPDATE outbox SET status='sending', attempts=attempts+1 WHERE id=?", (oid,))
    try:
        res = (bot or Bot()).send_message(outgoing["chat_id"], outgoing["text"])
    except Exception as err:
        conn.execute("UPDATE outbox SET status='queued', last_error=? WHERE id=?", (str(err)[:200], oid))
        raise
    with db.tx(conn):
        conn.execute("UPDATE outbox SET status='sent', sent_at=?, telegram_message_id=? WHERE id=?",
                     (db.now_iso(), (res or {}).get("message_id"), oid))
        conn.execute("UPDATE tickets SET status=?, updated_at=? WHERE id=?", (SENT, db.now_iso(), outgoing["ticket_id"]))
    db.audit("sent", f"ticket:{outgoing['ticket_id']}", f"telegram message {(res or {}).get('message_id')}")
    return "sent"


def history(tid:int):
    rows = db.rows("SELECT a.*, u.username, u.display_name FROM approvals a LEFT JOIN users u ON u.id=a.user_id WHERE ticket_id=? ORDER BY a.id", (tid,))
    return rows


def sources(tid:int):
    draft = latest_draft(tid)
    return json.loads(draft["sources_json"]) if draft else {}
