# Invoice Intake

Reads supplier invoices (PDF, scans, handwriting) with a vision LLM, **verifies the result
with deterministic checks**, lets a person review and correct it, and registers it in the
existing accounting system through its API.

```
upload / samples ─► ingest (PDF→images + text layer) ─► LLM transcription (OpenRouter, Gemini Flash)
                 ─► normalize (Python: era dates, △ minus, tax codes, units)
                 ─► validate (Python: arithmetic, partner master, duplicates, handwriting)
                 ─► READY / NEEDS_REVIEW ─► human approves (bulk for clean ones) ─► POST /invoices
```

The LLM only **transcribes**. Interpretation and every check is plain Python, and it is unit-tested.

## Run it (one command)

Prereqs: Python 3.10+ and Node 18+ **or** Docker. Put an OpenRouter key in `.env`:

```bash
cp .env.example .env          # then set OPENROUTER_API_KEY=sk-or-...
```

**Without Docker**
```bash
python -m venv .venv && .venv/Scripts/pip install -r backend/requirements.txt   # (bin/pip on macOS/Linux)
.venv/Scripts/python run.py
```
**With Docker**
```bash
docker compose up --build
```
Open **http://localhost:8000** and click **Load sample invoices**.

`run.py` starts the unmodified `accounting_api.py` on :8080 as a child process, builds the UI
on first run if needed, and serves the app on :8000. If an accounting API is already running on
:8080 (for example your own copy of `accounting_api.py`), it uses that one instead.

## Using it

1. **Invoices**: tabs sort the work, and each row says *why* it needs attention
   ("Total doesn't add up", "Already received", …):
   - **Needs attention**: a blocking issue, or a note worth a look (e.g. a stamp).
   - **Ready to register**: passed every check with nothing to look at; *Register N invoices*
     enters them all at once.
   - **Registered** / **Rejected**: done, with the accounting entry number or the rejection reason.
2. **Invoice page**: the original on the left; on the right, what needs attention in plain
   language (with *Go to field* / *Open the earlier copy*), the editable data, printed totals
   next to totals recalculated from the lines, and a readable history of every change.
   Handwritten notes must be explicitly resolved. *Register in accounting* stays disabled, with
   the reason shown, until nothing blocks it. *Reject* needs a reason. After either decision the
   page moves on to the next open invoice.
3. **Accounting ledger**: live `GET /invoices` from the accounting system.
4. **Reset demo data** (bottom of the list) clears the app and the accounting system. Reading
   results stay cached by file hash, so a re-run costs nothing.

## What the checks do

| Check | Severity | Catches |
|---|---|---|
| qty × unit price = amount; Σ lines = 小計; tax per code (floored) = printed tax; 小計 + tax = 合計; 合計 = 御請求金額 box | error | misread digits, supplier arithmetic errors (invoice_09: off by ¥1) |
| Partner by 登録番号, then name/alias after folding ㈱ / (株) / 株式会社 (before or after), half-width kana, variant kanji (髙→高, 﨑→崎); reg. no. must match the chosen partner | error | unknown suppliers (invoice_10), wrong supplier |
| Same partner + invoice no. in the accounting API or an earlier document | error | double payment (invoice_07 = rescan of invoice_01) |
| Same partner + total + issue date, different number | warning | possible duplicate |
| Digital PDFs: every amount, invoice no. and 登録番号 read by the model must literally appear in the PDF text layer (values typed by a reviewer are trusted) | error | a misread digit that still keeps a line balanced |
| Handwritten correction (変更 / 訂正 / → …) | error until resolved | invoice_08 due-date change |
| Other handwriting / stamps, model-reported low confidence, wrong addressee | warning | invoice_04 receipt stamp |
| Dates valid, due ≥ issue; tax code known; required fields present | error | API rejections before they happen |

Right before posting, approval re-runs every check against a fresh `GET /invoices`. The API
has no idempotency key, so this is the guard against double registration. Timeouts are
resolved by looking the invoice up, never by blind retry.

## Evaluation

```bash
.venv/Scripts/python eval/run_eval.py --register        # against http://localhost:8000
.venv/Scripts/python eval/run_eval.py --base-url https://<cloud-run-url>
```
Resets, imports the 12 samples, and compares the result field by field with hand-typed
`eval/ground_truth.json`. It reports field accuracy, routing accuracy and **UNSAFE** (should have
needed a human but was routed READY; this must be 0), plus measured cost and latency.

Latest results (google/gemini-3.8-flash, 2 fresh runs): **96/96 fields correct, 12/12 routed
correctly, 0 unsafe, about $0.0062–0.0073 and 13–14 s per invoice.**

Unit tests: `cd backend && ../.venv/Scripts/python -m pytest`

## Deploy to Google Cloud Run

