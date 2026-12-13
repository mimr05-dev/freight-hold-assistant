r"""
This shows the text around each leak test finding, with the personal value itself hidden.
Usage:  python scripts\explain_leaks.py           (the app's data)
        python scripts\explain_leaks.py --eval    (the copy made by the last eval run)

1. point the settings at the data to check
2. run the leak test to get the places with findings
3. for each place, print the text around the match with every known name shown as <NAME>, every e-mail
   as <EMAIL> and every digit as #, so only the shape (spaces, dashes, line breaks) is shown
The output goes to data/leak_context.md, which stays out of git.
"""
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

#CONSTANT CONFIG
AROUND = 80
NRIC_RE = re.compile(r"\b\d{6}-?\d{2}-?\d{4}\b")


def use_eval_copy():
    """Points the settings at the newest eval copy"""
    copies = sorted(Path(tempfile.gettempdir()).glob("fha_eval_*"), key=lambda p: p.stat().st_mtime)
    if not copies:
        print("no eval copy found; run python -m fha.cli eval first")
        sys.exit(1)
    os.environ.update({"DATA_DIR": str(copies[-1]), "LOG_DIR": str(copies[-1] / "logs")})
    return copies[-1]


def shape(text:str):
    """Digits become # and line breaks become a visible mark"""
    return re.sub(r"\d", "#", text).replace("\n", " ↵ ")


def hide(text:str, name_re):
    """Hides every known name, e-mail address and digit in the text around a finding"""
    if name_re:
        text = name_re.sub("<NAME>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.\w+", "<EMAIL>", text)
    return shape(text)


def around(text:str, start:int, end:int, middle:str, name_re):
    before = hide(text[max(0, start - AROUND):start], name_re)
    after = hide(text[end:end + AROUND], name_re)
    return f"...{before}{middle}{after}..."


def phone_span(text:str, digits:str):
    """Start and end of the characters whose digits make up the phone number"""
    places = [i for i, item in enumerate(text) if item.isdigit()]
    joined = "".join(text[i] for i in places)
    at = joined.find(digits)
    if at < 0:
        return None
    return places[at], places[at + len(digits) - 1] + 1


def main():
    where = use_eval_copy() if "--eval" in sys.argv else ROOT / "data"
    from fha.privacy.gateway import get_gateway
    from fha.privacy.leaktest import _digits, _targets
    from fha.privacy.vault import get_vault

    # step 1 and 2 : the same values and places as the leak test
    values = get_vault().all_values()
    names = sorted({v for k, v in values if k in ("PERSON", "STAFF") and len(v) >= 6 and " " in v.strip()})
    name_kinds = {}
    for kind, value in values:
        if value in names:
            name_kinds.setdefault(value, set()).add(kind)
    gazetteer_names = {g["value"] for g in get_vault().gazetteer() if g["kind"] in ("PERSON", "STAFF")}
    phones = sorted({_digits(v) for k, v in values if k == "PHONE" and len(_digits(v)) >= 9})
    known = get_gateway().known_phones
    name_re = re.compile("|".join(re.escape(n) for n in names), re.I) if names else None

    # step 3 : the text around each finding
    lines = [f"# Leak context ({where})", ""]
    for place, text in _targets():
        if not text:
            continue
        if name_re:
            for match in name_re.finditer(text):
                value = next(n for n in names if n.lower() == match.group(0).lower())
                lines.append(f"- name in {place}: words {len(value.split())}, vault kinds {sorted(name_kinds.get(value, []))}, "
                             f"in gazetteer {value in gazetteer_names}")
                lines.append(f"    {around(text, match.start(), match.end(), '<NAME>', name_re)}")
        for digits in phones:
            span = phone_span(text, digits)
            if span:
                start, end = span
                lines.append(f"- phone in {place}: {len(digits)} digits, known to the gateway {digits in known}")
                lines.append(f"    {around(text, start, end, '<' + shape(text[start:end]) + '>', name_re)}")
        for match in NRIC_RE.finditer(text):
            lines.append(f"- identity-number pattern in {place}")
            lines.append(f"    {around(text, match.start(), match.end(), '<' + shape(match.group(0)) + '>', name_re)}")
    if len(lines) == 2:
        lines.append("No findings.")
    out = ROOT / "data" / "leak_context.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(lines) - 2} lines)")


if __name__ == "__main__":
    main()
