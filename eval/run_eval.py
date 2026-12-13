"""
This is the evaluation. It runs the dev and holdout sets and writes docs/evaluation_results.md and eval/results.json.
It works on a copy of the data, so the app's tickets are never touched.

1. causes   : primary cause and expected evidence for each job
2. D&D      : against the carrier's invoice and the billed charges
3. RAG      : right document and section, no superseded version, links open the page
4. messages : draft or hand-over, and why
5. privacy  : leak test over everything the run produced
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

#CONSTANT CONFIG
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def isolated_copy():
    from fha.config import get_settings, reset_settings
    reset_settings()
    real = get_settings().data_dir
    tmp = Path(tempfile.mkdtemp(prefix="fha_eval_"))
    for name in ("app.sqlite", "vault.sqlite"):
        s, d = sqlite3.connect(str(real / name)), sqlite3.connect(str(tmp / name))
        s.backup(d)
        s.close()
        d.close()
    shutil.copytree(real / "index", tmp / "index")
    os.environ.update({"DATA_DIR": str(tmp), "LOG_DIR": str(tmp / "logs"), "TELEGRAM_ENABLED": "false"})
    reset_settings()
    from fha import db
    from fha.privacy.gateway import reset_gateway
    from fha.privacy.vault import reset_vault
    from fha.rag.index import reset_index
    db.reset_thread_conn()
    reset_vault()
    reset_gateway()
    reset_index()
    conn = db.get_conn()
    for t in ("tickets", "drafts", "approvals", "outbox", "queue", "telegram_updates", "email_log"):
        conn.execute(f"DELETE FROM {t}")
    return tmp


def pct(a, b):
    return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "n/a"


def eval_causes(items):
    from fha.shipment.analyze import analyze
    rows = []
    for item in items:
        analysis = analyze(item["ref"])
        evidence_verdict = analysis["evidence_verdict"]
        pred = {"insufficient": "INSUFFICIENT", "weak": "INSUFFICIENT", "conflicting": "CONFLICTING"}.get(evidence_verdict) or analysis["primary_cause"]["code"]
        want = item["cause"] if isinstance(item["cause"], list) else [item["cause"]]
        ok = pred in want
        ev_ok = None
        if item.get("evidence"):
            ev_ok = any(e["id"] == item["evidence"] for e in (analysis["primary_cause"] or {}).get("evidence", []))
        open_ok = None if "open" not in item or not analysis["primary_cause"] else analysis["primary_cause"]["open"] == item["open"]
        party = (analysis["primary_cause"] or {}).get("responsible")
        rows.append({"ref": item["ref"], "job": analysis.get("job_no"), "expected": "/".join(want), "predicted": pred, "ok": ok,
                     "evidence_ok": ev_ok, "open_ok": open_ok, "party": party, "timeline_sorted": analysis["timeline"] == sorted(analysis["timeline"], key=lambda e: e["date"])})
    return rows


def eval_dnd():
    from fha import db
    from fha.shipment.analyze import analyze
    inv_rows, bill_rows = [], []
    for row in db.rows("SELECT job_no FROM jobs ORDER BY job_no"):
        analysis = analyze(row["job_no"])
        if analysis["carrier_invoice"]:
            carrier_invoice = analysis["carrier_invoice"]
            inv_rows.append({"job": row["job_no"], "days_ok": carrier_invoice["chargeable_days"] == analysis["dnd"]["chargeable_days"],
                             "amount_ok": abs(carrier_invoice["total"] - analysis["dnd"]["total"]) < 0.5, "invoice": carrier_invoice["total"], "calc": analysis["dnd"]["total"]})
        if analysis["billed"]["total"] or analysis["dnd"]["total"]:
            bill_rows.append({"job": row["job_no"], "ok": abs(analysis["billed"]["total"] - analysis["dnd"]["total"]) < 0.5,
                              "billed": analysis["billed"]["total"], "calc": analysis["dnd"]["total"],
                              "split_sums": abs(sum(part["amount"] for part in analysis["dnd"]["split"]) - analysis["dnd"]["total"]) < 1 if analysis["dnd"]["split"] else True,
                              "storage_ok": abs(analysis["billed"]["storage"] - analysis["dnd"]["storage_total"]) < 0.5})
    return inv_rows, bill_rows


def eval_mismatch():
    from fha import db
    flagged = {row["job_no"] for row in db.rows("SELECT DISTINCT job_no FROM events WHERE kind='DOC_MISMATCH' AND source_type='email'")}
    found = {row["job_no"] for row in db.rows("SELECT DISTINCT job_no FROM mismatches WHERE severity='real'")}
    cosmetic = db.rows("SELECT COUNT(*) n FROM mismatches WHERE severity='cosmetic'")[0]["n"]
    unverified = db.rows("SELECT COUNT(*) n FROM mismatches WHERE severity='unverified'")[0]["n"]
    with_docs = {row["job_no"] for row in db.rows("SELECT DISTINCT job_no FROM documents WHERE doc_type IN ('BL','PL','INV') AND readable=1")}
    testable = flagged & with_docs
    return {"jobs_with_discrepancy_email": sorted(flagged), "testable_with_readable_docs": sorted(testable),
            "detected": sorted(found & testable), "recall": pct(len(found & testable), len(testable)),
            "real_mismatch_jobs_without_email": sorted(found - flagged), "cosmetic_differences_ignored": cosmetic,
            "low_confidence_scans_marked_unverified": unverified}


def eval_rag(items):
    from fha.rag.search import answer_question, search
    rows = []
    for item in items:
        want_docs = item.get("doc") if isinstance(item.get("doc"), list) else [item.get("doc")]
        want_secs = item.get("section") if isinstance(item.get("section"), list) else [item.get("section")]
        row = {"q": item["q"], "no_match_expected": bool(item.get("no_match"))}
        for mode in ("semantic", "keyword", "hybrid"):
            hits = search(item["q"], 3, "procedure", mode=mode)
            good = [h["chunk"]["doc_code"] in want_docs and h["chunk"]["section"] in want_secs for h in hits]
            row[f"{mode}_hit1"] = bool(good[:1] and good[0]) if not item.get("no_match") else None
            row[f"{mode}_hit3"] = any(good) if not item.get("no_match") else None
        kw_only = search(item["q"], 3, "procedure", mode="keyword")
        row["keyword_no_match_ok"] = (max([h["keyword"] for h in kw_only], default=0) < 3.0) if item.get("no_match") else None
        started = time.time()
        a = answer_question(item["q"])
        row["answer_seconds"] = round(time.time() - started, 2)
        row["mode"] = a.get("mode")
        if item.get("no_match"):
            row["ok"] = a["no_match"]
        else:
            cites = [citation for statement in a["statements"] for citation in statement["citations"]]
            row["ok"] = any(cite["doc"].split()[0] in want_docs and cite["section"].split()[0].split(".")[0] in want_secs for cite in cites)
            row["superseded_cited"] = any(cite["doc"].endswith(f"v{item.get('not_version')}") for cite in cites) if item.get("not_version") else False
            row["links_have_page"] = all(cite["url"].endswith(f"#page={cite['page']}") for cite in cites)
            row["cases_flagged_ok"] = all(("bad_practice" not in (case["citation"].get("flags") or []) or case["caution"]) for case in a["cases"])
        row["dropped_statements"] = a.get("dropped_statements", 0)
        rows.append(row)
    return rows


def chat_of(sender:str):
    """Telegram chat for a customer, from the local course files; unlinked senders get an unlinked made-up id."""
    from fha.config import get_settings
    import csv
    if sender.startswith("UNLINKED"):
        return "9" + sender[-1] * 8
    with (get_settings().company_dir / "telegram_contacts.csv").open(encoding="utf-8") as file:
        return next(row["chat_id"] for row in csv.DictReader(file) if row["party_id"] == sender)


def eval_messages(items):
    from fha import db
    from fha.agent.agent import create_ticket
    from fha.worker import drain
    rows = []
    for item in items:
        started = time.time()
        tid = create_ticket(chat_of(item["sender"]), item["text"])
        drain()
        secs = time.time() - started
        ticket = db.one("SELECT * FROM tickets WHERE id=?", (tid,))
        draft = db.one("SELECT * FROM drafts WHERE ticket_id=?", (tid,))
        got = "draft" if ticket["status"] == "Pending review" else "manual"
        val = json.loads(draft["validation_json"]) if draft else {}
        rows.append({"text": item["text"][:60], "expected": item["expect"], "got": got, "ok": got == item["expect"], "job": ticket["job_no"],
                     "reason": ticket["manual_reason"], "draft_mode": ticket["draft_mode"], "seconds": round(secs, 2),
                     "draft": (draft or {}).get("text", ""), "warnings": val.get("warnings", [])})
    return rows


def trace_stats(log_dir:Path):
    p = log_dir / "llm_trace.jsonl"
    out = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "embed_calls": 0, "embed_tokens": 0, "guard_rejections": 0,
           "invalid_outputs": 0, "errors": 0, "by_prompt": {}}
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["event"] == "llm_call":
            out["llm_calls"] += 1
            out["tokens_in"] += e.get("tokens_in", 0)
            out["tokens_out"] += e.get("tokens_out", 0)
            b = out["by_prompt"].setdefault(e["prompt_version"], {"calls": 0, "in": 0, "out": 0})
            b["calls"] += 1
            b["in"] += e.get("tokens_in", 0)
            b["out"] += e.get("tokens_out", 0)
        elif e["event"] == "embed_call":
            out["embed_calls"] += 1
            out["embed_tokens"] += e.get("tokens_in", 0)
        elif e["event"] == "draft_rejected_by_guard":
            out["guard_rejections"] += 1
        elif e["event"] == "llm_invalid_output":
            out["invalid_outputs"] += 1
        elif e["event"] == "llm_error":
            out["errors"] += 1
    return out


def main(which:str = "all"):
    tmp = isolated_copy()
    from fha.config import get_settings
    from fha.privacy.leaktest import run_leaktest
    from fha.web.auth import create_user
    from fha.agent.identity import link_chat
    import csv
    settings = get_settings()
    create_user("eval_ops", "ops", "Eval Ops", "eval@example.test", "eval-password-1")
    with (settings.company_dir / "telegram_contacts.csv").open(encoding="utf-8") as file:
        for row in csv.DictReader(file):
            link_chat(row["chat_id"], row["party_id"], None, "eval")
    ts = json.loads((ROOT / "eval" / "testset.json").read_text(encoding="utf-8"))
    sets = ["dev", "holdout"] if which == "all" else [which]
    res = {"model": settings.llm_model if settings.llm_enabled else "offline (templates, local vectors)", "run_at": time.strftime("%Y-%m-%d %H:%M"),
           "vectors": json.loads((tmp / "index" / "meta.json").read_text())["method"]}
    for name in sets:
        res[name] = {"causes": eval_causes(ts["causes"][name]), "rag": eval_rag(ts["rag"][name]),
                     "messages": eval_messages(ts["messages"][name])}
    inv, bill = eval_dnd()
    res["dnd"] = {"carrier_invoices": inv, "billed": bill}
    res["mismatch"] = eval_mismatch()
    leak = run_leaktest(write_report=False)
    res["leak"] = leak["summary"]
    # where each leak was found (kind and place only, never the value)
    res["leak_findings"] = leak["findings"][:50]
    res["trace"] = trace_stats(Path(settings.log_dir))
    (ROOT / "eval" / "results.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
    write_report(res, sets)
    print(json.dumps({k: res[k] for k in ("model", "leak", "trace")}, indent=2, default=str))
    print("wrote docs/evaluation_results.md and eval/results.json")


def write_report(res, sets):
    L = ["# Evaluation results", "", f"Model: **{res['model']}** · vectors: {res['vectors']} · run {res['run_at']}", "",
         "Generated by `python -m fha.cli eval`. Dev = items looked at while building; holdout = labelled afterwards and not used to tune.", ""]
    L += ["## Summary", "", "| Measure | " + " | ".join(sets) + " |", "| --- | " + " | ".join("---" for _ in sets) + " |"]

    def row(label, fn):
        L.append(f"| {label} | " + " | ".join(fn(res[name]) for name in sets) + " |")
    row("Primary cause correct", lambda row: pct(sum(item["ok"] for item in row["causes"]), len(row["causes"])))
    row("Expected evidence cited", lambda row: pct(sum(1 for item in row["causes"] if item["evidence_ok"]), sum(1 for item in row["causes"] if item["evidence_ok"] is not None)))
    row("Open/resolved state correct", lambda row: pct(sum(1 for item in row["causes"] if item["open_ok"]), sum(1 for item in row["causes"] if item["open_ok"] is not None)))
    row("RAG: semantic hit@1 / hit@3", lambda row: _rag(row, "semantic"))
    row("RAG: keyword (BM25) hit@1 / hit@3", lambda row: _rag(row, "keyword"))
    row("RAG: hybrid hit@1 / hit@3", lambda row: _rag(row, "hybrid"))
    row("RAG answer cites right document and section (or says no match)", lambda row: pct(sum(item["ok"] for item in row["rag"]), len(row["rag"])))
    row("Superseded version cited", lambda row: str(sum(1 for item in row["rag"] if item.get("superseded_cited"))))
    row("Citation links open at the page", lambda row: pct(sum(1 for item in row["rag"] if item.get("links_have_page")), sum(1 for item in row["rag"] if "links_have_page" in item)))
    row("Draft vs manual hand-over correct", lambda row: pct(sum(item["ok"] for item in row["messages"]), len(row["messages"])))
    row("Median seconds per message (system)", lambda row: str(sorted(item["seconds"] for item in row["messages"])[len(row["messages"]) // 2]))
    inv, bill = res["dnd"]["carrier_invoices"], res["dnd"]["billed"]
    L += ["", "## D&D (all jobs, calculated in code)", "",
          f"- Chargeable days equal to the carrier's D&D invoice: {pct(sum(item['days_ok'] for item in inv), len(inv))}",
          f"- Amount equal to the carrier's D&D invoice: {pct(sum(item['amount_ok'] for item in inv), len(inv))}",
          f"- Amount equal to DEM/DET billed in LEGACY_CHARGES: {pct(sum(item['ok'] for item in bill), len(bill))}",
          f"- Export port storage equal to STO billed: {pct(sum(item['storage_ok'] for item in bill), len(bill))}",
          f"- Split by cause adds up to the total: {pct(sum(item['split_sums'] for item in bill), len(bill))}"]
    mismatch = res["mismatch"]
    L += ["", "## Document mismatches", "", f"- Jobs where staff e-mailed about a B/L vs invoice discrepancy and readable documents exist: {len(mismatch['testable_with_readable_docs'])}",
          f"- Of those, real mismatch found by comparing the documents: {mismatch['recall']}",
          f"- Jobs with a real mismatch found but no discrepancy e-mail (to review): {', '.join(mismatch['real_mismatch_jobs_without_email']) or 'none'}",
          f"- Cosmetic differences ignored: {mismatch['cosmetic_differences_ignored']}; low-confidence scans marked unverified: {mismatch['low_confidence_scans_marked_unverified']}"]
    lk, tr = res["leak"], res["trace"]
    L += ["", "## Privacy and made-up answers", "", f"- Leak test: **{lk['leaks']} leaks** in {lk['targets_scanned']} places checked "
          f"({lk['sent_to_model']} model calls, {lk['index_chunks']} index chunks), {lk['known_values_checked']} known personal values searched.",
          f"- Model calls: {tr['llm_calls']} (tokens in {tr['tokens_in']}, out {tr['tokens_out']}); embedding calls {tr['embed_calls']}.",
          f"- Drafts blocked by the output guard (invented numbers, promises, personal data): {tr['guard_rejections']}; invalid model outputs: {tr['invalid_outputs']}.",
          f"- RAG statements dropped because their citation was not retrieved: {sum(item.get('dropped_statements', 0) for name in sets for item in res[name]['rag'])}."]
    for f in res.get("leak_findings", []):
        L.append(f"  - leak: {f['kind']} in {f['where']}")
    for name in sets:
        L += ["", f"## Details: {name}", "", "| Ref | Expected | Predicted | OK | Evidence | Party |", "| --- | --- | --- | --- | --- | --- |"]
        for item in res[name]["causes"]:
            L.append(f"| {item['ref']} | {item['expected']} | {item['predicted']} | {'yes' if item['ok'] else '**no**'} | {'' if item['evidence_ok'] is None else ('yes' if item['evidence_ok'] else 'no')} | {item['party'] or ''} |")
        L += ["", "| Message | Expected | Got | Job | Reason / mode |", "| --- | --- | --- | --- | --- |"]
        for item in res[name]["messages"]:
            L.append(f"| {item['text']} | {item['expected']} | {item['got']}{'' if item['ok'] else ' **(wrong)**'} | {item['job'] or ''} | {(item['reason'] or item['draft_mode'] or '')[:90]} |")
        L += ["", "| RAG question | sem@1 | kw@1 | hyb@1 | answer ok |", "| --- | --- | --- | --- | --- |"]
        for item in res[name]["rag"]:
            f = lambda v: "-" if v is None else ("yes" if v else "no")
            L.append(f"| {item['q'][:70]} | {f(item['semantic_hit1'])} | {f(item['keyword_hit1'])} | {f(item['hybrid_hit1'])} | {f(item['ok'])} |")
    (ROOT / "docs" / "evaluation_results.md").write_text("\n".join(L) + "\n", encoding="utf-8")


# ---------- helpers ----------
def _rag(row, mode):
    xs = [item for item in row["rag"] if item[f"{mode}_hit1"] is not None]
    return f"{sum(item[f'{mode}_hit1'] for item in xs)}/{len(xs)} / {sum(item[f'{mode}_hit3'] for item in xs)}/{len(xs)}"


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "all")