```bash
gcloud config set project YOUR_PROJECT
printf '%s' 'sk-or-...' | gcloud secrets create openrouter-api-key --data-file=-
./deploy/deploy-cloudrun.sh            # region defaults to asia-northeast1 (Tokyo)
```
One container, `--max-instances 1` (the mock API and SQLite are in-process state),
`--no-cpu-throttling` (extraction runs in background threads), `--port 8000` (8080 is taken by
the mock API inside the container). It scales to zero when idle, and then all state resets
together. The key comes from Secret Manager, never from the image.

> The deployed URL is **public with no login** (a deliberate choice for easy review). Anyone
> with the link can upload files and spend LLM credit. Set a credit limit on the OpenRouter
> key, and delete the service after the review.

### Deploy from GitHub (optional)

`.github/workflows/ci-deploy.yml` runs the unit tests and the frontend build on every push, and
deploys to Cloud Run on push to `main`. GitHub authenticates to GCP with **Workload Identity
Federation**, so no service-account key exists anywhere. The OpenRouter key stays in Secret
Manager only. One-time setup (run `./deploy/deploy-cloudrun.sh` once first; it creates the
runtime service account and the secret binding):

```bash
PROJECT=$(gcloud config get-value project); NUM=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
REPO=<github-user>/<repo>
gcloud iam service-accounts create github-deployer
for r in run.admin cloudbuild.builds.editor artifactregistry.admin storage.admin serviceusage.serviceUsageConsumer; do
  gcloud projects add-iam-policy-binding $PROJECT --member serviceAccount:github-deployer@$PROJECT.iam.gserviceaccount.com --role roles/$r; done
gcloud iam service-accounts add-iam-policy-binding invoice-intake-sa@$PROJECT.iam.gserviceaccount.com \
  --member serviceAccount:github-deployer@$PROJECT.iam.gserviceaccount.com --role roles/iam.serviceAccountUser
gcloud iam service-accounts add-iam-policy-binding $NUM-compute@developer.gserviceaccount.com \
  --member serviceAccount:github-deployer@$PROJECT.iam.gserviceaccount.com --role roles/iam.serviceAccountUser
gcloud iam workload-identity-pools create github --location global
gcloud iam workload-identity-pools providers create-oidc github --location global --workload-identity-pool github \
  --issuer-uri https://token.actions.githubusercontent.com \
  --attribute-mapping google.subject=assertion.sub,attribute.repository=assertion.repository \
  --attribute-condition "assertion.repository=='$REPO'"
gcloud iam service-accounts add-iam-policy-binding github-deployer@$PROJECT.iam.gserviceaccount.com \
  --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/$NUM/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"
echo "GCP_WORKLOAD_IDENTITY_PROVIDER=projects/$NUM/locations/global/workloadIdentityPools/github/providers/github"
echo "GCP_DEPLOYER_SA=github-deployer@$PROJECT.iam.gserviceaccount.com"
```

Then, in the repository under *Settings → Secrets and variables → Actions*:

| Name | Kind | Value |
|---|---|---|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | secret | printed above |
| `GCP_DEPLOYER_SA` | secret | printed above |
| `GCP_PROJECT_ID` | variable | your project id (deploy is skipped while unset) |
| `GCP_REGION` | variable | optional, default `asia-northeast1` |
| `CLOUD_RUN_SERVICE` | variable | optional, default `invoice-intake` |
| `LLM_MODEL` | variable | optional, default `google/gemini-3.8-flash` |

## Configuration

| Variable | Default | |
|---|---|---|
| `OPENROUTER_API_KEY` | required | |
| `LLM_MODEL` | `google/gemini-3.8-flash` | any OpenRouter vision model with JSON output |
| `ACCOUNTING_URL` / `ACCOUNTING_API_KEY` | `http://127.0.0.1:8080` / `demo-key-1234` | |
| `EXTRACTION_WORKERS` | 4 | parallel LLM calls (rate-limit / spend guard) |
| `MAX_UPLOAD_MB` | 10 | |
| `DATA_DIR` | `./data` | SQLite DB, stored files, extraction cache |

## Layout

```
accounting_api.py      mock accounting API, copied verbatim from the assignment
run.py                 single entrypoint (local + container)
backend/app/
  ingest.py            PDF/image → page JPEGs + PDF text layer
  extract.py           OpenRouter call, JSON schema, retries, cost/latency capture
  normalize.py         dates (incl. 令和), amounts (incl. △), tax codes, units, partner matching
  validate.py          all checks → issues (error / warning / info)
  service.py           pipeline, review actions, registration
  accounting.py        accounting API client
  db.py, main.py       SQLite, FastAPI routes
backend/tests/         unit tests for normalize + validate
frontend/              React + TypeScript (Vite) review UI
eval/                  ground truth + end-to-end evaluation
deploy/                Cloud Run script
```
