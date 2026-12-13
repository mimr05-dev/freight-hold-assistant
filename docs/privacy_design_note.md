# Privacy Design Note

Selat Bestari Logistics is the **data controller**. This tool processes personal data of customers' staff, suppliers'
staff, hauliers, drivers, carrier and terminal staff and our own employees. The design goal is that **no personal data
leaves Malaysia** and the model never needs it. This is a teaching exercise, not legal advice.

## 1. Personal data map

| Where | Personal data found | Sensitivity |
| --- | --- | --- |
| `SE16_PTYMST.txt` (party master) | Contact names, mobile numbers, e-mails, street addresses, company registration numbers, **NRIC numbers of sole proprietors** (3 parties); sole-proprietor company names are personal names | High (NRIC) |
| `LEGACY_JOB_LIST.txt` | Customer names, including sole proprietorships named after a person | Medium |
| `Ops_Tracker.xlsx` | Staff names (PIC column), customer contact names **with mobile numbers** (sheet AUG 26), free-text remarks | Medium |
| `emails/*.eml` | Sender/recipient names and e-mail addresses in headers, names in greetings ("Dear <first name>"), signatures with office and mobile numbers, forwarded notices with officer names | Medium |
| Text PDFs | B/L: consignee/shipper addresses, notify party "Attn:" name and phone, carrier signatory; invoices: contact names and phones, **bank account numbers**; delivery orders: **driver name, driver IC number, vehicle plate**, driver signature | High (IC) |
| Scanned PDFs (inside images) | Everything above as pixels, plus **handwritten notes with names and mobile numbers** ("pls call <name> 012-…"), signatures, received stamps; **6 identity-card copies** (photo, IC number, name, address); notices with officer names and phones | High |
| `company_files/closed_cases` | Customer and handler names in the header; 36 cases contain contact names, phones and e-mails in the text | Medium |
| `company_files/telegram_contacts.csv` | Chat id ↔ customer, contact name, mobile number | Medium |
| Telegram messages (live) | Whatever the customer types (names, phones); chat id | Medium |
| This tool's own data | Staff accounts (name, e-mail), audit log (username, IP), encrypted original Telegram messages | Low–medium |

## 2. Privacy gateway (`src/fha/privacy/gateway.py`, `vault.py`)

Everything passes the gateway **before** it is stored in the evidence tables, indexed, logged or sent anywhere.

| Input type | What happens |
| --- | --- |
| Structured fields | Party master goes only into the encrypted vault and the gazetteer. Jobs keep `party_id` and a token `[CUSTOMER_P1004]`, never the name. Tracker PIC becomes `[STAFF_n]`. |
| Free text (e-mails, remarks, cases, Telegram messages) | Identity numbers (`######-##-####`, any 12-digit ID, "IC: …") **removed** → `[ID_REMOVED]`; bank accounts → `[BANK_ACCOUNT_REMOVED]`; vehicle plates → `[VEHICLE_REMOVED]`; e-mails, phones, addresses → `[EMAIL_n]`, `[PHONE_n]`, `[ADDRESS_n]`; known companies → party tokens; unknown companies → `[ORG_n]`; known people (full names and name parts) → `[PERSON_n]`/`[STAFF_n]`; unknown people found by context (*Dear, Hi, Attn:, Signed:, Driver signature:, officer:, pls call, Contact …*) → new `[PERSON_n]`, learned into the gazetteer for a second pass. |
| OCR output | Same as free text, with OCR-tolerant matching (names match even when OCR drops spaces or dots, e.g. `Ahmada/lKumar` for "Ahmad a/l Kumar", or `w/p` read for `a/p`). |
| Images | OCR runs **on this PC**. ID cards are detected by their heading and **withheld completely**: no text stored except "ID card copy withheld", never indexed or sent. For staff viewing, redacted page images black out every line the gateway changed, the signature area above "Signed" and handwritten "pls call" notes (`data/redacted/*.png`). No image is ever sent to a model. |
| Customer messages | Original encrypted in the ticket (staff can read it); masked copy used by the agent and model. |

