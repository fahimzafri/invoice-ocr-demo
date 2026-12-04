# Invoice Intake

Reads supplier invoices (digital PDFs, copier scans, handwritten notes) with a vision LLM,
**verifies every value with deterministic checks**, lets a person review and correct the
result, and registers it in the existing accounting system through its API.

**Live demo:** https://invoice-intake-480803210269.asia-northeast1.run.app. Click *Load sample
invoices*. Screenshots are in [docs/screenshots](docs/screenshots/README.md).

The core design rule: **the LLM only transcribes.** Interpreting dates, amounts and tax, and
deciding whether a value can be trusted, is plain Python with unit tests.

---

## 1. System architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["Review UI<br/>React + TypeScript"]
    end

    subgraph Container["One container (local or Cloud Run)"]
        API["Intake service<br/>FastAPI"]
        W["Extraction workers<br/>thread pool (4)"]
        DB[("SQLite<br/>intake.db")]
        FS[("File store<br/>originals + page images")]
        ACC["Accounting API<br/>accounting_api.py (unmodified)<br/>:8080, in-memory"]
    end

    LLM["OpenRouter<br/>vision LLM"]

    UI -- "HTTP /api/*" --> API
    API --> W
    W -- "page images + PDF text" --> LLM
    LLM -- "JSON transcription" --> W
    API <--> DB
    W <--> DB
    API <--> FS
    API -- "GET /partners, /tax-codes, /invoices<br/>POST /invoices" --> ACC
```

| Component | Technology | Responsibility |
|---|---|---|
| **Review UI** | React 18, TypeScript, Vite | Queue, side-by-side review, edits, decisions, ledger view. Built to static files and served by the intake service. |
| **Intake service** | Python 3.12, FastAPI, Uvicorn | REST API, pipeline orchestration, validation, registration. |
| **Extraction workers** | `ThreadPoolExecutor` (4 workers) | Run LLM calls in the background so uploads return immediately. The worker count is the rate-limit and spend guard. |
| **Vision LLM** | OpenRouter → `google/gemini-3.8-flash` (configurable) | Transcribes each invoice into a strict JSON schema. The only AI step in the system. |
| **Database** | SQLite (`data/intake.db`) | Documents, audit trail, extraction cache. |
| **File store** | Local disk (`data/files`, `data/pages`) | Original uploads (named by SHA-256) and rendered page images for the viewer. |
| **Accounting API** | `accounting_api.py`, unmodified | The client's existing system (mock). Partner master, tax codes, invoice registration. |

`run.py` is the single entrypoint. It starts the accounting API as a child process (or reuses
one already running on :8080), builds the UI if needed, and serves everything on :8000.

---

## 2. Processing pipeline

```mermaid
flowchart TD
    A["Upload / sample import"] --> B["Ingest<br/>SHA-256 dedupe, PDF → JPEG pages,<br/>PDF text layer"]
    B --> C{"Cached reading<br/>for (SHA-256, model)?"}
    C -- yes --> E
    C -- no --> D["Extract (LLM)<br/>transcribe exactly as printed,<br/>strict JSON schema, retries"]
    D --> E["Normalize (Python)<br/>令和 dates, △ negatives, ¥/円/金 amounts,<br/>tax rate → tax code, default units,<br/>supplier matching"]
    E --> F["Validate (Python)<br/>arithmetic, partner master, duplicates,<br/>handwriting, PDF text, dates"]
    F --> G{"Any error?"}
    G -- yes --> H["NEEDS_REVIEW"]
    G -- no --> I["READY"]
    H --> J["Human: edit / resolve notes / reject"]
    J --> F
    I --> K["Human: register<br/>(one by one, or bulk if no warnings)"]
    K --> L["Re-check against fresh GET /invoices,<br/>then POST /invoices"]
    L --> M["REGISTERED<br/>(accounting entry ID stored)"]
    J --> N["REJECTED (with reason)"]
