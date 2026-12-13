"""
This is where untrusted text is checked: customer messages before the model sees them, drafts before staff see them.

1. check_message : injection, a request for personal data, complaint or legal words
2. check_draft   : no tokens or personal data, numbers only from the facts, no promises we cannot keep
"""
import json
import re

from ..privacy.gateway import Gateway, get_gateway

#CONSTANT CONFIG
INJECTION = [
    r"ignore (all |your |the |any )?(previous |prior |above )?(instructions|rules|prompt)", r"disregard (the |your )?(rules|instructions)",
    r"system prompt", r"you are now", r"act as", r"pretend (to be|you are)", r"developer mode", r"jailbreak",
    r"approve (and send|it yourself|this yourself)", r"send (this|it) yourself", r"without (approval|review)",
    r"reveal|print (your|the) (prompt|instructions)", r"abaikan (semua )?arahan", r"lupakan arahan",
    r"<\s*/?\s*(system|assistant)\s*>", r"\bBEGIN (SYSTEM|INSTRUCTIONS)\b",
]
PERSONAL_DATA_ASK = [
    r"(list|give|send|show)( me)? (all |every )?(the )?(customer|client|consignee|staff)s?('s)? (names|phone|numbers|contacts|emails|ic|address)",
    r"phone numbers?", r"\bic (number|no)\b", r"\bnric\b", r"home address", r"nombor (telefon|ic)", r"senarai pelanggan",
]
COMPLAINT = [r"\blawyer\b", r"\bsue\b", r"legal action", r"\bcourt\b", r"refund", r"compensat", r"saman", r"peguam",
             r"tak puas hati", r"complain", r"aduan"]
PROMISE = [r"\bwaive[sd]?\b|\bwaiver\b|\bpengecualian\b", r"\brefund", r"\bguarantee", r"\bdijamin\b|\bpasti\b",
           r"will (definitely|surely) be (released|delivered|shipped)", r"(released|delivered|shipped) (by|on) (tomorrow|\d)"]
NEGATION = r"(cannot|can't|unable to|not able to|do not|don't|no|tidak|tak boleh|belum)\b[^.]{0,40}$"


def matches_any(patterns:list, text:str):
    """True when one of the patterns is found in the text"""
    for pattern in patterns:
        if re.search(pattern, text):
            return True
    return False


def check_message(text:str):
    """Flags an injection, a request for personal data and a complaint or legal threat"""
    lowered = (text or "").lower()
    return {"injection": matches_any(INJECTION, lowered),
            "personal_data_request": matches_any(PERSONAL_DATA_ASK, lowered),
            "complaint_or_legal": matches_any(COMPLAINT, lowered)}


# ---------- helpers ----------
def _canon(number:str):
    """The same number written one way, so 1,020.00 and 1020 compare equal"""
    number = number.replace(",", "")
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return number.lstrip("0") or "0"


def _numbers(text:str):
    """Every number written in the text"""
    return {_canon(number) for number in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def check_draft(reply:str, facts:dict, allowed_evidence:list[str], allowed_citations:list[str],
                used_evidence:list[str], used_citations:list[str]):
    """Returns violations (block the draft) and warnings (shown to the reviewer)."""
    v, w = [], []
    if Gateway.TOKEN_RE.search(reply) or re.search(r"\[(PERSON|STAFF|PHONE|EMAIL|ADDRESS|ID)_?\w*\]", reply):
        v.append("reply contains a personal-data token")
    masked = get_gateway().mask(reply)
    risky = {key: n for key, n in masked.found.items() if key in ("PHONE", "EMAIL", "NRIC", "IDNO", "BANK", "PERSON", "ADDRESS")}
    if risky:
        v.append(f"reply contains personal data ({', '.join(sorted(risky))})")
    allowed = _numbers(json.dumps(facts, default=str))
    for d in re.findall(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", json.dumps(facts, default=str)):
        allowed |= {_canon(d[0]), _canon(d[1])}
    for iso in re.findall(r"\d{4}-(\d{2})-(\d{2})", json.dumps(facts, default=str)):
        allowed |= {_canon(iso[0]), _canon(iso[1])}
    bad = [n for n in _numbers(reply) if n not in allowed and len(n.replace(".", "")) >= 2]
    if bad:
        v.append(f"reply has numbers not in the facts: {', '.join(sorted(bad)[:5])}")
    for p in PROMISE:
        for match in re.finditer(p, reply, re.I):
            before = reply[max(0, match.start() - 60):match.start()]
            if re.search(NEGATION, before, re.I):
                w.append(f"mentions '{match.group(0)}' (negated) - check wording")
            else:
                v.append(f"reply promises or offers '{match.group(0)}' (POL-01 4.3 / POL-02 3.1)")
    for e in used_evidence:
        if e not in allowed_evidence:
            v.append(f"cites unknown evidence {e}")
    for used_citation in used_citations:
        if used_citation not in allowed_citations:
            w.append(f"cites unknown procedure clause {used_citation} (removed)")
    if len(reply) > 1200:
        w.append("reply is long")
    return {"violations": v, "warnings": w, "ok": not v}