Tokens are **stable** (same value → same token, by HMAC of the value), so evidence from different sources still links up.

## 3. What the AI must never see, and the proof

Never: identity numbers or ID-card images, bank accounts, vehicle plates, signatures or handwriting images, the party
master, real names, phones, e-mails or addresses, raw documents or e-mails.

Proof, in three layers:
1. **By construction** — prompts are built only from masked tables (`fact_sheet` in `shipment/analyze.py` passes job,
   B/L, container numbers, dates, cause labels, D&D figures and short masked evidence lines).
2. **Firewall** — `llm/client.py: firewall()` runs the gateway over every final prompt and every embedding input; if
   masking would change anything, the call is refused and logged as `pii_blocked`.
3. **Leak test** — `python -m fha.cli leaktest` searches the model trace (every prompt and output), the search index,
   the model cache, drafts, sent replies, masked tables and the audit log for every known personal value in the vault
   (1,657 values) and for NRIC/phone patterns. Result: **0 leaks** in 3,596 places (see `docs/evaluation_results.md`).
   `scan_repository()` checks the files to be committed the same way.

## 4. Data minimisation

The drafting model gets a fact sheet, not the shipment file: job, B/L and container numbers, status, ETA, the cause
label and customer wording, open/resolved, at most four short masked evidence lines, D&D figures already calculated,
and the procedure clauses for that cause. The intent model gets only the masked message. The chatbot model gets the
masked question and the retrieved clauses. Closed-case headers (customer name, handler) are not indexed at all. Replies
to customers contain no names; the output guard blocks tokens and personal data in drafts and in what staff send.

## 5. Cross-border transfer

| What leaves Malaysia | To | Why | Safeguards |
| --- | --- | --- | --- |
| Masked prompts and masked text for embeddings (no personal data, see §3) | OpenAI API (United States) | Wording replies and answers; search by meaning | Masking + firewall + leak test; data minimisation; API data not used for training by default under OpenAI's API terms (verify the current terms and the organisation's data-retention setting); a DPA with OpenAI; key in `.env` only |
| The approved reply text and the customer's chat id | Telegram (servers outside Malaysia) | The customer chose Telegram and wrote to us there | Replies contain only shipment facts the customer owns, no names or contact data; sent only to the linked chat; customers told at onboarding that Telegram is an overseas service |

Because the model receives no personal data, s.129 PDPA (transfer of personal data out of Malaysia) should not be
engaged for the model calls. The **residual risk** is a masking miss (a name the gazetteer does not know and no context
reveals). The firewall and the leak test reduce it but cannot prove it is zero for unseen data. So a **transfer impact
assessment (TIA)** is kept as if s.129 applied:

- *Destination law*: the US has no federal law substantially similar to the PDPA, so s.129(2) "substantially similar law"
  cannot be relied on; rely instead on contractual safeguards (s.129(3)) — a data processing agreement with standard
  contractual terms — and on the data being masked.
- *Recipient*: large processor with security certifications; API data retention can be limited.
- *Data*: masked business facts only; volume small; no sensitive data.
- *Conclusion*: acceptable with the safeguards above; review every 3 years or when the model, provider or data changes.
- **Safest option** (in the improvement plan): run a local model for intent and drafting, so nothing leaves Malaysia.

Telegram: messages reach Telegram whether or not we reply (the customer chose it), so our duty is to keep replies minimal
and send them only to verified chats.

## 6. Re-identification (staff only)

Real values live only in `data/vault.sqlite`, encrypted with `VAULT_KEY` (Fernet). The web app reveals tokens on staff
screens (ops and supervisor roles) through `Gateway.reveal()` and records each reveal in the vault's `reveal_log`.
The model never receives revealed text; admins cannot open tickets. Identity numbers cannot be revealed: they were
never stored.

