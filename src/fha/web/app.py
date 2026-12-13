"""
This is the backend for the staff screens: a FastAPI JSON API, which also serves the built Nuxt screens (web/.output/public)
so everything runs on one address. Every route checks the role on the server; hiding a button in the screens is never
the only protection.

Overview of the routes:

/api/auth/login, /api/auth/logout, /api/auth/me          sign in and out (cookie session, CSRF token in a header)
/api/notifications, /api/work                             pending-draft count and the user's open tickets
/api/tickets, /api/tickets/{tid}                          ticket list and one ticket with its draft, sources and analysis
/api/tickets/{tid}/approve, reject, reopen, close, reassign
/api/shipments                                            shipment lookup by job, B/L or container number
/api/chat                                                 staff chatbot (read only)
/api/files/procedures, cases, documents, redacted         PDFs and images for the citation links
/api/audit, /api/stats                                    supervisor views
/api/admin/users, /api/admin/chats, /api/admin/procedures admin views

Every POST needs the session's CSRF token in the X-CSRF-Token header, on top of the SameSite=Strict cookie.
"""
import copy
import hashlib
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .. import db
from ..agent import workflow as wf
from ..agent.agent import MANUAL, PENDING, decrypt
from ..agent.identity import link_chat, unlink_chat
from ..config import get_settings
from ..privacy.gateway import get_gateway
from ..privacy.vault import get_vault
from . import auth

#CONSTANT CONFIG
SCREENS_DIR = Path(__file__).resolve().parents[3] / "web" / ".output" / "public"
STATUSES = ["New", "Pending review", "Manual reply needed", "Approved", "Sent", "Rejected", "Closed"]
UNLINKED_REPLY = ("Hello, thank you for your message. For security we can only share shipment details with registered contacts. "
                  "Please contact your account handler at Selat Bestari Logistics, who will verify your details.")
MAX_UPLOAD = 10 * 1024 * 1024


class LoginForm(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=200)


class ApproveForm(BaseModel):
    text: str = Field(max_length=4000)
    note: str = Field(default="", max_length=300)


class RejectForm(BaseModel):
    reason: str = Field(default="", max_length=300)


class ReassignForm(BaseModel):
    to: int


class ChatForm(BaseModel):
    question: str = Field(max_length=1000)


class UserForm(BaseModel):
    action: str
    id: int | None = None
    username: str = Field(default="", max_length=40)
    display_name: str = Field(default="", max_length=80)
    email: str = Field(default="", max_length=120)
    role: str = Field(default="", max_length=20)
    password: str = Field(default="", max_length=200)


class ChatLinkForm(BaseModel):
    action: str = "link"
    chat_id: str = Field(max_length=30)
    party_id: str = Field(default="", max_length=20)
    verified: str = Field(default="", max_length=80)


@asynccontextmanager
async def lifespan(app:FastAPI):
    from ..worker import start_background, stop_background
    if getattr(app.state, "background", True):
        start_background()
    yield
    stop_background()


