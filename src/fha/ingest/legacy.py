"""
This is where the old system's downloads are cleaned: the fixed-width reports, the SE16 tables and the Excel tracker.
"""
import csv
import io
import re
from pathlib import Path

import openpyxl

from ..shipment.ids import (carrier_of, find_refs, norm_cntr, norm_job, parse_amount, parse_date)

#CONSTANT CONFIG
JOB_LINE = re.compile(r"^((?:IM|EX)26\d{4})\s+([IE])\s+(.{1,23}?)\s+([A-Z]{4}26\d{6})\s+(.+?)\s+(\d\d\.\d\d\.\d{4})\s+(\w{3})\s*$")


def read_cp1252(path:Path):
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def parse_job_list(path:Path):
    out = []
    for line in read_cp1252(path).splitlines():
        m = JOB_LINE.match(line.rstrip())
        if not m:
            continue  # page headers, dashes, subtotals and page breaks
        job, d, cust, bl, vessel, eta, stat = m.groups()
        out.append({"job_no": job, "direction": "IMPORT" if d == "I" else "EXPORT", "customer_name": cust.strip(),
                    "bl_no": bl, "vessel": vessel.strip(), "eta": parse_date(eta), "status": stat,
                    "carrier": carrier_of(bl)})
    return out


def parse_container_list(path:Path):
    out = []
    for row in csv.reader(io.StringIO(read_cp1252(path)), delimiter=";"):
        if len(row) < 9 or not re.fullmatch(r"(IM|EX)26\d{4}", row[0].strip()):
            continue
        job, cntr, sz, ty, seal, disch, gout, gin, ertn = [c.strip() for c in row[:9]]
        out.append({"job_no": job, "cntr_no": norm_cntr(cntr), "raw": cntr, "size": sz, "type": ty, "seal": seal,
                    "discharge": parse_date(disch), "gate_out": parse_date(gout), "gate_in": parse_date(gin),
                    "empty_return": parse_date(ertn)})
    return out


def parse_charges(path:Path):
    out = []
    for row in csv.reader(io.StringIO(read_cp1252(path)), delimiter=";"):
        if len(row) < 9 or not re.fullmatch(r"(IM|EX)26\d{4}", row[0].strip()):
            continue  # header and TOTAL lines
        job, ln, code, desc, cur, amt, rate, inv, posted = [c.strip() for c in row[:9]]
        out.append({"job_no": job, "line": int(ln), "code": code, "description": desc, "currency": cur,
                    "amount": parse_amount(amt), "invoice": inv, "posted": parse_date(posted)})
    return out


def parse_se16(path:Path):
    lines = read_cp1252(path).splitlines()
    start = next(i for i, line in enumerate(lines) if "\t" in line)
    header = lines[start].split("\t")
    out = []
    for line in lines[start + 1:]:
        if not line.strip():
            continue
        vals = line.split("\t")
        vals += [""] * (len(header) - len(vals))
        out.append({h.strip(): v.strip() for h, v in zip(header, vals)})
    return out


TRACKER_COLS = {
    "job": ["job", "job no", "job no."],
    "customer": ["customer", "consignee", "company", "shipper"],
    "bl": ["bl", "b/l no", "booking/bl"],
    "containers": ["container", "cntr no", "cont #"],
    "eta": ["eta", "arrival", "eta pkl", "etd"],
    "status": ["status"],
    "remark": ["remarks", "remark", "notes", "status / remarks"],
    "pic": ["pic", "handler", "staff"],
    "contact": ["cust contact"],
    "cutoff": ["cut-off"],
}


def parse_tracker(path:Path):
    """Reads every sheet, finds its header row, and maps the different column names to one layout."""
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        header_row, cols, combined = None, {}, False
        for r in range(1, min(ws.max_row, 8) + 1):
            vals = [str(c.value).strip().lower() if c.value is not None else "" for c in ws[r]]
            if any(val in ("job", "job no", "job no.") for val in vals):
                header_row = r
                combined = "status / remarks" in vals
                for key, names in TRACKER_COLS.items():
                    for i, val in enumerate(vals):
                        if val in names:
                            cols[key] = i
                            break
                break
        if header_row is None:
            continue
        for r in range(header_row + 1, ws.max_row + 1):
            cells = [c.value for c in ws[r]]
            get = lambda k: cells[cols[k]] if k in cols and cols[k] < len(cells) else None
            job = get("job")
            if not job or not re.fullmatch(r"(?i)(IM|EX)26\d{4}", str(job).strip()):
                continue
            status, remark = get("status"), get("remark")
            if combined and remark:
                parts = str(remark).split(" - ", 1)
                status, remark = parts[0], (parts[1] if len(parts) > 1 else None)
            out.append({"sheet": ws.title, "row": r, "job_no": norm_job(str(job)),
                        "customer": (str(get("customer")).strip() if get("customer") else None),
                        "bl_no": (str(get("bl")).strip().upper() if get("bl") else None),
                        "containers": [norm_cntr(container) for container in find_refs(str(get("containers") or ""))["containers"]],
                        "eta": parse_date(get("eta")), "status": (str(status).strip() if status else None),
                        "remark": (str(remark).strip() if remark else None),
                        "pic": (str(get("pic")).strip() if get("pic") else None),
                        "contact": (str(get("contact")).strip() if get("contact") else None),
                        "cutoff": (str(get("cutoff")).strip() if get("cutoff") else None)})
    return out


def parse_party_master(path:Path):
    rows = parse_se16(path)
    return [{"party_id": row["PARTYID"], "name": row["NAME"], "ptype": row["PTYPE"], "country": row["COUNTRY"],
             "address": row.get("ADDR", ""), "regno": row.get("REGNO", ""), "nric": row.get("NRIC", ""),
             "contact": row.get("CONTACT", ""), "phone": row.get("PHONE", ""), "email": row.get("EMAIL", "")} for row in rows]


def match_party(name:str, parties:list[dict]):
    """Finds the party for a (possibly truncated or upper-case) customer name."""
    if not name:
        return None
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    best = None
    for party in parties:
        pk = re.sub(r"[^a-z0-9]", "", party["name"].lower())
        if pk == key:
            return party["party_id"]
        if key and pk.startswith(key) and len(key) >= 12:
            best = best or party["party_id"]
    return best
