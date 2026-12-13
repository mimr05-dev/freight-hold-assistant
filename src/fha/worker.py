"""
This is the background work: Telegram polling, the job queue (process tickets, send replies) and reminder e-mails.

1. poller   : reads new Telegram updates, stores each update id once, notices when the simulator restarts
2. workers  : claim a job with a lease inside a write transaction, so two workers never take the same job,
              and a job whose worker died is picked up again when its lease runs out
3. failures : retried with backoff; a ticket that keeps failing is handed to a person instead of being lost
4. reminders: checks waiting drafts every minute
"""
import hashlib
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

from . import db
from .config import get_settings

#CONSTANT CONFIG
LEASE_SECONDS = 300
_stop = threading.Event()


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def claim():
    conn = db.get_conn()
    now = _now().isoformat()
    with db.tx(conn):
        r = conn.execute(
            "SELECT * FROM queue WHERE (status='queued' AND available_at<=?) OR (status='running' AND leased_until<?) "
            "ORDER BY id LIMIT 1", (now, now)).fetchone()
        if not r:
            return None
        conn.execute("UPDATE queue SET status='running', leased_until=?, attempts=attempts+1 WHERE id=?",
                     ((_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(), r["id"]))
        return dict(r) | {"attempts": r["attempts"] + 1}


def finish(job_id:int):
    db.get_conn().execute("UPDATE queue SET status='done', leased_until=NULL WHERE id=?", (job_id,))


def fail(job:dict, err:str):
    settings = get_settings()
    conn = db.get_conn()
    if job["attempts"] >= settings.job_max_attempts:
        conn.execute("UPDATE queue SET status='failed', last_error=? WHERE id=?", (err[:400], job["id"]))
        if job["kind"] == "process_ticket":
            from .agent.agent import MANUAL
            conn.execute("UPDATE tickets SET status=?, manual_reason=?, updated_at=? WHERE id=? AND status='New'",
                         (MANUAL, "Automatic processing failed repeatedly; please reply manually.", db.now_iso(), int(job["ref"])))
        return
    delay = min(300, 5 * (2 ** job["attempts"]))
    conn.execute("UPDATE queue SET status='queued', last_error=?, available_at=? WHERE id=?",
                 (err[:400], (_now() + timedelta(seconds=delay)).isoformat(), job["id"]))


def run_one():
    job = claim()
    if not job:
        return False
    try:
        if job["kind"] == "process_ticket":
            from .agent.agent import process_ticket
            process_ticket(int(job["ref"]))
        elif job["kind"] == "send_outbox":
            from .agent.workflow import send_outbox
            send_outbox(int(job["ref"]))
        finish(job["id"])
    except Exception as err:
        fail(job, f"{type(err).__name__}: {err}")
        print("[worker] job failed:", job["kind"], job["ref"], type(err).__name__, err, flush=True)
        traceback.print_exc()
    return True


def drain(max_jobs:int = 1000):
    """Runs queued jobs until the queue is empty (used by tests and the evaluation)."""
    n = 0
    while n < max_jobs and run_one():
        n += 1
    return n


def worker_loop(i:int):
    while not _stop.is_set():
        try:
            if not run_one():
                _stop.wait(0.5)
        except Exception as err:
            print(f"[worker {i}] {type(err).__name__}: {err}", flush=True)
            _stop.wait(2)


def fingerprint(update:dict):
    """A short hash that tells two messages apart even when they have the same update id (no text is stored)"""
    msg = update.get("message") or {}
    parts = [str((msg.get("chat") or {}).get("id")), str(msg.get("message_id")), str(msg.get("date")), msg.get("text") or ""]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def remember_update(update:dict):
    """Stores the update id and its fingerprint, also for updates that are not text messages"""
    msg = update.get("message") or {}
    conn = db.get_conn()
    conn.execute("INSERT OR IGNORE INTO telegram_updates(update_id,chat_id,message_id,received_at) VALUES(?,?,?,?)",
                 (update["update_id"], str((msg.get("chat") or {}).get("id")), msg.get("message_id"), db.now_iso()))
    conn.execute("UPDATE telegram_updates SET fingerprint=? WHERE update_id=? AND fingerprint IS NULL",
                 (fingerprint(update), update["update_id"]))


def is_new_message(update:dict):
    """True when this update id was never stored, or was stored for a different message"""
    row = db.one("SELECT chat_id, message_id, fingerprint FROM telegram_updates WHERE update_id=?", (update["update_id"],))
    if row is None:
        return True
    if row["fingerprint"]:
        return row["fingerprint"] != fingerprint(update)
    msg = update.get("message") or {}
    return (row["chat_id"], row["message_id"]) != (str((msg.get("chat") or {}).get("id")), msg.get("message_id"))


def check_counter_reset(bot, offset):
    """Returns the offset to use. Moves it back only when the bot server started its update ids again (the simulator
    does this after a restart; Telegram never does).

    A restart is recognised by a listed update whose id is below the saved offset but which is not the message stored
    under that id. Old messages that the server still lists match what was stored, so nothing is stored twice.
    """
    if offset is None:
        return None
    fresh = []
    for u in bot.get_updates(None, timeout=0):
        if u["update_id"] < int(offset) and is_new_message(u):
            fresh.append(u["update_id"])
    if not fresh:
        return offset
    lowest = min(fresh)
    conn = db.get_conn()
    with db.tx(conn):
        db.kv_set("telegram_offset", lowest)
        # ids from before the restart would wrongly look like duplicates
        conn.execute("DELETE FROM telegram_updates WHERE update_id >= ?", (lowest,))
    db.audit("telegram_counter_reset", "telegram", f"update ids restarted at {lowest}, saved offset was {offset}")
    print(f"[telegram] update ids restarted at {lowest} (saved offset {offset})", flush=True)
    return lowest


def poller_loop():
    """Long-polls getUpdates. The offset is saved after the updates are stored, and each update_id is stored once."""
    from .agent.agent import create_ticket
    from .telegram.client import Bot, TelegramError
    settings = get_settings()
    bot = Bot()
    try:
        bot.delete_webhook()
        print(f"[telegram] polling {settings.telegram_api_base} as {bot.get_me().get('username')}", flush=True)
    except TelegramError as err:
        print(f"[telegram] not reachable yet: {err}", flush=True)
    backoff = 1
    while not _stop.is_set():
        try:
            offset = check_counter_reset(bot, db.kv_get("telegram_offset"))
            updates = bot.get_updates(offset, timeout=10)
            for update in updates:
                msg = update.get("message") or {}
                text = msg.get("text")
                chat = (msg.get("chat") or {}).get("id")
                if text and chat is not None:
                    create_ticket(str(chat), text, update["update_id"], msg.get("message_id"))
                remember_update(update)
                db.kv_set("telegram_offset", update["update_id"] + 1)
            backoff = 1
            if not updates:
                _stop.wait(settings.telegram_poll_seconds)
        except TelegramError as err:
            print(f"[telegram] {err}; retrying in {backoff}s", flush=True)
            _stop.wait(backoff)
            backoff = min(60, backoff * 2)
        except Exception as err:
            print(f"[telegram] {type(err).__name__}: {err}", flush=True)
            _stop.wait(5)


def reminder_loop():
    from .notify.reminders import check_reminders
    from .notify.retention import purge
    settings = get_settings()
    last_purge = 0.0
    while not _stop.is_set():
        try:
            check_reminders()
            if time.time() - last_purge > 86400:
                purge()
                last_purge = time.time()
        except Exception as err:
            print(f"[reminders] {type(err).__name__}: {err}", flush=True)
        _stop.wait(settings.reminder_check_seconds)


def start_background():
    settings = get_settings()
    threads = [threading.Thread(target=worker_loop, args=(i,), daemon=True, name=f"worker-{i}") for i in range(settings.worker_threads)]
    threads.append(threading.Thread(target=reminder_loop, daemon=True, name="reminders"))
    if settings.telegram_enabled:
        threads.append(threading.Thread(target=poller_loop, daemon=True, name="telegram"))
    # Jobs that were running when the app stopped are released for another try.
    db.get_conn().execute("UPDATE queue SET status='queued' WHERE status='running'")
    for thread in threads:
        thread.start()
    return threads


def stop_background():
    _stop.set()
