#!/usr/bin/env bash
# Build the image and deploy one or all surface jobs. Safe to re-run.
#
#     ./deploy/job.sh                         build, deploy all three
#     ./deploy/job.sh board                   build, deploy bms-board
#     BMS_SKIP_BUILD=1 ./deploy/job.sh triage  redeploy the current image
#     BMS_EXTRA_ARGS=--dry-run ./deploy/job.sh board
#
# `gcloud run jobs deploy` replaces the job's args. They come from run_args,
# the same helper schedulers.sh uses for the override body.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

if gcloud artifacts repositories describe "$AR_REPO" --location "$REGION" --project "$PROJECT" &>/dev/null; then
  echo "ok   artifact repo ${AR_REPO} exists"
else
  gcloud artifacts repositories create "$AR_REPO" --repository-format=docker \
    --location "$REGION" --project "$PROJECT" >/dev/null
  echo "ok   created artifact repo ${AR_REPO}"
fi

if [ -n "${BMS_SKIP_BUILD:-}" ]; then
  echo "skip build (BMS_SKIP_BUILD is set)"
else
  gcloud builds submit --tag "$IMAGE" --project "$PROJECT" --region "$REGION"
fi

for surface in ${1:-$SURFACES}; do
  read -r CPU MEM TO RETRIES < <(resources_for "$surface")
  gcloud run jobs deploy "$(job_name "$surface")" \
    --image "$IMAGE" --region "$REGION" --project "$PROJECT" \
    --service-account "$SA" \
    --cpu "$CPU" --memory "$MEM" --task-timeout "$TO" --max-retries "$RETRIES" \
    --set-env-vars "GCP_PROJECT=${PROJECT}" \
    --args="$(args_csv "$surface")" >/dev/null
  echo "ok   $(job_name "$surface") cpu=${CPU} mem=${MEM} timeout=${TO} args: $(args_csv "$surface")"
done
echo
echo "run one by hand:  gcloud run jobs execute bms-board --region ${REGION} --project ${PROJECT} --wait"
