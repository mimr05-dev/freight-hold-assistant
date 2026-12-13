"""
This is the ingest: it reads every export and company file, masks personal data, links records and stores evidence.
Run it with:  python -m fha.cli ingest

1. legacy exports and the tracker  -> jobs, containers, charges, customs, permits
2. names and phones known so far    -> the gazetteer in the encrypted vault
3. e-mails                          -> masked text and evidence events
4. PDFs (local OCR, cached)         -> documents, fields, ID cards withheld
5. mismatches between documents     -> real or cosmetic
6. second masking pass              -> names learned from context are masked everywhere
"""
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from .. import db
from ..config import get_settings
from ..privacy.gateway import get_gateway, reset_gateway
from ..privacy.vault import get_vault
from ..shipment import causes as C
from ..shipment.ids import find_refs
from . import emails as E
from . import legacy as L
from .documents import extract_fields, link_doc, read_pdf, redact_image, split_bundle

#CONSTANT CONFIG
STAFF_DOMAIN = "selatbestari"


def log(msg:str):
    print(f"[ingest] {msg}", flush=True)


# ---------------------------------------------------------------------------------------------
# 1. Gazetteer: every known name, phone, e-mail, address and identity number goes into the vault.
# ---------------------------------------------------------------------------------------------
def build_gazetteer(src:Path, parties:list[dict], tracker:list[dict], mails:list[dict]):
    vault = get_vault()
    for party in parties:
        kind = "CUSTOMER" if party["ptype"] == "LOCAL" else "PARTY"
        tok = vault.tokenize(kind, party["name"], party_id=party["party_id"], source="PTYMST")
        vault.add_gazetteer(kind, party["name"], tok, party["party_id"])
        vault.add_gazetteer(kind, party["name"].replace("Sdn Bhd", "Sdn. Bhd."), tok, party["party_id"])
        if party["contact"]:
            vault.add_gazetteer("PERSON", party["contact"], vault.tokenize("PERSON", party["contact"], source="PTYMST"))
        for k, kind2 in (("phone", "PHONE"), ("email", "EMAIL"), ("address", "ADDRESS")):
            if party[k]:
                vault.add_gazetteer(kind2, party[k], vault.tokenize(kind2, party[k], source="PTYMST"))
        if party["nric"]:
            vault.add_gazetteer("NRIC", party["nric"])
        if party["regno"]:
            vault.add_gazetteer("REGNO", party["regno"])
    contacts = src / "company_files" / "telegram_contacts.csv"
    if contacts.exists():
        import csv
        for r in csv.DictReader(contacts.open(encoding="utf-8")):
            vault.add_gazetteer("PERSON", r["contact_name"], vault.tokenize("PERSON", r["contact_name"], source="telegram"))
            vault.add_gazetteer("PHONE", r["phone"], vault.tokenize("PHONE", r["phone"], source="telegram"))
    for t in tracker:
        if t["pic"]:
            vault.add_gazetteer("STAFF", t["pic"], vault.tokenize("STAFF", t["pic"], source="tracker"))
        if t["contact"]:
            m = re.match(r"(.+?)\s*(\+[\d\s-]+)$", t["contact"])
            if m:
                vault.add_gazetteer("PERSON", m.group(1), vault.tokenize("PERSON", m.group(1).strip(), source="tracker"))
                vault.add_gazetteer("PHONE", m.group(2), vault.tokenize("PHONE", m.group(2).strip(), source="tracker"))
    for m in mails:
        for name, addr in ((m["from_name"], m["from_addr"]), (m["to_name"], m["to_addr"])):
            if not name or "notification" in name.lower():
                continue
            kind = "STAFF" if STAFF_DOMAIN in addr else "PERSON"
            vault.add_gazetteer(kind, name, vault.tokenize(kind, name, source="email header"))
            vault.add_gazetteer("EMAIL", addr, vault.tokenize("EMAIL", addr, source="email header"))
        for ph in re.findall(r"\+60 [\d -]{6,14}\d", m["signature"]):
            vault.add_gazetteer("PHONE", ph, vault.tokenize("PHONE", ph.strip(), source="email signature"))
    reset_gateway()


