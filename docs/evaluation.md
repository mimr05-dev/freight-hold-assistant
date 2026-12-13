# Evaluation report

Latest numbers: [evaluation_results.md](evaluation_results.md) (written by `python -m fha.cli eval`; raw data in
`eval/results.json`). Run it once more with `gpt-6-luna` in `.env` to add the model's results.

## Test set (`eval/testset.json`)

My own set, in two parts:

- **dev** — what I looked at while building and tuning: 14 shipments (including the held ones and the traps I found:
  IM260097 with mis-labelled e-mails, IM260042 with a stale tracker remark, IM260056 with no explanation), 4 RAG
  questions, and the 12 sample messages.
- **holdout** — labelled afterwards from the raw e-mails, tracker and SE16 fields (a dump that did not go through my
  classifier), and **not used to change the rules**: 30 shipments across all 17 causes including exports, B/L and
  container references in odd formats, open and closed jobs and "not enough evidence" cases; 13 RAG questions written
  fresh (including Malay, a superseded-version trap and two "no match" questions); 14 new customer messages (Malay,
  injection in a different wording, request for a driver's phone number, legal threat, another customer's job, an
  unlinked sender, an open job with no hold, D&D in Malay).
- Not easy cases only: ambiguous jobs accept two answers (EX260029 docs vs VGM, IM260054 D/O hold vs HS query), and three
  jobs are labelled "insufficient".
- Automatic checks over **all** jobs: D&D against the 39 carrier D&D invoices and the 58 jobs with DEM/DET charges,
  export storage, and document mismatches against the 5 jobs where staff e-mailed about a discrepancy.

## Measures

| Measure | How |
| --- | --- |
| Cause accuracy | predicted primary cause (or INSUFFICIENT / CONFLICTING) equals the label |
| Evidence | the expected e-mail is among the evidence shown for the cause |
| Open/resolved | the cause's state matches the label for held/open jobs |
| D&D | chargeable days and amount equal the carrier invoice; amount equals the billed DEM/DET; storage equals STO; split adds up |
| Mismatches | real mismatch found for jobs with a discrepancy e-mail (recall); real mismatches found without one (possible false alarms); cosmetic differences ignored |
| Citations | RAG answer cites the expected document and section; superseded versions never cited; links carry `#page=N` |
| RAG vs keyword | hit@1 and hit@3 of semantic, BM25 keyword and hybrid retrieval on the same questions |
| Draft vs manual | ticket outcome equals the expected outcome |
| Privacy leaks | leak test over everything sent to/from the model, the index, logs, drafts and replies |
| Made-up answers | drafts blocked by the output guard (invented numbers, promises), invalid model outputs, RAG statements dropped for unretrieved citations |

## Results (offline run, 8 Dec 2026)

| Measure | dev | holdout |
| --- | --- | --- |
| Primary cause | 14/14 | 30/30 |
| Expected evidence cited | 7/7 | 20/20 |
| Draft vs manual | 12/12 | 14/14 |
| RAG answer, right document and section | 4/4 | 12/13 |
| Superseded version cited | 0 | 0 |

All jobs: D&D days and amount equal to the carrier invoice **39/39**, equal to billed DEM/DET **58/58**, export storage
57/58, split adds up 58/58. Mismatches: **5/5** found, 0 unconfirmed, 25 cosmetic differences ignored, 3 low-confidence
scans marked unverified. Leak test: **0 leaks**. Retrieval comparison on the holdout questions (offline vectors):
semantic hit@1 5/11, keyword 6/11, hybrid 8/11 — hybrid is used.

The 100% cause scores need an honest reading: the e-mails follow templates, and my rules were written for those
templates, so held-out jobs from the same data are close to the training distribution. The hidden marking set uses the
same data, so I expect similar but not perfect results; a new carrier's wording would be missed (see the improvement plan).

## Results with the model (`gpt-6-luna` through LangChain, LangGraph pipeline, 10 Dec 2026)

| Measure | dev | holdout |
| --- | --- | --- |
| Primary cause | 14/14 | 30/30 |
| Expected evidence cited | 7/7 | 20/20 |
| Draft vs manual | 12/12 | 14/14 |
| RAG answer, right document and section | 4/4 | 12/13 |
| Superseded version cited | 0 | 0 |