app = FastAPI(title="Freight Hold Assistant API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
router = APIRouter(prefix="/api")


@app.middleware("http")
async def security_headers(request:Request, call_next):
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(request:Request, exc:HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


# ---------- helpers ----------
def ip(request:Request):
    return request.client.host if request.client else ""


def signed_in(request:Request, *roles:str):
    """The signed-in user with one of the roles; a POST must also carry the session's CSRF token"""
    user = auth.require(request, *roles)
    if request.method == "POST":
        auth.check_csrf_header(request, user)
    return user


def pending_count(user:dict | None):
    if not user or user["role"] == "admin":
        return 0
    if user["role"] == "supervisor":
        return db.one("SELECT COUNT(*) n FROM tickets WHERE status=?", (PENDING,))["n"]
    return db.one("SELECT COUNT(*) n FROM tickets WHERE status=? AND (assigned_to=? OR assigned_to IS NULL)", (PENDING, user["id"]))["n"]


def _scope(user:dict):
    if user["role"] == "supervisor":
        return "1=1", ()
    return "(assigned_to=? OR assigned_to IS NULL)", (user["id"],)


def show_customer(party_id:str):
    """Customer name for staff screens, or its token when screens are masked"""
    token = f"[CUSTOMER_{party_id}]"
    if get_settings().screen_masked:
        return token
    return get_vault().reveal(token) or party_id


def reveal(text:str, user:dict, purpose:str):
    """Re-identification for authorised staff only. The model never sees the result."""
    if not text or user["role"] not in ("ops", "supervisor") or get_settings().screen_masked:
        return text
    toks = set(get_gateway().TOKEN_RE.findall(text))
    for tok in toks:
        get_vault().log_reveal(db.now_iso(), user["id"], tok, purpose)
    return get_gateway().reveal(text)


def reveal_analysis(analysis:dict | None, user:dict, purpose:str):
    """
    A copy of the shipment analysis with the text staff read re-identified:
    1. evidence detail and source of every cause
    2. conflicts, document comparison values, timeline and tracker remarks
    """
    if not analysis:
        return analysis
    view = copy.deepcopy(analysis)
    show = lambda text: reveal(text, user, purpose)
    causes = ([view["primary_cause"]] if view.get("primary_cause") else []) + (view.get("other_causes") or [])
    for cause in causes:
        for item in cause.get("evidence") or []:
            item["detail"] = show(item.get("detail"))
            item["source"] = show(item.get("source"))
    for conflict in view.get("conflicts") or []:
        conflict["detail"] = show(conflict.get("detail"))
        conflict["source"] = show(conflict.get("source"))
    for mismatch in view.get("mismatches") or []:
        mismatch["value_a"] = show(mismatch.get("value_a"))
        mismatch["value_b"] = show(mismatch.get("value_b"))
    for event in view.get("timeline") or []:
        event["event"] = show(event.get("event"))
        event["source"] = show(event.get("source"))
    view["tracker"] = [show(remark) for remark in view.get("tracker") or []]
    return view


def _load_ticket(tid:int, user:dict):
    ticket = db.one("SELECT t.*, u.display_name AS handler FROM tickets t LEFT JOIN users u ON u.id=t.assigned_to WHERE t.id=?", (tid,))
    if not ticket:
        raise HTTPException(404, "Ticket not found.")
    if user["role"] == "ops" and ticket["assigned_to"] not in (None, user["id"]):
        raise HTTPException(403, "This ticket is assigned to another executive.")
    return ticket


def _ticket_row(ticket:dict):
    """The ticket columns a list shows; never the encrypted message"""
    keys = ("id", "status", "job_no", "intent", "language", "handler", "created_at", "draft_ready_at", "reminder_sent_at",
            "manual_reason", "injection", "assigned_to")
    return {key: ticket.get(key) for key in keys}


def _act(request:Request, tid:int, action):
    user = signed_in(request, "ops", "supervisor")
    _load_ticket(tid, user)
    try:
        action(user)
    except wf.WorkflowError as err:
        raise HTTPException(409, str(err))
    return {"ok": True}


def _safe(folder:Path, name:str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(pdf|png)", name):
        raise HTTPException(400, "Bad file name.")
    path = (folder / name).resolve()
    if path.parent != folder.resolve() or not path.exists():
        raise HTTPException(404, "File not found.")
    return path


def _pdf(path:Path, name:str):
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


# ---- sign in -----------------------------------------------------------------------------------------
def _me(user:dict):
    return {"id": user["id"], "username": user["username"], "display_name": user["display_name"], "role": user["role"],
            "csrf": user["csrf"], "screen_masked": get_settings().screen_masked}


@router.post("/auth/login")
def login(form:LoginForm, request:Request, response:Response):
    result = auth.login(form.username, form.password, ip(request))
    if not result:
        raise HTTPException(401, "Wrong username or password, or the account is locked.")
    response.set_cookie(auth.COOKIE, result["sid"], httponly=True, samesite="strict", max_age=get_settings().session_minutes * 60)
    return _me(auth.session_user(result["sid"]))


@router.post("/auth/logout")
def logout(request:Request, response:Response):
    user = signed_in(request)
    auth.logout(request.cookies.get(auth.COOKIE, ""))
    db.audit("logout", f"user:{user['username']}", "", user)
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@router.get("/auth/me")
def me(request:Request):
    return _me(signed_in(request))


# ---- home and notifications ----------------------------------------------------------------------------
@router.get("/notifications")
def notifications(request:Request):
    return {"pending": pending_count(signed_in(request))}


@router.get("/work")
def work(request:Request):
    user = signed_in(request, "ops", "supervisor")
    where, params = _scope(user)
    mine = db.rows(f"SELECT * FROM tickets WHERE status IN (?,?) AND {where} ORDER BY created_at", (PENDING, MANUAL, *params))
    return {"pending": pending_count(user), "tickets": [_ticket_row(ticket) for ticket in mine]}


# ---- tickets -------------------------------------------------------------------------------------------
@router.get("/tickets")
def tickets(request:Request, status:str = "", mine:int = 0, overdue:int = 0):
    user = signed_in(request, "ops", "supervisor")
    where, params = _scope(user)
    sql = f"SELECT t.*, u.display_name AS handler FROM tickets t LEFT JOIN users u ON u.id=t.assigned_to WHERE {where}"
    if status:
        sql += " AND t.status=?"
        params += (status,)
    if mine:
        sql += " AND t.assigned_to=?"
        params += (user["id"],)
    if overdue:
        cut = (datetime.now(timezone.utc) - timedelta(minutes=get_settings().review_reminder_minutes)).isoformat()
        sql += " AND t.status=? AND t.draft_ready_at<=?"
        params += (PENDING, cut)
    rows = db.rows(sql + " ORDER BY t.id DESC LIMIT 300", params)
    return {"statuses": STATUSES, "tickets": [_ticket_row(ticket) for ticket in rows]}


@router.get("/tickets/{tid}")
def ticket(request:Request, tid:int):
    """
    One ticket for the review screen:
    1. the message (the full text, or the masked text when screens are masked)
    2. the latest draft and its sources, with evidence re-identified for staff
    3. approval history, outbox, reminder e-mails and the shipment analysis
    """
    user = signed_in(request, "ops", "supervisor")
    found = _load_ticket(tid, user)
    purpose = f"ticket {tid}"
    view = json.loads(found["analysis_json"] or "{}")
    draft = wf.latest_draft(tid)
    sources = json.loads(draft["sources_json"]) if draft else {}
    for item in sources.get("evidence") or []:
        item["detail"] = reveal(item.get("detail"), user, purpose)
        item["source"] = reveal(item.get("source"), user, purpose)
    db.audit("ticket_viewed", f"ticket:{tid}", "", user)
    full_message = found["message_enc"] and not get_settings().screen_masked
    staff = db.rows("SELECT id, display_name, role FROM users WHERE role IN ('ops','supervisor') AND active=1")
    return {"ticket": {**_ticket_row(found), "chat_id": found["chat_id"], "linked": bool(found["linked"]), "trace_id": found["trace_id"],
                       "draft_mode": found["draft_mode"]},
            "message": decrypt(found["message_enc"]) if full_message else found["message_masked"],
            "customer": show_customer(found["party_id"]) if found["party_id"] else None,
            "understanding": view.get("understanding") or {},
            "analysis": reveal_analysis(view.get("analysis"), user, purpose),
            "draft": {key: draft[key] for key in ("text", "model", "prompt_version")} if draft else None,
            "suggested_reply": "" if draft or found["linked"] else UNLINKED_REPLY,
            "sources": sources, "history": wf.history(tid),
            "outbox": db.one("SELECT status, sent_at, telegram_message_id, last_error FROM outbox WHERE ticket_id=?", (tid,)),
            "emails": db.rows("SELECT sent_at, recipients, status FROM email_log WHERE ticket_id=?", (tid,)),
            "staff": staff if user["role"] == "supervisor" else []}


@router.post("/tickets/{tid}/approve")
def approve(request:Request, tid:int, form:ApproveForm):
    return _act(request, tid, lambda user: wf.approve(tid, user, form.text, form.note))


@router.post("/tickets/{tid}/reject")
def reject(request:Request, tid:int, form:RejectForm):
    return _act(request, tid, lambda user: wf.reject(tid, user, form.reason or "no reason given"))


@router.post("/tickets/{tid}/reopen")
def reopen(request:Request, tid:int):
    return _act(request, tid, lambda user: wf.reopen_for_manual(tid, user))


@router.post("/tickets/{tid}/close")
def close(request:Request, tid:int):
    return _act(request, tid, lambda user: wf.close(tid, user))


@router.post("/tickets/{tid}/reassign")
def reassign(request:Request, tid:int, form:ReassignForm):
    return _act(request, tid, lambda user: wf.reassign(tid, user, form.to))


# ---- shipments and chatbot -------------------------------------------------------------------------------
@router.get("/shipments")
def shipment(request:Request, ref:str = ""):
    user = signed_in(request, "ops", "supervisor")
    if not ref.strip():
        raise HTTPException(400, "Type a job, B/L or container number.")
    from ..shipment.analyze import analyze
    db.audit("shipment_lookup", ref[:30], "", user)
    return reveal_analysis(analyze(ref[:40]), user, f"shipment {ref[:30]}")


@router.post("/chat")
def chat(request:Request, form:ChatForm):
    user = signed_in(request)
    from ..chatbot.bot import ask
    return ask(form.question, user)


# ---- files (citations open at the page) -------------------------------------------------------------------
@router.get("/files/procedures/{name}")
def file_procedure(request:Request, name:str):
    signed_in(request)
    settings = get_settings()
    for folder in (settings.company_dir / "procedures", settings.data_dir / "procedures"):
        if (folder / name).exists():
            return _pdf(_safe(folder, name), name)
    raise HTTPException(404, "File not found.")


@router.get("/files/cases/{name}")
def file_case(request:Request, name:str):
    user = signed_in(request, "ops", "supervisor")
    db.audit("case_file_opened", name, "", user)
    return _pdf(_safe(get_settings().company_dir / "closed_cases", name), name)


@router.get("/files/documents/{name}")
def file_document(request:Request, name:str):
    user = signed_in(request, "ops", "supervisor")
    db.audit("source_document_opened", name, "", user)
    return _pdf(_safe(get_settings().exports_dir / "documents", name), name)


@router.get("/files/redacted/{name}")
def file_redacted(request:Request, name:str):
    signed_in(request, "ops", "supervisor")
    return FileResponse(_safe(get_settings().data_dir / "redacted", name), media_type="image/png")


# ---- supervisor -------------------------------------------------------------------------------------------
@router.get("/audit")
def audit_view(request:Request):
    signed_in(request, "supervisor")
    approvals = db.rows("SELECT a.at, a.ticket_id, a.action, a.diff, a.note, u.display_name FROM approvals a "
                        "LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 200")
    log = db.rows("SELECT at, username, action, target, detail, ip FROM audit_log ORDER BY id DESC LIMIT 300")
    return {"approvals": approvals, "log": log}


@router.get("/stats")
def stats(request:Request):
    """Review time from draft ready to approval, and how often each cause and status comes up"""
    signed_in(request, "supervisor")
    rows = db.rows("SELECT t.id, t.created_at, t.draft_ready_at, t.status, t.intent, t.analysis_json, o.sent_at, a.at AS approved_at "
                   "FROM tickets t LEFT JOIN outbox o ON o.ticket_id=t.id "
                   "LEFT JOIN approvals a ON a.ticket_id=t.id AND a.action LIKE 'approved%'")
    waits, causes, statuses = [], {}, {}
    for row in rows:
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
        if row["draft_ready_at"] and row["approved_at"]:
            waits.append((datetime.fromisoformat(row["approved_at"]) - datetime.fromisoformat(row["draft_ready_at"])).total_seconds() / 60)
        analysis = (json.loads(row["analysis_json"] or "{}").get("analysis") or {})
        cause = (analysis.get("primary_cause") or {}).get("label") or ("Not enough evidence" if analysis else None)
        if cause:
            causes[cause] = causes.get(cause, 0) + 1
    waits.sort()
    summary = {"tickets": len(rows), "median_review_min": round(waits[len(waits) // 2], 1) if waits else None,
               "p90_review_min": round(waits[int(len(waits) * 0.9)], 1) if waits else None, "reviewed": len(waits)}
    return {"summary": summary, "causes": sorted(causes.items(), key=lambda item: -item[1]), "statuses": statuses}


# ---- admin -------------------------------------------------------------------------------------------------
@router.get("/admin/users")
def admin_users(request:Request):
    signed_in(request, "admin")
    return {"roles": list(auth.ROLES), "users": db.rows("SELECT id,username,display_name,email,role,active,created_at FROM users")}


@router.post("/admin/users")
def admin_users_post(request:Request, form:UserForm):
    user = signed_in(request, "admin")
    try:
        if form.action == "create":
            auth.create_user(form.username, form.role, form.display_name, form.email, form.password)
        elif form.action in ("deactivate", "activate"):
            if form.id == user["id"]:
                raise ValueError("You cannot deactivate yourself.")
            db.get_conn().execute("UPDATE users SET active=? WHERE id=?", (1 if form.action == "activate" else 0, form.id))
            db.get_conn().execute("DELETE FROM sessions WHERE user_id=?", (form.id,))
        elif form.action == "role":
            if form.role not in auth.ROLES:
                raise ValueError("Unknown role.")
            db.get_conn().execute("UPDATE users SET role=? WHERE id=?", (form.role, form.id))
            db.get_conn().execute("DELETE FROM sessions WHERE user_id=?", (form.id,))
        else:
            raise ValueError("Unknown action.")
    except ValueError as err:
        raise HTTPException(400, str(err))
    db.audit(f"user_{form.action}", f"user:{form.username or form.id}", "", user)
    return {"ok": True}


@router.get("/admin/chats")
def admin_chats(request:Request):
    signed_in(request, "admin")
    links = db.rows("SELECT chat_id, party_id, customer_token, verified_at, method, active FROM chat_links ORDER BY active DESC, chat_id")
    for link in links:
        token = link.pop("customer_token")
        link["customer"] = show_customer(link["party_id"]) if get_settings().screen_masked else (get_vault().reveal(token) or link["party_id"])
    parties = sorted({row["party_id"] for row in db.rows("SELECT DISTINCT party_id FROM jobs WHERE party_id IS NOT NULL")})
    customers = [{"party_id": party, "name": show_customer(party)} for party in parties]
    unlinked = db.rows("SELECT chat_id, COUNT(*) n, MAX(created_at) last FROM tickets WHERE linked=0 GROUP BY chat_id")
    return {"links": links, "customers": customers, "unlinked": unlinked}


@router.post("/admin/chats")
def admin_chats_post(request:Request, form:ChatLinkForm):
    user = signed_in(request, "admin")
    chat_id = re.sub(r"[^\d-]", "", form.chat_id)
    if not chat_id:
        raise HTTPException(400, "The chat id must be a number.")
    if form.action == "unlink":
        unlink_chat(chat_id, user)
    else:
        if not form.party_id or not form.verified.strip():
            raise HTTPException(400, "Pick a customer and say how the chat was verified.")
        link_chat(chat_id, form.party_id, user, method=f"admin; verified by: {form.verified[:80]}")
    return {"ok": True}


@router.get("/admin/procedures")
def admin_procedures(request:Request):
    signed_in(request, "admin")
    from ..rag.chunker import register
    meta = {}
    path = get_settings().data_dir / "index" / "meta.json"
    if path.exists():
        meta = json.loads(path.read_text())
    return {"register": register(get_settings().company_dir), "uploaded": db.rows("SELECT * FROM procedure_files ORDER BY id DESC"),
            "index": {"method": meta.get("method"), "chunks": meta.get("chunks"), "built_at": meta.get("built_at")}}


@router.post("/admin/procedures")
async def admin_procedures_post(request:Request):
    """
    A new procedure version:
    1. check the code, size and that it is a plain PDF
    2. save it, mark the earlier version of the same code as superseded
    3. rebuild the search index so only current versions are searched
    """
    user = signed_in(request, "admin")
    form = await request.form()
    upload = form.get("file")
    code = str(form.get("doc_code", "")).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}(-[A-Z]{3})?-\d{2}", code):
        raise HTTPException(400, "The document code looks wrong (it should look like SOP-IMP-04).")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(400, "Choose a PDF file.")
    data = await upload.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(400, "The file is larger than 10 MB.")
    if not data.startswith(b"%PDF-") or b"/JavaScript" in data or b"/Launch" in data:
        raise HTTPException(400, "Only plain PDF files are accepted.")
    version = int(form.get("version") or 1)
    name = f"{code}_v{version}_uploaded.pdf"
    dest = get_settings().data_dir / "procedures"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / name).write_bytes(data)
    conn = db.get_conn()
    conn.execute("UPDATE procedure_files SET status='Superseded' WHERE doc_code=?", (code,))
    conn.execute("INSERT INTO procedure_files(doc_code,version,title,file,status,effective_date,uploaded_by,uploaded_at,sha256) VALUES(?,?,?,?,?,?,?,?,?)",
                 (code, version, str(form.get("title", code))[:120], name, "Current", str(form.get("effective_date", ""))[:10], user["id"],
                  db.now_iso(), hashlib.sha256(data).hexdigest()))
    db.audit("procedure_uploaded", code, f"v{version} {name}", user)
    from ..rag.index import build_index
    build_index()
    return {"ok": True, "file": name}


app.include_router(router)


@app.get("/{path:path}", include_in_schema=False)
def screens(path:str):
    """
    The built Nuxt screens:
    1. a file that exists (scripts, styles, icons) is sent as it is
    2. any other address gets index.html, and the Nuxt router shows the right page
    """
    if path.startswith("api/"):
        raise HTTPException(404, "Not found.")
    index = SCREENS_DIR / "index.html"
    if not index.exists():
        return JSONResponse({"detail": "The staff screens are not built yet. Run: cd web, npm install, npm run generate"}, status_code=503)
    file = (SCREENS_DIR / path).resolve()
    if path and file.is_file() and SCREENS_DIR.resolve() in file.parents:
        return FileResponse(file)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def serve():
    import uvicorn
    settings = get_settings()
    if not settings.session_secret or not settings.vault_key:
        raise SystemExit("Run `python -m fha.cli init` first to create SESSION_SECRET and VAULT_KEY in .env")
    if not (SCREENS_DIR / "index.html").exists():
        print("Staff screens not built yet: run  cd web  then  npm install  and  npm run generate", flush=True)
    print(f"Freight Hold Assistant on http://{settings.host}:{settings.port}  ("
          f"Telegram: {settings.telegram_api_base}, model: {settings.llm_model if settings.llm_enabled else 'offline templates'})", flush=True)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")
