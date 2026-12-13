"""Clears the saved Telegram message counter after the simulator restarts.

The simulator starts its update ids again from 1001 when Docker restarts,
while the app still asks for updates after the last id it saw.

Steps:
1. remove the saved offset
2. remove the list of update ids already seen
Tickets, drafts and the approval history are not touched.
Run it while the app is stopped.
"""
import sqlite3
from pathlib import Path

#CONSTANT CONFIG
DB_FILE = Path(__file__).resolve().parent.parent / "data" / "app.sqlite"


def main():
    conn = sqlite3.connect(DB_FILE)

    # step 1 : remove the saved offset
    conn.execute("DELETE FROM kv WHERE key = ?", ("telegram_offset",))

    # step 2 : remove the update ids already seen
    removed = conn.execute("DELETE FROM telegram_updates").rowcount

    conn.commit()
    conn.close()
    print(f"reset done: offset cleared, {removed} seen update ids removed")


if __name__ == "__main__":
    main()
