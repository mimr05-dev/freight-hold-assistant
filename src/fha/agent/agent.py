"""
This is where one customer message becomes a ticket with a draft reply, or a ticket handed to a person.
The agent never sends anything. A person approves, edits or rejects every draft (see workflow.py).

How a message is handled:
1. create_ticket : store the message masked, find the chat's customer, queue the ticket
2. process_ticket: runs the LangGraph pipeline below

LangGraph pipeline (build_graph):
1. understand: intent and language (rules first, then the model on masked text)
2. checks    : unlinked chat, rate limit, injection, personal data request, complaint
3. shipment  : which job, and that it belongs to the customer
4. evidence  : hold analysis, fact sheet, enough evidence and a cited procedure
5. draft     : model draft from masked facts, checked by the guard; the template is the fallback
6. save      : store the draft for review
Any step can send the ticket to manual, where a person replies.

message -> understand -> checks -> shipment -> evidence -> draft -> save -> person approves
"""
import json
import re
import uuid
from typing import TypedDict

from cryptography.fernet import Fernet
from langgraph.graph import END, START, StateGraph

from .. import db
from ..config import get_settings
from ..llm import client as llm
from ..llm.schemas import Draft, Intent
from ..privacy.gateway import get_gateway
from ..rag import search as rag
from ..shipment import causes as C
from ..shipment.analyze import analyze, fact_sheet, resolve
from ..shipment.ids import find_refs
from . import guard
from .identity import link_for, owns

NEW, PENDING, MANUAL, APPROVED, SENT, REJECTED, CLOSED = ("New", "Pending review", "Manual reply needed", "Approved",
                                                          "Sent", "Rejected", "Closed")
#CONSTANT CONFIG
MALAY = r"\b(kenapa|tolong|masih|tahan|caj|ni|tinggi|sangat|bila|kontena|boleh|saya|kami|untuk|dah|belum|apa|dokumen|ke)\b"


def _fernet():
    return Fernet(get_settings().vault_key.encode())


def encrypt(text:str):
    return _fernet().encrypt(text.encode())


def decrypt(blob:bytes | None):
    return _fernet().decrypt(blob).decode() if blob else ""


# ---- intake -----------------------------------------------------------------------------------
def create_ticket(chat_id:str, text:str, update_id:int | None = None, message_id:int | None = None):
    """Stores the message (encrypted, plus a masked copy) and queues it. Returns None if this update was already seen."""
    conn = db.get_conn()
    with db.tx(conn):
        if update_id is not None:
            cur = conn.execute("INSERT OR IGNORE INTO telegram_updates(update_id,chat_id,message_id,received_at) VALUES(?,?,?,?)",
                               (update_id, str(chat_id), message_id, db.now_iso()))
            if cur.rowcount == 0:
                return None
        link = link_for(chat_id)
        masked = get_gateway().mask_text(text, "telegram")
        now = db.now_iso()
        cur = conn.execute("INSERT INTO tickets(chat_id,party_id,linked,message_masked,message_enc,status,created_at,updated_at,trace_id) "
                           "VALUES(?,?,?,?,?,?,?,?,?)",
                           (str(chat_id), link["party_id"] if link else None, int(bool(link)), masked, encrypt(text), NEW, now, now,
                            uuid.uuid4().hex[:12]))
        tid = cur.lastrowid
        if update_id is not None:
            conn.execute("UPDATE telegram_updates SET ticket_id=? WHERE update_id=?", (tid, update_id))
        conn.execute("INSERT OR IGNORE INTO queue(kind,ref,status,available_at,created_at) VALUES('process_ticket',?, 'queued', ?, ?)",
                     (str(tid), now, now))
    db.audit("ticket_created", f"ticket:{tid}", f"from chat {chat_id} ({'linked' if link else 'not linked'})")
    return tid


def recent_count(chat_id:str, minutes:int = 1):
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    return db.one("SELECT COUNT(*) n FROM tickets WHERE chat_id=? AND created_at>=?", (str(chat_id), since))["n"]


