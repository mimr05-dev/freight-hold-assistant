# Data Protection Impact Assessment (short)

Following the structure of the PDPC *DPIA Guideline* (30 Apr 2026): describe the processing, assess necessity, identify
risks, and record the measures and the residual risk. Teaching exercise, not legal advice.

## 1. Processing

| Item | Description |
| --- | --- |
| Purpose | Answer customers' and staff questions about held/delayed shipments and D&D charges faster and more accurately |
| Data subjects | Customers' and suppliers' contact staff, sole proprietors, hauliers and drivers, carrier/terminal/customs staff, own staff |
| Data | Names, phones, e-mails, addresses, company registration numbers, NRIC (3 parties, driver ICs, ID-card copies), bank accounts, plates, signatures, handwriting; Telegram chat ids and messages |
| Sources | Legacy exports, SE16 downloads, Excel tracker, e-mails, PDFs (text and scanned), company procedures and closed cases, Telegram |
| Recipients | Company staff (by role); OpenAI (masked text only); Telegram (approved replies only) |
| Storage | One office PC / server in Malaysia; database and encrypted vault in `data/` |
| Automated decisions | None about people. The tool proposes replies; a person decides. |

## 2. Necessity and proportionality

- The question can only be answered from shipment records, but **not from personal data**: the cause and D&D depend on
  dates, documents and statuses. So the tool masks personal data before analysis, and only staff can see it again.
- Customer identity is needed only to decide **who may receive** shipment details (chat ↔ customer link).
- ID-card copies and driver ICs have no role in answering these questions: they are withheld at ingest.

## 3. Risks and measures

| Risk | Likelihood / impact | Measures | Residual |
| --- | --- | --- | --- |
| Personal data sent to an overseas model | Medium / High | Gateway, firewall, minimised fact sheet, leak test (0 leaks), local OCR | Low (unknown names without context could slip; leak test on every change) |
| Shipment details sent to the wrong person | Medium / High | Admin-verified chat links, ownership check, re-check at approval and at send, unlinked → no details | Low |
| Wrong or invented cause told to a customer | Medium / Medium | Cause decided in code with evidence; "not enough evidence" path; output guard; human approval; sources shown | Low |
| Prompt injection via messages, e-mails or documents | Medium / Medium | Messages are data; injection detector → manual; model has no tools that act; approval required | Low |
| Over-retention of messages and logs | Medium / Low | Retention purge (90/365 days), originals encrypted | Low |
| Breach of the office PC | Low / High | Encrypted vault and OCR cache, sessions, audit, breach plan (72 h / 7 days) | Medium until hosted properly (backups, disk encryption) |
| Staff misuse (browsing names) | Low / Medium | Roles, reveal logging, audit of document access | Low |
| ID card images exposed in the repository or video | Low / High | `data/` and course files git-ignored; repository scan; demo uses redacted images | Low |

## 4. Outcome

Processing may go ahead with the measures above. Before real use: appoint/confirm the DPO, sign a data processing
agreement with the model provider, enable disk encryption and backups, and review this DPIA when the model, provider or
data sources change, or at least every year.
