# Security, load management and AI harness

## Security

| Control | Where | Notes |
| --- | --- | --- |
| Sign-in | `web/auth.py` | scrypt password hashes; 5 failed attempts lock the account for 15 minutes; random server-side session id (HttpOnly, SameSite=Strict cookie); 8-hour sessions; logout deletes the session |
| Role-based authority on the server | `auth.require()` on every route; `workflow.py` re-checks | Ops: own and unassigned tickets; Supervisor: all, reassign, audit, stats; Admin: users, chat links, procedures — **no** tickets, no approval. A direct POST by an admin to `/api/tickets/1/approve` returns 403 (tested in `tests/test_system.py`). Forbidden attempts are audited. |
| CSRF | Every POST from the Nuxt screens carries the session's token in the `X-CSRF-Token` header, on top of the SameSite=Strict cookie | Missing/wrong token → 403 (tested in `tests/test_system.py`) |
| Secrets | `.env` only (git-ignored); `.env.example` lists the keys with empty values | `OPENAI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `SESSION_SECRET`, `VAULT_KEY`; `python -m fha.cli init` generates the last two. Never logged; the bot token appears only in the request URL. |
| Encryption at rest | Vault (Fernet), OCR cache (Fernet), original Telegram messages (Fernet) | Masked tables hold no personal data |
| Prompt injection (customer messages) | `agent/guard.py`, intent prompt | Messages are wrapped as data (`<<< >>>`), detector patterns in English and Malay plus the model's own flag → ticket goes to a person with no draft (POL-02 5.1). The model has no tools that act; approval is code, not a model decision. |
| Prompt injection (e-mails, documents) | Ingest | E-mails and documents never reach the model as instructions: code extracts events with fixed patterns; the drafting prompt receives only short masked evidence lines and states that they are data |
| Output guard | `guard.check_draft()` | Blocks personal-data tokens, numbers not in the fact sheet, promises of waivers/refunds/dates; warnings shown to the reviewer |
| Safe file handling | `web/app.py` | Served files: fixed folders, name allow-list, resolved path must stay in the folder (path traversal → 400/404). Procedure upload: PDF magic bytes, 10 MB limit, rejects `/JavaScript` and `/Launch`, stored under `data/` with a generated name, SHA-256 recorded. PDFs from the exports are read with PyMuPDF only (no scripts executed). |
| Security headers | middleware | CSP (self only), X-Frame-Options, nosniff, no-referrer, no-store |
| Audit log | `audit_log` table, supervisor screen | Logins, failures, forbidden attempts, ticket views, drafts, approvals (with diff), rejections, sends, reminders, chat links, uploads, document openings, chatbot questions, retention purges |

## Load management

| Need | How |
| --- | --- |
| Many customers at once | Telegram long-polling stores each update in one transaction with `update_id` as primary key, so a message is stored **once** even if polled twice; the offset is saved after storing |
| Never lost | Every ticket gets a queue job in the same transaction. Workers claim jobs with a lease (`BEGIN IMMEDIATE`); a crashed worker's job is picked up when its lease expires; jobs running at shutdown are re-queued at start |
| Never answered twice | `outbox.ticket_id` is UNIQUE; sending marks the row `sending` first; an interrupted send is marked `check` for a person instead of being resent |
| Rate limits | Per chat: more than `CHAT_RATE_LIMIT_PER_MINUTE` messages → handled by a person (no model cost); model: `LLM_MAX_CONCURRENCY` semaphore; login lockout |
| Retries and timeouts | Model: timeout `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` with exponential backoff, then the fallback model; queue: up to `JOB_MAX_ATTEMPTS` with backoff, then "Manual reply needed" (never silently dropped); Telegram: backoff up to 60 s |
| Circuit breaker | After 5 model failures, model calls stop for 60 s and drafts come from templates immediately |
| Graceful degradation | No model → template drafts from the same checked facts, rule-based intent, extractive RAG answers quoting the clauses, local vectors for search |
| Caching | Shipment analysis cached per job and data version; model answers cached by prompt hash; embeddings cached; cleared on re-ingest |
| Many staff | SQLite WAL (many readers, one writer), short transactions, thread-local connections |

**Load test** (`python -m fha.cli loadtest --messages 80`, offline mode, one laptop-class container):

| Measure | Result |
| --- | --- |
| Messages sent through the simulator at once | 80 (including 10 from one chat flooding) |
| Tickets created | 80 — **0 lost, 0 duplicates**, 0 duplicate update ids |
| Unprocessed after the run | 0 |
| Flooding chat | 10 messages handed to a person by the rate limit |
| Throughput | about 40 messages per second end to end (template drafts) |

**Model down test** (mock API returning HTTP 500): first message drafted from the template after 12 s of retries and the
fallback model; the breaker then opened and the next messages took 0.0 s. Nothing was lost.

With `gpt-6-luna` each message needs two model calls (about 2–6 s); with 3 workers and 4 concurrent model calls the
expected throughput is roughly 30–60 messages per minute, far above the expected volume (see `cost.md`).

## AI harness

| Part | Implementation |
| --- | --- |
| Prompts | `prompts/*.md`, first line `version: <id>` (`intent-v2`, `draft-reply-v2`, `rag-answer-v1`, `chatbot-plan-v1`); system and user parts separated; placeholders filled with masked data only |
| Tool calls | The agent's tools are code functions it calls in a fixed order (resolve → ownership → analyse → procedures → cases); the chatbot routes to one of four read-only tools (rules first, model when unsure) |
| Retrieval | Hybrid: semantic vectors (OpenAI embeddings, or local LSA offline) fused with BM25 by reciprocal rank; a relevance gate for "no match"; a section router that matches the question's intent to the procedures' standard section titles; current versions only |
| Structured outputs | OpenAI strict JSON schema from pydantic models (`llm/schemas.py`); if a model refuses strict schemas, JSON mode with the schema in the prompt; every output validated again by pydantic |
| Validation of citations | `rag/search.validate_answer`: a statement whose citation id was not retrieved is dropped; cases flagged bad practice or incomplete always carry a caution |
| Guardrails | Input: identity, ownership, injection, personal-data requests, complaints, rate limit; support decided in code; output: `check_draft` (tokens/PII, numbers, promises, evidence ids); one retry, then the template |
| Fallbacks | Fallback model → template drafts; model unavailable → extractive answers; OpenAI embeddings unavailable → local vectors |
| Tracing | `data/logs/llm_trace.jsonl`: trace id (also on the ticket), prompt version, model, tokens in/out, latency, attempt, masked input and output; guard rejections, invalid outputs, errors, cache hits, `pii_blocked`. A masked sample is in `logs/` |
| Versioning | Prompt version and model are stored with every draft (`drafts.prompt_version`, `drafts.model`) and shown on the ticket |
| Testing without a key | `scripts/mock_openai.py` implements the chat and embeddings endpoints so the real code path (schema, validation, retries, breaker) is exercised in tests |