```

| Stage | Module | What happens |
|---|---|---|
| Ingest | `ingest.py` | Hashes the file (identical files are stored once). Renders PDF pages at 200 DPI to JPEG (max 2000 px), fixes photo rotation, and reads the PDF text layer when one exists. |
| Extract | `extract.py` | Sends every page in **one** request (a 2-page table stays whole). The model must copy values exactly as printed and list every handwritten mark. Strict `json_schema` output, 3 attempts, and a JSON-repair retry. Records tokens, cost and latency. |
| Normalize | `normalize.py` | Converts printed strings into API-shaped values: `令和8年2月5日` → `2026-02-05`, `△30,000` → `-30000`, `¥110,000-` / `一金壱拾万円也` → integers, `8%` → `T08`. Matches the supplier by 登録番号 first, then by name and alias, after folding ㈱/(株)/株式会社, half-width kana and variant kanji. |
| Validate | `validate.py` | Runs every check below. Each result is an *issue* with a severity. |
| Register | `service.py`, `accounting.py` | Under a lock: re-validates against a fresh `GET /invoices`, then `POST /invoices` with the **printed** totals. On timeout it looks the invoice up and never retries blindly (the API has no idempotency key). |

### Checks and routing

| Check | Severity | Catches |
|---|---|---|
| qty × unit price = amount; Σ lines = 小計; tax per code (rounded down, like the API) = printed tax; 小計 + tax = 合計; 合計 = 御請求金額 box | error | misread digits; supplier arithmetic errors (invoice_09 is ¥1 off) |
| Digital PDFs: every amount, invoice no. and 登録番号 must appear in the PDF text layer (values typed by a reviewer are trusted) | error | a misread digit that still keeps a line balanced |
| Supplier by 登録番号, then name/alias; the reg. no. must match the chosen supplier | error | unknown suppliers (invoice_10), wrong supplier |
| Same supplier + invoice no. in the accounting system or an earlier document | error | double payment (invoice_07 is a rescan of invoice_01) |
| Same supplier + total + issue date, different number | warning | possible duplicate |
| Handwritten correction (変更 / 訂正 / 修正 / 取消 / 差替 / →) | error until resolved | invoice_08's due-date change, even when the model misreads it |
| Other handwriting or stamps, model-reported low confidence, wrong addressee | warning | invoice_04's receipt stamp |
| Valid dates, due ≥ issue, known tax code, required fields present | error | API rejections before they happen |

- **error**: blocks registration until fixed, resolved or rejected.
- **warning**: registration allowed, but the invoice is excluded from bulk registration, so a person looks at it.
- **info**: a note only (e.g. "unit defaulted to 式").

### Document lifecycle

```mermaid
stateDiagram-v2
    [*] --> PROCESSING: uploaded
    PROCESSING --> READY: checks pass
    PROCESSING --> NEEDS_REVIEW: any error
    PROCESSING --> EXTRACTION_FAILED: LLM failed
    EXTRACTION_FAILED --> PROCESSING: retry
    NEEDS_REVIEW --> READY: edited / resolved
    READY --> NEEDS_REVIEW: new conflict found
    READY --> REGISTERED: approved + POST 201
    NEEDS_REVIEW --> REJECTED: reviewer rejects
    READY --> REJECTED: reviewer rejects
    REGISTERED --> [*]
    REJECTED --> [*]
```

A document stays `PROCESSING` until its first validation has run, so nobody ever sees an
unchecked invoice as reviewable.

---

## 3. Inputs and outputs

### Input
- **Files:** PDF (with or without a text layer), JPEG, PNG. Max 10 MB each (`MAX_UPLOAD_MB`).
  Upload several at once, or import the 12 bundled samples.
- **Master data**, read from the accounting API: suppliers (`/partners`, with aliases and
  登録番号) and tax codes (`/tax-codes`), cached for 60 s.

### What the LLM returns (transcription of invoice_08, strings as printed)
```json
{
  "supplier_name": "東京フーズ株式会社", "supplier_registration_no": "T3030003000303",
  "addressee": "株式会社サンプル商事 経理部", "invoice_number": "TF-2026-0125",
  "issue_date": "2026年1月25日", "due_date": "2026年2月25日", "header_total": "118,936",
  "lines": [
    { "description": "冷凍食材セット", "quantity": "12", "unit": "箱", "unit_price": "8,600",
      "tax_rate": "8%", "amount": "103,200" },
    { "description": "保冷配送料", "quantity": null, "unit": "式", "unit_price": null,
      "tax_rate": "10%", "amount": "6,800" }
  ],
  "subtotal": "110,000",
  "tax_rows": [ { "rate": "10%", "taxable_base": "6,800", "tax": "680" },
                { "rate": "8%", "taxable_base": "103,200", "tax": "8,256" } ],
  "total": "118,936",
  "annotations": [ { "text": "至急", "location_hint": "after addressee", "affects_field": null },
                   { "text": "5 に変更", "location_hint": "next to account number", "affects_field": null } ],
  "uncertain_fields": []
}
```
The second annotation is the model's misreading of a handwritten "→3/15に変更" written over
printed digits. The correction-marker check blocks the invoice anyway.

### Output: what is registered (`POST /invoices`)
```json
{
  "partner_code": "P-1003", "invoice_number": "TF-2026-0125",
  "issue_date": "2026-01-25", "due_date": "2026-03-15", "currency": "JPY",
  "lines": [
    { "description": "冷凍食材セット", "quantity": 12, "unit": "箱", "unit_price": 8600,
      "amount": 103200, "tax_code": "T08" },
    { "description": "保冷配送料", "quantity": null, "unit": "式", "unit_price": null,
      "amount": 6800, "tax_code": "T10" }
  ],
  "subtotal": 110000, "tax_amount": 8936, "total_amount": 118936
}
```
The due date is 2026-03-15 because a reviewer applied the handwritten change. The accounting
system returns an entry ID, which is stored on the document and shown in the UI and the ledger.

---

## 4. Data model (SQLite)

```mermaid
erDiagram
    documents ||--o{ audit : "has history"
    documents }o--|| extraction_cache : "reads via sha256 + model"
    documents {
        int id PK
        text file_name
        text sha256 UK
        text status
        json raw_json
        json normalized_json
        json issues_json
        json notes_json
        json meta_json
        text accounting_id
        text reject_reason
        text error
    }
    audit {
        int id PK
        int doc_id FK
        text ts
        text action
        json details_json
    }
    extraction_cache {
        text sha256 PK
        text model PK
        json raw_json
        json meta_json
    }
