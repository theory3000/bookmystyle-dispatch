#!/usr/bin/env bash
# Turn on the APIs the loop uses. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

echo "project ${PROJECT}, account $(gcloud config get-value account 2>/dev/null)"
gcloud services enable \
  run.googleapis.com cloudbuild.googleapis.com cloudscheduler.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com \
  --project "$PROJECT"
echo "ok   APIs enabled on ${PROJECT}"
