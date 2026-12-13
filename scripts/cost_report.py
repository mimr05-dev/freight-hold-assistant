"""
This reads eval/results.json (written by python -m fha.cli eval) and writes docs/cost_measured.md.
Prices are USD per million tokens; change them here when OpenAI's pricing page shows different numbers.
"""
import json
import sys
from datetime import date
from pathlib import Path

#CONSTANT CONFIG
ROOT = Path(__file__).resolve().parents[1]
PRICES = {"in": 0.10, "cached_in": 0.01, "out": 0.50, "embed": 0.02}
MESSAGES_PER_DAY = 60
QUESTIONS_PER_DAY = 40


def main():
    res = json.loads((ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
    trace = res["trace"]
    if not trace["llm_calls"]:
        sys.exit("The evaluation ran without a model (offline). Set LLM_PROVIDER=openai and OPENAI_API_KEY, then run eval again.")
    by_prompt = trace["by_prompt"]

    def cost(p):
        b = by_prompt.get(p, {"calls": 0, "in": 0, "out": 0})
        return b, (b["in"] * PRICES["in"] + b["out"] * PRICES["out"]) / 1e6

    n_msgs = sum(len(res[s]["messages"]) for s in ("dev", "holdout") if s in res)
    n_rag = sum(len(res[s]["rag"]) for s in ("dev", "holdout") if s in res)
    (ib, ic), (db_, dc), (rb, rc) = cost("intent-v2"), cost("draft-reply-v2"), cost("rag-answer-v1")
    emb = trace["embed_tokens"] * PRICES["embed"] / 1e6
    per_msg = (ic + dc) / max(n_msgs, 1)
    per_q = rc / max(n_rag, 1)
    lines = [f"# Measured cost ({res['model']}, run {res['run_at']}, report {date.today()})", "",
             "| Prompt | Calls | Tokens in | Tokens out | Avg in | Avg out | Cost USD |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, (b, c) in (("intent-v2", (ib, ic)), ("draft-reply-v2", (db_, dc)), ("rag-answer-v1", (rb, rc))):
        lines.append(f"| {name} | {b['calls']} | {b['in']} | {b['out']} | {b['in'] // max(b['calls'], 1)} | {b['out'] // max(b['calls'], 1)} | {c:.6f} |")
    lines += ["", f"- Embedding tokens in this run: {trace['embed_tokens']} (USD {emb:.6f})",
              f"- **Cost per customer message: USD {per_msg:.6f}** (over {n_msgs} messages, including ones handed to a person)",
              f"- **Cost per chatbot/RAG question: USD {per_q:.6f}** (over {n_rag} questions)",
              f"- Per day at {MESSAGES_PER_DAY} messages and {QUESTIONS_PER_DAY} questions: USD {MESSAGES_PER_DAY * per_msg + QUESTIONS_PER_DAY * per_q:.4f}",
              f"- Prices used (USD per 1M tokens): {PRICES}"]
    (ROOT / "docs" / "cost_measured.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
