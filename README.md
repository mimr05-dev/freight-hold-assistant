# Freight Hold Assistant — "Why is my container held?"

**Mohamed Irsshad bin Mohamed Ridzuan** · Capstone 2, GEN AI EEP · individual project

An AI-assisted tool for Selat Bestari Logistics (a fictional Port Klang forwarder). It answers two questions that
customers and sales staff ask every day:

- **Why is my container held, delayed or not shipped?**
- **Why was I charged demurrage and detention (D&D), and whose fault is it?**

It reads only what a real user could get (the exports, documents and company files; no database access), finds the
cause with evidence, does the D&D arithmetic in code, searches the procedures and closed cases with citations, and
drafts replies to Telegram messages that **a person approves before anything is sent**. No personal data reaches the
model, the search index or the logs.

> Demo video (2 min): see [Demo video](#demo-video) below.
---

## What it does

| Part | What you see |
| --- | --- |
| Shipment answers | For a job, B/L or container number (any format: `FQVU 522259-5`, `tzwu-1549775`): most likely cause, whether it is still open, the responsible party, a timeline, and the evidence (which e-mail, tracker remark, document page or SE16 field). Says **"not enough evidence"** or **"conflicting evidence"** when that is true. |
| D&D | Days over free time, tiered amount per container (TAR-01 v3), split by cause and party (POL-01 s.2–3), checked against the carrier invoice and the legacy charges. |
| Documents | Text PDFs and scanned PDFs (OCR runs locally, handles rotated and upside-down pages, flags unreadable scans), bundles split into separate documents, B/L vs invoice vs packing list vs K1/K2 compared for consignee, weight and quantity (cosmetic differences ignored). |
| Procedures and cases (RAG) | Search by meaning over the **current** procedures and 180 closed cases; every statement cited with document, section and page, with a link that opens the PDF at that page. Closed cases are shown as history, flagged when incomplete or bad practice. |
| Telegram tickets | Message → ticket → draft with sources, or "manual reply needed" with the reason. Staff approve, edit or reject; edits are recorded as a diff. Only linked chats get shipment details, and only for their own jobs. |
| Notifications | Pending-draft badge after sign-in and while working; one e-mail reminder per ticket after `REVIEW_REMINDER_MINUTES` (survives restarts, no customer data in the e-mail). |
| Staff chatbot | Procedure and case questions with citations; ticket status, overdue drafts and queue questions within the user's role. Read-only. |
| Roles | Operations executive, Supervisor, Admin — enforced on the server for every request. |

## Architecture

```mermaid
flowchart LR
  subgraph Sources["Sources (read only, never committed)"]
    X1[Legacy reports<br/>job, container, charges]
    X2[SE16 tables<br/>CUSREF, PRMMST, PTYMST*]
    X3[Ops tracker xlsx]
    X4[575 e-mails]
    X5[474 PDFs<br/>text + scans*]
    X6[Procedures + 180 closed cases]
  end
  subgraph Local["This PC — personal data stays here"]
    OCR[Local OCR<br/>Tesseract / RapidOCR]
    GW{{Privacy gateway<br/>mask · remove IDs · redact images}}
    V[(Encrypted vault<br/>token ↔ real value)]
    ING[Ingest: clean, link by<br/>job / B/L / container]
    EV[(Evidence store<br/>masked events)]
    ENG[Cause engine + D&D calculator<br/>plain code]
    IDX[(Search index<br/>masked chunks)]
    APP[Web app + roles<br/>tickets · approval · chatbot<br/>LangGraph ticket pipeline]
    Q[(Queue + outbox)]
  end
  subgraph Cloud["Outside Malaysia"]
    LLM[OpenAI gpt-6-luna<br/>+ embeddings, via LangChain]
    TG[Telegram / simulator]
  end
  X1 & X2 & X3 & X4 --> ING
  X5 --> OCR --> ING
  X6 --> GW
  ING --> GW --> EV
  GW <--> V
  GW --> IDX
  EV --> ENG --> APP
  IDX --> APP
  APP -- "masked prompts only<br/>(firewall re-checks)" --> LLM
  TG -- customer message --> Q --> APP
  APP -- "approved reply only" --> Q --> TG
  APP -. "staff re-identification" .-> V
```
`*` holds personal data. The dashed line is the only path back to real names, and it ends at staff screens.

**Stack:** Nuxt 4 staff screens over a FastAPI JSON API (FastAPI serves the built screens and `/api` on one address),
LangGraph (ticket pipeline), LangChain (`ChatOpenAI` structured output, `OpenAIEmbeddings`,
a retriever over hybrid BM25 + vector search), SQLite, PyMuPDF with local OCR.

```mermaid
flowchart LR
  S((start)) --> U[understand] --> C[checks] --> SH[shipment] --> E[evidence] --> D[draft] --> SV[save] --> X((end))
  C & SH & E & D -. reason .-> M[manual] --> X
```

More detail: [docs/design.md](docs/design.md) (users, flow, AI vs code vs human, data linking, assumptions).

## How to run it (Windows, conda)

You need: Python 3.11+ (conda), Node.js 20 or newer (for the Nuxt staff screens), Docker Desktop (for the legacy system's Telegram simulator and test mailbox), and
optionally **Tesseract OCR** for better scan reading (without it the tool uses RapidOCR, which installs with pip).

```cmd
:: 1. Put the course folder next to this project, e.g.
::    D:\...\Capstone 2\Capstone2_student      (exports\, company_files\, docker-compose.yml)
::    D:\...\Capstone 2\freight-hold-assistant  (this repository)

:: 2. Start the legacy system's test tools (Telegram simulator + mailbox)
cd /d "D:\...\Capstone 2\Capstone2_student"
system_start.bat

:: 3. Python environment
cd /d "D:\...\Capstone 2\freight-hold-assistant"
conda create -n freight python=3.11 -y
conda activate freight
pip install -r requirements.txt

:: 4. Settings: copy, then fill OPENAI_API_KEY (leave LLM_PROVIDER=offline to run without a model)
copy .env.example .env
notepad .env
set PYTHONPATH=src
python -m fha.cli init

:: 5. Build the data (first run OCRs ~200 scans: 5-15 min; later runs reuse the encrypted OCR cache)
python -m fha.cli ingest
python -m fha.cli index
python -m fha.cli seed-demo        & REM demo users (one per role) + links the simulator's chats

:: 6. Build the staff screens (Nuxt 4), first time and after a change in web\
cd web
npm install
npm run generate
cd ..

:: 7. Start everything on http://127.0.0.1:8000: the staff screens, API, Telegram poller, workers, reminder scheduler
run.bat
```

Open http://127.0.0.1:8000 and sign in with a demo user printed by `seed-demo` (`ops1`, `super1`, `admin1`).
The course's legacy job system stays on http://localhost:8081 and the Telegram simulator on http://127.0.0.1:8082.
`setup.bat` does steps 3 to 6 in one go.
Send a customer message from http://127.0.0.1:8082 and watch it become a ticket.

Other commands: `python -m fha.cli analyze IM260097` · `ask "question"` · `leaktest` · `eval` · `loadtest` · `purge`.
Tests: `python -m pytest -q tests` (19 tests).

**Real Telegram bot:** create a bot with BotFather, then set `TELEGRAM_API_BASE=https://api.telegram.org` and
`TELEGRAM_BOT_TOKEN=<token>` in `.env`. Link your own chat id on Admin → Telegram chats to a customer, and use only
made-up data. The code is the same; only the base address changes.

## Results (see [docs/evaluation.md](docs/evaluation.md))

With `gpt-6-luna` through LangChain and the LangGraph pipeline (10 Dec 2026, full table in
[docs/evaluation_results.md](docs/evaluation_results.md)): primary cause 44/44 (dev 14, holdout 30), expected evidence
cited 27/27, D&D equal to the carrier's invoice 39/39 and to the billed charges 58/58, document mismatches 5/5, draft vs
manual hand-over 26/26, RAG answers with the right document and section 16/17, 0 model errors or invalid outputs, and
**0 personal-data leaks** in 4,189 places checked. Load test: 80 simultaneous messages, 0 lost, 0 duplicates.

## Cost and time saved

- Measured: **USD 0.000237 per customer message** and **USD 0.000205 per chatbot question** with `gpt-6-luna`
  (USD 0.10 / 0.50 per million input/output tokens); about **USD 0.022 per day** at 60 messages and 40 questions.
  Details and how to measure: [docs/cost.md](docs/cost.md).
- Answering one "why is my container held?" question: **28 min before → about 4 min after** (86% saved);
  a D&D question: **34 min → about 5 min** (86%). Steps, assumptions and how the "after" time was measured:
  [docs/time_saved.md](docs/time_saved.md).

## Privacy (PDPA)

[Privacy Design Note](docs/privacy_design_note.md) · [DPIA](docs/dpia.md). In short: OCR runs on this PC; ID card
copies are detected and withheld; names, phones, e-mails, addresses, identity numbers, bank accounts and plates are
masked or removed before anything is stored, indexed, logged or sent; the model sees tokens and job/B/L/container
numbers only; a firewall re-checks every prompt; staff see real names through the encrypted vault; the leak test proves it.

## What is built and what is only designed

| Built and tested | Designed only (documented) |
| --- | --- |
| Ingest, OCR, bundles, mismatches, cause engine, D&D, RAG with page links, Telegram tickets, approval with diffs, outbox, reminders, chatbot, roles, audit log, queue, rate limit, cache, retries, circuit breaker, template fallback, tracing, leak test, load test, retention purge, admin procedure upload | Single sign-on and MFA, encrypted backups and key rotation, a DPO-run data-subject request process, production hosting (HTTPS, reverse proxy), a local LLM for drafting (bonus option, see improvement plan) |

## When not to trust the answer

- **"Not enough evidence"**, **"weak"** or **"conflicting"** banners: the tool will not draft; a person must check.
- Unreadable scans: about 45 scan pages are too poor to read (OCR confidence below 60). They are flagged, never used as evidence.
- Broadcast notices (port congestion advisories) are linked to every import at that terminal during the window; they are shown as possible contributing causes, not as the main cause, unless a job-specific source confirms them.
- D&D for shipments still in port is counted **to today** (20 Nov 2026) and keeps running.
- Malay questions in the staff chatbot work less well with the offline local vectors than with OpenAI embeddings.
- Labels in the evaluation are my own reading of the evidence; the hidden marking set may judge some cases differently.

## Assumptions

- "Today" is 20 November 2026 (`SCENARIO_TODAY`). Days in port = empty return date − discharge date (this matches all 39 carrier invoices).
- TAR-01 v3 (2026) and the REF tariff file are the current terms; TAR-01 v2 is superseded and never used.
- A hold lasts until the D/O is issued after customs release (import) or until the full box is gated in (export permit, K2, VGM).
- Content (containers, B/L in the text) beats a typed subject line when they disagree; the conflict is shown.
- Telegram chats in `telegram_contacts.csv` count as admin-verified links for the demo; real links need verification (call-back).
- Customer company names are tokenised too: three customers are sole proprietorships named after a person.

## Risks

Wrong cause stated to a customer (mitigated: code decides support, human approves, POL-02 checks); data leak through
the model or Telegram (mitigated: gateway, firewall, leak test, minimal replies); OCR misreading numbers (mitigated:
confidence thresholds, "unverified" mismatches); staff over-trusting drafts (mitigated: sources shown next to every
draft, edits recorded, supervisor stats); single-PC deployment (designed: backups, hosting).

## Improvement plan (my view)

**The prototype.** The weakest parts are (1) rule-based extraction that assumes today's e-mail templates — a new
carrier format would be missed until a rule is added, so I would add a model-assisted extractor that proposes
events for staff to confirm, with the rules kept as the first pass; (2) OCR on the worst scans, where a better scanner
setting would help more than any model; (3) the Malay coverage of the chatbot offline; (4) a single SQLite file and one
process — fine for one office, not for many users; next step is PostgreSQL, a proper job queue and HTTPS behind a proxy;
(5) a local model (for example a small Llama or Qwen on the office PC) for the intent and drafting steps, compared against
`gpt-6-luna` on the same test set, so no data leaves Malaysia at all.

**The company's way of working.** The tool can only read what people write down, and today the cause of a hold is
scattered across e-mail, a free-text tracker remark ("delay - pls chase") and memory. Three changes would matter more
than any AI: (1) a required **hold reason code** and start/end date in the job system whenever the status becomes HLD,
picked from the same 17 causes the procedures use; (2) carriers' and Customs' notices captured as structured events
(most already arrive as templates) instead of forwarded e-mails and screenshots; (3) stop putting personal data where it
is not needed — no phone numbers handwritten on documents, no ID card copies attached to shipment files, contact details
only in the party master — and use the customer's portal or Telegram link instead of personal phones.

**Plan.** First (month 1): hold reason codes and the tracker replaced by a form — small effort, needs the ops team and
the job-system vendor; risk is staff skipping the field, so make it required and show it in this tool. Second (months
2–3): run this tool beside the current process for one team, measure answer time and wrong answers, and tune; effort
about one developer for 6 weeks; risk is over-trust, so keep human approval. Third (months 4–6): customer-facing
Telegram for all customers after a verified onboarding (call-back), hosted on a Malaysian server with backups, and a
DPO review of the DPIA. Running cost is small (model use is cents per day); the real cost is staff time to change habits.

## Repository layout

```
src/fha/        ingest/ privacy/ shipment/ rag/ llm/ agent/ telegram/ notify/ chatbot/ web/ (FastAPI JSON API)
web/            Nuxt 4 staff screens: pages/, components/, composables/ (useApi, useAuth); `npm run dev` on port 3002 proxies to FastAPI
prompts/        versioned prompts (version line at the top of each file)
tests/          unit and system tests        eval/  test set + runner        scripts/  mock API, load test
docs/           design, privacy note, DPIA, security/load/harness, evaluation, cost, time saved
logs/           masked sample run log (from the leak-tested trace)
```

Never committed: `.env`, `data/` (database, vault, OCR cache, index, logs), the course exports and company files.

## Demo video



https://github.com/user-attachments/assets/ce5ae2bb-569a-4837-b8e7-9a247c43f49b



What it shows (1 min 53 s, staff screens masked, made-up data only): a customer message in the Telegram simulator →
the LangGraph pipeline drafts a reply and the Drafts badge pops up → the draft with its evidence, procedure citations
(a citation opens the PDF at the page) and D&D → a supervisor approves → the reply arrives in the simulator → a
prompt-injection message handed to a person with no draft → an unlinked chat that gets no shipment details → the
shipment lookup finding a real document mismatch → the staff chatbot answering with citations → the audit log and
stats → an admin who cannot open tickets.

## Licence

MIT — see [LICENSE](LICENSE). All companies, people and numbers in the course data are fictional.
