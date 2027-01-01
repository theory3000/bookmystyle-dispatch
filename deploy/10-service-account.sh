#!/usr/bin/env bash
# The runner's identity and its secret grants. Safe to re-run.
#
# Run it after secrets.sh: a grant needs the secret to exist. Until then it
# says which ones are missing and doesn't fail.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

if gcloud iam service-accounts describe "$SA" --project "$PROJECT" &>/dev/null; then
  echo "ok   service account ${SA_NAME} exists"
else
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT" \
    --display-name="BookMyStyle dispatch runner (board, triage, approval, review)" >/dev/null
  echo "ok   created service account ${SA_NAME}"
fi

missing=0
for S in $ALL_SECRETS; do
  if gcloud secrets describe "$S" --project "$PROJECT" &>/dev/null; then
    gcloud secrets add-iam-policy-binding "$S" --project "$PROJECT" \
      --member="serviceAccount:${SA}" --role="roles/secretmanager.secretAccessor" >/dev/null
    echo "ok   secretAccessor on ${S}"
  else
    echo "skip ${S} doesn't exist yet"
    missing=$((missing + 1))
  fi
done
# Done means serving: the approval job reads the commit label on the live
# ai-booking-web revision. roles/run.viewer on the production project is the
# whole grant: read services and revisions, nothing else. It's a grant on a
# project this repo doesn't own, so it needs someone with IAM there.
PROD_PROJECT="${PROD_PROJECT:-ai-booking-app-456507}"
if gcloud projects add-iam-policy-binding "$PROD_PROJECT" --member="serviceAccount:${SA}" \
     --role="roles/run.viewer" --condition=None >/dev/null 2>&1; then
  echo "ok   run.viewer on ${PROD_PROJECT} (deploy check)"
else
  echo "skip run.viewer on ${PROD_PROJECT}: no IAM rights there. Until it's granted, api cards stop at merged."
fi

[ "$missing" -gt 0 ] && echo && echo "${missing} secret(s) missing. Run ./deploy/secrets.sh, then this again."
exit 0
