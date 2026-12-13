"""
This is where procedures are split into numbered sections and closed cases into one chunk each,
with the page number kept for every citation.
"""
import csv
import re
from pathlib import Path

import pymupdf

#CONSTANT CONFIG
SECTION_RE = re.compile(r"^\s*(\d{1,2})\.\s+([A-Z][^\n]{2,80})$")
SUB_RE = re.compile(r"^\s*(\d{1,2}\.\d{1,2})\s+(.+)$")
FOOTER_RE = re.compile(r"Fictional document for a training exercise.*|^Selat Bestari Logistics \|.*$|Page \d+ of \d+")
INCOMPLETE = [r"Outcome not recorded", r"TBC - handler left", r"not recorded"]
BAD_PRACTICE = [r"do not repeat", r"without approval", r"forwarded another customer", r"definitely be released",
                r"Reported as a data incident"]


def register(company_dir:Path):
    with (company_dir / "procedures" / "PROCEDURE_REGISTER.csv").open(encoding="utf-8") as file:
        return [dict(r) for r in csv.DictReader(file)]


# ---------- helpers ----------
def _page_lines(path:Path):
    """Yields (page, line); cells of one table row (same height on the page) are joined into one line."""
    doc = pymupdf.open(path)
    for pno, page in enumerate(doc, start=1):
        rows: list = []
        for block in page.get_text("dict")["blocks"]:
            for l in block.get("lines", []):
                t = " ".join(span["text"] for span in l["spans"]).strip()
                if not t:
                    continue
                y = round(l["bbox"][1])
                for row in rows:
                    if abs(row["y"] - y) <= 3:
                        row["cells"].append((l["bbox"][0], t))
                        break
                else:
                    rows.append({"y": y, "cells": [(l["bbox"][0], t)]})
        rows.sort(key=lambda r: r["y"])
        for row in rows:
            line = " | ".join(t for _, t in sorted(row["cells"]))
            if line.strip() and not FOOTER_RE.search(line.strip()):
                yield pno, line


def procedure_chunks(path:Path, meta:dict):
    """One chunk per numbered section; each sub-clause keeps its own number and page."""
    chunks, cur = [], None
    pending = None  # a wrapped line belongs to the previous sub-clause
    for pno, line in _page_lines(path):
        m = SECTION_RE.match(line)
        if m and not SUB_RE.match(line):
            cur = {"id": f"{meta['doc_code']}#s{m.group(1)}", "kind": "procedure", "doc_code": meta["doc_code"],
                   "version": int(meta["version"]), "status": meta["status"], "title": meta["title"], "file": meta["file"],
                   "section": m.group(1), "section_title": m.group(2).strip(), "page": pno, "clauses": []}
            chunks.append(cur)
            continue
        if cur is None:
            continue
        s = SUB_RE.match(line)
        if s:
            pending = {"no": s.group(1), "text": s.group(2).strip(), "page": pno}
            cur["clauses"].append(pending)
        elif pending is not None and " | " not in line:
            pending["text"] += " " + line.strip()
        else:
            # Table rows (tariff, who pays) are kept as clauses of their section.
            cur["clauses"].append({"no": f"{cur['section']}.t", "text": " ".join(line.split()), "page": pno})
    for chunk in chunks:
        lines = [f"{clause['no']} {clause['text']}" for clause in chunk["clauses"]]
        chunk["text"] = f"{chunk['doc_code']} v{chunk['version']} {chunk['title']} - section {chunk['section']}. {chunk['section_title']}\n" + "\n".join(lines)
    return chunks


def case_chunk(path:Path, row:dict, gateway):
    """One chunk per closed case, masked before it is stored or embedded; section pages kept for citations."""
    sections, cur = {}, None
    header = []
    for pno, line in _page_lines(path):
        m = re.match(r"^\s*([1-6])\.\s+(Customer question|What happened|Cause found|Action taken|Outcome|Reply sent and lesson)", line)
        if m:
            cur = m.group(1)
            sections[cur] = {"title": m.group(2), "page": pno, "text": ""}
            continue
        if cur:
            sections[cur]["text"] += " " + line.strip()
        else:
            header.append(line.strip())
    raw = " ".join(s["text"] for s in sections.values())
    flags = []
    if _mentions(INCOMPLETE, raw):
        flags.append("incomplete")
    if _mentions(BAD_PRACTICE, raw):
        flags.append("bad_practice")
    for s in sections.values():
        s["text"] = gateway.mask_text(" ".join(s["text"].split()), "closed case")
    body = "\n".join(f"{k}. {v['title']}: {v['text']}" for k, v in sorted(sections.items()))
    return {"id": row["case_id"], "kind": "case", "doc_code": row["case_id"], "version": None, "status": "Closed case",
            "title": f"Closed case {row['case_id']} ({row['direction'].lower()}, {row['carrier']})", "file": row["file"],
            "section": "1", "section_title": "Case", "page": 1, "closed_date": row["closed_date"],
            "direction": row["direction"], "flags": flags,
            "sections": {key: {"title": value["title"], "page": value["page"], "text": value["text"]} for key, value in sections.items()},
            "text": f"Closed case {row['case_id']} {row['direction']} {row['carrier']}\n{body}"}


def _mentions(patterns:list, text:str):
    """True when one of the patterns is in the text, ignoring capitals"""
    for pattern in patterns:
        if re.search(pattern, text, re.I):
            return True
    return False
