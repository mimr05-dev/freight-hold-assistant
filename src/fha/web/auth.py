"""
This is staff sign-in: passwords, sessions, CSRF and role checks. Every check runs on the server for every request.
"""
import csv
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from .. import db
from ..config import get_settings

#CONSTANT CONFIG
ROLES = ("ops", "supervisor", "admin")
COOKIE = "fha_session"
MAX_FAILED = 5
LOCK_MINUTES = 15


def hash_password(pw:str, salt:bytes | None = None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw:str, stored:str):
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(pw, bytes.fromhex(salt)), stored)


def create_user(username:str, role:str, display_name:str, email:str, password:str):
    if role not in ROLES:
        raise ValueError("unknown role")
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    cur = db.get_conn().execute(
        "INSERT INTO users(username,display_name,email,role,password_hash,created_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(username) DO UPDATE SET role=excluded.role, display_name=excluded.display_name, email=excluded.email, "
        "password_hash=excluded.password_hash, active=1",
        (username, display_name, email, role, hash_password(password), db.now_iso()))
    db.audit("user_created", f"user:{username}", role)
    return cur.lastrowid


def login(username:str, password:str, ip:str):
    user = db.one("SELECT * FROM users WHERE username=? AND active=1", (username,))
    now = datetime.now(timezone.utc)
    if user and user["locked_until"] and user["locked_until"] > now.isoformat():
        db.audit("login_locked", f"user:{username}", "", ip=ip)
        return None
    if not user or not verify_password(password, user["password_hash"]):
        if user:
            n = (user["failed_logins"] or 0) + 1
            lock = (now + timedelta(minutes=LOCK_MINUTES)).isoformat() if n >= MAX_FAILED else None
            db.get_conn().execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?", (0 if lock else n, lock, user["id"]))
        db.audit("login_failed", f"user:{username}", "", ip=ip)
        return None
    db.get_conn().execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (user["id"],))
    sid = secrets.token_urlsafe(32)
    exp = (now + timedelta(minutes=get_settings().session_minutes)).isoformat()
    db.get_conn().execute("INSERT INTO sessions(sid,user_id,csrf,created_at,expires_at) VALUES(?,?,?,?,?)",
                          (sid, user["id"], secrets.token_urlsafe(24), db.now_iso(), exp))
    db.audit("login", f"user:{username}", "", user, ip)
    return {"sid": sid, "user": user}


def logout(sid:str):
    db.get_conn().execute("DELETE FROM sessions WHERE sid=?", (sid,))


def current_user(request:Request):
    return session_user(request.cookies.get(COOKIE, ""))


def session_user(sid:str):
    """The active user behind a session id, with the session's CSRF token, or None when the session is unknown or expired"""
    if not sid:
        return None
    session = db.one("SELECT s.csrf, s.expires_at, u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.sid=? AND u.active=1", (sid,))
    if not session or session["expires_at"] < datetime.now(timezone.utc).isoformat():
        return None
    session.pop("password_hash", None)
    return session


def require(request:Request, *roles:str):
    """Raises 401 if not signed in and 403 if the role is not allowed. Used by every protected route."""
    u = current_user(request)
    if not u:
        raise HTTPException(status_code=401, detail="sign in required")
    if roles and u["role"] not in roles:
        db.audit("forbidden", request.url.path, f"role {u['role']}", u, request.client.host if request.client else "")
        raise HTTPException(status_code=403, detail="your role may not do this")
    return u


def check_csrf_header(request:Request, user:dict):
    """Every POST from the screens carries the session's CSRF token in the X-CSRF-Token header"""
    token = request.headers.get("x-csrf-token", "")
    if not token or not hmac.compare_digest(token, user["csrf"]):
        raise HTTPException(status_code=403, detail="The page's security token is out of date. Reload the page.")


def seed_demo():
    """Demo staff (one per role, plus a second ops user) and the simulator's chat links. Passwords printed once."""
    settings = get_settings()
    users = [("ops1", "ops", "Ops Executive One", "ops1@selatbestari.example"),
             ("ops2", "ops", "Ops Executive Two", "ops2@selatbestari.example"),
             ("super1", "supervisor", "Operations Supervisor", "supervisor@selatbestari.example"),
             ("admin1", "admin", "System Admin", "admin@selatbestari.example")]
    for u, role, name, mail in users:
        pw = f"{u}-Demo-2026!"
        create_user(u, role, name, mail, pw)
        print(f"  {u:7s} {role:10s} password: {pw}")
    path = settings.company_dir / "telegram_contacts.csv"
    from ..agent.identity import link_chat
    n = 0
    with path.open(encoding="utf-8") as file:
        for r in csv.DictReader(file):
            link_chat(r["chat_id"], r["party_id"], None, method="seed from telegram_contacts.csv (admin-verified list)")
            n += 1
    print(f"  linked {n} Telegram chats to their customers (admin can change them on the Admin > Telegram chats page)")
