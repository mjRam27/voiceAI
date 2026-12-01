#!/usr/bin/env bash
# Deploy to Google Cloud Run. Run from the project folder, in Cloud Shell or Git Bash with gcloud:
#
#   PROJECT=my-gcp-project bash deploy/cloudrun.sh
#
# Optional: REGION (default europe-west1), SERVICE (default voiceai), ENV_FILE (default .env).
#
# What it sets up, and why:
#   * one always-on instance (min=max=1, CPU not throttled): the LiveKit voice agent keeps a
#     connection open and must never sleep; limits and live sessions are per-instance.
#   * 2 vCPU / 2 GiB, gen2 runtime: room for the agent plus a headless Chromium per call.
#   * a Cloud Storage bucket + a dedicated service account: the SQLite database (accounts,
#     history, minutes) is restored from / backed up to it, because Cloud Run's disk is temporary.
#   * a 60-minute request timeout: the browser-voice fallback streams events over long requests.
set -euo pipefail

PROJECT="${PROJECT:?Set PROJECT, e.g. PROJECT=my-gcp-project bash deploy/cloudrun.sh}"
REGION="${REGION:-europe-west1}"
SERVICE="${SERVICE:-voiceai}"
ENV_FILE="${ENV_FILE:-.env}"
BUCKET="${BUCKET:-${PROJECT}-${SERVICE}-data}"
SA_NAME="${SERVICE}-run"
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
ENV_YAML="deploy/.cloudrun.env.yaml"
PY="${PY:-$(command -v python3 || command -v python)}"

[ -f "$ENV_FILE" ] || { echo "No $ENV_FILE found. Run this from the project folder."; exit 1; }
# The generated env file holds secrets: always delete it, even if a step fails.
trap 'rm -f "$ENV_YAML"' EXIT

echo "==> Project $PROJECT, region $REGION, service $SERVICE"
gcloud config set project "$PROJECT" >/dev/null
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  storage.googleapis.com iam.googleapis.com --quiet

echo "==> Letting Cloud Build build from source"
# Newer projects don't give the default build account access to uploaded sources
# ("compute@developer... does not have storage.objects.get"). This role covers source,
# image registry and build logs.
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$BUILD_SA" \
  --role="roles/cloudbuild.builds.builder" --condition=None --quiet >/dev/null

echo "==> Bucket for database backups: gs://$BUCKET"
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 || \
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access --quiet

echo "==> Service account $SA"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SA_NAME" --display-name="$SERVICE on Cloud Run" --quiet
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:$SA" --role="roles/storage.objectAdmin" --quiet >/dev/null

echo "==> Environment variables from $ENV_FILE (values stay out of git and out of the upload)"
"$PY" deploy/env_to_yaml.py "$ENV_FILE" "$ENV_YAML" \
  --set HEADLESS=true AUTH_DEV_BYPASS=false DATA_DIR=/srv/data "DATA_BACKUP_BUCKET=$BUCKET" \
  --drop WEB_HOST WEB_PORT PORT PUBLIC_BASE_URL

echo "==> Building and deploying (first build takes ~5-8 minutes)"
gcloud run deploy "$SERVICE" --source . --region "$REGION" --quiet \
  --service-account "$SA" --env-vars-file "$ENV_YAML" --allow-unauthenticated \
  --port 8080 --cpu 2 --memory 2Gi --execution-environment gen2 --cpu-boost \
  --min-instances 1 --max-instances 1 --no-cpu-throttling \
  --timeout 3600 --concurrency 80

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "==> Setting PUBLIC_BASE_URL=$URL"
gcloud run services update "$SERVICE" --region "$REGION" --update-env-vars "PUBLIC_BASE_URL=$URL" --quiet >/dev/null

cat <<EOF

Deployed: $URL
Health:   $URL/healthz

Next, in Google Cloud Console -> APIs & Services -> Credentials -> your OAuth client,
add these Authorized redirect URIs:
  $URL/auth/google/callback
  $URL/auth/gmail/callback

Logs: gcloud run services logs read $SERVICE --region $REGION --limit 100
EOF
