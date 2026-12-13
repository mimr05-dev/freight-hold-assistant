"""
This is the shipment analysis for one job: most likely cause, timeline, evidence, who pays and D&D.
All of it is plain code over the evidence events stored by ingest. The model only words the reply.

1. resolve      : find the job from a job, B/L or container number
2. hold windows : when each hold started and ended, from the evidence
3. pick_primary : the best supported cause, and whether the evidence is enough
4. D&D          : per container, then split by cause and who pays (dnd.py)
5. fact_sheet   : the small masked set of facts the drafting model may use
"""
import json
from datetime import date

from .. import db
from ..config import get_settings
from . import causes as C
from .dnd import compute
from .ids import find_refs, norm_cntr

#CONSTANT CONFIG
STATUS_TEXT = {"OPN": "open (vessel not yet arrived or not yet cleared)", "HLD": "held", "REL": "released, awaiting delivery",
               "CLS": "closed", "BKD": "booked (export)"}
AUTHORITY_ROLES = {"carrier", "terminal", "depot", "haulier", "customs"}
CUSTOMS_CAUSES = {"HS_QUERY", "VALUATION_QUERY", "CUSTOMS_EXAM", "DUTY_UNPAID", "DOC_MISMATCH"}
EXPORT_HOLD_BEFORE_CUTOFF = ["LATE_DOCS", "VGM_MISSING", "K2_QUERY", "EXPORT_PERMIT", "EMPTY_SHORTAGE"]


def resolve(ref_text:str):
    """Returns the job numbers a job, B/L or container reference points to."""
    refs = find_refs(ref_text)
    jobs = []
    for j in refs["jobs"]:
        if db.one("SELECT 1 FROM jobs WHERE job_no=?", (j,)):
            jobs.append(j)
    for b in refs["bls"]:
        r = db.one("SELECT job_no FROM jobs WHERE bl_no=?", (b,))
        if r:
            jobs.append(r["job_no"])
    for container in refs["containers"]:
        for r in db.rows("SELECT job_no FROM containers WHERE cntr_no=?", (norm_cntr(container),)):
            jobs.append(r["job_no"])
    return list(dict.fromkeys(jobs))


# ---------- helpers ----------
def _d(s):
    return date.fromisoformat(s[:10]) if s else None


def _score(event:dict):
    if event["data"].get("broadcast"):
        return 1
    if event["source_type"] == "email":
        role = event.get("sender_role")
        if role in AUTHORITY_ROLES or event["kind"] in ("HS_QUERY", "VALUATION_QUERY", "IMPORT_PERMIT", "EXPORT_PERMIT",
                                                     "DUTY_UNPAID", "CUSTOMS_EXAM", "K2_QUERY", "DO_HOLD_FREIGHT"):
            return 3
        return 3 if role == "internal" else 2
    if event["source_type"] == "document":
        return 3 if event["kind"] == "NOTICE" else 2
    if event["source_type"] == "field":
        return 2
    if event["source_type"] == "tracker":
        return 1
    return 1


def load(job_no:str):
    job = db.one("SELECT * FROM jobs WHERE job_no=?", (job_no,))
    evs = db.rows("SELECT e.*, m.sender_role FROM events e LEFT JOIN emails m ON e.source_type='email' AND m.file=e.source_id "
                  "WHERE e.job_no=? ORDER BY COALESCE(e.event_date,'9999'), e.id", (job_no,))
    for event in evs:
        event["data"] = json.loads(event.pop("data_json") or "{}")
    return {"job": job, "events": evs, "containers": db.rows("SELECT * FROM containers WHERE job_no=?", (job_no,)),
            "customs": db.one("SELECT * FROM customs WHERE job_no=?", (job_no,)),
            "permits": db.rows("SELECT * FROM permits WHERE job_no=?", (job_no,)),
            "charges": db.rows("SELECT * FROM charges WHERE job_no=? ORDER BY line", (job_no,)),
            "mismatches": db.rows("SELECT * FROM mismatches WHERE job_no=?", (job_no,)),
            "documents": db.rows("SELECT doc_id,file,page_from,page_to,doc_type,method,ocr_quality,readable,rotated,link_method,pii_flags,received_date FROM documents WHERE job_no=?", (job_no,))}


def _first_after(evs, kinds, after):
    for event in evs:
        if event["kind"] in kinds and event["event_date"] and (after is None or event["event_date"] >= after):
            return event
    return None