# ---------- helpers ----------
# ---------------------------------------------------------------------------------------------
# 2. Documents: OCR with an encrypted cache, so the slow part runs once.
# ---------------------------------------------------------------------------------------------
def _ocr_one(args):
    path, cache_path, key = args
    f = Fernet(key.encode())
    if os.path.exists(cache_path):
        return json.loads(f.decrypt(Path(cache_path).read_bytes()))
    pages = read_pdf(Path(path))
    data = [{"index": page.index, "text": page.text, "method": page.method, "conf": page.conf, "rotation": page.rotation,
             "width": page.width, "height": page.height, "doc_type": page.doc_type,
             "lines": [{"text": line.text, "conf": line.conf, "box": list(line.box)} for line in page.lines]} for page in pages]
    Path(cache_path).write_bytes(f.encrypt(json.dumps(data).encode()))
    return data


def ocr_all(files:list[Path], workers:int):
    settings = get_settings()
    cache = settings.data_dir / "ocr_cache"
    cache.mkdir(parents=True, exist_ok=True)
    jobs = [(str(file), str(cache / (file.name + ".enc")), settings.vault_key) for file in files]
    out = {}
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, (p, data) in enumerate(zip(files, ex.map(_ocr_one, jobs, chunksize=2))):
            out[p.name] = data
            if (i + 1) % 25 == 0:
                log(f"  read {i + 1}/{len(files)} PDFs ({time.time() - t0:.0f}s)")
    return out


def _pages_from_cache(data:list):
    from .documents import Page, page_type
    from .ocr import OcrLine
    # The page type is worked out again from the cached text, so classifier fixes apply without re-running OCR.
    return [Page(d["index"], d["text"], [OcrLine(line["text"], line["conf"], tuple(line["box"])) for line in d["lines"]],
                 d["method"], d["conf"], d["rotation"], d["width"], d["height"], None, page_type(d["text"])) for d in data]


