r"""
This removes test tickets from a given ticket number onwards, for the duplicates left by a polling fault.
Usage:  python scripts\remove_tickets_from.py FIRST_TICKET_NUMBER
Run it while the app is stopped.

1. remove the tickets and their drafts, approvals, outbox rows, queue jobs and reminder log rows
2. keep the list of Telegram update ids already seen, so the same messages are not stored again
3. set the saved offset to the latest seen update id, so the poller continues after it
4. write one audit log entry
"""
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

#CONSTANT CONFIG
DB_FILE = Path(__file__).resolve().parent.parent / "data" / "app.sqlite"


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        print("usage: python scripts\\remove_tickets_from.py <first ticket number>")
        return
    first = int(sys.argv[1])
    conn = sqlite3.connect(DB_FILE)

    # step 1 : remove the tickets and everything that belongs to them
    ids = [row[0] for row in conn.execute("SELECT id FROM tickets WHERE id >= ?", (first,))]
    outbox_ids = [row[0] for row in conn.execute("SELECT id FROM outbox WHERE ticket_id >= ?", (first,))]
    for outbox_id in outbox_ids:
        conn.execute("DELETE FROM queue WHERE kind = 'send_outbox' AND ref = ?", (str(outbox_id),))
    for ticket_id in ids:
        conn.execute("DELETE FROM queue WHERE kind = 'process_ticket' AND ref = ?", (str(ticket_id),))
    for table in ("drafts", "approvals", "outbox", "email_log"):
        conn.execute(f"DELETE FROM {table} WHERE ticket_id >= ?", (first,))
    conn.execute("DELETE FROM tickets WHERE id >= ?", (first,))

    # step 2 : keep the seen update ids, only drop the link to the removed tickets
    conn.execute("UPDATE telegram_updates SET ticket_id = NULL WHERE ticket_id >= ?", (first,))

    # step 3 : continue after the latest update id
    last_id = conn.execute("SELECT MAX(update_id) FROM telegram_updates").fetchone()[0]
    if last_id is not None:
        conn.execute("INSERT INTO kv(key, value) VALUES('telegram_offset', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(last_id + 1),))

    # step 4 : record what was removed
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    conn.execute("INSERT INTO audit_log(at, user_id, username, action, target, detail, ip) VALUES(?, NULL, 'system', ?, ?, ?, '')",
                 (now, "tickets_removed", f"tickets >= {first}", f"{len(ids)} test tickets removed by script"))
    conn.commit()
    conn.close()
    print(f"removed {len(ids)} tickets from #{first} onwards; next update id {None if last_id is None else last_id + 1}")


if __name__ == "__main__":
    main()
