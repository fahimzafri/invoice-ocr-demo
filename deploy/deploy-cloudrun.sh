#!/usr/bin/env bash
# Deploy to Cloud Run (one container: intake app + mock accounting API).
#
# Prereqs (once):
#   gcloud auth login
#   gcloud config set project YOUR_PROJECT_ID
#   printf '%s' 'sk-or-...' | gcloud secrets create openrouter-api-key --data-file=-
#
# Usage:  ./deploy/deploy-cloudrun.sh [region]
set -euo pipefail

REGION="${1:-asia-northeast1}"   # Tokyo: closest to the client
SERVICE="invoice-intake"
PROJECT="$(gcloud config get-value project)"
SA="${SERVICE}-sa@${PROJECT}.iam.gserviceaccount.com"

gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com

# Dedicated runtime identity that can only read the one secret.
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "${SERVICE}-sa" --display-name "Invoice intake runtime"
gcloud secrets add-iam-policy-binding openrouter-api-key \
  --member "serviceAccount:${SA}" --role roles/secretmanager.secretAccessor >/dev/null

# Why these flags:
#  --port 8000             accounting_api.py hard-codes 8080 inside the container
#  --max-instances 1       the mock accounting API and SQLite are in-process state
#  --no-cpu-throttling     extraction runs in background threads after the HTTP response
#  --min-instances 0       scales to zero when idle (state resets, together, by design)
gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --port 8000 \
  --cpu 1 --memory 1Gi \
  --min-instances 0 --max-instances 1 \
  --no-cpu-throttling \
  --concurrency 40 \
  --timeout 300 \
  --service-account "$SA" \
  --set-secrets OPENROUTER_API_KEY=openrouter-api-key:latest \
  --set-env-vars LLM_MODEL=google/gemini-3.8-flash,EXTRACTION_WORKERS=4,MAX_UPLOAD_MB=10 \
  --allow-unauthenticated

gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)'