def hold_windows(data:dict, today:str):
    """Builds one window per cause: when the hold started, when it ended (or that it is still open), and its evidence."""
    job, evs = data["job"], data["events"]
    by_cause: dict = {}
    for event in evs:
        if event["cause"]:
            by_cause.setdefault(event["cause"], []).append(event)
    # A cut-off reminder followed by a missed cut-off means the documents were late.
    missed = [event for event in evs if event["kind"] == "MISSED_CUTOFF"]
    warn = [event for event in evs if event["kind"] == "LATE_DOCS_WARNING"]
    if missed and warn and "LATE_DOCS" not in by_cause:
        by_cause["LATE_DOCS"] = warn
    out = []
    discharge = min((container["discharge"] for container in data["containers"] if container["discharge"]), default=None)
    for cause, items in by_cause.items():
        dated = [event for event in items if event["event_date"]]
        start = min((event["event_date"] for event in dated), default=None)
        end, end_src = None, None
        if start:
            if cause in CUSTOMS_CAUSES or cause in ("IMPORT_PERMIT", "DO_HOLD_FREIGHT"):
                # The hold lasts until the container can actually be collected: D/O issued after customs release.
                x = _first_after(evs, ("RELEASED",), start) or _first_after(evs, ("CUSTOMS_RELEASED",), start)
            elif cause in ("EXPORT_PERMIT", "K2_QUERY", "VGM_MISSING"):
                # Without the permit, K2 or VGM the full box cannot be gated in, so the hold ends at gate-in.
                x = (_first_after(evs, ("GATE_IN",), start) or _first_after(evs, ("PERMIT_APPROVED",), start)
                     or _first_after(evs, ("K2_APPROVED",), start))
            else:
                x = None
            if x:
                end, end_src = x["event_date"], x["source_label"]
            else:
                until = [d for event in dated for d in (event["data"].get("dates") or []) if d and d >= start]
                if cause in ("CONSIGNEE_NOT_READY", "HAULIER_SHORTAGE", "EMPTY_SHORTAGE", "ROLLED", "LATE_DOCS", "VESSEL_DELAY") and until:
                    end, end_src = (until[0] if cause != "VESSEL_DELAY" else until[0]), "date given in the message"
                elif cause == "CONGESTION":
                    w = next((event["data"].get("window") for event in items if event["data"].get("window")), None)
                    if w:
                        start, end, end_src = w[0], w[1], "advisory window"
        status_open = end is None or end > today
        # D&D only counts hold days inside the free-time clock (from discharge for imports).
        clock_start = start
        if job["direction"] == "IMPORT" and discharge and start and start < discharge:
            clock_start = discharge
        days = (_d(end or today) - _d(clock_start)).days if clock_start else 0
        score = sum(_score(event) for event in items)
        out.append({"cause": cause, "label": C.label(cause), "start": start, "end": end, "end_source": end_src,
                    "open": status_open, "days": max(0, days), "score": score,
                    "sources": sorted({event["source_type"] for event in items}),
                    "evidence": [{"date": event["event_date"], "source": event["source_label"], "detail": event["detail"], "id": event["source_id"],
                                  "type": event["source_type"]} for event in items]})
    return out


def pick_primary(job:dict, windows:list[dict]):
    """Chooses the most likely cause. Returns (cause, evidence verdict, competing causes)."""
    if not windows:
        return None, "insufficient", []
    held = job["status"] in ("HLD", "OPN", "REL", "BKD")
    ranked = sorted(windows, key=lambda w: (
        (w["open"] if held else 0),
        w["score"] >= 3,
        w["cause"] not in C.NO_DND or not held,
        w["days"] if not held else 0,
        w["score"],
        w["start"] or ""), reverse=True)
    top = ranked[0]
    if top["score"] < 2:
        return top, "weak", ranked[1:]
    competing = [w for w in ranked[1:] if w["score"] >= 3 and w["open"] == top["open"] and w["cause"] not in C.NO_DND
                 and (held and w["open"])]
    return top, ("conflicting" if competing else "sufficient"), ranked[1:]


def timeline(data:dict):
    skip = {"TRACKER_REMARK", "CONFLICT", "DOCUMENT"}
    out = []
    seen = set()
    for event in data["events"]:
        if event["kind"] in skip or not event["event_date"]:
            continue
        key = (event["event_date"], event["kind"], event["detail"][:60])
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": event["event_date"], "event": event["detail"], "source": event["source_label"], "cause": event["cause"]})
    return out


def legacy_dnd(data:dict):
    lines = [charge for charge in data["charges"] if charge["code"] in ("DEM", "DET", "STO", "CRD")]
    return {"lines": lines, "total": round(sum(line["amount"] or 0 for line in lines if line["code"] in ("DEM", "DET")), 2),
            "storage": round(sum(line["amount"] or 0 for line in lines if line["code"] == "STO"), 2),
            "credits": round(sum(line["amount"] or 0 for line in lines if line["code"] == "CRD"), 2)}


def carrier_invoice(data:dict):
    for event in data["events"]:
        if event["kind"] == "DD_INVOICE":
            f = event["data"]
            try:
                return {"source": event["source_label"], "chargeable_days": int(f.get("days")), "free_days": int(f.get("free")),
                        "total": float(str(f.get("total")).replace(",", ""))}
            except (TypeError, ValueError):
                return None
    return None


