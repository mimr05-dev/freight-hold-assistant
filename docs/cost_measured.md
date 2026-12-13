# Measured cost (gpt-6-luna, run 2026-12-09 12:03, report 2026-12-09)

| Prompt | Calls | Tokens in | Tokens out | Avg in | Avg out | Cost USD |
| --- | --- | --- | --- | --- | --- | --- |
| intent-v2 | 25 | 12174 | 2789 | 486 | 111 | 0.002612 |
| draft-reply-v2 | 14 | 18499 | 3422 | 1321 | 244 | 0.003561 |
| rag-answer-v1 | 14 | 21539 | 2655 | 1538 | 189 | 0.003481 |

- Embedding tokens in this run: 367 (USD 0.000007)
- **Cost per customer message: USD 0.000237** (over 26 messages, including ones handed to a person)
- **Cost per chatbot/RAG question: USD 0.000205** (over 17 questions)
- Per day at 60 messages and 40 questions: USD 0.0224
- Prices used (USD per 1M tokens): {'in': 0.1, 'cached_in': 0.01, 'out': 0.5, 'embed': 0.02}
