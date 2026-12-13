"""
This is where job, B/L and container numbers are cleaned and found in messy text.
"""
import re
from datetime import date, datetime

#CONSTANT CONFIG
JOB_RE = re.compile(r"\b((?:IM|EX)\s?26\d{4})\b", re.I)
BL_RE = re.compile(r"\b((?:MRDN|ORCH|PLCN|TJMR)\s?26\d{6})\b", re.I)
# Owner code + 6 digits + check digit, written as ABCU1234567, ABCU 123456 7, ABCU-1234567 or abcu1234567.
CNTR_RE = re.compile(r"\b([A-Z]{3}U)[\s-]?(\d{6})[\s-]?(\d)\b", re.I)
CARRIER_BY_PREFIX = {"MRDN": "MRDN", "ORCH": "ORCH", "PLCN": "PLCN", "TJMR": "TJMR"}
CARRIER_BY_VESSEL = {"MERIDIAN": "MRDN", "ORCHID": "ORCH", "PELICAN": "PLCN", "TANJUNG": "TJMR"}


def norm_job(text:str):
    return re.sub(r"\s", "", text).upper()


def norm_bl(text:str):
    return re.sub(r"\s", "", text).upper()


def norm_cntr(text:str):
    return re.sub(r"[^A-Za-z0-9]", "", text).upper()


def check_digit_ok(cntr:str):
    # ISO 6346 check digit. Letters map to 10..38 skipping multiples of 11.
    cntr = norm_cntr(cntr)
    if not re.fullmatch(r"[A-Z]{4}\d{7}", cntr):
        return False
    values, value = {}, 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if value % 11 == 0:
            value += 1
        values[ch] = value
        value += 1
    total = sum((values[item] if item.isalpha() else int(item)) * (2 ** i) for i, item in enumerate(cntr[:10]))
    return total % 11 % 10 == int(cntr[10])


def find_refs(text:str):
    """Returns the job, B/L and container numbers found in a piece of text, normalised and de-duplicated."""
    text = text or ""
    jobs = sorted({norm_job(match.group(1)) for match in JOB_RE.finditer(text)})
    bls = sorted({norm_bl(match.group(1)) for match in BL_RE.finditer(text)})
    cntrs = sorted({(match.group(1) + match.group(2) + match.group(3)).upper() for match in CNTR_RE.finditer(text)})
    return {"jobs": jobs, "bls": bls, "containers": cntrs}


def parse_date(text):
    """Reads the many date formats in the exports (dd.mm.yyyy, dd.mm.yy, dd/mm/yyyy, 03-Jul, Excel dates)."""
    if text is None or text == "":
        return None
    if isinstance(text, datetime):
        return text.date().isoformat()
    if isinstance(text, date):
        return text.isoformat()
    text = str(text).strip()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    match = re.fullmatch(r"(\d{1,2})[-\s]([A-Za-z]{3})", text)
    if match:
        try:
            return datetime.strptime(f"{match.group(1)} {match.group(2)} 2026", "%d %b %Y").date().isoformat()
        except ValueError:
            return None
    return None


def parse_amount(text):
    """Reads amounts like '1.320,00', '830,00-' (trailing minus) and 'RM 3,060.00'."""
    if text is None:
        return None
    text = str(text).strip().replace("RM", "").replace("MYR", "").strip()
    if not text:
        return None
    neg = text.endswith("-") or text.startswith("-")
    text = text.strip("-").strip()
    if re.fullmatch(r"[\d.]+,\d{1,2}", text):
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return None
    return -value if neg else value


def carrier_of(bl_or_vessel:str):
    text = (bl_or_vessel or "").upper()
    for key, value in CARRIER_BY_PREFIX.items():
        if text.startswith(key):
            return value
    for key, value in CARRIER_BY_VESSEL.items():
        if text.startswith(key):
            return value
    return None
