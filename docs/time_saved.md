# Time saved

One question: a customer asks "why is my container held?" (or "why this D&D?") and an operations executive answers it.

## Assumptions

- "Before" follows the README's description of today's work: the executive opens the job system, the customs portal,
  permit status, the shipping-line e-mails, scanned documents and the Excel tracker one by one, answers from memory of
  the procedures, and for D&D works the days and tiers out by hand. Minutes are my estimates for an experienced
  executive with the systems already open; searching the mailbox and scans is the slow part (575 e-mails, 474 PDFs, some
  mis-labelled or unreadable).
- "After" includes the person's review time (the system never sends on its own).
- System time was measured with `python -m fha.cli eval` and `gpt-6-luna` on 9 Dec 2026: median **3.3–3.8 s** per
  message from arrival to draft (0.01 s without the model).
- Review time was measured on the prototype from the audit log: the time from first opening a ticket
  (`ticket_viewed`) to approving or sending the reply, for the tickets handled during testing on 8–9 Dec 2026.

## Review time measured on the prototype

| Ticket | Kind | Opened → approved or sent |
| --- | --- | --- |
| #13 | Hold question from the real Telegram bot, model draft approved unchanged | 35 s |
| #5 | Prompt injection, short manual reply | 22 s |
| #1 | Not enough evidence, manual reply | 86 s |
| #4 | Malay hold question, model draft edited | 237 s |
| #3 | Hold question, model draft edited (amount format, removed an out-of-date request) | 262 s |
| #6 | Unlinked chat, manual reply | 266 s |

Median **2.7 minutes** (mean 2.5). Left out: one ticket approved the next morning and one rejected while a bug was being
fixed. The longer times include checking the draft with a second person during testing, so day-to-day review should be
shorter; a draft that needs no edit took 35 seconds. No D&D draft was approved during testing, so the D&D review time
below is still an estimate (one minute more than a hold question, for the D&D table).

## Hold / delay question

| Step | Before (min) | After (min) |
| --- | --- | --- |
| Read the message, work out which shipment (job, B/L or container in odd formats) | 2 | 0 (system) |
| Open the job system, find the job, read the status code | 2 | 0 (system) |
| Check customs status and permit status (portal, SE16 screens) | 4 | 0 (system) |
| Search the mailbox for carrier, customs and customer e-mails about this job | 8 | 0 (system) |
| Open scans and the Excel tracker, read remarks (some in Malay, some unreadable) | 5 | 0 (system) |
| Recall or look up the procedure: what to tell the customer, which documents | 3 | 0 (system, with citations) |
| Write the reply (and check it is not promising anything) | 4 | 0 (draft) |
| **Review**: read the draft, open the evidence and citation, edit if needed, approve | – | 2.7 (measured median) |
| Wait for the draft and the send | – | 0.1 (measured: about 4 s) |
| Supervisor / colleague check when unsure | – | 1 (when the tool says "manual reply needed": shown with the reason) |
| **Total** | **28** | **3.8** |

**Time saved: about 24 minutes per question (≈ 86%).** (28 → 3.8 minutes)

## D&D question

| Step | Before (min) | After (min) |
| --- | --- | --- |
| All steps of the hold question up to the procedure | 21 | 0 (system) |
| Find discharge and empty-return dates, free time and tariff for the carrier | 3 | 0 (system) |
| Work out chargeable days, tiers per container, total | 4 | 0 (code, checked against the carrier invoice) |
| Decide which days are due to which cause and who pays (POL-01) | 3 | 0 (code) |
| Write the reply | 3 | 0 (draft) |
| **Review** draft, D&D table, evidence | – | 3.7 (estimate: measured hold review + 1 min) |
| Send | – | 0.1 |
| Escalation when evidence is missing | – | 1 |
| **Total** | **34** | **4.8** |

**Time saved: about 29 minutes per question (≈ 86%).** (34 → 4.8 minutes)

At the current volume (about 1 such question per working day by e-mail) that is roughly 25 minutes a day; at the
Telegram volume assumed in `cost.md` it is several hours a day of an executive's time. The biggest gain is not speed
but fewer wrong answers: the D&D figures match all 39 carrier invoices, and the tool says "not enough evidence" instead
of guessing.
