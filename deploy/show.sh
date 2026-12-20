#!/usr/bin/env bash
# What's live right now, next to what this checkout says it should be. Read-only.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

d () { gcloud run jobs describe "$1" --region "$REGION" --project "$PROJECT" --format="value($2)" 2>/dev/null; }

echo "project ${PROJECT}  region ${REGION}"
echo
for surface in $SURFACES; do
  job="$(job_name "$surface")"
  if ! gcloud run jobs describe "$job" --region "$REGION" --project "$PROJECT" &>/dev/null; then
    echo "job ${job}  (not deployed)"; echo; continue
  fi
  echo "job ${job}"
  echo "  args:     $(d "$job" 'spec.template.spec.template.spec.containers[0].args' | tr ';' ' ')"
  echo "  expected: $(args_csv "$surface" | tr ',' ' ')"
  echo "  image:    $(d "$job" 'spec.template.spec.template.spec.containers[0].image')"
  echo "  runner:   $(d "$job" 'spec.template.spec.template.spec.serviceAccountName')"
  echo "  bindings: $(gcloud run jobs get-iam-policy "$job" --region "$REGION" --project "$PROJECT" \
                     --format='value(bindings.role)' 2>/dev/null | tr ';' ' ')"
  gcloud run jobs executions list --job "$job" --region "$REGION" --project "$PROJECT" --limit 3 \
    --format='table[no-heading](name,status.conditions[0].type,status.conditions[0].status,status.completionTime)' \
    2>/dev/null | sed 's/^/  run: /' || true
  echo
done
for surface in $SURFACES; do
  name="$(sched_name "$surface")"
  if ! gcloud scheduler jobs describe "$name" --location "$REGION" --project "$PROJECT" &>/dev/null; then
    echo "scheduler ${name}  (not deployed)"; continue
  fi
  echo "scheduler ${name}"
  gcloud scheduler jobs describe "$name" --location "$REGION" --project "$PROJECT" \
    --format='value[separator="  "](schedule,state,lastAttemptTime,status.code)' | sed 's/^/  /'
  # A scheduler that can't start its job still says ENABLED. status 7 is PERMISSION_DENIED.
  gcloud scheduler jobs describe "$name" --location "$REGION" --project "$PROJECT" \
    --format='value(httpTarget.body)' | base64 --decode 2>/dev/null | sed 's/^/  body: /'; echo
done
echo
echo "secrets:"
for S in $ALL_SECRETS; do
  if gcloud secrets describe "$S" --project "$PROJECT" &>/dev/null; then
    echo "  ok   ${S} ($(gcloud secrets versions list "$S" --project "$PROJECT" --filter=state=enabled --format='value(name)' | wc -l | tr -d ' ') enabled version(s))"
  else
    echo "  --   ${S} missing"
  fi
done
