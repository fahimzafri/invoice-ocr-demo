# Submission

- Name: Fahim Zafri
- Submission date 2026-12-4
- Hours actually spent: 5
- Live demo: <!-- TODO: https://invoice-intake-<project-number>.asia-northeast1.run.app --> (Google Cloud Run; data resets when idle. Click *Load sample invoices* to start.)
- Repository: https://github.com/fahimzafri/invoice-ocr-demo
- Run locally: `cp .env.example .env` (add an OpenRouter key), then `python run.py` or `docker compose up --build`, and open http://localhost:8000. Details in README.md.

## 1. Understanding the request

**What the client described:** staff type every invoice by hand; month-end close means overtime; a typo nearly caused a double payment. "Can AI read the invoices and enter them?"
Also Mr. Seiichi Yamashita said that the invoices can be handwritten or of different layouts too

**What I set out to solve:** the costly failure is not slow typing but **a wrong or duplicate payment entering the books**. The near-miss in the email is the real requirement. So the goal is *fewer keystrokes without lowering accuracy*: the AI does the reading, deterministic checks decide what can be trusted, and a person stays accountable for every registration (A proper Human in the Loop system). A system that is 95% automated but occasionally registers a wrong amount is worse than what they have today, because the errors stop being visible.

That shaped three decisions: (1) the AI's output is never trusted on its own; every invoice is cross-checked against itself, the partner master and the accounting system; (2) problems are explained to the reviewer in plain terms rather than silently "fixed"; (3) duplicate detection is a first-class feature, not an afterthought.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| Must a person approve every invoice, or do you want fully automatic registration? | A person approves every one; clean invoices can be approved in bulk with one click. | The accounting API cannot edit or delete a record, so a wrong registration cannot be undone through it. Trust has to be earned on real volume first. |
| When the supplier's own numbers are wrong (invoice_09 is ¥1 off), do you register the correct amount or send it back? | Send it back; never "fix" a supplier's invoice. | You pay what a valid invoice says. Correcting it ourselves hides the error and breaks the audit trail. |
| Who decides handwritten changes (invoice_08: "→3/15に変更")? Are they authorised instructions? | A person decides; the system blocks the invoice until someone does. | A handwritten change to a due date or bank account is a classic fraud and error vector. |
| Who maintains the partner master? What happens with new suppliers (invoice_10)? | The invoice is held, and the reason says the master needs the supplier. The system never creates partners (the API can't either). | Supplier onboarding usually involves checks (bank details, 登録番号) that should not be automated away. |
| Is the 登録番号 (qualified invoice number) authoritative for supplier identity? | Yes: it is matched first; a name match that contradicts it is an error. | It is unique and legally meaningful; supplier names vary (ヤマダ製作所 vs 株式会社山田製作所). |
| What is the convention for `unit` when the invoice prints none (invoice_01)? | `式` for lump sums, `個` otherwise, shown to the reviewer as a note. | The API requires a unit; the value doesn't affect amounts. |
| How do invoices arrive (email, shared folder, copier), and at what volume and peak? | Upload / sample import for the demo; ~1,000 per month, peaking at month-end. | Changes ingestion, not the core; sizing in §7. |
| Who reviews: one clerk or several at once? Is login needed? | 1–2 reviewers; no login in the demo. | Keeps scope small; multi-user locking and auth are listed as cuts. |
| Can invoice images (incl. bank details) be sent to a third-party LLM provider? | Yes for the demo; production needs a provider with no data retention / a Japan region. | Needs a data-protection decision from the client or a protected VPC. |

## 3. Scoping decisions

**What you built** (in priority order)
1. **Extraction → normalization → validation pipeline.** The LLM transcribes exactly what is printed; Python converts eras (令和8年 → 2026), △ minus signs, tax rates → codes; Python verifies everything.
2. **Verification checks** that mirror what the accounting API enforces and what it doesn't: line math, subtotal, tax per code rounded down (the API's rule), total, header-box total, partner master + 登録番号, duplicates (locally and in the accounting system), handwriting, dates.
3. **Registration** with a re-check against a fresh `GET /invoices` right before every POST, and timeout handling that looks the invoice up instead of retrying.
4. **Review UI**: document image beside the editable data, issues highlighted per field, printed vs recomputed totals, explicit resolution of handwritten notes, reject-with-reason, audit trail, bulk approval of clean invoices only.
5. **Evaluation script** with hand-typed ground truth for all 12 invoices, measuring field accuracy, routing accuracy and *unsafe* routes.
6. Single command (`python run.py` / `docker compose up`), Cloud Run deployment.

