# Invoice Intake: Step-by-Step Plan (FastAPI + React/TypeScript)

Time budget is about 8 hours of real work. The hour estimates per phase are targets. Stick to them; going over budget costs you points.

---

## Phase 0: Understand the traps before writing code (30 min)

You are graded mostly on judgment. The sample set has deliberate edge cases. These are my findings; open each file and confirm them yourself before relying on them.

| File | Invoice no. | Supplier → partner | What's special | Correct outcome |
|---|---|---|---|---|
| 01 | YM-2026-0107 | 株式会社山田製作所 → P-1001 | Text PDF. **No unit column printed**, but the API requires `unit` | Register (default unit + warning) |
| 02 | OSK-26-0112 | 大阪機械工業 → P-1004 | **2 pages**, 26 lines | Register (tests multi-page) |
| 03 | TF-2026-0115 | 東京フーズ → P-1003 | **Mixed 8% / 10%**. 8% tax = 6,067.2 → **floor** 6,067 | Register |
| 04 | SATO-260118 | 有限会社佐藤商店 → P-1002 | Slash dates `2026/01/18`. Handwritten **"受領 1/20 経理"** (a receipt stamp, not a data change) | Register; show the annotation |
| 05 | MIT-2026-011 | みらいIT → P-1005 | Lump-sum lines (式) with no qty or unit price | Register (qty/price = null) |
| 06 | YM-2026-0122 | **ヤマダ製作所** (katakana alias) → P-1001 | Name differs from the master; match by alias or registration no. | Register |
| 07 | YM-2026-0107 | 山田製作所 → P-1001 | **Same invoice as 01, rescanned.** This is the CEO's "nearly paid twice" scenario | **Block as duplicate** |
| 08 | TF-2026-0125 | 東京フーズ → P-1003 | Mixed tax. **Handwritten red "→3/15に変更"**: due date changed from 2/25 to 3/15? | **Human decides** the due date |
| 09 | OSK-26-0128 | 大阪機械工業 → P-1004 | PDF with image only (no text layer). **Supplier arithmetic error:** 134,088 + 13,408 = **147,496**, but the printed total is **147,497** | **Hold.** API returns AMOUNT_MISMATCH. Do not silently fix it; contact the supplier |
| 10 | SSL-2026-0203 | **新星ロジスティクス** (T9090009000909) | **Not in the partner master** | **Hold.** PARTNER_NOT_FOUND. The master must be updated first |
| 11 | SATO-260205 | 佐藤商店 → P-1002 | **Japanese era dates: 令和8年 = 2026** | Register |
| 12 | MIT-2026-014 | みらいIT → P-1005 | **Discount line `△30,000` = −30,000** (△ means minus) | Register (negative amount) |

Expected end state: **8 registered, 4 not registered (07 duplicate, 08 needs a decision, 09 supplier error, 10 unknown partner).** Invoice 08 becomes registered once a human picks the due date.

> Never hardcode these per-file answers in your code. Use them only as **ground truth for your evaluation script** (Phase 5).

