"""
This is where the PDFs are read: text PDFs directly, scans through local OCR.

1. read each page and decide its type (B/L, invoice, packing list, K1, permit, ID card, ...)
2. split a bundle of several documents into one document each
3. pull out the fields (consignee, weight, quantity, numbers)
4. withhold ID card pages and keep only a redacted image
5. link each document to a job
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from ..shipment.ids import find_refs, norm_job, parse_amount, parse_date
from .ocr import OcrLine, ocr_page

#CONSTANT CONFIG
DOC_TYPES = [
    ("IDCARD", r"IDENTITY\s*CARD|KAD\s*PENGENALAN|MYKAD"),
    ("NOTICE", r"(HOLD|RELEASE|EXAMINATION|INSPECTION|QUERY|ARRIVAL)\s*NOTICE|NOTIFICATION"),
    ("K1", r"FORM\s*K\s*[1Il]\b|DECLARATION\s+FORM\s+K[1Il]"),
    ("K2", r"FORM\s*K\s*2\b"),
    ("BL", r"BILL\s*OF\s*LADING"),
    ("INV", r"COMMERCIAL\s*IN\s*V?\s*OICE"),
    ("PL", r"PACKING\s*LIST"),
    ("DO", r"DELIVERY\s*ORDER"),
    ("PERMIT", r"PERMIT|LICEN[CS]E\s*APPLICATION|APPROVAL\s*LETTER"),
]
MIN_READABLE_CONF = 60.0


@dataclass
class Page:
    index: int
    text: str
    lines: list
    method: str
    conf: float
    rotation: int
    width: int
    height: int
    image: np.ndarray | None = None
    doc_type: str = "UNKNOWN"


@dataclass
class Doc:
    doc_id: str
    file: str
    pages: list
    doc_type: str
    fields: dict = field(default_factory=dict)

    @property
    def text(self):
        return "\n".join(page.text for page in self.pages)

    @property
    def method(self):
        return self.pages[0].method

    @property
    def conf(self):
        return float(np.mean([page.conf for page in self.pages]))

    @property
    def readable(self):
        return self.doc_type != "UNKNOWN" and (self.method == "text" or self.conf >= MIN_READABLE_CONF) and bool(self.key_fields())

    def key_fields(self):
        keys = {"BL": ["bl_no"], "INV": ["invoice_no"], "PL": ["invoice_ref", "bl_no"], "K1": ["decl_no"],
                "K2": ["decl_no"], "PERMIT": ["permit_no"], "DO": ["bl_no"], "NOTICE": ["reason"], "IDCARD": ["id_card"]}
        return [k for k in keys.get(self.doc_type, []) if self.fields.get(k)]


def page_type(text:str):
    head = " ".join(text.upper().split()[:40])
    for t, rx in DOC_TYPES:
        if re.search(rx, head):
            return t
    return "UNKNOWN"


def text_lines(page:pymupdf.Page):
    out = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            t = " ".join(span["text"] for span in line["spans"]).strip()
            if t:
                x0, y0, x1, y1 = line["bbox"]
                out.append(OcrLine(t, 100.0, (x0, y0, x1, y1)))
    out.sort(key=lambda l: (round(l.box[1] / 4), l.box[0]))
    return out


def read_pdf(path:Path, keep_images:bool = False):
    doc = pymupdf.open(path)
    pages = []
    for i, item in enumerate(doc):
        raw = item.get_text().strip()
        if len(raw.split()) >= 15:
            lines = text_lines(item)
            pages.append(Page(i, "\n".join(line.text for line in lines), lines, "text", 100.0, 0, item.rect.width, item.rect.height))
        else:
            other_line = ocr_page(doc, i)
            pages.append(Page(i, other_line.text, other_line.lines, "ocr:" + other_line.engine, other_line.conf, other_line.rotation, other_line.width, other_line.height,
                              other_line.image if keep_images else None))
    for page in pages:
        page.doc_type = page_type(page.text)
    return pages


def split_bundle(path:Path, pages:list[Page]):
    """A page with its own heading starts a new document; an unreadable page stays with the one before it."""
    docs, cur = [], None
    for page in pages:
        if cur is None or (page.doc_type != "UNKNOWN" and page.doc_type != cur.doc_type):
            cur = Doc(doc_id=f"{path.stem}#p{page.index + 1}", file=path.name, pages=[page], doc_type=page.doc_type)
            docs.append(cur)
        else:
            cur.pages.append(page)
            if cur.doc_type == "UNKNOWN":
                cur.doc_type = page.doc_type
    return docs


# ---- field extraction -----------------------------------------------------------------------
def value_below(lines:list, label:str, max_lines:int = 1):
    """Finds a label and returns the text written under it in the same column"""
    rx = re.compile(label, re.I)
    for i, line in enumerate(lines):
        match = rx.search(line.text)
        if not match:
            continue
        lx0, ly1 = line.box[0], line.box[3]
        if len(line.text) > 0 and match.start() > 0:
            # The label is not at the start of the line: estimate its x position from the character offset.
            lx0 = line.box[0] + (line.box[2] - line.box[0]) * match.start() / max(len(line.text), 1)
        height = max(line.box[3] - line.box[1], 1)
        below = [other_line for other_line in lines if other_line.box[1] >= ly1 - height * 0.3 and other_line.box[1] <= ly1 + height * 4 * max_lines
                 and abs(other_line.box[0] - lx0) <= height * 3 and other_line is not line]
        below.sort(key=lambda other_line: other_line.box[1])
        if below:
            return " ".join(other_line.text for other_line in below[:max_lines]).strip()
    return None


NUM = r"(\d[\d.,]*\d|\d)"


# ---------- helpers ----------
def _num(s):
    if s is None:
        return None
    s = s.strip()
    # 2.017.7 (OCR) or 2,017.7 both mean two thousand and seventeen point seven.
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+[.,]\d{1,2}", s):
        return float(re.sub(r"[.,]", "", s[:-2] if s[-2] in ".," else s[:-3]) + "." + re.split(r"[.,]", s)[-1])
    return parse_amount(s)


ORG_TAIL = re.compile(r"((?:[A-Z][A-Za-z&'.-]*\s?){1,6}?(?:Sdn\.?\s?Bhd\.?|Co\.?,?\s?Ltd\.?|GmbH|Pvt\.?\s?Ltd|Pte\.?\s?Ltd|Pty\.?\s?Ltd|LLC|Inc\.?|AB|PT|Enterprise))")


def org_name(s:str | None):
    # Keeps only the company name from a captured value (drops addresses, container numbers and contact lines)
    if not s:
        return None
    match = ORG_TAIL.search(s)
    return match.group(1).strip() if match else None


def extract_fields(d:Doc):
    t = d.text
    lines = [line for page in d.pages for line in page.lines]
    f: dict = {}
    refs = find_refs(t)
    f["containers"] = refs["containers"]
    f["bls"] = refs["bls"]
    f["jobs"] = refs["jobs"] + [norm_job("IM" + m) for m in re.findall(r"\b[1lI]M(26\d{4})\b", t)]
    if refs["bls"]:
        f["bl_no"] = refs["bls"][0]
    match = re.search(r"\b(RECEIVED|REC'D)\s*(\d{1,2}\s*[A-Z]{3}\s*\d{4})", t.upper())
    if match:
        f["received"] = parse_date(re.sub(r"\s+", " ", match.group(2)).title())
    if d.doc_type == "BL":
        match = re.search(NUM + r"\s*CARTONS", t, re.I)
        f["packages"] = _num(match.group(1)) if match else None
        match = re.search(NUM + r"\s*KGS", t, re.I)
        f["gross_kg"] = _num(match.group(1)) if match else None
        f["consignee"] = org_name(value_below(lines, r"CONS\s*IGNEE"))
        f["shipper"] = org_name(value_below(lines, r"^SHIPPER|\bSHIPPER\b(?!'S)"))
        f["notify"] = org_name(value_below(lines, r"NOTIFY\s*PARTY"))
        match = re.search(r"((?:TANJUNG|PELICAN|ORCHID|MERIDIAN)\s+[A-Z]+\s+V\.?\s?\w+)", t)
        f["vessel"] = match.group(1) if match else None
        match = re.search(r"Description of goods:\s*(.+)", t, re.I)
        f["goods"] = match.group(1).strip() if match else None
    elif d.doc_type == "INV":
        match = re.search(r"\b([SE]I-26-\d{4})\b", t)
        f["invoice_no"] = match.group(1) if match else None
        f["seller"] = org_name(value_below(lines, r"\bSELLER\b"))
        f["buyer"] = org_name(value_below(lines, r"\bBUYER\b"))
        qty = [int(q.replace(",", "")) for q in re.findall(r"type [A-Z]\s+([\d,]+)\s+[\d.]+\s+[\d,.]+", t)]
        f["qty_total"] = sum(qty) if qty else None
        match = re.search(r"TOTAL\s*\((\w+)\)\s*:\s*(\w+)\s*([\d,.]+)", t)
        if match:
            f["incoterm"], f["currency"], f["amount"] = match.group(1), match.group(2), _num(match.group(3))
    elif d.doc_type == "PL":
        match = re.search(r"\b([SE]I-26-\d{4})\b", t)
        f["invoice_ref"] = match.group(1) if match else None
        f["consignee"] = org_name(value_below(lines, r"CONS\s*IGNEE"))
        match = re.search(r"TOTAL:?\s*" + NUM + r"\s*cartons", t, re.I)
        f["cartons"] = _num(match.group(1)) if match else None
        match = re.search(r"Gross:?\s*" + NUM + r"\s*kg", t, re.I)
        f["gross_kg"] = _num(match.group(1)) if match else None
        match = re.search(r"Net:?\s*" + NUM + r"\s*kg", t, re.I)
        f["net_kg"] = _num(match.group(1)) if match else None
    elif d.doc_type in ("K1", "K2"):
        match = re.search(r"\b(K[12]/26/PKL/\d{7})\b", t)
        f["decl_no"] = match.group(1) if match else None
        f["party"] = org_name(value_below(lines, r"IMPORTER|EXPORTER"))
        match = re.search(r"\b(\d{8})\s+(.+?)\s+([\d,]+)\s*$", t, re.M)
        if match:
            f["hs_code"], f["goods"], f["quantity"] = match.group(1), match.group(2).strip(), _num(match.group(3))
        match = re.search(r"STATUS:\s*(.+)", t)
        f["status"] = match.group(1).strip() if match else None
    elif d.doc_type == "PERMIT":
        match = re.search(r"\b(PRM\s?\d{6})\b", t)
        f["permit_no"] = match.group(1).replace(" ", "") if match else None
        match = re.search(r"Status:\s*(\w+)", t, re.I)
        f["status"] = match.group(1).upper() if match else None
        f["applicant"] = org_name(value_below(lines, r"APPLICANT"))
        match = re.search(r"HS\s*(\d{8})", t)
        f["hs_code"] = match.group(1) if match else None
    elif d.doc_type == "DO":
        match = re.search(r"\b(DO\d{6})\b", t)
        f["do_no"] = match.group(1) if match else None
        f["deliver_to"] = org_name(value_below(lines, r"DELIVER\s*TO"))
        f["has_driver_id"] = bool(re.search(r"\bIC\b|Driver", t))
    elif d.doc_type == "NOTICE":
        match = re.search(r"Reason\s*:\s*(.+)", t)
        f["reason"] = match.group(1).strip() if match else None
        match = re.search(r"^(.*NOTICE.*)$", t, re.M)
        f["notice_type"] = match.group(1).strip() if match else None
        dates = re.findall(r"\b(\d{2}/\d{2}/\d{4})\b", t)
        f["date"] = parse_date(dates[0]) if dates else None
    elif d.doc_type == "IDCARD":
        f["id_card"] = True
    f["signature"] = bool(re.search(r"\bSigned\b|signature", t, re.I))
    f["handwriting"] = bool(re.search(r"\bp[il1]s\.?\s*ca[l1]", t, re.I))
    return f


# ---- image redaction (for showing scans to staff without exposing personal data) -------------
def redact_image(page:Page, gateway):
    """Blacks out lines that contain personal data, the signature area and handwritten notes. ID cards go fully black."""
    if page.image is None:
        return None
    img = cv2.cvtColor(page.image, cv2.COLOR_GRAY2BGR)
    if page.doc_type == "IDCARD":
        img[:] = 0
        cv2.putText(img, "ID CARD COPY REMOVED", (80, img.shape[0] // 2), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 6)
        return img
    for line in page.lines:
        masked = gateway.mask_text(line.text)
        hand = re.search(r"\bp[il1]s\.?\s*ca[l1]", line.text, re.I)
        sig = re.search(r"\bSigned\b", line.text, re.I)
        x0, y0, x1, y1 = [int(v) for v in line.box]
        if sig:
            h = y1 - y0
            cv2.rectangle(img, (x0 - 10, y0 - h * 5), (x1 + 10, y0), (0, 0, 0), -1)
        if masked != line.text or hand:
            cv2.rectangle(img, (x0 - 6, y0 - 6), (x1 + 6, y1 + 6), (0, 0, 0), -1)
    return img


def link_doc(f:dict, index:dict):
    """Links a document to a job using, in order: job number, B/L, container, declaration, invoice, permit."""
    for j in f.get("jobs", []):
        if j in index["jobs"]:
            return j, "job number in document"
    for b in f.get("bls", []):
        if b in index["bl"]:
            return index["bl"][b], "B/L number"
    for container in f.get("containers", []):
        if container in index["cntr"]:
            return index["cntr"][container], "container number"
    for key, idx, label in (("decl_no", "decl", "declaration number"), ("invoice_no", "invoice", "invoice number"),
                            ("invoice_ref", "invoice", "invoice reference"), ("permit_no", "permit", "permit number")):
        v = f.get(key)
        if v and v in index[idx]:
            return index[idx][v], label
    return None, "not linked"
