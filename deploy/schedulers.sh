#!/usr/bin/env bash
# The only place the schedulers are defined. Safe to re-run.
#
#     ./deploy/schedulers.sh              all three
#     ./deploy/schedulers.sh board        one
#
# The scheduler calls the Run API with override args. roles/run.invoker has
# run.jobs.run but not run.jobs.runWithOverrides, and a scheduler missing it
# fires, gets a 403 and logs nothing. The custom role carries exactly both.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

PERMS="run.jobs.run,run.jobs.runWithOverrides"
if gcloud iam roles describe "$ROLE_ID" --project "$PROJECT" &>/dev/null; then
  gcloud iam roles update "$ROLE_ID" --project "$PROJECT" --permissions="$PERMS" --quiet >/dev/null
  echo "ok   role ${ROLE_ID} is current"
else
  gcloud iam roles create "$ROLE_ID" --project "$PROJECT" \
    --title="Run a Cloud Run Job with argument overrides" --permissions="$PERMS" >/dev/null
  echo "ok   created role ${ROLE_ID}"
fi

for surface in ${1:-$SURFACES}; do
  job="$(job_name "$surface")"; name="$(sched_name "$surface")"; cron="$(cron_for "$surface")"
  if ! gcloud run jobs describe "$job" --region "$REGION" --project "$PROJECT" &>/dev/null; then
    echo "skip ${name}: job ${job} isn't deployed yet (./deploy/job.sh ${surface})"
    continue
  fi
  gcloud run jobs add-iam-policy-binding "$job" --region "$REGION" --project "$PROJECT" \
    --member="serviceAccount:${SA}" --role="projects/${PROJECT}/roles/${ROLE_ID}" >/dev/null
  body="{\"overrides\":{\"containerOverrides\":[{\"args\":$(args_json "$surface")}]}}"
  if gcloud scheduler jobs describe "$name" --location "$REGION" --project "$PROJECT" &>/dev/null; then
    verb=update
  else
    verb=create
  fi
  gcloud scheduler jobs "$verb" http "$name" --location "$REGION" --project "$PROJECT" \
    --schedule "$cron" --time-zone "$TZ_NAME" --uri "$(run_uri "$surface")" --http-method POST \
    --oauth-service-account-email "$SA" --message-body "$body" >/dev/null
  echo "ok   ${verb}d ${name}: '${cron}' ${TZ_NAME}, args $(args_csv "$surface")"
done
echo
echo "pause one:  gcloud scheduler jobs pause bms-triage --location ${REGION} --project ${PROJECT}"