**What you left out, and why**
- **Authentication / multi-user locking**: needed in production, not for proving the approach. Approval is serialised by a process lock (fine with one instance).
- **Automatic registration without a human**: deliberately not built. It needs evidence from far more than 12 invoices first (§8).
- **Email / folder ingestion**: plumbing; it doesn't change the hard part.
- **Partner-master maintenance**: the API offers no endpoint for it, and onboarding is a business process.
- **Durable storage**: SQLite in the container resets together with the in-memory mock API, which keeps the two consistent. Production would use Cloud SQL.
- **Japanese UI**: the staff are Japanese; the UI labels are English with Japanese field names. Translating is cheap but came after correctness.
- **Model fallback / second-opinion extraction**: designed for (the model is a config value) but not built; the checks currently catch what a second model would.

## 4. Design and technology choices

```
file ─► ingest ─► LLM (transcribe) ─► normalize (Python) ─► validate (Python) ─► READY / NEEDS_REVIEW
                                                                        └─► human ─► approve ─► re-check ─► POST /invoices
```

- **LLM: Gemini Flash (`google/gemini-3.8-flash`) via OpenRouter.** It reads all 12 Japanese invoices, scans and handwriting included, correctly at ~$0.007 per invoice. OpenRouter keeps the model a config value, so it can be swapped for another vision model without code changes. *Rejected:* classic OCR (Tesseract) + regex/templates: brittle across supplier layouts and useless on handwriting; Azure/Google Document AI invoice models: good, but more setup and weaker on Japanese-specific fields (登録番号, 和暦) for this scope; a local model: no GPU, and accuracy would be the bottleneck.
- **"Transcribe, don't interpret."** The model returns strings exactly as printed (`"令和8年2月5日"`, `"△30,000"`) through a strict JSON schema. Conversion happens in tested Python. That makes failures *visible*: if the model misreads a digit, the arithmetic breaks instead of being silently "corrected".
- **PDF text layer + image together.** For text PDFs the text layer is passed as authoritative characters and the image for layout, which removes OCR risk for those files.
- **Validation is independent of the model.** I never ask the LLM whether its own output is right. The invoice must agree with itself (lines → subtotal → tax → total → header box), with the partner master, and with history.
- **Severity drives routing:** *error* blocks approval; *warning* allows approval but excludes the invoice from bulk approval; *info* is just a note.
- **FastAPI + React/TypeScript, SQLite, one container on Cloud Run** (max 1 instance, since the mock API is in-memory). *Rejected:* separate services (more moving parts, the same single-instance constraint), Firestore / Cloud SQL (cost and setup for a demo whose accounting backend resets anyway).

## 5. How you used AI, and how you checked it

**What you delegated to AI**
- *At runtime:* reading the invoices, which is the only AI step in the product.
- *During development:* I used an AI coding assistant as a pair programmer to scaffold the FastAPI/React code, write unit tests, and draft this document from my notes.

**How you verified the output**
- *Runtime output:* every extraction goes through the deterministic checks in §3. On top of that, `eval/run_eval.py` compares the result field by field with ground truth I typed by hand from the 12 documents. The key metric is **unsafe routes**: invoices that should need a person but were marked READY. Two fresh runs: **96/96 fields correct, 12/12 routed correctly, 0 unsafe** (after the fix below).
- *Generated code:* reviewed every module, with unit tests for each normalisation and validation rule (64 tests), including the tricky cases: per-code floor rounding (6,067.2 → 6,067), negative discount lines, era dates, duplicate ordering. Two bugs were found this way: a duplicate warning wrongly flagged the *original* invoice, and a race let the UI show a document as reviewable before its checks had run.

**A case where the AI got it wrong**
On invoice_08 someone wrote "→3/15に変更" (change to 3/15) in red ink, directly under the due date. The "→ 3/1" part is written **on top of the printed bank account number "1234567"**. The model could not separate the handwritten digits from the printed ones underneath. It transcribed the note as **"5 に変更"**, placed it "next to the bank account number", and judged that it changed **no field** (no suggested value). My first design trusted the model's judgement about which field a note affects, so the invoice was routed **READY**. The eval flagged it as the only unsafe route. Rewording the prompt did **not** fix it: the next fresh runs gave the same partial reading.

The fix was to stop relying on the model's interpretation. Any handwritten note containing correction language (変更, 訂正, 修正, 取消, 差替, →) is now a **correction marker** that blocks approval whatever the model says the note means. The reviewer reads the real value off the image, enters 3/15, and resolves the note. Every step is logged. Measured over 3 runs:

| Handwriting on the samples | Found | Read exactly | Routed safely |
|---|---|---|---|
| 04 "受領 1/20 経理" (receipt stamp) | 3/3 | 3/3 | 3/3 (warning) |
| 08 "至急" (urgent) | 3/3 | 3/3 | 3/3 (warning) |
| 08 "→3/15に変更" (due-date change over printed digits) | 3/3 | **0/3** | **3/3 (blocked)** |

The model reliably *notices* handwriting but cannot be trusted to *read* handwritten digits that overlap print. So the design does not depend on that reading. A handwritten change to a payment term is a human decision anyway, so even a perfect reading should not be applied automatically. Lesson: use the LLM to *find* things, and let deterministic rules decide what they mean for money.