# ---------------------------------------------------------------------------------------------
# 3. The main run.
# ---------------------------------------------------------------------------------------------
def run(workers:int | None = None, redact_images:bool = True):
    settings = get_settings()
    src = settings.source_dir
    exp = settings.exports_dir
    if not exp.exists():
        raise SystemExit(f"Cannot find {exp}. Set SOURCE_DIR in .env to the folder that holds exports/ and company_files/.")
    conn = db.get_conn()
    t0 = time.time()

    parties = L.parse_party_master(exp / "SE16_PTYMST.txt")
    jobs = L.parse_job_list(exp / "LEGACY_JOB_LIST.txt")
    cntrs = L.parse_container_list(exp / "LEGACY_CONTAINER_LIST.csv")
    charges = L.parse_charges(exp / "LEGACY_CHARGES.csv")
    cus = L.parse_se16(exp / "SE16_CUSREF.txt")
    prm = L.parse_se16(exp / "SE16_PRMMST.txt")
    tracker = L.parse_tracker(exp / "Ops_Tracker.xlsx")
    mails = [E.parse_eml(p) for p in sorted((exp / "emails").glob("*.eml"))]
    log(f"read {len(jobs)} jobs, {len(cntrs)} containers, {len(charges)} charge lines, {len(mails)} emails, {len(tracker)} tracker rows")

    # Tokens are stable: the same value always gets the same token, so older tickets stay readable after a re-run.
    build_gazetteer(src, parties, tracker, mails)
    gateway = get_gateway()
    log("gazetteer built and stored in the encrypted vault")

    # Reset shipment tables.
    for t in ("jobs", "containers", "charges", "customs", "permits", "tracker", "emails", "events", "documents", "mismatches"):
        conn.execute(f"DELETE FROM {t}")

    ref = {r["hs_code"]: r for r in _csv(exp / "REF_hs_codes_and_permits.csv")}
    party_by_name = {}
    for j in jobs:
        j["party_id"] = L.match_party(j["customer_name"], parties)
        party_by_name[j["customer_name"]] = j["party_id"]
    cus_by_job = {declaration["JOBNO"]: declaration for declaration in cus}

    with db.tx(conn):
        for j in jobs:
            c = cus_by_job.get(j["job_no"], {})
            hs = c.get("HSCODE") or None
            conn.execute("INSERT INTO jobs(job_no,direction,party_id,customer_token,bl_no,carrier,vessel,eta,status,hs_code,goods) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (j["job_no"], j["direction"], j["party_id"], f"[CUSTOMER_{j['party_id']}]", j["bl_no"], j["carrier"],
                          j["vessel"], j["eta"], j["status"], hs, (ref.get(hs) or {}).get("description")))
        for c in cntrs:
            conn.execute("INSERT OR REPLACE INTO containers VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (c["job_no"], c["cntr_no"], c["size"], c["type"], c["seal"], c["discharge"], c["gate_out"],
                          c["gate_in"], c["empty_return"], c["raw"]))
        for c in charges:
            conn.execute("INSERT OR REPLACE INTO charges VALUES(?,?,?,?,?,?,?,?)",
                         (c["job_no"], c["line"], c["code"], c["description"], c["currency"], c["amount"], c["invoice"], c["posted"]))
        for c in cus:
            conn.execute("INSERT OR REPLACE INTO customs VALUES(?,?,?,?,?,?,?,?,?)",
                         (c["JOBNO"], c["FORMTYPE"], c["FORMNO"], c["SUBMITDT"] or None, c["CUSSTATUS"], c["APPRDT"] or None,
                          c["HSCODE"], float(c["CIFMYR"] or 0), float(c["DUTYMYR"] or 0)))
        for p in prm:
            conn.execute("INSERT OR REPLACE INTO permits VALUES(?,?,?,?,?,?)",
                         (p["JOBNO"], p["PRMTYPE"], p["PRMNO"], p["APPLDT"] or None, p["APPRDT"] or None, p["STATUS"]))

    # Indexes used for linking.
    job_set = {j["job_no"] for j in jobs}
    idx = {"jobs": job_set, "bl": {j["bl_no"]: j["job_no"] for j in jobs},
           "cntr": {}, "decl": {declaration["FORMNO"]: declaration["JOBNO"] for declaration in cus}, "invoice": {},
           "permit": {permit["PRMNO"]: permit["JOBNO"] for permit in prm}}
    for c in cntrs:
        idx["cntr"].setdefault(c["cntr_no"], c["job_no"])
    job_by_no = {j["job_no"]: j for j in jobs}
    events = []

    # ---- tracker remarks ----------------------------------------------------------------
    with db.tx(conn):
        for t in tracker:
            jn = t["job_no"] if t["job_no"] in job_set else None
            remark = t["remark"] or ""
            masked = gateway.mask_text(remark, "tracker")
            pic = get_vault().tokenize("STAFF", t["pic"]) if t["pic"] else None
            conn.execute("INSERT INTO tracker(sheet,row,job_no,bl_no,containers,eta,status,remark,remark_masked,pic_token) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (t["sheet"], t["row"], jn, t["bl_no"], ",".join(t["containers"]), t["eta"], t["status"], None, masked, pic))
            if jn and remark:
                cause = remark_cause(remark, job_by_no[jn]["direction"])
                events.append(dict(job_no=jn, event_date=None, kind="TRACKER_REMARK", cause=cause,
                                   detail=f"Ops tracker remark: \"{masked}\"" + ("" if cause else " (does not name a cause)"),
                                   source_type="tracker", source_id=f"{t['sheet']}!R{t['row']}",
                                   source_label=f"Ops_Tracker.xlsx, sheet '{t['sheet']}', row {t['row']}, Remarks", data={}))
            # Tracker containers that disagree with the job system are worth knowing about.
            if jn:
                legacy = {container["cntr_no"] for container in cntrs if container["job_no"] == jn}
                extra = set(t["containers"]) - legacy
                if extra and legacy:
                    events.append(dict(job_no=jn, event_date=None, kind="CONFLICT", cause=None,
                                       detail=f"Tracker lists container(s) {', '.join(sorted(extra))} that the job system does not have for this job",
                                       source_type="tracker", source_id=f"{t['sheet']}!R{t['row']}",
                                       source_label=f"Ops_Tracker.xlsx, sheet '{t['sheet']}', row {t['row']}", data={}))

    # ---- emails ---------------------------------------------------------------------------
    voyage = {}
    for mail in mails:
        for event in E.classify(mail):
            if event["kind"] == "SHIPMENT_ADVICE":
                refs = find_refs(event["fields"].get("cntrs", ""))
                jn = next((idx["cntr"][container] for container in refs["containers"] if container in idx["cntr"]), None)
                if jn:
                    voyage[jn] = event["fields"].get("vessel")
    terminal = {}
    linked = 0
    with db.tx(conn):
        for mail in mails:
            evs = E.classify(mail)
            jn, method, note, targets = link_email(mail, evs, idx, job_by_no, voyage, party_by_name, parties, cntrs, terminal)
            cat = evs[0]["category"]
            subj = gateway.mask_text(mail["subject"], "email")
            body = gateway.mask_text(mail["content"], "email")
            role = E.sender_role(mail["from_addr"])
            conn.execute("INSERT INTO emails VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (mail["email_id"], mail["file"], mail["sent_at"], role,
                          get_vault().tokenize("STAFF" if role == "internal" else "PERSON", mail["from_name"]) if mail["from_name"] else None,
                          subj, body, json.dumps(E.email_refs(mail)), jn, method, note, cat))
            if jn:
                linked += 1
            for event in evs:
                if event["category"] in ("noise", "other"):
                    continue
                for tj in (targets or ([jn] if jn else [])):
                    events.append(email_event(mail, event, tj, body, note if tj == jn else "broadcast notice matched by " + method))
                    if event["kind"] in ("PRE_ALERT", "RELEASED", "CUSTOMS_EXAM") and event["fields"].get("terminal"):
                        terminal.setdefault(tj, E.terminal_code(event["fields"]["terminal"]))
            if note and jn:
                events.append(dict(job_no=jn, event_date=mail["sent_at"][:10], kind="CONFLICT", cause=None, detail=note,
                                   source_type="email", source_id=mail["file"], source_label=f"Email {mail['file']}", data={}))
    log(f"emails: {linked}/{len(mails)} linked to a job")

    # Congestion advisories are broadcasts: they apply to imports at that terminal while boxes were in port.
    link_congestion(mails, events, cntrs, job_by_no, terminal)

    # ---- structured fields as events -------------------------------------------------------
    for c in cus:
        jn = c["JOBNO"]
        if c["SUBMITDT"]:
            events.append(field_event(jn, c["SUBMITDT"], "DECLARATION_SUBMITTED", f"{c['FORMTYPE']} declaration submitted", "SE16_CUSREF", "SUBMITDT"))
        if c["APPRDT"]:
            events.append(field_event(jn, c["APPRDT"], "CUSTOMS_RELEASED" if c["FORMTYPE"] == "K1" else "K2_APPROVED",
                                      f"{c['FORMTYPE']} approved by Customs (status {c['CUSSTATUS']})", "SE16_CUSREF", "APPRDT"))
        elif c["CUSSTATUS"] == "SUB":
            events.append(field_event(jn, None, "DECLARATION_PENDING", f"{c['FORMTYPE']} submitted, not yet approved (status SUB)", "SE16_CUSREF", "CUSSTATUS"))
    for p in prm:
        jn = p["JOBNO"]
        kind = "IMPORT_PERMIT" if jn.startswith("IM") else "EXPORT_PERMIT"
        if p["APPLDT"]:
            events.append(field_event(jn, p["APPLDT"], "PERMIT_APPLIED", f"{p['PRMTYPE']} applied ({p['PRMNO']})", "SE16_PRMMST", "APPLDT"))
        if p["APPRDT"]:
            events.append(field_event(jn, p["APPRDT"], "PERMIT_APPROVED", f"{p['PRMTYPE']} approved ({p['PRMNO']})", "SE16_PRMMST", "APPRDT"))
        if p["STATUS"] == "PND":
            e = field_event(jn, p["APPLDT"], kind, f"{p['PRMTYPE']} still pending (status PND)", "SE16_PRMMST", "STATUS")
            events.append(e)
    for c in cntrs:
        jn = c["job_no"]
        for fld, kind, txt in (("discharge", "DISCHARGED", "discharged at Port Klang"), ("gate_out", "GATE_OUT",
                               "gated out" if jn.startswith("IM") else "empty picked up (gate out)"),
                               ("gate_in", "GATE_IN", "full container gated in at port"), ("empty_return", "EMPTY_RETURNED", "empty returned")):
            if c[fld]:
                events.append(dict(job_no=jn, event_date=c[fld], kind=kind, cause=None, detail=f"Container {c['cntr_no']} {txt}",
                                   source_type="field", source_id=f"LEGACY_CONTAINER_LIST:{jn}:{c['cntr_no']}:{fld}",
                                   source_label=f"LEGACY_CONTAINER_LIST.csv, {c['cntr_no']}, {fld.upper().replace('_', ' ')}",
                                   data={"container": c["cntr_no"]}))

    # ---- documents ------------------------------------------------------------------------
    pdfs = sorted((exp / "documents").glob("*.pdf"))
    data = ocr_all(pdfs, workers or max(1, min(4, (os.cpu_count() or 2) - 1)))
    doc_rows = []
    redacted_dir = settings.data_dir / "redacted"
    redacted_dir.mkdir(parents=True, exist_ok=True)
    for p in pdfs:
        pages = _pages_from_cache(data[p.name])
        for doc_row in split_bundle(p, pages):
            doc_row.fields = extract_fields(doc_row)
            doc_rows.append(doc_row)
    # Invoices link through their packing list (same invoice number, packing list carries the B/L).
    for doc_row in doc_rows:
        if doc_row.doc_type == "PL" and doc_row.fields.get("invoice_ref"):
            jn, _ = link_doc(doc_row.fields, idx)
            if jn:
                idx["invoice"][doc_row.fields["invoice_ref"]] = jn
    n_link = 0
    with db.tx(conn):
        for doc_row in doc_rows:
            jn, how = link_doc(doc_row.fields, idx)
            if doc_row.doc_type == "IDCARD":
                text_masked = "[ID CARD COPY - content withheld; never indexed or sent to any model]"
                fields = {"id_card": True}
            else:
                text_masked = gateway.mask_text(doc_row.text, "document")
                fields = {key: (gateway.mask_text(value) if isinstance(value, str) else value) for key, value in doc_row.fields.items()}
            flags = [x for x, on in (("id_card", doc_row.doc_type == "IDCARD"), ("signature", doc_row.fields.get("signature")),
                                     ("handwriting", doc_row.fields.get("handwriting")), ("driver_id", doc_row.fields.get("has_driver_id"))) if on]
            received = doc_row.fields.get("received") or _scan_date(p_name=doc_row.file)
            conn.execute("INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (doc_row.doc_id, doc_row.file, doc_row.pages[0].index + 1, doc_row.pages[-1].index + 1, doc_row.doc_type, doc_row.method,
                          round(doc_row.conf, 1), int(doc_row.readable), int(any(page.rotation for page in doc_row.pages)), jn, how,
                          json.dumps(fields), text_masked, ",".join(flags), received))
            if jn:
                n_link += 1
                for e in document_events(doc_row, jn, fields, received):
                    events.append(e)
    log(f"documents: {len(doc_rows)} documents from {len(pdfs)} PDFs, {n_link} linked to a job")
    if redact_images:
        make_redacted_samples(pdfs, doc_rows, redacted_dir, gateway)

    # ---- mismatches -----------------------------------------------------------------------
    from ..shipment.mismatch import find_mismatches
    mm = find_mismatches(doc_rows, idx, job_by_no, parties)
    seen_mm = set()
    with db.tx(conn):
        for mail in mm:
            conn.execute("INSERT INTO mismatches(job_no,field,doc_a,value_a,doc_b,value_b,severity,note) VALUES(?,?,?,?,?,?,?,?)",
                         (mail["job_no"], mail["field"], mail["doc_a"], gateway.mask_text(str(mail["value_a"])), mail["doc_b"],
                          gateway.mask_text(str(mail["value_b"])), mail["severity"], mail["note"]))
            if mail["severity"] == "real" and (mail["job_no"], mail["field"]) not in seen_mm:
                seen_mm.add((mail["job_no"], mail["field"]))
                events.append(dict(job_no=mail["job_no"], event_date=None, kind="DOC_MISMATCH_FOUND", cause="DOC_MISMATCH",
                                   detail=f"{mail['field']} differs: {mail['doc_a']} vs {mail['doc_b']}", source_type="document",
                                   source_id=mail["doc_a"], source_label=f"Documents {mail['doc_a']} and {mail['doc_b']}", data={}))
    log(f"mismatches: {sum(1 for m in mm if m['severity'] == 'real')} real, {sum(1 for m in mm if m['severity'] != 'real')} cosmetic or unverified")

    # ---------- second pass: names learned from context are masked everywhere ----------
    gw2 = reset_and_reload()
    for e in events:
        e["detail"] = gw2.mask_text(e["detail"])
    remask_stored(conn, gw2)
    # names learned during that pass are masked in the rows it had already done
    for attempt in range(3):
        if remask_stored(conn, reset_and_reload()) == 0:
            break
    log("second masking pass done with names learned from context")

    # ---- store events and job terminals ---------------------------------------------------
    with db.tx(conn):
        for e in events:
            conn.execute("INSERT INTO events(job_no,event_date,kind,cause,detail,source_type,source_id,source_label,data_json) VALUES(?,?,?,?,?,?,?,?,?)",
                         (e["job_no"], e["event_date"], e["kind"], e["cause"], e["detail"], e["source_type"], e["source_id"],
                          e["source_label"], json.dumps(e.get("data", {}))))
        for jn, tcode in terminal.items():
            conn.execute("UPDATE jobs SET terminal=? WHERE job_no=?", (tcode, jn))
        db.kv_set("ingest_done_at", db.now_iso())
        conn.execute("INSERT OR REPLACE INTO ingest_meta VALUES('version', ?)", (str(int(time.time())),))
    conn.execute("DELETE FROM cache")
    log(f"stored {len(events)} evidence events in {time.time() - t0:.0f}s")
    return {"jobs": len(jobs), "emails": len(mails), "documents": len(doc_rows), "events": len(events)}


