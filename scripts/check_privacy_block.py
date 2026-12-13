r"""
This shows which part of a draft prompt the privacy check treats as personal data.
Usage:  python scripts\check_privacy_block.py JOB_NUMBER INTENT "CUSTOMER MESSAGE"

1. build the same facts and procedure excerpts the draft step sends to the model
2. mask each part on its own
3. print the part name and the masked text around each token (the real value is never printed)
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fha.agent.agent import procedure_excerpts
from fha.llm.client import load_prompt
from fha.privacy.gateway import get_gateway
from fha.shipment.analyze import analyze, fact_sheet

#CONSTANT CONFIG
TOKEN_RE = re.compile(r"\[[A-Z]+_[A-Z0-9]+\]")
AROUND = 50


def show(part:str, text:str, gateway):
    """Prints the masked text around each token found in one part"""
    result = gateway.mask(text, "privacy_check")
    if result.text == text:
        # nothing new was masked, so the check would let this part through
        return 0
    kinds = {}
    for kind, count in result.found.items():
        if kind != "ORG":
            kinds[kind] = count
    if not kinds:
        return 0
    print(f"\n== {part}: {kinds}")
    for match in TOKEN_RE.finditer(result.text):
        start = max(0, match.start() - AROUND)
        end = min(len(result.text), match.end() + AROUND)
        print("   ..." + result.text[start:end].replace("\n", " ") + "...")
    return 1


def main():
    if len(sys.argv) != 4:
        print('usage: python scripts\\check_privacy_block.py <job> <intent> "<customer message>"')
        return
    job, intent, message = sys.argv[1], sys.argv[2], sys.argv[3]
    gateway = get_gateway()

    # step 1 : the same inputs as the draft step
    analysis = analyze(job)
    facts = fact_sheet(analysis)
    procedures = procedure_excerpts(analysis, intent)
    version, prompt = load_prompt("draft_reply")

    # step 2 and 3 : check each part on its own
    flagged = 0
    flagged += show("prompt text", prompt, gateway)
    flagged += show("customer message", gateway.mask_text(message, "telegram"), gateway)
    for key, value in facts.items():
        flagged += show(f"facts.{key}", json.dumps(value, ensure_ascii=False, default=str), gateway)
    for item in procedures:
        flagged += show(f"procedure {item['citation']['id']}", item["text"], gateway)
    print(f"\n{flagged} part(s) flagged for {job} ({version})")


if __name__ == "__main__":
    main()