## 7. Access control

Staff sign in (scrypt-hashed passwords, lockout after 5 failures, 8-hour sessions, CSRF tokens). Roles are checked on
the server for every route: ops see their own and unassigned tickets; supervisors see all; admins manage users, chat
links and procedures but cannot approve or read tickets. Source documents, closed-case PDFs and redacted images are
served only to ops and supervisors, and every opening is audited.

## 8. Logs, retention and deletion

| Data | Kept | How deleted |
| --- | --- | --- |
| Model trace (masked) | 90 days (`LOG_RETENTION_DAYS`) | `python -m fha.cli purge` (also runs daily) |
| Encrypted original Telegram message | Until the ticket is closed/sent/rejected + 365 days (`TICKET_RETENTION_DAYS`) | Purge sets it to NULL; masked copy and audit stay |
| Model/embedding cache, finished queue rows, expired sessions | 90 days | Purge |
| Evidence tables, index, OCR cache (encrypted) | Rebuilt from the source files each ingest | Delete `data/` |
| Audit log, approvals | Kept (accountability) | Contain usernames and actions, no customer data |

## 9. Breach response (short plan)

1. Contain: stop the app, rotate `VAULT_KEY`/`SESSION_SECRET`/API and bot tokens, revoke sessions.
2. Assess within hours: what data, how many people, encrypted or not (vault and OCR cache are encrypted; masked tables are not personal data).
3. Notify the Commissioner **as soon as practicable and within 72 hours** where the breach causes or is likely to cause
   significant harm (or affects more than 1,000 people), and affected individuals **within 7 days** of that notice
   (PDPC Data Breach Notification Guideline, Feb 2025, in force 1 June 2025).
4. Record the incident, causes and fixes; the DPO reviews the DPIA.

## 10. Human review of AI output

No reply is sent without a person's approval (enforced in `agent/workflow.py` and checked again before sending). The
code decides whether evidence supports a draft; the output guard blocks invented numbers, promises of waivers/refunds/dates
and personal data; reviewers see every source next to the draft; edits are stored as diffs; supervisors see response
times and who approved what.

## 11. Telegram

- **What customers may be sent:** shipment facts for jobs their company owns (status, cause, what to do, documents
  needed, D&D figures) — no names, no other customers, no personal data they did not ask for (POL-02 3.4).
- **How a chat is verified:** an admin links a chat id to a customer only after verifying the person (for example a
  call-back to the number in the party master, or written confirmation from the customer), and records how. Unlinked
  chats get no shipment details, not even whether a job exists.
- **Overseas service:** Telegram is outside Malaysia; customers are told this when they are onboarded; replies are minimal.

## 12. Search index

Procedures are indexed after masking (they contain no personal data). Closed cases are indexed **without their header**
(customer and handler names) and with the text masked; their embeddings are computed from masked text only. The index
chunks are part of the leak test. Chatbot answers show masked case text; staff can open the PDF itself if needed (audited).

## Sources (checked 8 Dec 2026)

- Personal Data Protection Act 2010 (Act 709), as amended by the Personal Data Protection (Amendment) Act 2024 (Act A1727),
  in force in phases on 1 Jan, 1 Apr and 1 Jun 2025 (cross-border rules from 1 Apr 2025; DPO and breach notification from 1 Jun 2025).
- PDPC, *Guideline on Cross Border Personal Data Transfer*, 29 Apr 2025 (conditions under s.129, transfer impact assessment).
- PDPC, *Guideline on Data Breach Notification*, 25 Feb 2025 (72 hours to the Commissioner, 7 days to data subjects).
- PDPC, *Guideline on Appointment of Data Protection Officer*, Feb 2025.
- PDPC, *Personal Data Protection Guideline: Data Protection Impact Assessment*, 30 Apr 2026.
- Personal Data Protection Standard 2015 (security, retention and data integrity standards).