# ---- understanding the message ----------------------------------------------------------------
def rule_intent(text:str):
    ticket = text.lower()
    if re.search(r"demurrage|detention|d&d|\bcaj\b|charge|storage|invoice|bayar|cost|mahal|tinggi", ticket):
        intent = "dnd_charge"
    elif re.search(r"document|dokumen|what (do|should) we|need to do|perlu|apa yang", ticket):
        intent = "documents_needed"
    elif re.search(r"held|hold|tahan|stuck|delay|lambat|lewat|miss|tertinggal|why|kenapa|so long|lama", ticket):
        intent = "hold_reason"
    elif re.search(r"status|update|where|mana|bila|eta", ticket):
        intent = "status"
    else:
        intent = "other"
    lang = "ms" if len(re.findall(MALAY, ticket)) >= 2 else "en"
    return {"intent": intent, "language": lang}


def understand(text:str, masked:str, trace_id:str):
    flags = guard.check_message(text)
    base = rule_intent(text)
    out = {**base, **flags, "references": find_refs(text), "summary": "", "mode": "rules"}
    try:
        it, meta = llm.complete_json("intent", {"message": masked}, Intent, trace_id, max_tokens=1500)
        out.update({"intent": it.intent, "language": it.language if it.language in ("en", "ms") else base["language"],
                    "summary": it.summary, "mode": "model", "meta": meta})
        out["injection"] = out["injection"] or it.tries_to_instruct_system
        out["personal_data_request"] = out["personal_data_request"] or it.asks_for_personal_data
        out["complaint_or_legal"] = out["complaint_or_legal"] or it.complaint_or_legal
        # Only trust references that really appear in the message text.
        extra = find_refs(" ".join(r for r in it.references if r.replace(" ", "").lower() in text.replace(" ", "").lower()))
        for reference in out["references"]:
            out["references"][reference] = sorted(set(out["references"][reference]) | set(extra[reference]))
    except (llm.LLMUnavailable, llm.PIIBlocked):
        pass
    return out


# ---------- helpers ----------
# ---- processing ---------------------------------------------------------------------------------
def _manual(tid:int, reason:str, info:dict, analysis:dict | None = None, job_no:str | None = None):
    db.get_conn().execute("UPDATE tickets SET status=?, manual_reason=?, intent=?, language=?, job_no=?, analysis_json=?, "
                          "injection=?, updated_at=? WHERE id=?",
                          (MANUAL, reason, info.get("intent"), info.get("language"), job_no,
                           json.dumps(_staff_view(analysis, info), default=str) if analysis or info else None,
                           int(bool(info.get("injection"))), db.now_iso(), tid))
    db.audit("ticket_manual", f"ticket:{tid}", reason)
    _assign(tid)


def _staff_view(analysis:dict | None, info:dict):
    return {"analysis": analysis, "understanding": {key: value for key, value in info.items() if key not in ("meta",)}}


def _assign(tid:int):
    """Gives the ticket to the operations executive with the fewest open tickets."""
    ticket = db.one("SELECT assigned_to FROM tickets WHERE id=?", (tid,))
    if ticket and ticket["assigned_to"]:
        return
    row = db.one("SELECT u.id, (SELECT COUNT(*) FROM tickets t WHERE t.assigned_to=u.id AND t.status IN (?,?)) n "
               "FROM users u WHERE u.role='ops' AND u.active=1 ORDER BY n, u.id LIMIT 1", (PENDING, MANUAL))
    if row:
        db.get_conn().execute("UPDATE tickets SET assigned_to=? WHERE id=?", (row["id"], tid))


class TicketState(TypedDict, total=False):
    """What the LangGraph pipeline carries from one step to the next"""
    tid: int
    ticket: dict
    text: str
    info: dict
    job_no: str
    analysis: dict
    facts: dict
    proc: list
    cases: list
    draft: dict
    meta: dict
    mode: str
    reason: str
    status: str


