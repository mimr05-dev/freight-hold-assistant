"""
This is the privacy gateway. Everything passes through here before a model, a log or the search index sees it.

What it does to text (fields, e-mail bodies, OCR text, customer messages):
1. removes identity numbers (NRIC/MyKad, any 12-digit ID), bank account numbers and vehicle plates
2. replaces customer and partner company names with party tokens
3. replaces people's names, phone numbers, e-mail addresses and street addresses with vault tokens
4. catches names it has never seen by their context (Dear, Attn:, Signed:, pls call, Driver:)
The real values are kept only in the encrypted vault, so staff screens can show them again.
"""
import re
import threading
from dataclasses import dataclass, field

from .vault import get_vault

#CONSTANT CONFIG
NRIC_RE = re.compile(r"\b\d{6}\s?-\s?\d{2}\s?-\s?\d{4}\b")
ID12_RE = re.compile(r"(?<![\d/])\d{12}(?![\d/])")
IC_LABEL_RE = re.compile(r"\b(?:IC|NRIC|MyKad|Kad Pengenalan)\s*(?:No\.?)?\s*[:#]?\s*[\dA-Z-]{6,16}", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RES = [
    re.compile(r"\+\s?\d{1,3}[\s-]?\(?\d{1,4}\)?(?:[\s-]?\d{2,5}){1,3}"),
    re.compile(r"(?<![\w/.-])0\d{1,2}[\s-]\d{3,4}[\s-]?\d{3,4}(?![\w/])"),
    re.compile(r"(?<![\w/.-])01\d[\s-]?\d{7,8}(?![\w/])"),
    re.compile(r"(?<!\d)6?01\d{8,9}(?!\d)"),
]
# Phone numbers as OCR damages them: odd separators, a lost plus sign, letters stuck in front
LOOSE_PHONE_RE = re.compile(r"(?<![A-Za-z0-9/])(\+?\d(?:[\d \-\u00b7.]|\n(?=\d)){7,20}\d)(?![A-Za-z0-9/])")
PHONE_PREFIXES = ("601", "6001", "01", "603", "03", "62", "65", "66", "84", "86", "81", "82", "91", "61", "971", "49", "46", "44", "1", "28")
# OCR glues handwritten notes together, so the name and the phone number touch the words around them
HANDNOTE_RE = re.compile(r"\b(p[il1]s\s?c[a-z]{1,4})\s?([A-Za-z][a-z]{1,20})(?=\s?\d)")
GLUED_PHONE_RE = re.compile(r"(?<=[A-Za-z])(\+?6?01\d[\s\-\u00b7]?\d{3,4}[\s\-\u00b7]?\d{4})(?!\d)")
BANK_RE = re.compile(r"\b(?:Bank\s*)?A/?C(?:\s*No\.?)?\s*[:.]?\s*[\d][\d\s-]{5,}\d", re.I)
VEHICLE_RE = re.compile(r"\b(?:Vehicle|Lorry|Prime mover|No\.? kenderaan)\s*[:#]?\s*[A-Z]{1,3}\s?\d{1,4}\s?[A-Z]?\b", re.I)
ADDRESS_RE = re.compile(
    r"\b(?:Lot|No\.?)\s*\d+[A-Z]?\s*,?\s*(?:[A-Z][\w'.-]*\s?){0,6}(?:Jalan|Jln|Persiaran|Lorong|Road|Street|Strasse|Avenue|Industrial|Taman|Kawasan)"
    r"[^\n]{0,90}?(?:Malaysia|\b\d{5}\b[^\n,]{0,30}|Road,\s*[A-Z][a-z]+|Street,\s*[A-Z][a-z]+)", re.I)
ORG_SUFFIX = r"(?:Sdn\.?\s*Bhd\.?|Enterprise|Co\.?,?\s*Ltd\.?|GmbH|Pvt\.?\s*Ltd\.?|Pte\.?\s*Ltd\.?|Pty\.?\s*Ltd\.?|LLC|Inc\.?|\bAB\b|\bPT\b|Industries)"
ORG_RE = re.compile(r"\b((?:[A-Z][A-Za-z&'-]+\.?\s){1,5}" + ORG_SUFFIX + r")")
NAME_WORD = r"(?:[A-Z][a-zA-Z'-]+|[a-z]/[a-z]|bin|binti|bt|bte)"
TRIGGER_RE = re.compile(
    r"(?P<trig>\b(?i:Dear|Hi|Hello|Attn:?|Attention:?|Signed:?|Signed by|Driver signature[:.]?|Signature[:.]?|Driver:?|officer:?|Contact(?: person)?:?|pls call|please call|call|Regards,?|PIC:?|Handler:?|Sales:?|Encik|Puan|Cik|Mr\.?|Ms\.?|Mrs\.?|Dr\.?|Tuan)\s+)"
    r"(?P<name>" + NAME_WORD + r"(?:\s" + NAME_WORD + r"){0,4})")
TRIGGER_STOP = {"Sir", "Madam", "Valued", "Customer", "Customers", "Shipper", "Team", "All", "There", "Sir/Madam",
                "Boss", "Carrier", "The", "Please", "Pls", "For", "Us", "Me", "Our", "Your", "Customs", "Kastam",
                "Officer", "SMK", "Selat", "Bestari", "Logistics", "Operations", "Executive", "Port", "Westports",
                "Northport", "Tel", "HP", "Fax", "Contact"}
NAME_PART_SKIP = {"bin", "binti", "bt", "bte", "a/l", "a/p", "mohd", "muhammad", "siti", "nor", "nurul", "team",
                  "haulage", "notification", "admin", "sales", "line", "depot", "agency", "controller"}
SHORT_SURNAMES = {"lim", "tan", "lee", "ong", "goh", "koh", "teo", "liu", "ng", "wan"}
# OCR often drops the space after a label or before a/l and a/p
GLUED_LABEL_RE = re.compile(r"\b(Contact|Signed|Signature|Attn|Driver|Tel)(?=[A-Z][a-z])")
GLUED_PARENT_RE = re.compile(r"(?<=[a-z])(a/l|a/p)(?=[\s\[A-Z]|$)|(?<=[a-z])(binti|bin)(?=[A-Z\[])")
# column headings and form words that OCR can put after a signature label; they are never names
DOCUMENT_WORDS = {"code", "hs", "description", "quantity", "qty", "weight", "gross", "net", "total", "amount", "date",
                  "number", "no", "item", "unit", "price", "value", "remarks", "name", "page", "signature", "stamp"}
# words that are also first names, so a single one on its own is not masked
COMMON_WORDS = DOCUMENT_WORDS | {"soon"}
CORPORATE_WORDS = {"Sdn", "Bhd", "Ltd", "Co", "Enterprise", "Logistics", "Line", "Shipping", "Marine", "Container",
                   "Transport", "Haulage", "Port", "Westports", "Northport", "Customs", "Kastam", "Agency"}


@dataclass
class MaskResult:
    text: str
    found: dict = field(default_factory=dict)

    def add(self, kind:str):
        self.found[kind] = self.found.get(kind, 0) + 1


def _flex(name:str):
    # Builds a regex for a name that still matches when OCR drops or doubles spaces and dots.
    parts = [re.escape(p) for p in re.split(r"[\s.]+", name.strip()) if p]
    return r"[\s.]*".join(parts)


class Gateway:
    def __init__(self):
        self.vault = get_vault()
        self._lock = threading.Lock()
        self.reload()

    def reload(self):
        self.learned = 0
        g = self.vault.gazetteer()
        orgs = [entry for entry in g if entry["kind"] in ("CUSTOMER", "PARTY")]
        persons = []
        for entry in g:
            # skip names learned by mistake from document headings
            if entry["kind"] in ("PERSON", "STAFF") and entry["value"].split()[0].lower() not in DOCUMENT_WORDS:
                persons.append(entry)
        others = [entry for entry in g if entry["kind"] in ("PHONE", "EMAIL", "ADDRESS")]
        self.nric_values = [entry["value"] for entry in g if entry["kind"] == "NRIC"]
        self.org_map = {}
        for entry in sorted(orgs, key=lambda entry: -len(entry["value"])):
            self.org_map.setdefault(entry["value"].lower(), entry)
        self.org_re = self._alt([entry["value"] for entry in orgs])
        self.person_map = {}
        for entry in persons:
            self.person_map.setdefault(re.sub(r"[\s.]+", "", entry["value"].lower()), entry)
        values = sorted({entry["value"] for entry in persons if len(entry["value"].strip()) >= 3}, key=len, reverse=True)
        self.person_re = None
        self.glued_person_re = None
        if values:
            # the father's name after bin / binti / a/l / a/p belongs to the same person, even when OCR drops the spaces
            self.person_re = re.compile(r"(?<![\w])(" + "|".join(_flex(value) for value in values) + r")"
                                        r"(\s*(?:binti|bin|bte|bt|a/l|a/p)\s*[A-Za-z][\w!|']*)?(?![\w])", re.I)
        # full names of two or more words are distinctive enough to find even when OCR glues them to other text
        long_names = [value for value in values if len(value.split()) >= 2 and len(re.sub(r"\W", "", value)) >= 8]
        self.glued_person_re = re.compile("(" + "|".join(_flex(value) for value in long_names) + ")", re.I) if long_names else None
        first = {}
        for entry in persons:
            for tok in re.split(r"[\s]+", entry["value"]):
                if tok.lower() in NAME_PART_SKIP or tok.lower() in COMMON_WORDS or tok in CORPORATE_WORDS or "/" in tok:
                    continue
                if len(tok) >= 4 or tok.lower() in SHORT_SURNAMES:
                    first.setdefault(tok.lower(), set()).add(entry["token"])
        self.first_map = first
        self.first_re = re.compile(r"\b(" + "|".join(sorted((re.escape(key) for key in first), key=len, reverse=True)) + r")\b", re.I) if first else None
        self.other_map = {re.sub(r"\W", "", entry["value"].lower()): entry for entry in others}
        self.other_re = self._alt([entry["value"] for entry in others])
        # every phone number already in the vault, matched by its digits even when OCR splits or joins them
        self.known_phones = {}
        for kind, value in self.vault.all_values():
            digits = re.sub(r"\D", "", value)
            if kind == "PHONE" and 9 <= len(digits) <= 15:
                self.known_phones.setdefault(digits, value)
        patterns = []
        for digits in sorted(self.known_phones, key=len, reverse=True):
            patterns.append(r"[\s\-.\u00b7/=~_]{0,2}".join(digits))
        self.known_phone_re = re.compile(r"(?<!\d)(" + "|".join(patterns) + r")(?!\d)") if patterns else None

    @staticmethod
    def _alt(values:list[str]):
        values = sorted({value for value in values if len(value.strip()) >= 3}, key=len, reverse=True)
        if not values:
            return None
        return re.compile(r"(?<![\w])(" + "|".join(_flex(value) for value in values) + r")(?![\w])", re.I)

    # ---- the main entry point -------------------------------------------------------------
    def mask(self, text:str | None, source:str = ""):
        res = MaskResult(text or "")
        if not res.text:
            return res
        t = res.text

        # 1. Identity numbers, bank accounts and plates are removed outright; they are never needed.
        def drop(kind, label):
            def f(match):
                res.add(kind)
                return label
            return f
        t = GLUED_LABEL_RE.sub(r"\1 ", t)
        t = GLUED_PARENT_RE.sub(lambda match: " " + match.group(0), t)
        t = IC_LABEL_RE.sub(drop("NRIC", "[ID_REMOVED]"), t)
        t = NRIC_RE.sub(drop("NRIC", "[ID_REMOVED]"), t)
        for value in self.nric_values:
            t = re.sub(_flex(value), drop("NRIC", "[ID_REMOVED]"), t)
        t = BANK_RE.sub(drop("BANK", "[BANK_ACCOUNT_REMOVED]"), t)
        t = VEHICLE_RE.sub(drop("VEHICLE", "[VEHICLE_REMOVED]"), t)
        t = ID12_RE.sub(drop("IDNO", "[ID_REMOVED]"), t)

        t = HANDNOTE_RE.sub(lambda match: match.group(1) + " " + self._tok(res, "PERSON", match.group(2), source) + " ", t)
        t = GLUED_PHONE_RE.sub(lambda match: self._tok(res, "PHONE", match.group(1), source), t)

        # 2. E-mail addresses, then known phone numbers, e-mails and addresses from the gazetteer.
        t = EMAIL_RE.sub(lambda match: self._tok(res, "EMAIL", match.group(0), source), t)
        if self.other_re:
            t = self.other_re.sub(lambda match: self._gaz(res, self.other_map, re.sub(r"\W", "", match.group(0).lower()), "CONTACT"), t)

        # 3. Company names: known parties first, then anything that looks like a company.
        if self.org_re:
            t = self.org_re.sub(lambda match: self._org(res, match.group(0)), t)
        t = ORG_RE.sub(lambda match: match.group(0) if match.group(0).startswith("[") else self._tok(res, "ORG", match.group(0), source), t)

        # 4. People: known full names, names found by context, then known first names.
        if self.person_re:
            t = self.person_re.sub(lambda match: self._gaz(res, self.person_map, re.sub(r"[\s.]+", "", match.group(1).lower()), "PERSON"), t)
        if self.glued_person_re:
            t = self.glued_person_re.sub(lambda match: self._gaz(res, self.person_map, re.sub(r"[\s.]+", "", match.group(1).lower()), "PERSON"), t)
        t = TRIGGER_RE.sub(lambda match: self._trigger(res, match, source), t)
        if self.first_re:
            t = self.first_re.sub(lambda match: self._first(res, match.group(0)), t)

        # 5. Any remaining phone numbers and street addresses.
        for pattern in PHONE_RES:
            t = pattern.sub(lambda match: self._phone(res, match.group(0), source), t)
        t = LOOSE_PHONE_RE.sub(lambda match: self._loose_phone(res, match.group(1), source), t)
        if self.known_phone_re:
            t = self.known_phone_re.sub(lambda match: self._known_phone(res, match.group(0)), t)
        t = ADDRESS_RE.sub(lambda match: self._tok(res, "ADDRESS", match.group(0), source), t)
        res.text = t
        return res

    def mask_text(self, text:str | None, source:str = ""):
        return self.mask(text, source).text

    # ---- helpers ----------------------------------------------------------------------
    def _tok(self, res:MaskResult, kind:str, value:str, source:str):
        res.add(kind)
        return self.vault.tokenize(kind, value.strip(), source=source)

    def _gaz(self, res, mapping, key, kind):
        entry = mapping.get(key)
        res.add(kind)
        if entry and entry.get("token"):
            return entry["token"]
        return "[" + kind + "]"

    def _org(self, res, value):
        entry = self.org_map.get(value.lower())
        if entry is None:
            key = re.sub(r"[\s.]+", " ", value.lower()).strip()
            for k, v in self.org_map.items():
                if re.sub(r"[\s.]+", " ", k).strip() == key:
                    entry = v
                    break
        res.add(entry["kind"] if entry else "ORG")
        return entry["token"] if entry else self.vault.tokenize("ORG", value)

    def _trigger(self, res, match, source):
        name = match.group("name")
        words = name.split()
        # Keep words that are clearly not a name (Dear Sir, Hi team, Signed for the Carrier ...).
        while words and (words[0] in TRIGGER_STOP or words[0].startswith("[")):
            return match.group(0)
        kept = []
        for w in words:
            if w in TRIGGER_STOP or w in CORPORATE_WORDS or w.lower() in DOCUMENT_WORDS:
                break
            kept.append(w)
        if not kept:
            return match.group(0)
        rest = name[len(" ".join(kept)):]
        res.add("PERSON")
        key = re.sub(r"[\s.]+", "", " ".join(kept).lower())
        entry = self.person_map.get(key)
        if entry:
            tok = entry["token"]
        else:
            tok = self.vault.tokenize("PERSON", " ".join(kept), source=source)
            if len(kept) >= 2:
                self.vault.add_gazetteer("PERSON", " ".join(kept), tok)
                self.learned += 1
        return match.group("trig") + tok + rest

    def _first(self, res, value):
        toks = self.first_map.get(value.lower(), set())
        res.add("PERSON")
        return next(iter(toks)) if len(toks) == 1 else "[PERSON]"

    def _loose_phone(self, res, value, source):
        digits = re.sub(r"\D", "", value)
        has_sep = bool(re.search(r"[ \-\u00b7.\n]", value.strip()))
        if not (9 <= len(digits) <= 13) or not (value.startswith("+") or has_sep):
            return value
        if not digits.startswith(PHONE_PREFIXES) or re.fullmatch(r"\d{1,3}(\.\d{3})+(\.\d+)?", value):
            return value
        return self._tok(res, "PHONE", value, source)

    def _known_phone(self, res, value):
        original = self.known_phones.get(re.sub(r"\D", "", value))
        if original is None:
            return value
        res.add("PHONE")
        return self.vault.tokenize("PHONE", original)

    def _phone(self, res, value, source):
        digits = re.sub(r"\D", "", value)
        if len(digits) < 8 or len(digits) > 15:
            return value
        return self._tok(res, "PHONE", value, source)

    # ---- re-identification for staff screens --------------------------------------------
    TOKEN_RE = re.compile(r"\[(?:CUSTOMER|PARTY|PERSON|STAFF|PHONE|EMAIL|ADDRESS|ORG|CONTACT)_[A-Z0-9]+\]")

    def reveal(self, text:str):
        if not text:
            return text
        found = self.vault.reveal_many(self.TOKEN_RE.findall(text))
        return self.TOKEN_RE.sub(lambda match: found.get(match.group(0), match.group(0)), text)


_gw = None
_gw_lock = threading.Lock()


def get_gateway():
    global _gw
    with _gw_lock:
        if _gw is None:
            _gw = Gateway()
        return _gw


def reset_gateway():
    global _gw
    with _gw_lock:
        _gw = None


def mask(text:str | None, source:str = ""):
    return get_gateway().mask_text(text, source)
