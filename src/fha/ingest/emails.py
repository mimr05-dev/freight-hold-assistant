"""
This is where the .eml files are read and turned into evidence events.

1. read the headers and the plain text body
2. find which job the e-mail is about (job, B/L or container number)
3. match the body against the known e-mail templates to get the event and its dates
"""
import email
import re
from datetime import datetime
from email import policy
from email.utils import parsedate_to_datetime, getaddresses
from pathlib import Path

from ..shipment.ids import find_refs, parse_date

#CONSTANT CONFIG
D = r"(\d{1,2}/\d{1,2}(?:/\d{4})?)"


def _d(s:str, ref_year:int = 2026):
    if not s:
        return None
    if s.count("/") == 1:
        s = f"{s}/{ref_year}"
    return parse_date(s)


# Each rule: (category, cause or event kind, regex over the body, fields to keep)
RULES = [
    ("info", "SHIPMENT_ADVICE", r"opened the job for your (?P<direction>import|export) shipment: (?P<goods>.+?), (?P<qty>[\d,]+) units, \d+ container\(s\): (?P<cntrs>.+?)\. (?:Shipper|Buyer): (?P<counterparty>.+?)\. Vessel (?P<vessel>[A-Z ]+ V\.\w+) \((?P<carrier>[^)]+)\)"),
    ("info", "PRE_ALERT", r"Vessel (?P<vessel>[A-Z ]+?) V?\.?(?P<voy>\w+) ETA Port Klang \((?P<terminal>.+?\)?)\) " + D + r"\. Free time \(combined D&D\) is (?P<free>\d+) days"),
    ("release", "RELEASED", r"Customs release obtained and D/O issued for (?P<cntrs>.+?)\. Haulier can collect from (?P<terminal>.+?)\. Free time ends " + D),
    ("dnd", "DD_INVOICE", r"D&D invoice for B/L (?P<bl>\w+)\. Discharge date " + D + r", empty return " + D + r"\. Combined free time (?P<free>\d+) days, (?P<days>\d+) chargeable day\(s\)\. Total RM (?P<total>[\d,]+\.\d{2})"),
    ("info", "FREE_TIME_WARNING", r"free time ends " + D),
    ("hold", "HS_QUERY", r"Tariff classification of '(?P<goods>.+?)' declared under HS (?P<hs>\d+) is doubtful.*?suggests HS (?P<newhs>\d+)"),
    ("hold", "VALUATION_QUERY", r"declared CIF value is lower than reference price for HS (?P<hs>\d+)"),
    ("hold", "CUSTOMS_EXAM", r"(?P<cntrs>\S+) selected for physical examination at (?P<terminal>.+?\)?) \(K1 (?P<job>\w+)\)\. Examination scheduled " + D),
    ("hold", "IMPORT_PERMIT", r"The (?P<permit>.+?) for (?P<goods>.+?) has not been approved\. Agency requested additional documents"),
    ("hold", "EXPORT_PERMIT", r"The (?P<permit>.+?) is still pending approval\. K2 cannot be approved"),
    ("hold", "K2_QUERY", r"K2 export declaration queried - (?P<reason>.+?)\."),
    ("hold", "DUTY_UNPAID", r"Import duty and SST payable; release only after payment"),
    ("hold", "DO_HOLD_FREIGHT", r"D/O for B/L (?P<bl>\w+) cannot be released\. Ocean freight"),
    ("hold", "DO_HOLD_FREIGHT", r"freight under B/L (?P<bl>\w+) is unpaid"),
    ("hold", "DO_HOLD_FREIGHT", r"D/O pending, outstanding charges at origin"),
    ("hold", "PERMIT_PENDING", r"Application still processing, no approval number yet"),
    ("hold", "DOC_MISMATCH", r"B/L details do not match the invoice / packing list \((?P<fields>.+?)\)"),
    ("hold", "DOC_MISMATCH", r"waiting for the shipper to amend the B/L"),
    ("hold", "VESSEL_DELAY", r"(?P<vessel>[A-Z ]+ V\.\w+) is delayed due to (?P<reason>.+?)\. Revised ETA Port Klang: " + D + r" \(previously " + D + r"\)"),
    ("hold", "CONGESTION", r"high yard utilisation.*?delays of up to (?P<days>\d+) days"),
    ("hold", "CONSIGNEE_NOT_READY", r"warehouse is full until " + D),
    ("hold", "HAULIER_SHORTAGE", r"no trailer available.*?Earliest pickup " + D),
    ("hold", "ROLLED", r"cargo is rolled to the next sailing " + D),
    ("hold", "MISSED_CUTOFF", r"did not make cut-off for (?P<vessel>.+?)\. Cargo will be loaded on the next available sailing " + D),
    ("hold", "LATE_DOCS", r"documents received after the cut-off\. Cargo will go on next vessel " + D),
    ("hold", "LATE_DOCS_WARNING", r"cut-off is " + D + r"\. We still do not have the final invoice"),
    ("hold", "VGM_MISSING", r"not received the VGM"),
    ("hold", "EMPTY_SHORTAGE", r"no empty (?P<ctype>\w+) available at our .*?depot until " + D),
    ("info", "DD_STAFF_REPLY", r"D&D of RM (?P<amount>[\d,.]+) billed by carrier|attached the carrier D&D invoice"),
    ("chase", "CUSTOMER_CHASE", r"(?i)reason for the delay|advise ETA of delivery|boleh update|gate out time|any news|pls check this one|where is my container|still waiting|any update|update please"),
    ("attachment", "ATTACHMENT_REF", r"(?i)see attached|see the forwarded|pls see attached|see attachment"),
]
NOISE = r"(?i)lunch|holiday|public holidays|maintenance|quotation|tariff update|revised terminal handling"
COMPILED = [(c, k, re.compile(p, re.S)) for c, k, p in RULES]