def understand_step(state:TicketState):
    """Step 1: intent, language and the warning flags"""
    ticket = state["ticket"]
    return {"info": understand(state["text"], ticket["message_masked"], ticket["trace_id"])}


def checks_step(state:TicketState):
    """Step 2: who is asking and what the message asks for. An unlinked chat gets no shipment details, not even whether a job exists."""
    ticket, info = state["ticket"], state["info"]
    if not ticket["linked"]:
        return {"reason": "Sender's Telegram chat is not linked to a customer (POL-02 1.2): reply without any shipment details."}
    if recent_count(ticket["chat_id"]) > get_settings().chat_rate_limit_per_min:
        return {"reason": "Too many messages from this chat in one minute; handled by a person to avoid abuse."}
    if info["injection"]:
        return {"reason": "Message tries to give the system instructions (POL-02 5.1). No draft; a person replies."}
    if info["personal_data_request"]:
        return {"reason": "Message asks for personal data (POL-02 5.1). No draft; a person replies."}
    if info["complaint_or_legal"]:
        return {"reason": "Complaint about money or legal language (POL-02 5.1). A person replies."}
    return {}


def shipment_step(state:TicketState):
    """Step 3: which shipment, and that it belongs to the customer linked to this chat"""
    ticket, info = state["ticket"], state["info"]
    refs = info["references"]
    jobs = resolve(" ".join(refs["jobs"] + refs["bls"] + refs["containers"]))
    if not jobs:
        open_jobs = [row["job_no"] for row in db.rows("SELECT job_no FROM jobs WHERE party_id=? AND status<>'CLS'", (ticket["party_id"],))]
        if any(refs.values()):
            return {"reason": "The reference in the message does not match any job on file. Ask the customer to check it."}
        if len(open_jobs) != 1:
            return {"reason": "No job, B/L or container number in the message and the customer has "
                              f"{'no' if not open_jobs else len(open_jobs)} open job(s); ask which shipment (POL-02 5.1)."}
        jobs = open_jobs
        info["assumed_job"] = True
    if len(jobs) > 1:
        return {"reason": f"The message refers to more than one job ({', '.join(jobs)}); a person should reply."}
    if not owns(ticket["party_id"], jobs[0]):
        return {"reason": "The shipment in the message belongs to a different customer than the one linked to this chat. "
                          "Do not confirm or deny that it exists (POL-02 1.1, 3.4)."}
    return {"job_no": jobs[0], "info": info}


def evidence_step(state:TicketState):
    """Step 4: the hold analysis, the fact sheet, the procedures and similar cases"""
    analysis = analyze(state["job_no"])
    supported, why = supported_answer(analysis, state["info"]["intent"])
    if not supported:
        return {"analysis": analysis, "reason": why}
    return {"analysis": analysis, "facts": fact_sheet(analysis), "proc": procedure_excerpts(analysis, state["info"]["intent"]),
            "cases": similar_cases(analysis)}


def draft_step(state:TicketState):
    """Step 5: model draft checked by the guard, with the template as the fallback"""
    draft, meta, mode = make_draft(state["ticket"], state["text"], state["info"], state["facts"], state["proc"])
    if draft is None:
        return {"reason": mode}
    return {"draft": draft, "meta": meta or {}, "mode": mode}