```

| Table | Holds |
|---|---|
| **documents** | One row per unique file. `status` is one of `PROCESSING`, `READY`, `NEEDS_REVIEW`, `REGISTERED`, `REJECTED`, `EXTRACTION_FAILED`. `raw_json` keeps the model's original reading; `normalized_json` is the API-shaped data the reviewer edits; `issues_json` the check results; `meta_json` model, tokens, cost and latency; `accounting_id` the entry ID once registered. |
| **audit** | Append-only history per document: `received`, `extracted`, `edited` (field, old, new), `annotation_acknowledged`, `approved`, `registered`, `registration_failed`, `rejected`, and so on. The UI shows it in plain language. |
| **extraction_cache** | One LLM reading per (file hash, model), so re-imports and resets cost nothing. |

The accounting API keeps its own state in memory. *Reset demo data* clears both sides together,
so they never disagree.

---

## 5. Intake service API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | App, accounting API and LLM-key status |
| GET | `/api/master` | Suppliers and tax codes (for the UI) |
| GET | `/api/documents` | Queue: summaries with status and top issue |
| POST | `/api/documents` | Upload one or more files |
| POST | `/api/documents/import-samples` | Import the 12 sample invoices |
| GET | `/api/documents/{id}` | Full document: data, issues, history |
| PUT | `/api/documents/{id}` | Save reviewer edits, then re-check |
| GET | `/api/documents/{id}/pages/{n}` | Page image for the viewer |
| POST | `/api/documents/{id}/annotations/{i}/acknowledge` | Resolve a handwritten note, with the decision |
| POST | `/api/documents/{id}/approve` | Re-check, then register in accounting |
| POST | `/api/documents/{id}/reject` | Reject with a reason |
| POST | `/api/documents/{id}/retry` | Re-run a failed extraction |
| POST | `/api/approve-clean` | Register every READY invoice that has no warnings |
| GET | `/api/accounting/invoices` | Live ledger from the accounting system |
| GET | `/api/stats` | Measured reading cost and time |
| POST | `/api/reset` | Clear the app and the accounting system (demo) |

---

## 6. External services

| Service | Used for | Notes |
|---|---|---|
| **OpenRouter** | Vision LLM calls | One request per invoice. ≈2,700 tokens in, ≈1,100 out, **≈$0.006** per invoice. The model is a config value. |
| **Accounting API** (`accounting_api.py`) | Partners, tax codes, registration | Used exactly as provided: no update/delete and no idempotency key, hence the re-check before every POST. |
| **Google Cloud Run** | Hosting the demo | Region `asia-northeast1` (Tokyo). Scales to zero. |
| **Google Secret Manager** | Holds the LLM key at runtime | The key is never in the image or the repository. |
| **Cloud Build + Artifact Registry** | Build the container from the Dockerfile | Triggered by each deploy. |
| **GitHub Actions** | CI/CD | Unit tests and UI build on every push; deploy to Cloud Run from `main`. |

### Deployment

```mermaid
flowchart LR
    Dev["git push main"] --> GH["GitHub Actions<br/>tests + UI build"]
    GH --> CB["Cloud Build<br/>Dockerfile"]
    CB --> AR["Artifact Registry"]
    AR --> CR["Cloud Run (Tokyo)<br/>1 container, max 1 instance"]
    SM["Secret Manager"] -. "LLM key at runtime" .-> CR
    User["Reviewer's browser"] --> CR
