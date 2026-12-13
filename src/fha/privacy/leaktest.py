"""
This is the leak test. It searches everything sent to or returned by the model, the search index, the logs and the
replies sent to customers, for every known piece of personal data in the vault and for ID and phone patterns.
The report names the kind of data and where it was found, never the value itself.
"""
import json
import re
from pathlib import Path

from .. import db
from ..config import ROOT, get_settings
from .vault import get_vault

#CONSTANT CONFIG
NRIC_RE = re.compile(r"\b\d{6}-?\d{2}-?\d{4}\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?6?01\d[\s\-\u00b7]{0,2}\d{3,4}[\s\-\u00b7]{0,2}\d{4}|\+60\s?\d{1,2}[\s\-\u00b7]{1,2}\d{3,4}\s?\d{4})(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.(?:example|com|my|net|org)\b")
COMPANY_EMAIL = re.compile(r"freight-assistant@|@selatbestari\.example")  # the system's own sender and staff addresses in config


def _targets():
    """(location, text) pairs to scan."""
    settings = get_settings()
    out = []
    trace = Path(settings.log_dir) / "llm_trace.jsonl"
    if trace.exists():
        for i, line in enumerate(trace.read_text(encoding="utf-8").splitlines()):
            try:
                rec = json.loads(line)
                label = f"model trace line {i + 1} ({rec.get('event', '')} {rec.get('prompt_version', '')} trace {rec.get('trace_id', '')})"
                # the trace id is random hex and can look like an identity number, so it is not scanned
                rec.pop("trace_id", None)
                line = json.dumps(rec, ensure_ascii=False)
            except ValueError:
                label = f"model trace line {i + 1}"
            out.append((label, line))
    chunks = settings.data_dir / "index" / "chunks.json"
    if chunks.exists():
        for c in json.loads(chunks.read_text(encoding="utf-8")):
            out.append((f"search index chunk {c['id']}", c["text"]))
    for row in db.rows("SELECT key, value FROM cache WHERE key LIKE 'llm:%'"):
        # trace ids are random hex and can look like an identity number
        out.append(("model output cache", re.sub(r'"trace_id":\s*"[^"]*"', '"trace_id": ""', row["value"])))
    for row in db.rows("SELECT id, text FROM outbox"):
        out.append((f"reply sent to customer (outbox {row['id']})", row["text"]))
    for row in db.rows("SELECT id, text FROM drafts"):
        out.append((f"draft {row['id']}", row["text"]))
    for row in db.rows("SELECT id, message_masked FROM tickets"):
        out.append((f"masked ticket message {row['id']}", row["message_masked"] or ""))
    for row in db.rows("SELECT email_id, body_masked, subject_masked FROM emails"):
        out.append((f"masked email {row['email_id']}", (row["subject_masked"] or "") + " " + (row["body_masked"] or "")))
    for row in db.rows("SELECT doc_id, text_masked FROM documents"):
        out.append((f"masked document {row['doc_id']}", row["text_masked"] or ""))
    for row in db.rows("SELECT id, detail FROM events"):
        out.append((f"evidence event {row['id']}", row["detail"] or ""))
    for row in db.rows("SELECT id, remark_masked FROM tracker"):
        out.append((f"masked tracker remark {row['id']}", row["remark_masked"] or ""))
    for row in db.rows("SELECT id, detail, target FROM audit_log"):
        out.append((f"audit log {row['id']}", (row["detail"] or "") + " " + (row["target"] or "")))
    return out


def _digits(s:str):
    return re.sub(r"\D", "", s)


def run_leaktest(write_report:bool = True, extra_targets:list | None = None):
    values = get_vault().all_values()
    names = sorted({value for kind, value in values if kind in ("PERSON", "STAFF") and len(value) >= 6 and " " in value.strip()})
    phones = sorted({_digits(value) for kind, value in values if kind == "PHONE" and len(_digits(value)) >= 9})
    emails = sorted({value.lower() for kind, value in values if kind == "EMAIL"})
    nrics = sorted({_digits(value) for kind, value in values if kind in ("NRIC",)})
    addrs = sorted({value.lower()[:25] for kind, value in values if kind == "ADDRESS" and len(value) > 15})
    findings = []
    targets = _targets() + (extra_targets or [])
    name_re = re.compile("|".join(re.escape(n) for n in names), re.I) if names else None
    for loc, text in targets:
        if not text:
            continue
        low = text.lower()
        dig = _digits(text)
        for n in nrics:
            if n and n in dig:
                findings.append({"kind": "identity number (vault)", "where": loc})
        for match in NRIC_RE.finditer(text):
            findings.append({"kind": "identity number (pattern)", "where": loc})
        if name_re:
            for match in name_re.finditer(text):
                findings.append({"kind": "name", "where": loc})
        for phone in phones:
            if phone in dig:
                findings.append({"kind": "phone", "where": loc})
        for match in PHONE_RE.finditer(text):
            findings.append({"kind": "phone (pattern)", "where": loc})
        for email in emails:
            if email in low and not COMPANY_EMAIL.search(email):
                findings.append({"kind": "email", "where": loc})
        for addr in addrs:
            if addr in low:
                findings.append({"kind": "address", "where": loc})
    by_kind: dict = {}
    for finding in findings:
        by_kind[finding["kind"]] = by_kind.get(finding["kind"], 0) + 1
    summary = {"targets_scanned": len(targets), "known_values_checked": len(names) + len(phones) + len(emails) + len(nrics) + len(addrs),
               "leaks": len(findings), "by_kind": by_kind,
               "sent_to_model": sum(1 for l, _ in targets if l.startswith("model trace")),
               "index_chunks": sum(1 for l, _ in targets if l.startswith("search index"))}
    if write_report:
        lines = ["# Leak test report", "", f"Run at {db.now_iso()}. Values come from the encrypted vault; this report never shows them.", "",
                 "| Measure | Result |", "| --- | --- |"]
        for kind, value in summary.items():
            lines.append(f"| {kind.replace('_', ' ')} | {value} |")
        lines += ["", "## Findings", ""] + ([f"- {finding['kind']} in {finding['where']}" for finding in findings[:200]] or ["None. No personal data found."])
        (get_settings().data_dir / "leak_test_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"summary": summary, "findings": findings}


def scan_repository(root:Path = ROOT):
    """Checks the files that would be committed (everything outside data/ and .env) for personal data."""
    values = get_vault().all_values()
    names = sorted({value for kind, value in values if kind in ("PERSON", "STAFF") and len(value) >= 6 and " " in value.strip()})
    name_re = re.compile("|".join(re.escape(n) for n in names), re.I) if names else None
    phones = sorted({_digits(value) for kind, value in values if kind == "PHONE" and len(_digits(value)) >= 9})
    nrics = {_digits(value) for kind, value in values if kind == "NRIC"}
    out = []
    for file in root.rglob("*"):
        rel = file.relative_to(root).as_posix()
        if file.is_dir() or rel.startswith(("data/", ".git/", ".env", "node_modules/")) or "__pycache__" in rel or file.suffix in (".png", ".pyc", ".mp4", ".gif"):
            continue
        try:
            text = file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        dig = _digits(text)
        if name_re and name_re.search(text):
            out.append({"file": rel, "kind": "name"})
        if any(phone in dig for phone in phones):
            out.append({"file": rel, "kind": "phone"})
        if any(n in dig for n in nrics) or NRIC_RE.search(text):
            out.append({"file": rel, "kind": "identity number"})
    return out
