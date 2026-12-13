"""
This is where the B/L, invoice, packing list and declaration of one job are compared: consignee, weight and quantity.
Real differences are flagged. Cosmetic ones (Sdn. Bhd. against Sdn Bhd, capitals, rounding, OCR noise) are not.
"""
import re
from difflib import SequenceMatcher

#CONSTANT CONFIG
WEIGHT_TOLERANCE = 0.03  # 3 %: in this data, rounding/tare noise is under 1.5 % and real errors are over 10 %
TRUSTED_OCR_CONF = 80.0


def norm_name(s:str | None):
    s = (s or "").lower()
    s = re.sub(r"\bsdn\.?\s*bhd\.?", "sdn bhd", s)
    s = re.sub(r"\bco\.?,?\s*ltd\.?", "co ltd", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(s.split())


def names_differ(a:str | None, b:str | None):
    """Returns 'real', 'cosmetic' or None (same)."""
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return None
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return "cosmetic" if (a or "").strip() != (b or "").strip() else None
    ta, tb = set(na.split()), set(nb.split())
    extra = (ta ^ tb)
    # OCR noise changes letters inside words; a real difference adds or removes whole words.
    if SequenceMatcher(None, na, nb).ratio() >= 0.9 and len(ta) == len(tb):
        return "cosmetic"
    if extra:
        return "real"
    return None


# ---------- helpers ----------
def _best(docs, dtype):
    cands = [doc for doc in docs if doc.doc_type == dtype and doc.readable]
    if not cands:
        return None
    cands.sort(key=lambda d: (d.method == "text", d.conf), reverse=True)
    return cands[0]


def _label(d):
    return f"{d.doc_type} {d.doc_id}"


def find_mismatches(docs, idx, job_by_no, parties):
    from ..ingest.documents import link_doc
    by_job: dict = {}
    for doc in docs:
        key, _ = link_doc(doc.fields, idx)
        if key:
            by_job.setdefault(key, []).append(doc)
    out = []
    for key, value in by_job.items():
        job = job_by_no.get(key)
        if not job:
            continue
        bl, inv, pl = _best(value, "BL"), _best(value, "INV"), _best(value, "PL")
        decl = _best(value, "K1" if job["direction"] == "IMPORT" else "K2")

        def add(field, da, va, db, vb, sev, note=""):
            trust = all(x.method == "text" or x.conf >= TRUSTED_OCR_CONF for x in (da, db))
            out.append({"job_no": key, "field": field, "doc_a": _label(da), "value_a": va, "doc_b": _label(db), "value_b": vb,
                        "severity": sev if (trust or sev != "real") else "unverified",
                        "note": note or ("" if trust else "one document is a low-confidence scan; check the original")})

        # Consignee (imports) or shipper (exports) named on each document.
        if job["direction"] == "IMPORT":
            names = [(bl, bl and bl.fields.get("consignee")), (inv, inv and inv.fields.get("buyer")),
                     (pl, pl and pl.fields.get("consignee")), (decl, decl and decl.fields.get("party"))]
            fname = "consignee"
        else:
            names = [(bl, bl and bl.fields.get("shipper")), (inv, inv and inv.fields.get("seller")),
                     (decl, decl and decl.fields.get("party"))]
            fname = "shipper/exporter"
        names = [(d, v) for d, v in names if d and v]
        if names:
            ref_d, ref_v = names[0]
            for doc, v in names[1:]:
                sev = names_differ(ref_v, v)
                if sev:
                    add(fname, ref_d, ref_v, doc, v, sev, "" if sev == "real" else "spelling/format only")
        # Gross weight: B/L vs packing list.
        if bl and pl and bl.fields.get("gross_kg") and pl.fields.get("gross_kg"):
            a, b = bl.fields["gross_kg"], pl.fields["gross_kg"]
            diff = abs(a - b) / max(a, b)
            if diff > WEIGHT_TOLERANCE:
                add("gross weight (kg)", bl, a, pl, b, "real", f"differs by {diff * 100:.1f}%")
            elif a != b:
                add("gross weight (kg)", bl, a, pl, b, "cosmetic", f"differs by {diff * 100:.1f}% (within tolerance)")
        # Package count: B/L vs packing list.
        if bl and pl and bl.fields.get("packages") and pl.fields.get("cartons"):
            if bl.fields["packages"] != pl.fields["cartons"]:
                add("packages/cartons", bl, bl.fields["packages"], pl, pl.fields["cartons"], "real")
        # Quantity: invoice vs declaration.
        if inv and decl and inv.fields.get("qty_total") and decl.fields.get("quantity"):
            if int(inv.fields["qty_total"]) != int(decl.fields["quantity"]):
                # Item lines read by OCR are easily missed, so a scanned invoice total is only a hint.
                sev = "real" if inv.method == "text" else "unverified"
                add("quantity (units)", inv, inv.fields["qty_total"], decl, decl.fields["quantity"], sev,
                    "" if sev == "real" else "invoice is a scan; item lines may be missing - check the original")
    return out