def remask_stored(conn, gw):
    """Masks the stored text again with everything the vault knows now. Returns how many rows changed."""
    changed = 0
    with db.tx(conn):
        for row in db.rows("SELECT doc_id, text_masked, fields_json FROM documents"):
            text, fields = gw.mask_text(row["text_masked"]), gw.mask_text(row["fields_json"])
            if (text, fields) != (row["text_masked"], row["fields_json"]):
                conn.execute("UPDATE documents SET text_masked=?, fields_json=? WHERE doc_id=?", (text, fields, row["doc_id"]))
                changed += 1
        for row in db.rows("SELECT email_id, body_masked, subject_masked FROM emails"):
            body, subject = gw.mask_text(row["body_masked"]), gw.mask_text(row["subject_masked"])
            if (body, subject) != (row["body_masked"], row["subject_masked"]):
                conn.execute("UPDATE emails SET body_masked=?, subject_masked=? WHERE email_id=?", (body, subject, row["email_id"]))
                changed += 1
        for row in db.rows("SELECT id, remark_masked FROM tracker"):
            remark = gw.mask_text(row["remark_masked"])
            if remark != row["remark_masked"]:
                conn.execute("UPDATE tracker SET remark_masked=? WHERE id=?", (remark, row["id"]))
                changed += 1
        for row in db.rows("SELECT id, value_a, value_b FROM mismatches"):
            a, b = gw.mask_text(row["value_a"]), gw.mask_text(row["value_b"])
            if (a, b) != (row["value_a"], row["value_b"]):
                conn.execute("UPDATE mismatches SET value_a=?, value_b=? WHERE id=?", (a, b, row["id"]))
                changed += 1
        for row in db.rows("SELECT id, detail FROM events"):
            detail = gw.mask_text(row["detail"])
            if detail != row["detail"]:
                conn.execute("UPDATE events SET detail=? WHERE id=?", (detail, row["id"]))
                changed += 1
    return changed