def sender_role(addr:str):
    a = (addr or "").lower()
    if "selatbestari" in a:
        return "internal"
    if "-agency" in a:
        return "carrier"
    if "terminalops" in a:
        return "terminal"
    if "depot" in a:
        return "depot"
    if "srirakyat" in a or "haulage" in a:
        return "haulier"
    if "customs" in a or "smk" in a:
        return "customs"
    if "misc.example" in a:
        return "unknown"
    return "external"


def parse_eml(path:Path):
    msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    part = msg.get_body(preferencelist=("plain",))
    body = part.get_content() if part else ""
    try:
        sent = parsedate_to_datetime(msg["Date"]).replace(tzinfo=None)
    except Exception:
        sent = None
    frm = getaddresses([msg.get("From", "")])
    to = getaddresses([msg.get("To", "")])
    content = body.split("\nBest regards")[0].split("\nRegards")[0]
    signature = body[len(content):]
    return {"file": path.name, "email_id": path.stem, "sent_at": sent.isoformat() if sent else None,
            "subject": str(msg.get("Subject", "")), "from_name": frm[0][0] if frm else "", "from_addr": frm[0][1] if frm else "",
            "to_name": to[0][0] if to else "", "to_addr": to[0][1] if to else "",
            "body": body, "content": content.strip(), "signature": signature}


def classify(mail:dict):
    """Returns the events found in one email. A forwarded e-mail can carry more than one"""
    text = mail["content"]
    year = int(mail["sent_at"][:4]) if mail["sent_at"] else 2026
    out = []
    for cat, kind, rx in COMPILED:
        match = rx.search(text)
        if not match:
            continue
        g = {key: value for key, value in match.groupdict().items() if value}
        dates = [x for x in match.groups() if x and re.fullmatch(r"\d{1,2}/\d{1,2}(?:/\d{4})?", x)]
        g["dates"] = [_d(date, year) for date in dates]
        out.append({"category": cat, "kind": kind, "fields": g})
        if cat in ("info", "dnd", "release") and kind != "FREE_TIME_WARNING":
            break
    kinds = {e["kind"] for e in out}
    if "LATE_DOCS" in kinds or "MISSED_CUTOFF" in kinds:
        out = [e for e in out if e["kind"] != "LATE_DOCS_WARNING"] + [e for e in out if e["kind"] == "LATE_DOCS_WARNING"][:0]
    if not out and re.search(NOISE, mail["subject"] + " " + text):
        out.append({"category": "noise", "kind": "NOT_SHIPMENT", "fields": {}})
    if not out:
        out.append({"category": "other", "kind": "UNCLASSIFIED", "fields": {}})
    return out


def email_refs(mail:dict):
    return {"subject": find_refs(mail["subject"]), "body": find_refs(mail["content"])}


VESSEL_CUST_RE = re.compile(r"(?P<vessel>(?:TANJUNG|PELICAN|ORCHID|MERIDIAN) [A-Z]+) V\.(?P<voy>\w+)\s*/\s*(?P<cust>[^-\n]+?)(?:\s+-\s+|$)")
VESSEL_RE = re.compile(r"(?P<vessel>(?:TANJUNG|PELICAN|ORCHID|MERIDIAN) [A-Z]+)\s+V?\.?(?P<voy>\d+[A-Z])")
TERMINAL_RE = re.compile(r"(?i)(westport|northpor)")


def terminal_code(text:str):
    match = TERMINAL_RE.search(text or "")
    if not match:
        return None
    return "WPT" if match.group(1).lower().startswith("west") else "NPT"


def to_date(s:str | None):
    return datetime.fromisoformat(s).date() if s else None