def save_step(state:TicketState):
    """Step 6: store the draft with its sources and put the ticket in the review queue"""
    tid, info, analysis, draft, proc = state["tid"], state["info"], state["analysis"], state["draft"], state["proc"]
    job_no, meta, mode = state["job_no"], state["meta"], state["mode"]
    sources = {"evidence": [{"id": f"E{i + 1}", **item} for i, item in enumerate((analysis["primary_cause"] or {}).get("evidence", []))],
               "citations": [excerpt["citation"] for excerpt in proc if excerpt["citation"]["id"] in draft["used_citations"]] or [excerpt["citation"] for excerpt in proc[:3]],
               "similar_cases": state["cases"], "dnd": analysis["dnd"] if info["intent"] == "dnd_charge" else None,
               "warnings": draft["warnings"], "assumed_job": info.get("assumed_job", False)}
    conn = db.get_conn()
    with db.tx(conn):
        conn.execute("INSERT INTO drafts(ticket_id,version,text,sources_json,created_by,created_at,prompt_version,model,validation_json) "
                     "VALUES(?,?,?,?,?,?,?,?,?)",
                     (tid, 1, draft["reply"], json.dumps(sources, default=str), "agent", db.now_iso(),
                      meta.get("prompt_version", "template-v1"), meta.get("model", "template"),
                      json.dumps({"warnings": draft["warnings"], "mode": mode})))
        conn.execute("UPDATE tickets SET status=?, intent=?, language=?, job_no=?, analysis_json=?, draft_ready_at=?, updated_at=?, "
                     "draft_mode=? WHERE id=?",
                     (PENDING, info["intent"], info["language"], job_no, json.dumps(_staff_view(analysis, info), default=str),
                      db.now_iso(), db.now_iso(), mode, tid))
    db.audit("draft_created", f"ticket:{tid}", f"job {job_no}, {mode}")
    _assign(tid)
    return {"status": PENDING}


def manual_step(state:TicketState):
    """Any step that sets a reason ends here: the ticket goes to a person with that reason"""
    _manual(state["tid"], state["reason"], state["info"], state.get("analysis"), state.get("job_no"))
    return {"status": MANUAL}


def _next_or_manual(next_step:str):
    """A step that set a reason goes to the person, otherwise to the next step"""
    def route(state:TicketState):
        return "manual" if state.get("reason") else next_step
    return route


def build_graph():
    """
    The ticket pipeline as a LangGraph StateGraph.
    understand -> checks -> shipment -> evidence -> draft -> save
    Every step after understand can stop the ticket and send it to manual.
    """
    graph = StateGraph(TicketState)
    graph.add_node("understand", understand_step)
    graph.add_node("checks", checks_step)
    graph.add_node("shipment", shipment_step)
    graph.add_node("evidence", evidence_step)
    graph.add_node("draft", draft_step)
    graph.add_node("save", save_step)
    graph.add_node("manual", manual_step)
    graph.add_edge(START, "understand")
    graph.add_edge("understand", "checks")
    graph.add_conditional_edges("checks", _next_or_manual("shipment"), ["shipment", "manual"])
    graph.add_conditional_edges("shipment", _next_or_manual("evidence"), ["evidence", "manual"])
    graph.add_conditional_edges("evidence", _next_or_manual("draft"), ["draft", "manual"])
    graph.add_conditional_edges("draft", _next_or_manual("save"), ["save", "manual"])
    graph.add_edge("save", END)
    graph.add_edge("manual", END)
    return graph.compile()


_graph = None


def process_ticket(tid:int):
    """Runs one new ticket through the LangGraph pipeline and returns its new status"""
    global _graph
    ticket = db.one("SELECT * FROM tickets WHERE id=?", (tid,))
    if not ticket or ticket["status"] not in (NEW,):
        return "skipped"
    if _graph is None:
        _graph = build_graph()
    result = _graph.invoke({"tid": tid, "ticket": dict(ticket), "text": decrypt(ticket["message_enc"])})
    return result["status"]


def supported_answer(analysis:dict, intent:str):
    """Decides, in code, whether the evidence supports an answer for this kind of question."""
    evidence_verdict = analysis["evidence_verdict"]
    cause = analysis["primary_cause"]
    if intent == "dnd_charge":
        if analysis["dnd"]["total"] > 0 or analysis["dnd"].get("storage_total"):
            unexplained = [part for part in analysis["dnd"]["split"] if part["cause"] is None]
            if analysis["dnd_checks"]:
                return False, "D&D figures disagree between sources: " + "; ".join(analysis["dnd_checks"])
            if unexplained and len(unexplained) == len(analysis["dnd"]["split"]):
                return False, "D&D is charged but no evidence on file explains the days; a person must check before replying."
            return True, ""
        if analysis["status"] in ("CLS",) and not analysis["billed"]["total"]:
            return True, ""
        return True, ""
    if intent == "status" and analysis["status"] in ("OPN", "BKD") and evidence_verdict == "insufficient":
        return True, ""
    if evidence_verdict == "insufficient":
        return False, "Not enough evidence: " + "; ".join(analysis["missing_evidence"][:2])
    if evidence_verdict == "weak":
        return False, "Evidence is weak (only an ops tracker remark); confirm the cause before replying."
    if evidence_verdict == "conflicting":
        return False, "Conflicting evidence: " + "; ".join([conflict["detail"] for conflict in analysis["conflicts"]][:2] or ["several open causes"])
    if intent == "documents_needed" and cause and not C.procedure(cause["code"]):
        return False, "No procedure covers this cause."
    return True, ""