def reset_and_reload():
    reset_gateway()
    return get_gateway()


def _csv(path:Path):
    import csv
    return [r for r in csv.DictReader(path.open(encoding="utf-8")) if r.get(next(iter(r)), "")]


def _scan_date(p_name:str):
    m = re.match(r"scan_(\d{4})(\d{2})(\d{2})_", p_name)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def remark_cause(remark:str, direction:str):
    r = remark.lower().strip()
    if re.fullmatch(C.VAGUE_REMARKS, r):
        return None
    for rx, code in C.REMARK_RULES:
        if re.search(rx, r):
            if code == "PERMIT":
                return "IMPORT_PERMIT" if direction == "IMPORT" else "EXPORT_PERMIT"
            return code
    return None


def field_event(jn, d, kind, detail, table, fld):
    cause = kind if kind in C.CAUSES else None
    return dict(job_no=jn, event_date=d or None, kind=kind, cause=cause, detail=detail, source_type="field",
                source_id=f"{table}:{jn}:{fld}", source_label=f"{table}.txt, job {jn}, field {fld}", data={})


EVENT_TEXT = {
    "SHIPMENT_ADVICE": "Job opened and shipment advice sent", "PRE_ALERT": "Pre-alert: vessel ETA and free time advised",
    "RELEASED": "Customs release obtained and D/O issued", "DD_INVOICE": "Carrier D&D invoice received",
    "FREE_TIME_WARNING": "Free time warning sent to customer", "CUSTOMER_CHASE": "Customer chased for an update",
    "ATTACHMENT_REF": "Email refers to an attachment (see linked scans)", "DD_STAFF_REPLY": "Staff replied about D&D charges",
    "MISSED_CUTOFF": "Carrier: container did not make the vessel cut-off; next sailing advised",
    "LATE_DOCS_WARNING": "Cut-off reminder: final invoice, packing list and shipping instruction still missing",
    "PERMIT_PENDING": "Agency counter: permit application still processing",
}


