# Cost estimation per run

## Prices (checked 8 Dec 2026)

| Model | Price (USD per 1M tokens) | Source |
| --- | --- | --- |
| `gpt-6-luna` (drafts, intent, chatbot) | input 0.10 · cached input 0.01 · output 0.50 | OpenAI API pricing page, developers.openai.com/api/docs/pricing (rates as republished by several price trackers in Sep–Oct 2026) |
| `text-embedding-3-small` (search) | input 0.02 | OpenAI model page, developers.openai.com/api/docs/models/text-embedding-3-small |

Please re-check both on OpenAI's pricing page before handing in and update the date above.

## Tokens per run (measured)

Measured with `gpt-6-luna` on 9 Dec 2026 over the evaluation run (26 customer messages, 17 procedure questions):
`python -m fha.cli eval` then `python scripts\cost_report.py` (full table in `docs/cost_measured.md`).
`gpt-6-luna` is a reasoning model, so output tokens include hidden reasoning; `reasoning_effort=low` keeps it small.

| Call | Calls | Avg input tokens | Avg output tokens | Cost per call (USD) |
| --- | --- | --- | --- | --- |
| Intent of a customer message (`intent-v2`) | 25 | 486 | 111 | 0.000104 |
| Draft reply (`draft-reply-v2`) | 14 | 1,321 | 244 | 0.000254 |
| Procedure answer (`rag-answer-v1`) | 14 | 1,538 | 189 | 0.000248 |
| Embeddings (all queries in the run) | 24 | 367 in total | – | 0.000007 in total |

| | Measured (USD) |
| --- | --- |
| Message that gets a draft (intent + draft) | 0.000358 |
| **Average per customer message**, including the ones handed to a person by code | **0.000237** |
| **Average per chatbot question**, including "no match" answers that need no model call | **0.000205** |
| Building the index once (287 chunks, masked) | about 0.0007 once |

Messages handed to a person by code (unlinked chat, injection, wrong customer, not enough evidence) cost only the intent
call or nothing; template drafts cost nothing.

My first estimate (before the real run) was USD 0.00046 per message and 0.00042 per question. It assumed about 600 output
tokens per message for reasoning; the real run used about 355, and almost half of the messages never reach the drafting
model. The tables above now use the measured values.

## Per day at the expected volume

Assumption: the exports show about 100 jobs in 5½ months, with roughly 70 customer chases and 30 D&D questions by
e-mail (about 1 a day). With Telegram open to all 21 customers and sales staff using the chatbot, I assume up to
**60 customer messages** and **40 staff questions** per working day (a generous upper bound, ~20× today's e-mail volume).

| | Per day | Per month (22 days) |
| --- | --- | --- |
| 60 messages × 0.000237 | 0.0142 | 0.31 |
| 40 chatbot questions × 0.000205 | 0.0082 | 0.18 |
| **Total** | **≈ USD 0.022 (≈ RM 0.10)** | **≈ USD 0.49 (≈ RM 2.20)** |

## How it is kept low

- Code does the expensive work (linking, causes, D&D, mismatches) — no model tokens.
- The model receives a short fact sheet, not documents or e-mails.
- Cases that cannot be answered never reach the drafting model.
- Caching: repeated questions and identical prompts reuse stored answers; embeddings cached.
- Prompt caching (cached input is 10× cheaper) works because system prompts come first and are stable.
- The chatbot routes by rules first; the model is asked only when the rules cannot decide.
- Evaluation runs could use the Batch API at half price.
- A local model for intent and drafting would bring the cost to zero (and keep everything in Malaysia).

## How to measure again

```cmd
python -m fha.cli eval
python scripts\cost_report.py
```
`eval` runs the 26 test messages and 17 RAG questions with the model in `.env` and records every call's tokens in the
trace; `cost_report.py` reads `eval/results.json` and writes `docs/cost_measured.md` with tokens per call, cost per
message and per question, and the daily cost at the volume above. Run both again after changing a prompt or the model
and update the tables above from that report.