def analyze(ref:str, today:str | None = None):
    today = today or get_settings().today
    jobs = resolve(ref)
    if not jobs:
        return {"found": False, "ref": ref, "message": "No job, B/L or container matches this reference."}
    job_no = jobs[0]
    cache_key = f"analysis:{job_no}:{today}:{db.one('SELECT value FROM ingest_meta WHERE key=?', ('version',)) or ''}"
    hit = db.one("SELECT value FROM cache WHERE key=?", (cache_key,))
    if hit:
        return json.loads(hit["value"])
    data = load(job_no)
    job = data["job"]
    windows = hold_windows(data, today)
    primary, verdict, others = pick_primary(job, windows)
    sail = None
    for w in windows:
        if w["cause"] in ("ROLLED", "LATE_DOCS", "VGM_MISSING") and w["end"]:
            sail = w["end"]
    for event in data["events"]:
        if event["kind"] == "MISSED_CUTOFF" and event["data"].get("dates"):
            sail = event["data"]["dates"][-1]
    holds = [{"cause": w["cause"], "start": w["start"], "end": w["end"], "days": w["days"], "evidence": w["evidence"][:2]}
             for w in windows if w["start"] and w["cause"] not in C.NO_DND and w["score"] >= 2]
    dnd = compute(job, data["containers"], holds, today, sail)
    conflicts = [{"detail": event["detail"], "source": event["source_label"]} for event in data["events"] if event["kind"] == "CONFLICT"]
    # A permit copy that disagrees with the permit table is a conflict worth showing.
    for event in data["events"]:
        if event["kind"] == "PERMIT_DOCUMENT":
            st = (event["data"].get("status") or "").upper()
            tbl = next((permit for permit in data["permits"] if permit["permit_no"] == event["data"].get("permit_no")), None)
            if tbl is None and data["permits"] and st:
                conflicts.append({"detail": f"Permit document {event['data'].get('permit_no')} ({st}) does not match the permit on file "
                                            f"({', '.join(permit['permit_no'] + ' ' + permit['status'] for permit in data['permits'])})",
                                  "source": event["source_label"]})
            elif tbl and st and ((st == "PENDING") != (tbl["status"] == "PND")):
                conflicts.append({"detail": f"Permit document says {st} but SE16_PRMMST says {tbl['status']}", "source": event["source_label"]})
    # A tracker remark that the system fields contradict is conflicting evidence, not a cause.
    if primary and primary["cause"] in ("IMPORT_PERMIT", "EXPORT_PERMIT") and set(primary["sources"]) == {"tracker"}:
        first_box = min((container["discharge"] or container["gate_out"] for container in data["containers"] if container["discharge"] or container["gate_out"]), default=None)
        appr = [permit for permit in data["permits"] if permit["status"] == "APR" and permit["approved"]]
        if appr and first_box and all(permit["approved"] <= first_box for permit in appr):
            conflicts.append({"detail": f"Tracker says a permit is pending, but SE16_PRMMST shows {appr[0]['permit_no']} approved on "
                                        f"{appr[0]['approved']}, before the container arrived", "source": "SE16_PRMMST.txt / Ops_Tracker.xlsx"})
            verdict = "conflicting"
    missing = []
    for doc in data["documents"]:
        if not doc["readable"]:
            missing.append(f"{doc['file']} (pages {doc['page_from']}-{doc['page_to']}) is an unreadable scan; check the original")
    if verdict == "insufficient":
        missing.append("No email, notice, remark or field on file states why this shipment is held or delayed")
    if verdict == "weak":
        missing.append("The only evidence is an ops tracker remark; no email, notice or system field confirms it")
    leg = legacy_dnd(data)
    inv = carrier_invoice(data)
    checks = []
    if dnd["total"] and leg["total"] and abs(dnd["total"] - leg["total"]) > 0.5:
        checks.append(f"Calculated D&D RM {dnd['total']:,.2f} differs from the amount billed in LEGACY_CHARGES (RM {leg['total']:,.2f})")
    if inv and abs(inv["total"] - dnd["total"]) > 0.5 and not dnd["running"]:
        checks.append(f"Carrier invoice total RM {inv['total']:,.2f} differs from the calculated RM {dnd['total']:,.2f}")
    result = {
        "found": True, "job_no": job_no, "other_matches": jobs[1:], "direction": job["direction"],
        "customer": job["customer_token"], "party_id": job["party_id"], "bl_no": job["bl_no"], "carrier": job["carrier"],
        "vessel": job["vessel"], "eta": job["eta"], "terminal": job["terminal"], "status": job["status"],
        "status_text": STATUS_TEXT.get(job["status"], job["status"]), "goods": job["goods"],
        "containers": [{k: container[k] for k in ("cntr_no", "size", "discharge", "gate_out", "gate_in", "empty_return")} for container in data["containers"]],
        "primary_cause": None if not primary or verdict == "insufficient" else {
            "code": primary["cause"], "label": primary["label"], "open": primary["open"], "start": primary["start"],
            "end": primary["end"], "responsible": C.party(primary["cause"]), "paid_by": C.paid_by(primary["cause"]),
            "procedure": C.procedure(primary["cause"]), "customer_wording": C.customer_wording(primary["cause"]),
            "evidence": primary["evidence"]},
        "evidence_verdict": verdict,
        "other_causes": [{"code": w["cause"], "label": w["label"], "open": w["open"], "start": w["start"], "end": w["end"],
                          "score": w["score"], "evidence": w["evidence"][:3]} for w in others],
        "timeline": timeline(data), "dnd": dnd, "billed": leg, "carrier_invoice": inv, "dnd_checks": checks,
        "mismatches": data["mismatches"], "conflicts": conflicts, "missing_evidence": missing,
        "customs": data["customs"], "permits": data["permits"], "documents": data["documents"],
        "tracker": [event["detail"] for event in data["events"] if event["kind"] == "TRACKER_REMARK"],
    }
    db.get_conn().execute("INSERT OR REPLACE INTO cache(key,value,created_at) VALUES(?,?,?)",
                          (cache_key, json.dumps(result, default=str), db.now_iso()))
    return result


