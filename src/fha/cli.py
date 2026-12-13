"""
This is the command line: python -m fha.cli <command>

init                 create .env secrets (session secret, vault key) if missing
ingest               read exports and company files, mask, link, store evidence (runs OCR once)
index                build the masked search index over procedures and closed cases
create-user          add a staff user:   create-user USERNAME ROLE "Display name" email
seed-demo            create demo users (one per role) and link the simulator's Telegram chats
link-chat            link a Telegram chat to a customer:   link-chat CHAT_ID PARTY_ID
serve                start the web app, Telegram poller, workers and reminder scheduler
analyze              print the analysis of one shipment:   analyze JOB_NUMBER
ask                  ask the procedures and cases search:  ask "QUESTION"
leaktest             scan prompts, logs, index and outputs for personal data
remask               mask the stored text again with every name and phone the vault knows now
eval                 run the evaluation sets and write docs/evaluation_results.md
loadtest             send many simulator messages at once and check none is lost or answered twice
purge                apply the retention rules now
export-log           copy the latest model trace to logs/ after a leak test (the masked run log for the repository)
"""
import argparse
import json
import re
import secrets
import sys
from pathlib import Path

from .config import ROOT, get_settings, reset_settings


def cmd_init(_):
    env = ROOT / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else (ROOT / ".env.example").read_text(encoding="utf-8")
    from .privacy.vault import new_key
    changes = {"SESSION_SECRET": secrets.token_urlsafe(48), "VAULT_KEY": new_key()}
    lines = text.splitlines()
    for key, value in changes.items():
        found = False
        for i, line in enumerate(lines):
            if line.startswith(key + "="):
                found = True
                if line.strip() == key + "=":
                    lines[i] = f"{key}={value}"
        if not found:
            lines.append(f"{key}={value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote secrets to {env} (keep this file private; it is in .gitignore)")


def cmd_ingest(args):
    from .ingest.run import run
    print(json.dumps(run(workers=args.workers, redact_images=not args.no_images), indent=2))


def cmd_index(_):
    from .rag.index import build_index
    print(json.dumps(build_index(), indent=2))


def cmd_create_user(args):
    from .web.auth import create_user
    pw = args.password or secrets.token_urlsafe(10)
    create_user(args.username, args.role, args.display_name, args.email, pw)
    print(f"created {args.username} ({args.role}) password: {pw}")


def cmd_seed_demo(_):
    from .web.auth import seed_demo
    seed_demo()


def cmd_link_chat(args):
    from .agent.identity import link_chat
    link_chat(args.chat_id, args.party_id, user=None, method="cli")
    print(f"linked chat {args.chat_id} to {args.party_id}")


def cmd_serve(_):
    from .web.app import serve
    serve()


def cmd_analyze(args):
    from .shipment.analyze import analyze
    print(json.dumps(analyze(args.ref), indent=2, default=str))


def cmd_ask(args):
    from .rag.search import answer_question
    print(json.dumps(answer_question(args.question), indent=2, default=str))


def cmd_remask(_):
    from . import db
    from .ingest.run import remask_stored, reset_and_reload
    # a pass can learn new names from their context, so repeat until nothing changes
    passes = []
    for attempt in range(4):
        changed = remask_stored(db.get_conn(), reset_and_reload())
        passes.append(changed)
        if changed == 0:
            break
    print(json.dumps({"rows_masked_again": sum(passes), "passes": passes}, indent=2))


def cmd_leaktest(_):
    from .privacy.leaktest import run_leaktest
    r = run_leaktest()
    print(json.dumps(r["summary"], indent=2))
    sys.exit(0 if r["summary"]["leaks"] == 0 else 1)


def cmd_eval(args):
    sys.path.insert(0, str(ROOT))
    from eval.run_eval import main
    main(args.set)


def cmd_loadtest(args):
    sys.path.insert(0, str(ROOT))
    from scripts.loadtest import main
    main(args.messages)


def cmd_export_log(args):
    """Copies the latest model trace lines to logs/masked_run_log.jsonl, but only if the leak test finds nothing in them."""
    from .privacy.leaktest import run_leaktest
    settings = get_settings()
    src = Path(settings.log_dir) / "llm_trace.jsonl"
    if not src.exists():
        sys.exit("No trace yet. Run the app or `eval` with the model first.")
    lines = src.read_text(encoding="utf-8").splitlines()[-args.lines:]
    # trace ids are random hex and can look like an identity number, so they are not scanned
    scanned = re.sub(r'"trace_id":\s*"[^"]*"', '"trace_id": ""', "\n".join(lines))
    r = run_leaktest(write_report=True, extra_targets=[("export", scanned)])
    if r["summary"]["leaks"]:
        for f in r["findings"][:20]:
            print(f"  leak: {f['kind']} in {f['where']}")
        sys.exit(f"Leak test found {r['summary']['leaks']} item(s); nothing exported. See data/leak_test_report.md")
    out = ROOT / "logs" / "masked_run_log.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"exported {len(lines)} leak-tested lines to {out}")


def cmd_purge(_):
    from .notify.retention import purge
    print(json.dumps(purge(), indent=2))


def main(argv=None):
    p = argparse.ArgumentParser(prog="fha")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(f=cmd_init)
    settings = sub.add_parser("ingest")
    settings.add_argument("--workers", type=int, default=None)
    settings.add_argument("--no-images", action="store_true")
    settings.set_defaults(f=cmd_ingest)
    sub.add_parser("index").set_defaults(f=cmd_index)
    settings = sub.add_parser("create-user")
    settings.add_argument("username")
    settings.add_argument("role", choices=["ops", "supervisor", "admin"])
    settings.add_argument("display_name")
    settings.add_argument("email")
    settings.add_argument("--password")
    settings.set_defaults(f=cmd_create_user)
    sub.add_parser("seed-demo").set_defaults(f=cmd_seed_demo)
    settings = sub.add_parser("link-chat")
    settings.add_argument("chat_id")
    settings.add_argument("party_id")
    settings.set_defaults(f=cmd_link_chat)
    sub.add_parser("serve").set_defaults(f=cmd_serve)
    settings = sub.add_parser("analyze")
    settings.add_argument("ref")
    settings.set_defaults(f=cmd_analyze)
    settings = sub.add_parser("ask")
    settings.add_argument("question")
    settings.set_defaults(f=cmd_ask)
    sub.add_parser("remask").set_defaults(f=cmd_remask)
    sub.add_parser("leaktest").set_defaults(f=cmd_leaktest)
    settings = sub.add_parser("eval")
    settings.add_argument("--set", default="all", choices=["dev", "holdout", "all"])
    settings.set_defaults(f=cmd_eval)
    settings = sub.add_parser("loadtest")
    settings.add_argument("--messages", type=int, default=60)
    settings.set_defaults(f=cmd_loadtest)
    sub.add_parser("purge").set_defaults(f=cmd_purge)
    settings = sub.add_parser("export-log")
    settings.add_argument("--lines", type=int, default=200)
    settings.set_defaults(f=cmd_export_log)
    args = p.parse_args(argv)
    reset_settings()
    args.f(args)


if __name__ == "__main__":
    main()