For the same reason, digital PDFs get one more model-independent check. Every amount, invoice number and 登録番号 the model returns must literally appear in the PDF's text layer. This catches a misread digit that still keeps a line balanced, which the arithmetic alone would miss. Values typed in by a reviewer are exempt.

## 6. Integrating with the accounting system

Constraints and how they are handled:
- **Dates `YYYY-MM-DD`, integer yen, tax codes not rates:** normalised in Python (incl. 令和, full-width digits, △); tax codes come from `GET /tax-codes` rather than being hardcoded.
- **The API recalculates and rejects mismatches:** I validate with the *same* rule before posting (per code, rounded down), so an `AMOUNT_MISMATCH` surfaces in review with an explanation instead of as an API error. I send the *printed* totals, never my recomputed ones.
- **`unit` required:** defaulted (`式`/`個`) and shown as a note.
- **Only master partners:** matched by 登録番号, then name/alias; unknown suppliers are held.
- **No idempotency key, no update/delete:** duplicates are checked locally and against `GET /invoices` immediately before every POST, under a lock. On a timeout the invoice is looked up before anything is retried.

| Invoice | Result | How you handled it |
|---|---|---|
| 01 YM-2026-0107 | Registered | No units printed → defaulted, noted |
| 02 OSK-26-0112 | Registered | 2 pages, 26 lines in one extraction |
| 03 TF-2026-0115 | Registered | 8%/10% mixed; 8% tax 6,067.2 → 6,067 matches the API's floor rule |
| 04 SATO-260118 | Registered after a look | Receipt stamp "受領 1/20 経理" → warning, excluded from bulk approval |
| 05 MIT-2026-011 | Registered | Lump-sum lines: quantity / price null |
| 06 YM-2026-0122 | Registered | Printed as ヤマダ製作所 → P-1001 via 登録番号 + alias |
| 07 YM-2026-0107 | **Not registered (rejected)** | Same supplier + number as 01: the "pay twice" case. Approval is refused (409) |
| 08 TF-2026-0125 | Registered after a human decision | Handwritten change blocks it; reviewer set due date 2026-03-15 and resolved the note (logged) |
| 09 OSK-26-0128 | **Not registered (rejected)** | 134,088 + 13,408 = 147,496 but 147,497 printed: supplier error, return to the supplier |
| 10 SSL-2026-0203 | **Not registered (held)** | 新星ロジスティクス (T9090009000909) is not in the partner master |
| 11 SATO-260205 | Registered | 令和8年 → 2026 |
| 12 MIT-2026-014 | Registered | "△30,000" discount → −30,000 |

## 7. Cost, limits, and risk in production

- **Cost per invoice:** measured **$0.006–0.007** of LLM cost (≈2,600 input tokens, mostly the page image, plus ≈1,200 output tokens of JSON). Plus reviewer time: about 30 s for a clean invoice and 2–3 min for a flagged one, versus several minutes of manual typing today. <!-- TODO: confirm a manual-entry time with real numbers if you can -->
- **Monthly cost at 1,000 invoices per month:** LLM ≈ **$7**; retries and re-runs add a little. Cloud Run (1 vCPU, always-allocated CPU while running, scale to zero) ≈ $10–20 during business hours. Total roughly **$20–30/month**, negligible next to the staff hours saved.
- **Processing time per invoice:** **13–14 s** for the LLM call; checks are milliseconds. With 4 parallel workers, 1,000 invoices take ≈ 1 hour, which works for a month-end batch. More workers are limited by provider rate limits, not by the app.
- **Where this breaks first:** (1) the **single instance**: the in-memory mock API, SQLite and the process lock tie everything to one container; production needs Cloud SQL and DB-level uniqueness on (partner, invoice number). (2) **LLM provider rate limits and outages** at month-end: needs a queue with backoff and a fallback model. (3) **Partner-master drift**: every new supplier is a manual stop until the master is updated. (4) Unusual handwriting: mitigated by blocking on any correction mark, at the cost of more manual reviews.
- **How you would find out if something was registered incorrectly:** every document has an audit trail (extracted values, each human edit with old/new values, approval, API response). I would add a daily reconciliation of `GET /invoices` against approved documents, track the override and edit rate per supplier and field (a rising rate means the extraction is drifting), and re-run the evaluation set whenever the model or prompt changes.

## 8. What you would do with another 8 hours

1. **A larger, uglier evaluation set**: 12 invoices prove the design, not the accuracy. Collect ~100 real invoices with corrections from reviewers, and measure per-field error and unsafe-route rates. Everything else (auto-approval, model choice) depends on that data.
2. **Production hardening of registration**: Cloud SQL with a unique constraint on (partner, invoice number), auth for reviewers, a job queue with retries and a fallback model. These remove the single-instance limits in §7.
3. **Auto-approval for proven suppliers**: once the evaluation shows a supplier's invoices consistently pass clean, let those register without a click, with sampling-based spot checks. This is where the real time savings are, but only after (1).