Leak test **0 leaks** in 4,189 places (81 model calls), 1,675 known personal values searched. 48 model calls, 0 errors,
0 invalid outputs, 2 drafts blocked by the output guard (the template reply was used instead). Retrieval with OpenAI
embeddings on the holdout questions: semantic hit@1 9/11, keyword 6/11, hybrid 9/11 (hit@3: 11/11, 9/11, 10/11).

Compared with the run on 9 Dec (direct OpenAI SDK, before the move to LangChain and LangGraph), every result is the same
or better. The holdout status question "Where is TZWU8111440?" was handed to a person on 9 Dec (the model said the
records do not confirm where the container is now) and got a draft this time, so draft vs manual went from 13/14 to
14/14. I did not tune anything on this item; it is a borderline case where the model's caution varies between runs.

## Error analysis and what I changed

| # | What went wrong (found by) | Why | Change | Effect |
| --- | --- | --- | --- | --- |
| 1 | IM260042 had no cause at all (dev) | The AUG sheet has no Status column; my parser treated every remark as "Status - Remark" and moved "OGA approval pending" into status | Split only when the column is "Status / Remarks" | Remark found; the tool then showed it **conflicts** with PRMMST (permit approved before arrival) → "conflicting evidence", no draft |
| 2 | IM260034 and others missed the congestion advisory | Subject says "Northpor" (cut off) | Terminal pattern accepts "northpor" | Advisories linked |
| 3 | Broadcast congestion became the main cause of IM260070 over a valuation query | Advisories attach to every import at the terminal and scored like a direct e-mail | Broadcasts score as weak (1) and are excluded from the D&D split unless confirmed | IM260070 → valuation query |
| 4 | IM260013: 11 of 14 D&D days "not explained" | Permit hold ended at permit approval (07/07), but the box was released 17/07 | A hold ends when the D/O is issued after release (imports) or at gate-in (exports) | Unexplained days fell sharply; remaining ones are genuine |
| 5 | IM260073 mismatch score 15 | One event per document pair | One event per job and field | Scores comparable |
| 6 | 4 "real" weight mismatches with no staff e-mail | 0.5% tolerance | Looked at all B/L–packing list pairs: noise ≤1.4%, real ≥10.9% → 3% | 0 unconfirmed; 5/5 still found |
| 7 | EX260048 quantity mismatch | OCR missed invoice item lines | Quantity sums from scanned invoices are "unverified" | No false alarm; shown for checking |
| 8 | Two D&D drafts refused by the guard | "1,475.00" in the reply vs 1475.0 in the facts | Numbers compared in canonical form | Correct drafts pass; invented numbers still blocked (unit test) |
| 9 | Leak test: 7 names + 1 phone in masked OCR text | "Driver signature: <name>" was not a trigger; names found by context were not reused | Trigger added; learned names go into the gazetteer; a second masking pass over everything | **0 leaks** |
| 10 | "How do I book a flight to Bangkok?" matched a procedure | Malay glossary mapped "do" to "delivery order" | Glossary only maps "d/o" | Correct "no match" |
| 11 | RAG found the right SOP but the wrong section (e.g. "Actions" instead of "Documents required") | Short section chunks; local vectors weak | Section router (question intent → standard section titles), document title matching, light stemming, hybrid retrieval | Holdout answers 10/13 → 12/13 |
| 12 | Carrier-invoice comparison showed "n/a" | Total captured with the sentence's full stop ("1,060.00.") | Tighter pattern | 39/39 compared and equal |
| 13 | Clean install with RapidOCR (no Tesseract): **14 leaks**, all phone numbers; IM260022 cause missed | RapidOCR drops spaces and damages numbers: "plscall <name>012-555xxxx", "+6012·555xxxx", "et60 12-555 xxxx", a number split over two lines; headings like "D/ORELEASEHOLDNOTICE" | OCR-tolerant phone detector on digit groups (odd separators, line breaks, prefixes), handwritten-note pattern, headings and labels matched without spaces, page types re-derived from cached text | **0 leaks** with both engines; IM260022 found from the hold notice |
| 14 | Live test: a draft said "RM1,020.0" and asked a customer to send a payment slip for a hold that ended in September | Amounts reached the model as 1020.0; the prompt did not stress whether the hold was still open | Fact sheet gives amounts as "RM 1,020.00" (also per container), says "still open" or "resolved on …" and when the boxes left the port; prompt `draft-reply-v2` asks for nothing on a resolved hold; resolved holds get no "documents required" excerpts | Drafts in the past tense with correct amounts (ticket #10) |
| 15 | Live test: "Caj demurrage … kenapa tinggi sangat?" went to a person as a complaint | The intent prompt flagged any "complaint about money" | `intent-v2`: only refunds, waivers, compensation, threats or legal language count; asking why a charge is high is a D&D question | Draft as expected; legal-threat holdout message still goes to a person |
| 16 | Live test: AI drafts fell back to the template ("model unavailable") | The privacy firewall found a "name": OCR had taught the system "Code" and "Description" as names, and my own prompt says "checked in code" | Form and heading words are never learned as names; the firewall checks only the data put into a prompt; the warning now says the real reason | Model drafts again; leak test still 0 |
| 17 | Live test: reply to an unlinked chat refused with HTTP 409 | Approval refused every reply to an unlinked chat, though the page offered a safe one | Replies to unlinked chats are allowed only without any job, B/L or container number and without a linked job (checked again at send time) | Safe reply sent; test added |
| 18 | Live test: after the simulator restarted, no new message arrived; my first fix then stored old messages again and again | The simulator starts its update ids again; it also lists old messages when asked without an offset | A restart is recognised only by a message newer than the last one stored but with a lower id; duplicates removed with `scripts/remove_tickets_from.py` | Test reproduces the loop (21 tickets instead of 3) and passes with the fix |
| 19 | Model run: 2–3 leaks in stored OCR text with RapidOCR ("Signed:Namebinti…", "+60 12=345 6789", "eomtactName…") and a trace id read as an identity number | OCR glued names to labels, read "-" as "=", and names learned late were not applied to earlier documents | Glued labels and "a/l"/"binti" separated, full names found even when glued, known phones matched by their digits with odd separators, `fha.cli remask` repeats until nothing changes, trace ids not scanned | **0 leaks** |

## Local OCR engines compared (the sensitive step runs locally)

Reading scans — including ID cards, signatures and handwriting — is the most sensitive step, so it never leaves the PC.
Two local engines were run on the same 474 PDFs with the same pipeline (`scripts/ocr_compare.py`):

| Measure | Tesseract 5 | RapidOCR (ONNX, pip only) |
| --- | --- | --- |
| Scanned documents found (bundles split) | 219 | 221 |
| Readable (confidence ≥ 60 and key fields found) | 117 | 131 |
| Linked to a job | 120 | 132 |
| Mean OCR confidence | 77.5 | 81.7 |
| Rotated pages corrected | 21 | 45 |
| ID-card copies detected and withheld | 9 | 9 |
| Primary cause (dev / holdout) | 14/14 · 30/30 | 14/14 · 30/30 |
| Real mismatches found (of 5 confirmed) | 5/5 | 4/5 |
| Leak test | 0 | 0 |

RapidOCR reads more of the poor and rotated scans; Tesseract keeps the page layout better, which helps the column-based
field extraction (consignee under its label), so it finds one more mismatch. `OCR_ENGINE=auto` uses Tesseract when it is
installed and RapidOCR otherwise; both are acceptable, and neither sends anything off the PC.

## Remaining errors and limits

- *"Kastam tahan kontena sebab duti belum bayar, apa perlu buat?"* finds SOP-IMP-01 instead of SOP-IMP-05 with the
  offline local vectors (they are not multilingual). With OpenAI embeddings the semantic search finds it first; keyword
  and hybrid still miss it at rank 1, but the answer cites the right section.
- The model is sometimes over-cautious on plain status questions ("Where is TZWU8111440?") and hands them to a person.
  Safe, but it costs staff time; a status-only answer built in code would avoid the model call.
- OCR of poor scans keeps producing new shapes of names and phone numbers. The leak test and `fha.cli remask` catch them,
  so both should run after every ingest.
- Export storage for EX260094: the box is still in port and the next sailing date is not in the evidence, so storage
  cannot be calculated yet (billed RM 240 already). Shown as missing.
- About 45 scan pages are unreadable; they are flagged and never used as evidence.
- Labels are my own reading; for EX260029 (missing documents e-mail vs "tunggu VGM" remark) and IM260054 two answers are
  accepted.