def email_event(m, ev, jn, body_masked, note):
    kind = ev["kind"]
    cause = kind if kind in C.CAUSES else None
    if kind == "LATE_DOCS_WARNING":
        cause = None
    fields = ev["fields"]
    dates = fields.get("dates", [])
    data = {key: value for key, value in fields.items() if key not in ("dates",)}
    data["dates"] = dates
    if kind == "PERMIT_PENDING":
        cause = "IMPORT_PERMIT" if jn.startswith("IM") else "EXPORT_PERMIT"
    detail = C.label(cause) if cause else EVENT_TEXT.get(kind, kind.replace("_", " ").title())
    snippet = re.sub(r"\s+", " ", body_masked)[:220]
    return dict(job_no=jn, event_date=(m["sent_at"] or "")[:10] or None, kind=kind, cause=cause,
                detail=f"{detail}: \"{snippet}\"", source_type="email", source_id=m["file"],
                source_label=f"Email {m['file']} ({(m['sent_at'] or '')[:10]}), subject \"{get_gateway().mask_text(m['subject'])}\"",
                data=data)


def link_email(m, evs, idx, job_by_no, voyage, party_by_name, parties, cntrs, terminal):
    """Returns (job, method, conflict note, extra target jobs for broadcast notices)."""
    sref = find_refs(m["subject"])
    bref = find_refs(m["content"])

    def jobs_of(r):
        out = []
        for j in r["jobs"]:
            if j in idx["jobs"]:
                out.append(j)
        for b in r["bls"]:
            if b in idx["bl"]:
                out.append(idx["bl"][b])
        for container in r["containers"]:
            if container in idx["cntr"]:
                out.append(idx["cntr"][container])
        return list(dict.fromkeys(out))

    bj, sj = jobs_of(bref), jobs_of(sref)
    # Content (containers, B/L) is more reliable than a subject line someone typed.
    strong_body = [idx["cntr"][container] for container in bref["containers"] if container in idx["cntr"]] + [idx["bl"][b] for b in bref["bls"] if b in idx["bl"]]
    if strong_body:
        jn = strong_body[0]
        note = None
        if sj and jn not in sj:
            note = f"Subject names {', '.join(sj)} but the containers/B/L in the text belong to {jn}; linked by content"
        return jn, "container/B/L in text", note, None
    if sj:
        return sj[0], "reference in subject", None, None
    if bj:
        return bj[0], "reference in text", None, None
    match = E.VESSEL_CUST_RE.search(m["subject"])
    if match:
        pid = L.match_party(match.group("cust").strip(), parties)
        vname = match.group("vessel")
        cands = [j for j, value in job_by_no.items() if value["party_id"] == pid and value["vessel"] == vname]
        cands2 = [j for j in cands if voyage.get(j, "").endswith("V." + match.group("voy"))]
        pick = cands2 or cands
        if len(pick) == 1:
            return pick[0], "vessel/voyage and customer in subject", None, None
    if any(event["kind"] == "VESSEL_DELAY" for event in evs):
        vv = next(event for event in evs if event["kind"] == "VESSEL_DELAY")["fields"].get("vessel", "")
        targets = [j for j, value in voyage.items() if value and value.replace(" ", "") == vv.replace(" ", "")]
        if targets:
            return None, "vessel and voyage", None, targets
    if any(event["kind"] == "PERMIT_PENDING" for event in evs):
        dom = (m["to_addr"] or "").split("@")[-1] + "|" + (m["from_addr"] or "").split("@")[-1]
        pids = [party["party_id"] for party in parties if party["email"] and party["email"].split("@")[-1] in dom]
        d = m["sent_at"][:10]
        cands = []
        for row in db.rows("SELECT * FROM permits"):
            jb = job_by_no.get(row["job_no"])
            if jb and jb["party_id"] in pids and (row["applied"] or "") <= d and (not row["approved"] or row["approved"] >= d):
                cands.append(row["job_no"])
        if len(cands) == 1:
            return cands[0], "sender's company and open permit", None, None
    return None, "not linked", None, None