def money(amount):
    """Amount written the way customers read it, with RM, commas and two decimals"""
    return f"RM {float(amount or 0):,.2f}"


def fact_sheet(analysis:dict):
    """The minimum the drafting model needs: no names, no contacts, no raw documents (data minimisation)."""
    from ..privacy.gateway import get_gateway
    if not analysis.get("found"):
        return {"found": False}
    cause = analysis["primary_cause"]
    dnd_info = analysis["dnd"]
    gateway = get_gateway()
    evidence = []
    for i, event in enumerate((cause or {}).get("evidence", [])[:4]):
        # mask again before the text leaves the system, then shorten
        what = gateway.mask_text(event["detail"], "fact_sheet")
        evidence.append({"id": f"E{i + 1}", "date": event["date"], "what": what[:200]})
    if not cause:
        hold_now = "no hold reason is recorded"
    elif cause["open"]:
        hold_now = "still open: the shipment is still held for this reason"
    else:
        hold_now = f"resolved on {cause['end']}: the shipment is no longer held for this reason" if cause["end"] else "resolved"
    dnd = None
    if dnd_info["total"] or dnd_info.get("storage_total"):
        dnd = {"chargeable_days": dnd_info["chargeable_days"], "free_days": dnd_info["free_days"], "total_rm": dnd_info["total"],
               "total_text": money(dnd_info["total"]), "still_running": dnd_info["running"],
               "per_container": [{"container": container["container"], "chargeable_days": container["chargeable_days"], "amount_text": money(container["amount"])}
                                 for container in dnd_info["containers"]],
               "split": [{"cause": part["label"], "days": part["days"], "amount_rm": part["amount"], "amount_text": money(part["amount"]),
                          "paid_by": part["paid_by"]} for part in dnd_info["split"]],
               "storage_rm": dnd_info.get("storage_total", 0), "storage_text": money(dnd_info.get("storage_total", 0))}
    return {
        "job_no": analysis["job_no"], "direction": analysis["direction"], "bl_no": analysis["bl_no"], "status": analysis["status_text"],
        "eta": analysis["eta"],
        "containers": [{"container": container["cntr_no"], "left_port_on": container.get("gate_out"), "empty_returned_on": container.get("empty_return"),
                        "gated_in_on": container.get("gate_in")} for container in analysis["containers"]],
        "hold_now": hold_now,
        "cause": None if not cause else {"label": cause["label"], "customer_wording": cause["customer_wording"],
                                      "customer_wording_ms": C.MALAY_WORDING.get(cause["code"], ""), "still_open": cause["open"],
                                      "since": cause["start"], "resolved_on": cause["end"], "responsible_party": cause["responsible"],
                                      "procedure": cause["procedure"]},
        "evidence_verdict": analysis["evidence_verdict"],
        "evidence_ids": [f"E{i + 1}" for i in range(len(cause["evidence"]))] if cause else [],
        "evidence_summary": evidence,
        "dnd": dnd,
        "missing_or_conflicting": analysis["missing_evidence"] + [conflict["detail"] for conflict in analysis["conflicts"]][:3],
        "mismatches": [f"{mismatch['field']} differs between {mismatch['doc_a'].split()[0]} and {mismatch['doc_b'].split()[0]}" for mismatch in analysis["mismatches"] if mismatch["severity"] == "real"],
    }
