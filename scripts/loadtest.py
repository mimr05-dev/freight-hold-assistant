"""
This is the load test. It sends many customer messages through the Telegram simulator at once, then checks that
every message became exactly one ticket, that every ticket was processed, and how long it took.
One chat floods on purpose to show the per-chat rate limit.
Run it while python -m fha.cli serve is running:  python -m fha.cli loadtest --messages 60
"""
import json
import random
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

#CONSTANT CONFIG
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

MESSAGES = ["Why is {job} held?", "Kenapa {job} masih tahan?", "Status of {job} please", "Caj demurrage untuk {job} kenapa tinggi?",
            "What documents do you need for {job}?", "Any update on {job}?"]


def main(n:int = 60):
    from fha import db
    from fha.config import get_settings
    settings = get_settings()
    owners = {}
    for r in db.rows("SELECT j.job_no, c.chat_id FROM jobs j JOIN chat_links c ON c.party_id=j.party_id AND c.active=1"):
        owners.setdefault(r["chat_id"], []).append(r["job_no"])
    if not owners:
        raise SystemExit("No linked chats. Run `python -m fha.cli seed-demo` first.")
    chats = sorted(owners)
    lines = []
    for i in range(n - 10):
        chat = random.Random(i).choice(chats)
        job = random.Random(i + 7).choice(owners[chat])
        lines.append(f"{chat} | {random.Random(i).choice(MESSAGES).format(job=job)} (load {i})")
    flood = chats[0]
    lines += [f"{flood} | Any update on {owners[flood][0]}? (flood {i})" for i in range(10)]
    before = db.one("SELECT COALESCE(MAX(id),0) m FROM tickets")["m"]
    t0 = time.time()
    data = urllib.parse.urlencode({"lines": "\n".join(lines)}).encode()
    base = settings.telegram_api_base.rstrip("/")
    urllib.request.urlopen(urllib.request.Request(base + "/bulk", data=data, method="POST"), timeout=30).read()
    print(f"sent {len(lines)} messages to the simulator in {time.time() - t0:.1f}s; waiting for processing...")
    deadline = time.time() + 300
    while time.time() < deadline:
        r = db.one("SELECT COUNT(*) n, SUM(status='New') pending FROM tickets WHERE id>? AND (message_masked LIKE '%(load %' OR message_masked LIKE '%(flood %')", (before,))
        if r["n"] >= len(lines) and not r["pending"]:
            break
        time.sleep(1)
    elapsed = time.time() - t0
    rows = db.rows("SELECT id, chat_id, status, message_masked, created_at, updated_at, manual_reason FROM tickets WHERE id>? "
                   "AND (message_masked LIKE '%(load %' OR message_masked LIKE '%(flood %')", (before,))
    texts = [row["message_masked"] for row in rows]
    dup = len(texts) - len(set(texts))
    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    flooded = [row for row in rows if "(flood" in row["message_masked"] and "Too many messages" in (row["manual_reason"] or "")]
    dup_updates = db.one("SELECT COUNT(*) - COUNT(DISTINCT update_id) d FROM telegram_updates")["d"]
    result = {"messages_sent": len(lines), "tickets_created": len(rows), "lost": len(lines) - len(set(texts)), "duplicates": dup,
              "duplicate_update_ids": dup_updates, "still_unprocessed": by_status.get("New", 0), "by_status": by_status,
              "rate_limited_from_flooding_chat": len(flooded), "seconds_total": round(elapsed, 1),
              "messages_per_second": round(len(rows) / elapsed, 2) if elapsed else None}
    print(json.dumps(result, indent=2))
    (settings.data_dir / "loadtest_result.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