def link_congestion(mails, events, cntrs, job_by_no, terminal):
    for mail in mails:
        for ev in E.classify(mail):
            if ev["kind"] != "CONGESTION":
                continue
            tcode = E.terminal_code(mail["subject"])
            d0 = date.fromisoformat(mail["sent_at"][:10])
            days = int(ev["fields"].get("days", 3))
            d1 = d0 + timedelta(days=days)
            hit = set()
            for container in cntrs:
                j = job_by_no.get(container["job_no"])
                if not j or j["direction"] != "IMPORT" or not container["discharge"] or terminal.get(container["job_no"]) != tcode:
                    continue
                disch = date.fromisoformat(container["discharge"])
                out = date.fromisoformat(container["gate_out"]) if container["gate_out"] else date(2026, 11, 20)
                if disch <= d1 and out >= d0:
                    hit.add(container["job_no"])
            body = get_gateway().mask_text(mail["content"])
            for jn in sorted(hit):
                e = email_event(mail, ev, jn, body, None)
                e["data"]["broadcast"] = True
                e["data"]["window"] = [d0.isoformat(), d1.isoformat()]
                e["detail"] = f"Port congestion advisory for this terminal while the container was in port: \"{re.sub(chr(10), ' ', body)[:160]}\""
                events.append(e)