### Todo
- [ ] Read `TAKE_HOME.md` end to end once more.
- [ ] Open every invoice and confirm the table above.
- [ ] Start `SUBMISSION.md` now (copy the template) and fill section 2 (questions + assumptions) while it's fresh. Questions to include:
  - Handwritten corrections (08): does the handwritten due date override the printed one? *Assumption:* never auto-apply; a human decides.
  - Supplier math errors (09): register the corrected amount or reject? *Assumption:* reject and contact the supplier, because the amount to pay must match the supplier's document.
  - Unknown suppliers (10): who maintains the partner master? *Assumption:* hold the invoice and notify; never auto-create partners (the API can't anyway).
  - Missing `unit` (01): what is the accounting convention? *Assumption:* `式` for lump-sum lines, else `個`, marked as a warning.
  - Is a human approval step acceptable, or do they want zero-touch? *Assumption:* human approval for v1; trust is earned before auto-posting.
  - Volume, timing, and who reviews (one clerk or several)? *Assumption:* about 1,000/month peak at month-end, 1 or 2 reviewers.
  - Where do invoices arrive (email, shared folder, copier)? *Assumption:* uploaded or dropped in a folder for the demo.
  - Is the registration number (登録番号, the qualified invoice number) authoritative for supplier identity? *Assumption:* yes, it is the strongest key.

---

## Phase 1: Project skeleton (45 min)

### Target layout
```
invoice-intake/
├── accounting_api.py          # copied verbatim from TAKE_HOME §8. DO NOT MODIFY
├── backend/
│   ├── pyproject.toml / requirements.txt
│   ├── app/
│   │   ├── main.py            # FastAPI app, routes, serves frontend build
│   │   ├── config.py          # env vars: LLM key, model, ACCOUNTING_URL, API key
│   │   ├── models.py          # Pydantic: ExtractedInvoice, Line, Issue, InvoiceRecord
│   │   ├── db.py              # SQLite (sqlite3 or SQLModel)
│   │   ├── ingest.py          # file → page images (+ text layer if any)
│   │   ├── extract.py         # LLM call → ExtractedInvoice (raw)
│   │   ├── normalize.py       # dates, amounts, tax codes, units (deterministic)
│   │   ├── validate.py        # all checks → list[Issue]
│   │   ├── partners.py        # partner matching
│   │   └── accounting.py      # client for :8080 (GET partners/invoices, POST)
│   └── tests/
│       ├── test_normalize.py
│       └── test_validate.py
├── frontend/                  # Vite + React + TS
├── eval/
│   ├── ground_truth.json      # hand-written expected values for the 12 invoices
│   └── run_eval.py            # field-by-field accuracy report
├── invoices/                  # the 12 samples
├── docker-compose.yml         # (or run.py, see Phase 8)
├── README.md
└── SUBMISSION.md
```

### Todo
- [ ] `git init`, add a `.gitignore` (`.env`, `node_modules`, `__pycache__`, `*.db`, `dist`).
- [ ] Copy §8 into `accounting_api.py`. Run `python accounting_api.py` and check `curl http://localhost:8080/health`.
- [ ] `curl -H "X-API-Key: demo-key-1234" http://localhost:8080/partners`. Save the output; you'll refer to it.
- [ ] Backend deps: `fastapi uvicorn[standard] pydantic httpx pymupdf python-multipart` + an HTTP client for the LLM provider (OpenRouter).
- [ ] Frontend: `npm create vite@latest frontend -- --template react-ts`, then `npm i @tanstack/react-query` (optional but saves time).
- [ ] `.env.example` with `LLM_API_KEY=`, `LLM_MODEL=`, `ACCOUNTING_URL=http://localhost:8080`, `ACCOUNTING_API_KEY=demo-key-1234`.

---

## Phase 2: Ingest + LLM extraction (1.5 h)

### 2.1 Ingest (`ingest.py`)
- [ ] For `.pdf`: open with PyMuPDF (`fitz`). For **each page**, render a PNG at about 200 DPI **and** extract `page.get_text()`.
  - Text non-empty → text-layer PDF (01–03). Empty → scanned PDF (09).
- [ ] For `.jpg/.png`: use the image as-is (optionally downscale the long side to about 2000 px to cut tokens).
- [ ] Output: `IngestedDoc { file_name, sha256, pages: [{image_png_bytes, text_layer|None}] }`.
- [ ] **Compute a sha256 of the file**, a cheap first duplicate guard (same file uploaded twice).

### 2.2 Extraction schema (`models.py`): extract **as printed**, normalize later
Ask the LLM for raw strings where interpretation is risky. That way normalization is deterministic Python you can unit-test.
```python
class RawLine(BaseModel):
    description: str
    quantity: str | None        # as printed, e.g. "120"
    unit: str | None            # e.g. "個", "式", None if blank
    unit_price: str | None      # e.g. "1,250"
    tax_rate: str | None        # e.g. "8%" if a per-line column exists
    amount: str                 # e.g. "150,000" or "△30,000"

class RawTaxRow(BaseModel):
    rate: str                   # "10%"
    taxable_base: str | None    # "対象 304,000"
    tax: str

class Annotation(BaseModel):
    text: str                   # transcription of handwriting/stamp
    location_hint: str          # "near due date", "next to addressee"
    possible_effect: str        # e.g. "may change due_date to 3/15"

class RawInvoice(BaseModel):
    supplier_name: str
    supplier_registration_no: str | None   # T + 13 digits
    addressee: str | None
    invoice_number: str
    issue_date: str             # as printed: "令和8年2月5日", "2026/01/18"
    due_date: str | None
    header_total: str | None    # 御請求金額 box
    lines: list[RawLine]
    subtotal: str | None
    tax_rows: list[RawTaxRow]
    total: str | None
    annotations: list[Annotation]  # handwriting, stamps, strike-throughs
    page_count_seen: int
    uncertain_fields: list[str]    # fields the model could not read clearly
```

### 2.3 LLM call (`extract.py`)
- [ ] Choose **one vision model** and wrap it behind `extract(doc) -> RawInvoice` so it's swappable. Pick one:
  - **Gemini Flash (free tier):** zero cost, good Japanese OCR. Easiest to justify given "bring your own key".
  - **Larger frontier vision models:** a few cents per invoice, very strong at Japanese and handwriting.
  - Document the choice and what you rejected (e.g. Tesseract/classic OCR + regex: brittle across layouts and handwriting; Azure Document Intelligence: good, but more setup and lock-in for an 8 h scope).
- [ ] Send **all page images in one request** (handles 02's 2 pages) + text layer if present ("Use this text layer as authoritative for characters; use the image for layout").
- [ ] Use **structured output / JSON schema mode** (tool-calling or `response_schema`) so you get valid JSON. Validate with Pydantic. On failure, retry once with the validation error in the prompt, then mark `extraction_failed`.
- [ ] Prompt rules (write them explicitly):
  - "Transcribe values exactly as printed. Do not calculate, correct, or infer missing values."
  - "△ or ▲ before a number means negative. Keep the symbol."
  - "If a field is blank on the document, return null. Do not guess."
  - "List every handwritten mark, stamp, or correction in `annotations`. Do not apply them to other fields."
  - "If a value is hard to read, add the field name to `uncertain_fields`."
- [ ] Temperature 0. Log raw request metadata, response, token usage, and latency per invoice (needed for the cost section).
- [ ] **Cache extraction results by file sha256** to disk/DB. Re-running won't re-bill you, and the demo stays fast.

---

## Phase 3: Deterministic normalization (45 min) + unit tests

`normalize.py`: pure functions, **no LLM**. Write the tests first; they're quick.

- [ ] `parse_amount("△30,000") -> -30000`. Strip `¥ , 円 spaces`, handle full-width digits (`unicodedata.normalize("NFKC", s)`), `△ ▲ -` → negative. Raise on decimals.
- [ ] `parse_date(s) -> date`:
  - `2026年1月7日`, `2026/01/18`, `2026-01-18`
  - Japanese era: `令和N年M月D日` → year = 2018 + N (令和1 = 2019; 令和8 = 2026). Also handle `R8`. Optionally 平成 (1988 + N).
  - Raise on anything else (→ issue, not a guess).
- [ ] `rate_to_tax_code("10%") -> "T10"`, `"8%" -> "T08"`, anything else → error. Get the list from `GET /tax-codes` at startup; don't hardcode.
- [ ] **Per-line tax code assignment:**
  - Line has its own rate column (03, 08) → use it.
  - Else, a single tax row on the invoice → apply that rate to all lines.
  - Else (multiple rates, no per-line column) → issue `TAX_CODE_AMBIGUOUS`, human picks.
- [ ] `unit` default: missing unit → `"式"` if quantity is null, else `"個"`; add a **warning** issue `UNIT_DEFAULTED`.
- [ ] `quantity` / `unit_price` → int or None.
- [ ] Output `NormalizedInvoice`, shaped exactly like the API payload plus `partner_code: str | None`, and keep the printed totals alongside for comparison.
- [ ] `pytest` cases: every example above + 令和8年2月5日 → 2026-02-05.

---

## Phase 4: Verification layer (1.5 h). This is the core of the grade.

`validate.py` returns `list[Issue]` where `Issue = {code, severity: "error"|"warning"|"info", field, message, details}`.

**Principle:** the LLM reads; Python verifies. Never ask the LLM "is this correct?" as your check. Use arithmetic and master data, which are independent of the model.

### Checks (implement in this order of value)
- [ ] **A. Arithmetic cross-check** (catches misreads *and* supplier errors):
  1. Each line: if qty and unit_price are present, `qty * unit_price == amount`, else error `LINE_MATH`.
  2. `sum(line.amount) == printed subtotal`, else error `SUBTOTAL_MISMATCH`.
  3. Per tax code: `floor(sum(amounts for code) * rate) == printed tax for that rate` (**same rule as the API**: floor, per code), else `TAX_MISMATCH`.
  4. `subtotal + tax == printed total`, else `TOTAL_MISMATCH` (this catches 09).
  5. `printed total == header_total` (御請求金額 box), else `HEADER_TOTAL_MISMATCH`.
  - *Why this check:* a single misread digit almost always breaks at least one of these equations. It's free, deterministic, and mirrors exactly what the API will reject.
  - **Important:** when the math fails, do NOT "fix" by sending recomputed totals. Either the model misread (human corrects the field) or the supplier erred (reject). The human decides which.
- [ ] **B. Partner matching** (`partners.py`), in priority order:
  1. `registration_no` exact match against the master → strong match.
  2. Normalized name match: NFKC, strip `株式会社 / 有限会社 / (株) / (有)` and spaces, compare against `name` + `aliases`.
  3. If 1 and 2 disagree → error `PARTNER_CONFLICT`. If neither matches → error `PARTNER_NOT_IN_MASTER` (10).
  4. Name matched but reg no missing/unreadable → warning.
- [ ] **C. Duplicate detection**:
  1. Same file sha256 already processed → error `DUPLICATE_FILE`.
  2. Same `(partner_code, invoice_number)` in the **local DB** *or* in `GET /invoices` from the accounting API → error `DUPLICATE_INVOICE` (07).
  3. Soft: same partner + same total + same issue date but a different number → warning `POSSIBLE_DUPLICATE`.
- [ ] **D. Dates**: parseable, `due_date >= issue_date`, issue date not in the future, not older than, e.g., 1 year → warning.
- [ ] **E. Annotations present** → warning `HANDWRITTEN_NOTE`, with the transcription shown to the reviewer. If `possible_effect` mentions a field (08 due date) → **error** `HANDWRITTEN_CHANGE` that blocks until a human resolves it.
- [ ] **F. Model-flagged uncertainty**: each `uncertain_fields` entry → warning on that field.
- [ ] **G. Addressee check**: addressee should contain `サンプル商事`, else warning (misdelivered invoice).
- [ ] **H. Required API fields present** (lines ≥ 1, every line has description/unit/amount/tax_code).

### Routing (status machine)
```
uploaded → extracting → extracted
   extracted + any error   → NEEDS_REVIEW
   extracted + only warn   → NEEDS_REVIEW (soft: shown as "ready, check notes")
   extracted + no issues   → READY
READY / NEEDS_REVIEW --(human approve)--> REGISTERING → REGISTERED | REGISTRATION_FAILED
any --(human reject + reason)--> REJECTED
```
- [ ] Decide and **write down** your line: v1 = **every invoice needs a human click**, but READY ones can be **bulk-approved** in one action. Error-level issues **block** approval until edited or overridden with a typed reason (audit trail). Justify it: the cost of a wrong payment far exceeds a few seconds of review, and the CEO's pain is typing, not clicking.

---

## Phase 5: Evaluation script (45 min). Proves you verified the AI.

- [ ] `eval/ground_truth.json`: for each of the 12 files, the values **you typed by hand from the documents**: invoice_number, partner_code (or null), issue/due date, every line amount, subtotal, tax, total, and expected final outcome (`registered` / `duplicate` / `needs_decision` / `supplier_error` / `unknown_partner`).
- [ ] `eval/run_eval.py`: run the pipeline (extract → normalize → validate) on all 12, compare field by field, and print:
  - per-field accuracy (e.g. `invoice_number 12/12, line amounts 61/62`),
  - per-invoice: expected outcome vs routed status,
  - **critical:** count of invoices that would be **wrongly auto-routed to READY** (this must be 0).
- [ ] Run it 2–3 times (or with 2 models). Note any variance. Paste the table into SUBMISSION §5 and the "AI got it wrong" example (you'll likely find one: handwriting, the △ sign, era dates, or 2-page totals).

---

## Phase 6: Accounting integration (45 min)

`accounting.py` (httpx, timeout 10 s, `X-API-Key` header from env):
- [ ] `get_partners()`, `get_tax_codes()`: fetch at startup and cache. Refresh button or TTL.
- [ ] `list_invoices()` for the duplicate check.
- [ ] `register(payload)`:
  1. **Re-run validation immediately before posting** (the data may have been edited).
  2. **Re-check duplicates against `GET /invoices` right before POST** (idempotency; the API has no idempotency key, so this is your guard).
  3. POST. On `success: true` store `accounting_id`, status `REGISTERED`, timestamp, who approved.
  4. Map each error code to a human message + status:

| Code | What you do |
|---|---|
| `PARTNER_NOT_FOUND` | `REGISTRATION_FAILED`: "Supplier not in master; ask IT to add it, then retry" |
| `DUPLICATE_INVOICE` | Mark `DUPLICATE`; link to the existing accounting record. **Never retry** |
| `AMOUNT_MISMATCH` | Show `details.expected_*` vs sent values side by side; back to `NEEDS_REVIEW` |
| `UNKNOWN_TAX_CODE` / `VALIDATION_ERROR` / `DUE_DATE_BEFORE_ISSUE_DATE` | Back to `NEEDS_REVIEW` with message (these mean your own validation missed something; log it as a bug) |
| `UNAUTHORIZED` / connection error / 5xx | Keep status, show "accounting system unavailable", allow retry. **Do not** retry blindly on timeouts: check `GET /invoices` first, because the POST may have succeeded |

- [ ] Payload mapper: `NormalizedInvoice → API JSON`, `currency: "JPY"`, ints only, `quantity/unit_price` null for lump sums.
- [ ] Note in the submission: the API has no update/delete-one endpoint, so a wrong registration **cannot be fixed via API**. That's another reason for human approval before POST.

---

## Phase 7: FastAPI routes + React review UI (2 h)

### Backend routes (`main.py`)
| Method | Path | Purpose |
|---|---|---|
| POST | `/api/documents` | Upload 1..n files (multipart) → create records, run pipeline (BackgroundTasks) |
| POST | `/api/documents/import-samples` | Load all 12 from `invoices/` (demo button) |
| GET | `/api/documents` | List: id, file, supplier, invoice no., total, status, issue counts |
| GET | `/api/documents/{id}` | Full record: raw extraction, normalized data, issues, history |
| GET | `/api/documents/{id}/pages/{n}` | Page PNG for side-by-side view |
| PUT | `/api/documents/{id}` | Save human edits → **re-validate** → return new issues |
| POST | `/api/documents/{id}/approve` | Body: `{override_reason?}` → register |
| POST | `/api/documents/approve-ready` | Bulk approve all READY |
| POST | `/api/documents/{id}/reject` | Body: `{reason}` |
| GET | `/api/health` | Includes accounting API reachability |

- [ ] Store an **audit log** per document: extracted values, every human edit (field, old, new, when), approval, API response. Cheap to do; great for the "how would you find out if something was wrong" answer.
- [ ] Mount the built frontend: `app.mount("/", StaticFiles(directory="frontend/dist", html=True))` (after the API routes).
- [ ] CORS for `http://localhost:5173` in dev.

### Frontend (React + TS)
- [ ] `src/types.ts`: mirror the Pydantic models by hand (or generate with `openapi-typescript` from `/openapi.json`, a nice touch).
- [ ] **Queue page:** table with status badges (READY green, NEEDS_REVIEW amber, REGISTERED grey, REJECTED/DUPLICATE red), an "Import samples" button, a "Approve all ready (N)" button, and upload.
- [ ] **Review page (two columns):**
  - Left: document page images (scrollable; both pages for 02).
  - Right: editable form (header fields, partner dropdown from master, line table with add/remove row, totals).
  - Issues panel at top: each issue highlights its field in red/amber. Show handwritten annotations prominently.
  - Live recomputed subtotal/tax/total next to the printed values (computed client-side the same way: floor per code) so the reviewer sees mismatches as they type.
  - Buttons: Save, Approve (disabled while errors exist unless an override reason is entered), Reject (reason required).
- [ ] Keep styling minimal (plain CSS or Tailwind). Don't spend time on polish.

---

## Phase 8: Single command to start (30 min)

Pick **one**:

**Option A: Docker Compose (recommended: works on any reviewer machine)**
- [ ] `Dockerfile` (multi-stage): Node stage builds `frontend/dist` → Python stage installs backend, copies dist.
- [ ] `docker-compose.yml`: service `accounting` (python:3.12-slim running `accounting_api.py`, port 8080), service `app` (port 8000, env from `.env`, `ACCOUNTING_URL=http://accounting:8080`, mounts `./invoices`).
- [ ] Command: `docker compose up --build` → open http://localhost:8000.

**Option B: no Docker**
- [ ] `run.py` that starts `accounting_api.py` as a subprocess, then `uvicorn app.main:app`, serving a **pre-built `frontend/dist` committed to the repo**. Command: `python run.py`.

- [ ] Also add a CLI path for graders who skip the UI: `python -m app.cli process invoices/ --auto-approve-ready` → prints a results table.
- [ ] Test from a fresh clone before submitting.

---

## Phase 9: Production numbers (20 min). Measure, don't guess.

From your logs (Phase 2):
- [ ] Average input/output tokens per invoice (images dominate; a 1-page scan is roughly 1–2k image tokens, depending on the model and resolution).
- [ ] Cost per invoice = tokens × model price (look up current pricing at submission time). Show the formula.
- [ ] × 1,000/month, plus retries (~5%), plus reviewer time (e.g. 30 s READY, 2–3 min NEEDS_REVIEW vs ~5 min manual typing). **Labour saved will dwarf the LLM cost; say so with numbers.**
- [ ] Latency per invoice (measured), and month-end burst: 1,000 invoices × N s / concurrency. Note free-tier rate limits (RPM/RPD) as the first thing that breaks.
- [ ] "Where it breaks first", candidates: LLM rate limits at month-end; partner master drift (new suppliers); no update/delete in the accounting API; handwriting variety; very long multi-page invoices; PII and bank details sent to a third-party LLM (data-retention terms).
- [ ] "How you'd detect a wrong registration": the audit log, a daily reconciliation of `GET /invoices` vs approved records, sampled spot-checks of READY items, and alerts on a rising override rate.

---

## Phase 10: Demo + submission (1 h)

- [ ] **Demo video ≤ 3 min** (OBS or Xbox Game Bar `Win+Alt+R`):
  1. (15 s) Problem framing.
  2. (30 s) Import samples → queue fills; point at the statuses.
  3. (60 s) Open **07**: duplicate blocked ("this is the double payment"). Open **09**: 1-yen supplier error caught. Open **08**: handwritten due date → you choose 3/15 → approve.
  4. (30 s) Open **10**: unknown supplier, explain the hold.
  5. (30 s) Bulk approve READY → show `GET /invoices` with 8 records.
  6. (15 s) Eval script output.
- [ ] Fill every `SUBMISSION.md` section. **Don't change the `##` headings.** Aim for 3–4 pages:
  - §1 Problem the client described ("typing is slow") vs the real one ("month-end crunch + **wrong/duplicate payments**"). Accuracy and duplicate prevention matter more than raw automation.
  - §3 Cut list with reasons, e.g. email ingestion, auth/multi-user, partner master editing, auto-approve without a human, retry queue, per-field confidence calibration, deployment.
  - §5 Be honest about what the AI wrote vs what you checked; include one concrete miss from the eval.
  - §6 Fill the 12-row table from your actual run.
  - §8 Next 8 h, e.g. (1) confidence-based auto-approval once eval accuracy is proven on more data, (2) email/folder ingestion + month-end queueing, (3) supplier-specific learned corrections / partner-master workflow.
- [ ] Log your actual hours honestly.
- [ ] Final check: fresh clone → single command → import → results match ground truth.

---

## Suggested time allocation
| Phase | Time |
|---|---|
| 0 Analysis + questions | 0:30 |
| 1 Skeleton | 0:45 |
| 2 Extraction | 1:30 |
| 3 Normalization + tests | 0:45 |
| 4 Validation + routing | 1:30 |
| 5 Eval | 0:45 |
| 6 Integration | 0:45 |
| 7 API + UI | 2:00 |
| 8 One command | 0:30 |
| 9–10 Numbers, demo, docs | 1:20 |
| **Total** | **~10 h** → cut UI polish/bulk approve/CLI first if over |

**If short on time, cut in this order:** CLI → bulk approve → live recompute in the UI → Docker (fall back to Option B). **Never cut** the validation layer, the eval script, duplicate detection, or the SUBMISSION.md. Those carry the score.