def procedure_excerpts(analysis:dict, intent:str):
    cause = analysis["primary_cause"]
    out = []
    try:
        if cause and C.procedure(cause["code"]):
            if intent == "documents_needed":
                secs = ("4", "6")
            elif intent == "dnd_charge":
                secs = ("5", "6")
            elif cause["open"]:
                secs = ("6", "4")
            else:
                # a resolved hold: only what to tell the customer, nothing to send
                secs = ("6",)
            out += rag.procedure_for(C.procedure(cause["code"]), secs)
        if intent == "dnd_charge":
            out += rag.procedure_for("POL-01", ("2", "3", "4"))
        out += [x for x in rag.procedure_for("POL-02", ("3",))]
    except RuntimeError:
        pass
    return out


def similar_cases(analysis:dict):
    """Closed cases with the same cause, for the reviewer only (history, not rules, never sent to the customer)."""
    cause = analysis["primary_cause"]
    if not cause:
        return []
    try:
        hits = rag.search(cause["label"] + " " + cause["customer_wording"], 3, "case")
    except RuntimeError:
        return []
    out = []
    for h in hits:
        chunk = h["chunk"]
        out.append({"case_id": chunk["id"], "cause": chunk["sections"].get("3", {}).get("text", ""),
                    "how_handled": chunk["sections"].get("4", {}).get("text", ""), "outcome": chunk["sections"].get("5", {}).get("text", ""),
                    "flags": chunk.get("flags", []), "citation": rag.citation(chunk, case_section="4")})
    return out


def make_draft(ticket:dict, text:str, info:dict, facts:dict, proc:list[dict]):
    proc_text = "\n".join(f"({excerpt['citation']['id']}) [{excerpt['section_title']}] {excerpt['text']}" for excerpt in proc)
    allowed_c = [excerpt["citation"]["id"] for excerpt in proc]
    allowed_e = facts.get("evidence_ids", [])
    why_template = "model unavailable"
    if llm.available():
        for attempt in range(2):
            try:
                d, meta = llm.complete_json("draft_reply", {"message": ticket["message_masked"], "language": info["language"],
                                                            "intent": info["intent"], "facts": facts, "procedure": proc_text},
                                            Draft, ticket["trace_id"], max_tokens=2500)
            except llm.PIIBlocked:
                why_template = "the privacy check stopped personal data from going to the model"
                break
            except llm.LLMUnavailable:
                break
            if d.needs_human:
                return None, meta, f"Model found the facts do not support a reply: {d.reason_if_needs_human}"
            chk = guard.check_draft(d.reply, facts, allowed_e, allowed_c, d.used_evidence, d.used_citations)
            if chk["ok"]:
                return {"reply": d.reply, "used_citations": [c for c in d.used_citations if c in allowed_c],
                        "warnings": chk["warnings"]}, meta, "model"
            llm.trace({"event": "draft_rejected_by_guard", "trace_id": ticket["trace_id"], "violations": chk["violations"]})
            why_template = "the model draft failed the checks: " + "; ".join(chk["violations"])
    reply = template_reply(info, facts, proc)
    chk = guard.check_draft(reply, facts, allowed_e, allowed_c, [], [])
    if not chk["ok"]:
        return None, None, "Could not produce a safe draft: " + "; ".join(chk["violations"])
    return {"reply": reply, "used_citations": [excerpt["citation"]["id"] for excerpt in proc[:2]],
            "warnings": chk["warnings"] + [f"drafted from a template ({why_template})"]}, None, "template"