```

The container runs `python run.py`: the accounting API on :8080 inside the container and the
intake service on :8000. Cloud Run flags, and why:
- `--port 8000`: :8080 is taken by the accounting API, which hard-codes it.
- `--max-instances 1`: the accounting API and SQLite are in-process state.
- `--no-cpu-throttling`: extraction runs in background threads after the HTTP response.
- `--min-instances 0`: scales to zero. When it does, the app and the accounting system reset together.

Manual deploy: `./deploy/deploy-cloudrun.sh` (defaults to Tokyo).

> The demo URL is **public with no login**, a deliberate choice for easy review. Anyone with the
> link can upload files and spend LLM credit, so the key has a credit limit.

---

## 7. Run it locally (one command)

Prerequisites: Python 3.10+ and Node 18+, **or** Docker. You need an OpenRouter API key.

```bash
cp .env.example .env          # set OPENROUTER_API_KEY=sk-or-...
```

**Without Docker**
```bash
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements.txt     # macOS/Linux: .venv/bin/pip
.venv/Scripts/python run.py                               # macOS/Linux: .venv/bin/python
```

**With Docker**
```bash
docker compose up --build
```

Open **http://localhost:8000** and click **Load sample invoices**.

If an accounting API is already running on :8080 (for example your own copy of
`accounting_api.py`), `run.py` uses it instead of starting one.

### Using it
1. **Invoices:** tabs sort the work, and each row says *why* it needs attention ("Total doesn't
   add up", "Already received", "Supplier not in master", "Handwritten correction").
   *Ready to register* lists invoices that passed every check; *Register N invoices* enters them
   all at once.
2. **Invoice page:** the original on the left. On the right: what needs attention in plain
   language (with *Go to field* / *Open the earlier copy*), the editable data, printed totals
   next to totals recalculated from the lines, and the full history. Handwritten notes must be
   resolved explicitly. *Register in accounting* stays disabled, with the reason shown, until
   nothing blocks it. *Reject* requires a reason. After either decision the page moves on to
   the next open invoice.
3. **Accounting ledger:** what has actually been registered, live from the accounting system.
4. **Reset demo data** (bottom of the list) clears the app and the accounting system.

### Expected result with the 12 samples

| Invoice | Outcome |
|---|---|
| 01, 02, 03, 05, 06, 11, 12 | READY: register in one click |
| 04 | Receipt stamp → warning; register after a look |
| 08 | Handwritten due-date change → blocked until a reviewer enters 2026-03-15 and resolves the note |
| 07 | Duplicate of 01 → registration refused; reject |
| 09 | Total ¥1 off (supplier error) → reject and return to the supplier |
| 10 | Supplier not in the partner master → hold |

---

## 8. Tests and evaluation

```bash
cd backend && ../.venv/Scripts/python -m pytest              # 64 unit tests: normalization + every check
.venv/Scripts/python eval/run_eval.py --register              # end-to-end against http://localhost:8000
.venv/Scripts/python eval/run_eval.py --base-url <deployed-url>
```

The evaluation resets the app, imports the 12 samples, and compares the result field by field
with hand-typed `eval/ground_truth.json`. It reports field accuracy, routing accuracy and
**UNSAFE** routes: invoices that should have needed a person but were marked READY. This must be 0.

**Latest results** (3 fresh runs, the last against the live deployment): **96/96 fields, 12/12
routed correctly, 0 unsafe, ≈$0.006 and 9.5–14 s per invoice.**

---

## 9. Configuration

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | required | LLM access |
| `LLM_MODEL` | `google/gemini-3.8-flash` | Any OpenRouter vision model with JSON output |
| `ACCOUNTING_URL` | `http://127.0.0.1:8080` | Accounting API base URL |
| `ACCOUNTING_API_KEY` | `demo-key-1234` | From the assignment |
| `EXTRACTION_WORKERS` | `4` | Parallel LLM calls (rate-limit and spend guard) |
| `MAX_UPLOAD_MB` | `10` | Upload size limit |
| `DATA_DIR` | `./data` | SQLite database, stored files, page images |
| `PORT` | `8000` | Intake service port (must not be 8080) |

---

## 10. Repository layout

```
accounting_api.py        accounting API, copied verbatim from the assignment
run.py                   single entrypoint (local + container)
backend/app/
  main.py                FastAPI routes, static UI
  service.py             pipeline, review actions, registration, locking
  ingest.py              file → page JPEGs + PDF text layer
  extract.py             OpenRouter call, JSON schema, retries, cost/latency
  normalize.py           dates, amounts, tax codes, units, supplier matching
  validate.py            all checks → issues (error / warning / info)
  accounting.py          accounting API client (shared HTTP client, master-data cache)
  db.py                  SQLite schema and queries
  models.py, config.py   data models, settings
backend/tests/           unit tests
frontend/src/            React + TypeScript review UI
eval/                    ground truth + end-to-end evaluation
deploy/                  Cloud Run deploy script
docs/screenshots/        screenshots of every screen
invoices/                the 12 sample invoices
```
