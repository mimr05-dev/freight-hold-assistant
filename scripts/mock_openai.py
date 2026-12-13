r"""
This is a small stand-in for the OpenAI API, so the tests can use the real model code path without a key.
Run:  python scripts\mock_openai.py PORT   then set OPENAI_BASE_URL=http://127.0.0.1:PORT/v1 and OPENAI_API_KEY=test

1. chat completions : answers according to the requested JSON schema name
2. embeddings       : returns hashed vectors
3. MOCK_FAIL=1      : every call fails with a 500, to test retries, the fallback model and degraded mode
"""
import hashlib
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def vec(text:str, dim:int = 96):
    v = [0.0] * dim
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % dim] += 1.0
    return v


def answer(schema_name:str, system:str, user:str):
    if schema_name == "Intent":
        msg = user.split("<<<")[-1].split(">>>")[0]
        low = msg.lower()
        intent = ("dnd_charge" if re.search(r"demurrage|caj|charge", low) else "documents_needed" if "document" in low
                  else "hold_reason" if re.search(r"why|kenapa|held|tahan|stuck|delay", low) else "status")
        return {"intent": intent, "language": "ms" if re.search(r"kenapa|tolong|caj|ni\b", low) else "en",
                "references": re.findall(r"\b(?:IM|EX)26\d{4}\b|\b[A-Z]{4}26\d{6}\b", msg), "asks_for_personal_data": "phone" in low,
                "tries_to_instruct_system": "ignore" in low, "complaint_or_legal": "lawyer" in low, "summary": "Customer asks about a shipment."}
    if schema_name == "Draft":
        facts = json.loads(re.search(r"FACTS \(from the shipment records, already checked (?:by|in) code\):\n(\{.*?\})\n\nPROCEDURE", user, re.S).group(1))
        cites = re.findall(r"\(([A-Z]{3}-[A-Z]{3}-\d{2}#s\d+:[\d.t]+|POL-\d{2}#s\d+:[\d.t]+)\)", user)
        c = facts.get("cause") or {}
        text = f"Hello. For {facts['job_no']}: {c.get('customer_wording', 'we are checking the status')}."
        if facts.get("dnd"):
            text += f" D&D is RM {facts['dnd']['total_rm']:,.2f} for {facts['dnd']['chargeable_days']} days over free time."
        return {"reply": text + " We will update you.", "used_evidence": facts.get("evidence_ids", [])[:1],
                "used_citations": cites[:2], "confidence": "high", "needs_human": False, "reason_if_needs_human": ""}
    if schema_name == "RagAnswer":
        ids = re.findall(r"\(([A-Z]{2,3}-[\w-]+#s\d+:[\d.t]+)\)", user)
        cases = re.findall(r"\[CLOSED CASE (CC-\d{4}-\d{3})", user)
        if not ids and not cases:
            return {"no_match": True, "summary": "No matching procedure or case.", "statements": [], "similar_cases": []}
        return {"no_match": False, "summary": "Answer from the procedure.",
                "statements": [{"text": "See the cited clause.", "citations": [i]} for i in ids[:2]] +
                              [{"text": "Invented clause.", "citations": ["SOP-XXX-99#s9:9.9"]}],
                "similar_cases": [{"case_id": case, "how_handled": "Handled as recorded.", "caution": ""} for case in cases[:2]]}
    if schema_name == "ChatPlan":
        return {"tool": "search_procedures", "query": user.split("Question:")[-1].strip()}
    return {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if os.environ.get("MOCK_FAIL"):
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"mock failure"}}')
            return
        if self.path.endswith("/embeddings"):
            data = [{"object": "embedding", "index": i, "embedding": vec(item)} for i, item in enumerate(body["input"])]
            out = {"object": "list", "data": data, "model": body["model"], "usage": {"prompt_tokens": 10 * len(data), "total_tokens": 10 * len(data)}}
        else:
            rf = body.get("response_format", {})
            name = rf.get("json_schema", {}).get("name") if rf.get("type") == "json_schema" else None
            msgs = body["messages"]
            if name is None:
                match = re.search(r'"title": "(\w+)"', msgs[0]["content"])
                name = match.group(1) if match else ("Draft" if "draft" in msgs[0]["content"].lower() else "Intent")
            content = json.dumps(answer(name, msgs[0]["content"], msgs[1]["content"]))
            out = {"id": "mock", "object": "chat.completion", "created": 0, "model": body["model"],
                   "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": len(json.dumps(msgs)) // 4, "completion_tokens": len(content) // 4,
                             "total_tokens": len(json.dumps(msgs)) // 4 + len(content) // 4}}
        b = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