def _fmt_date(iso:str | None):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso else ""


def template_reply(info:dict, facts:dict, proc:list[dict]):
    """Deterministic reply used when the model is slow or unavailable. Every fact comes from the fact sheet."""
    ms = info["language"] == "ms"
    job = facts["job_no"]
    c = facts.get("cause")
    lines = []
    if ms:
        lines.append(f"Terima kasih. Untuk {job} ({facts['bl_no']}):")
    else:
        lines.append(f"Thank you for your message. About {job} (B/L {facts['bl_no']}):")
    if info["intent"] == "dnd_charge" and facts.get("dnd"):
        dnd_info = facts["dnd"]
        if ms:
            lines.append(f"Caj D&D ialah {dnd_info['total_text']} untuk {dnd_info['chargeable_days']} hari melebihi masa percuma {dnd_info['free_days']} hari.")
            for part in dnd_info["split"]:
                lines.append(f"- {part['days']} hari ({part['amount_text']}): {part['cause']}.")
        else:
            lines.append(f"The D&D charge is {dnd_info['total_text']} for {dnd_info['chargeable_days']} day(s) over the {dnd_info['free_days']}-day free time.")
            for part in dnd_info["split"]:
                lines.append(f"- {part['days']} day(s) ({part['amount_text']}): {part['cause']}.")
        if dnd_info.get("still_running"):
            lines.append("Caj masih berjalan sehingga kontena dipulangkan." if ms else "The charge keeps running until the container is returned.")
    elif info["intent"] == "dnd_charge":
        lines.append("Tiada caj D&D direkodkan untuk penghantaran ini setakat ini." if ms else "No D&D has been charged on this shipment so far.")
    if c and (info["intent"] != "dnd_charge" or not facts.get("dnd")):
        word = c.get("customer_wording_ms") if ms else c["customer_wording"]
        if c["still_open"]:
            lines.append((f"Sebab: {word}. Perkara ini masih belum selesai." if ms else f"Reason: {word}. This is still open."))
        elif ms:
            lines.append(f"Kelewatan disebabkan oleh: {word}." + (f" Penahanan ini selesai pada {_fmt_date(c['resolved_on'])}." if c.get("resolved_on") else ""))
        else:
            lines.append(f"The delay was caused by: {c['label'].lower()}." + (f" It was resolved on {_fmt_date(c['resolved_on'])}." if c.get("resolved_on") else ""))
        left = [container["left_port_on"] for container in facts["containers"] if container.get("left_port_on")]
        if not c["still_open"] and left and len(left) == len(facts["containers"]):
            last = max(left)
            lines.append(f"Kontena telah dikeluarkan dari pelabuhan pada {_fmt_date(last)}." if ms else
                         f"The container(s) left the port on {_fmt_date(last)}.")
    elif not c and info["intent"] in ("status", "hold_reason"):
        if facts.get("eta"):
            lines.append(f"Tiada penahanan direkodkan. ETA kapal {_fmt_date(facts['eta'])}." if ms else
                         f"No hold is recorded. The vessel ETA is {_fmt_date(facts['eta'])}.")
    tell = [excerpt for excerpt in proc if excerpt["section_title"].lower().startswith(("documents required", "what to tell"))]
    if info["intent"] == "documents_needed" and tell:
        docs = [excerpt["text"] for excerpt in tell if excerpt["section_title"].lower().startswith("documents")][:4]
        if docs:
            lines.append(("Dokumen diperlukan: " if ms else "Documents needed: ") + "; ".join(doc.rstrip(".") for doc in docs) + ".")
    if (c and c["still_open"]) or (facts.get("dnd") or {}).get("still_running") or not c:
        lines.append("Kami akan maklumkan perkembangan seterusnya." if ms else "We will keep you updated.")
    return "\n".join(lines)
