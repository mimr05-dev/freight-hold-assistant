"""
This is the staff chatbot. It only reads: procedure and case search, ticket status, overdue and queue questions.
There is no tool to approve, edit, send or delete, and ticket answers follow the user's role.

question -> plan (rules or model) -> one read-only tool -> answer with citations
"""
import re
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import get_settings
from ..llm import client as llm
from ..llm.schemas import ChatPlan
from ..privacy.gateway import get_gateway
from ..rag.search import answer_question, superseded_note


def visible_tickets_sql(user:dict):
    if user["role"] == "supervisor":
        return "1=1", ()
    if user["role"] == "ops":
        return "(assigned_to=? OR assigned_to IS NULL)", (user["id"],)
    return "0=1", ()


def plan(question:str, trace_id:str):
    q = question.lower()
    match = re.search(r"(?:ticket|tiket)\s*#?\s*(\d+)|#(\d+)", q)
    if match:
        return {"tool": "ticket_status", "query": match.group(1) or match.group(2), "mode": "rules"}
    if re.search(r"overdue|waiting (too )?long|lewat|tertunggak|late review|more than 2 hours", q):
        return {"tool": "overdue_tickets", "query": "", "mode": "rules"}
    if re.search(r"my queue|waiting for me|how many (drafts|tickets)|who is handling|assigned to", q):
        return {"tool": "my_queue", "query": "", "mode": "rules"}
    try:
        p, _ = llm.complete_json("chatbot_plan", {"question": get_gateway().mask_text(question)}, ChatPlan, trace_id, max_tokens=800)
        return {"tool": p.tool, "query": p.query, "mode": "model"}
    except (llm.LLMUnavailable, llm.PIIBlocked):
        return {"tool": "search_procedures", "query": question, "mode": "rules"}


# ---------- helpers ----------
def _age(ts:str | None):
    if not ts:
        return "-"
    mins = int((datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds() // 60)
    return f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m"


def ask(question:str, user:dict):
    trace_id = f"chat-{user['id']}-{int(datetime.now().timestamp())}"
    p = plan(question, trace_id)
    db.audit("chatbot_question", "chatbot", p["tool"], user)
    where, params = visible_tickets_sql(user)
    if p["tool"] in ("ticket_status", "overdue_tickets", "my_queue") and user["role"] == "admin":
        return {"tool": p["tool"], "answer": "Your role (admin) does not include ticket content. Ask a supervisor.", "items": []}
    if p["tool"] == "ticket_status":
        tid = re.sub(r"\D", "", p["query"] or "")
        t = db.one(f"SELECT t.*, u.display_name AS handler FROM tickets t LEFT JOIN users u ON u.id=t.assigned_to WHERE t.id=? AND {where}",
                   (tid, *params)) if tid else None
        if not t:
            return {"tool": "ticket_status", "answer": f"No ticket #{tid} that you can see.", "items": []}
        return {"tool": "ticket_status", "answer": f"Ticket #{t['id']} is {t['status']}" + (f" for {t['job_no']}" if t['job_no'] else "")
                + f", handled by {t['handler'] or 'nobody yet'}, created {_age(t['created_at'])} ago."
                + (f" Reason for manual reply: {t['manual_reason']}" if t["manual_reason"] else ""),
                "items": [{"label": f"Open ticket #{t['id']}", "url": f"/tickets/{t['id']}"}]}
    if p["tool"] == "overdue_tickets":
        cut = (datetime.now(timezone.utc) - timedelta(minutes=get_settings().review_reminder_minutes)).isoformat()
        rows = db.rows(f"SELECT t.id, t.job_no, t.draft_ready_at, u.display_name AS handler FROM tickets t LEFT JOIN users u ON u.id=t.assigned_to "
                       f"WHERE t.status='Pending review' AND t.draft_ready_at<=? AND {where} ORDER BY t.draft_ready_at", (cut, *params))
        return {"tool": "overdue_tickets", "answer": f"{len(rows)} draft(s) waiting longer than {get_settings().review_reminder_minutes} minutes"
                + ("" if user["role"] == "supervisor" else " in your queue") + ".",
                "items": [{"label": f"#{row['id']} {row['job_no'] or ''} waiting {_age(row['draft_ready_at'])} - {row['handler'] or 'unassigned'}",
                           "url": f"/tickets/{row['id']}"} for row in rows]}
    if p["tool"] == "my_queue":
        rows = db.rows(f"SELECT status, COUNT(*) n FROM tickets WHERE {where} GROUP BY status", params)
        mine = db.one("SELECT COUNT(*) n FROM tickets WHERE status='Pending review' AND assigned_to=?", (user["id"],))["n"]
        return {"tool": "my_queue", "answer": f"{mine} draft(s) are waiting for your approval. "
                + ", ".join(f"{row['n']} {row['status']}" for row in rows) + ".", "items": [{"label": "Open my queue", "url": "/tickets?mine=1"}]}
    if p["tool"] == "none":
        return {"tool": "none", "answer": "I can answer questions about procedures, closed cases and tickets only.", "items": []}
    a = answer_question(p["query"] or question, trace_id)
    note = superseded_note(question)
    return {"tool": "search_procedures", "answer": a["answer"], "statements": a["statements"], "cases": a["cases"],
            "no_match": a["no_match"], "note": note, "mode": a.get("mode"), "items": []}
