# Design

## Users and who answers whom

| Who | Asks or does | Through |
| --- | --- | --- |
| Customer (importer/exporter staff) | "Why is my container held?", "Why this D&D?", "What documents do you need?" | Telegram |
| Sales staff | Same questions on behalf of a customer | Staff chatbot / shipment lookup |
| Operations executive | Reviews drafts, opens evidence and citations, approves/edits/rejects, replies by hand | Web app |
| Supervisor | Sees all tickets and overdue ones, approves, reassigns, sees who approved what, response-time stats | Web app |
| Admin | Users and roles, links Telegram chats to customers, uploads new procedure versions; **cannot** approve or read tickets | Web app |

## Flow of one customer message

```mermaid
sequenceDiagram
  participant C as Customer (Telegram)
  participant P as Poller
  participant Q as Queue
  participant A as Agent
  participant E as Evidence + D&D (code)
  participant R as RAG
  participant M as gpt-6-luna
  participant S as Staff
  C->>P: message
  P->>Q: ticket (encrypted original + masked copy), one per update_id
  Q->>A: process ticket
  A->>A: linked chat? injection? personal-data request? complaint? rate limit?
  A->>M: masked message → intent, language (fallback: rules)
  A->>E: resolve job/B/L/container, check ownership, analyse
  E-->>A: cause, verdict, timeline, evidence, D&D split (no AI)
  A->>A: does the evidence support an answer? (code decides)
  A->>R: procedure sections for the cause, similar cases (staff only)
  A->>M: masked fact sheet + procedure → draft (fallback: template)
  A->>A: output guard: no tokens/PII, numbers only from facts, no promises
  A-->>S: Pending review (or Manual reply needed + reason, no draft)
  S->>S: approve / edit / reject (diff recorded)
  S->>Q: outbox (one per ticket)
  Q->>C: approved reply only
```

## What is done by AI, by plain code and by a person — and why

| Step | Done by | Why |
| --- | --- | --- |
| Cleaning exports, linking job/B/L/container, OCR, bundle splitting | Code (local) | Deterministic, repeatable, and keeps documents on the PC |
| Finding events in e-mails, tracker remarks, notices | Code (rules per template; English and Malay) | The e-mails are templated; rules are exact, testable and never invent a cause |
| Choosing the most likely cause, open/resolved, verdict (sufficient / weak / conflicting / insufficient) | Code | The marking penalises invented reasons; a rule that can say "not enough evidence" is safer than a model |
| D&D days, tiers, split by cause and party | Code (POL-01 2.4 forbids estimates) | Arithmetic must be exact; matches all carrier invoices |
| Document mismatches | Code with tolerances learned from the data | Numbers and names; cosmetic vs real is a threshold question |
| Masking personal data, ID card detection, image redaction | Code (local) | Must happen before any model sees anything |
| Understanding the customer's message (intent, language) | **AI** (fallback: rules) | Free text in English, Malay and mixed; rules alone miss phrasing |
| Wording the reply in the customer's language | **AI** (fallback: template) | Natural replies in English/Malay from checked facts |
| Answering procedure questions from retrieved sections | **AI** with validated citations (fallback: quoting the clauses) | Summarising several clauses into an answer; every statement must cite a retrieved clause |
| Search by meaning | Embeddings (fallback: local LSA vectors) + BM25, fused | Meaning plus exact words; compared in the evaluation |
| Approving, editing, rejecting, replying by hand | **Person** | POL-02 2.1: every reply is approved by a staff member |
| Linking a Telegram chat to a customer | **Person** (admin) | Identity verification cannot be automated safely |

## Data linking

| Source | Key used | Notes |
| --- | --- | --- |
| LEGACY_JOB_LIST | job no, B/L no | Customer name is truncated to 23 characters → matched to the party master by prefix |
| LEGACY_CONTAINER_LIST | job no + container | Five container formats normalised (`ABCU 123456 7`, `abcu-1234567` …); all 167 pass the ISO 6346 check digit |
| LEGACY_CHARGES | job no | Comma decimals, thousands dots, trailing minus (credit notes) |
| SE16_CUSREF / PRMMST | job no | Customs status/approval date; permit status/approval date |
| SE16_PTYMST | party id | Personal data: goes only into the encrypted vault and gazetteer |
| Ops_Tracker.xlsx | job no (any case), containers | Five sheets with different layouts, combined "Status / Remarks" column, Malay remarks |
| E-mails | containers/B/L in the text, then subject reference, then vessel+voyage+customer, then broadcast (vessel delay by voyage, congestion by terminal and dates) | When subject and content disagree, content wins and a conflict is recorded (e.g. two e-mails titled IM260097 are about IM260098) |
| Documents | job no in text, B/L, container, declaration no (via CUSREF), invoice no (via the packing list), permit no (via PRMMST) | 399 of 498 documents linked; the rest are unreadable scans or ID cards |
| Closed cases, procedures | case id; doc code + version from the register | Superseded versions never indexed |

## Assumptions

See the README section "Assumptions". Additional technical ones:

- The hold window used for D&D starts at the first evidence of the hold (not before discharge) and ends when the
  container can be collected (D/O issued after release) or gated in (exports). This reproduces the per-cause split
  POL-01 describes; days no evidence explains are shown as "not explained", never assigned to a party.
- A tracker remark alone is "weak" evidence; vague remarks ("delay - pls chase", "follow up", "pending") are not causes.
- Broadcast congestion advisories count as weak (score 1) unless a job-specific source confirms them.
- Weight differences under 3% between B/L and packing list are cosmetic (the data shows ≤1.4% noise vs ≥10.9% real errors).

## Technology

Python 3.11+, Nuxt 4 staff screens (`web/`) over a FastAPI JSON API (cookie session with a CSRF token header; FastAPI serves
the built screens and the API on one address), SQLite in WAL mode (app data and evidence),
a separate encrypted SQLite vault (Fernet), PyMuPDF, Tesseract or RapidOCR, OpenCV, scikit-learn (local vectors),
rank-bm25, LangChain (`ChatOpenAI.with_structured_output` with a strict JSON schema, `OpenAIEmbeddings`, and a
`BaseRetriever` over the hybrid search), LangGraph (the ticket pipeline as a `StateGraph`:
understand → checks → shipment → evidence → draft → save, with every step able to route to manual). Background threads in the same process run
the Telegram poller, queue workers and the reminder scheduler.