def document_events(d, jn, fields, received):
    out = []
    label = f"{d.file} (pages {d.pages[0].index + 1}-{d.pages[-1].index + 1}, {d.doc_type}{', OCR' if d.method != 'text' else ''})"
    base = dict(job_no=jn, source_type="document", source_id=d.doc_id, source_label=label)
    if not d.readable:
        out.append(dict(base, event_date=received, kind="UNREADABLE_DOCUMENT", cause=None,
                        detail=f"Scanned {d.doc_type if d.doc_type != 'UNKNOWN' else 'document'} could not be read reliably (OCR confidence {d.conf:.0f}); check the original", data={}))
        return out
    if d.doc_type == "NOTICE":
        reason = (fields.get("reason") or "").lower()
        cause = None
        if "freight" in reason or "surrender" in reason:
            cause = "DO_HOLD_FREIGHT"
        elif "exam" in reason or "inspect" in reason:
            cause = "CUSTOMS_EXAM"
        elif "duty" in reason or "tax" in reason:
            cause = "DUTY_UNPAID"
        elif "permit" in reason or "approval" in reason:
            cause = "IMPORT_PERMIT" if jn.startswith("IM") else "EXPORT_PERMIT"
        elif "amend" in reason or "mismatch" in reason or "discrepan" in reason:
            cause = "DOC_MISMATCH"
        out.append(dict(base, event_date=fields.get("date") or received, kind="NOTICE", cause=cause,
                        detail=f"{fields.get('notice_type') or 'Notice'}: {fields.get('reason') or ''}", data={}))
    elif d.doc_type == "PERMIT":
        st = fields.get("status")
        out.append(dict(base, event_date=received, kind="PERMIT_DOCUMENT", cause=None,
                        detail=f"Permit document {fields.get('permit_no')} shows status {st}", data={"status": st, "permit_no": fields.get("permit_no")}))
    elif d.doc_type in ("K1", "K2"):
        out.append(dict(base, event_date=received, kind="DECLARATION_DOCUMENT", cause=None,
                        detail=f"{d.doc_type} copy {fields.get('decl_no')} shows status {fields.get('status')}", data={"status": fields.get("status")}))
    elif d.doc_type == "IDCARD":
        out.append(dict(base, event_date=received, kind="ID_CARD_COPY", cause=None,
                        detail="An identity card copy was found in the documents; it is withheld and never used as evidence", data={}))
    else:
        out.append(dict(base, event_date=received, kind="DOCUMENT", cause=None, detail=f"{d.doc_type} on file", data={}))
    return out


def make_redacted_samples(pdfs, docs, out_dir, gw, limit:int = 12):
    """Writes redacted page images (personal data blacked out) for a sample of scans, to show the image gateway working."""
    import cv2
    import pymupdf
    from .ocr import ocr_page
    wanted = []
    for doc in docs:
        if doc.method != "text" and (doc.doc_type == "IDCARD" or doc.fields.get("handwriting") or doc.fields.get("signature")):
            wanted.append(doc)
    seen = set()
    for doc in wanted:
        if len(seen) >= limit or (doc.file, doc.pages[0].index) in seen:
            continue
        seen.add((doc.file, doc.pages[0].index))
        pdf = pymupdf.open(next(pdf for pdf in pdfs if pdf.name == doc.file))
        o = ocr_page(pdf, doc.pages[0].index)
        from .documents import Page
        pg = Page(doc.pages[0].index, o.text, o.lines, "ocr", o.conf, o.rotation, o.width, o.height, o.image, doc.doc_type)
        img = redact_image(pg, gw)
        if img is not None:
            small = cv2.resize(img, None, fx=0.35, fy=0.35)
            cv2.imwrite(str(out_dir / f"{doc.file[:-4]}_p{doc.pages[0].index + 1}_redacted.png"), small)
