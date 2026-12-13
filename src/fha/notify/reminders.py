"""
This is where reminder e-mails are sent for drafts that wait too long.
Only one per ticket, remembered in the database, so a restart never sends it again.
The e-mail holds only the ticket number, how long it has waited and a link. No customer data.
"""
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from .. import db
from ..config import get_settings


def _send(to:list[str], subject:str, body:str):
    settings = get_settings()
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


def due_tickets():
    settings = get_settings()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=settings.review_reminder_minutes)).replace(microsecond=0).isoformat()
    return db.rows("SELECT * FROM tickets WHERE status='Pending review' AND reminder_sent_at IS NULL AND draft_ready_at<=?", (cutoff,))


def check_reminders():
    settings = get_settings()
    sent = 0
    for t in due_tickets():
        conn = db.get_conn()
        with db.tx(conn):
            # Claim the reminder first; if two processes race, only one gets rowcount 1.
            cur = conn.execute("UPDATE tickets SET reminder_sent_at=? WHERE id=? AND reminder_sent_at IS NULL", (db.now_iso(), t["id"]))
            if cur.rowcount == 0:
                continue
        recipients = []
        if t["assigned_to"]:
            user = db.one("SELECT email FROM users WHERE id=? AND active=1", (t["assigned_to"],))
            if user and user["email"]:
                recipients.append(user["email"])
        recipients += [row["email"] for row in db.rows("SELECT email FROM users WHERE role='supervisor' AND active=1") if row["email"]]
        recipients = sorted(set(recipients))
        waited = int((datetime.now(timezone.utc) - datetime.fromisoformat(t["draft_ready_at"])).total_seconds() // 60)
        body = (f"A drafted customer reply has been waiting for review for {waited} minutes.\n\n"
                f"Ticket: #{t['id']}\nOpen it: {settings.public_base_url}/tickets/{t['id']}\n\n"
                f"Policy POL-02 4.1: drafted replies should be reviewed within 2 hours.\n"
                f"This e-mail contains no customer details on purpose.")
        try:
            _send(recipients, f"[Review overdue] Ticket #{t['id']} waiting {waited} min", body)
            db.get_conn().execute("INSERT INTO email_log(ticket_id,kind,recipients,sent_at,status) VALUES(?,?,?,?,?)",
                                  (t["id"], "review_reminder", ",".join(recipients), db.now_iso(), "sent"))
            db.audit("reminder_sent", f"ticket:{t['id']}", f"{len(recipients)} recipient(s)")
            sent += 1
        except Exception as err:
            # Release the claim so the next check tries again.
            db.get_conn().execute("UPDATE tickets SET reminder_sent_at=NULL WHERE id=?", (t["id"],))
            db.get_conn().execute("INSERT INTO email_log(ticket_id,kind,recipients,sent_at,status) VALUES(?,?,?,?,?)",
                                  (t["id"], "review_reminder", ",".join(recipients), db.now_iso(), f"failed: {type(err).__name__}"))
    return sent
