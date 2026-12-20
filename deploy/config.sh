#!/usr/bin/env bash
# The single source of truth for the deploy. Source it, don't execute it.
#
# One image, three Cloud Run Jobs (one per surface, sized to its work), three
# schedulers. Everything that describes a run comes from run_args below, so the
# job's default args and the scheduler's override body can't drift apart.

PROJECT="${PROJECT:-bookmystyle-dev}"
REGION="${REGION:-us-central1}"
TZ_NAME="America/Chicago"
AR_REPO="${AR_REPO:-bms}"
IMAGE="${IMAGE:-${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/bms-dispatch:latest}"
SA_NAME="bms-dispatch-runner"
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
ROLE_ID="bmsJobRunner"
SURFACES="board triage approval"

job_name ()  { echo "bms-$1"; }          # board -> bms-board
sched_name () { echo "bms-$1"; }

# Crons, America/Chicago, jittered off the hour.
cron_for () {
  case "$1" in
    board)    echo "13 * * * *" ;;
    triage)   echo "19 */4 * * *" ;;
    approval) echo "41 */4 * * *" ;;
    *) echo "unknown surface: $1" >&2; return 2 ;;
  esac
}

# cpu memory timeout retries
resources_for () {
  case "$1" in
    board)    echo "1 512Mi 300s 0" ;;
    triage)   echo "2 2Gi 1800s 0" ;;   # clone + up to 3 model loops
    approval) echo "1 512Mi 600s 0" ;;  # sleeps 17s per build it fires
    *) echo "unknown surface: $1" >&2; return 2 ;;
  esac
}

# Secrets each surface reads. Grants are per secret, never project-wide.
secrets_for () {
  case "$1" in
    triage) echo "bms-trello bms-github-token bms-anthropic-key bms-report-webhook" ;;
    *)      echo "bms-trello bms-github-token bms-report-webhook" ;;
  esac
}
ALL_SECRETS="bms-trello bms-github-token bms-anthropic-key bms-report-webhook"

# What a run looks like. BMS_EXTRA_ARGS=--dry-run rolls a surface out dry.
run_args () {
  printf '%s\n' --surface "$1"
  if [ -n "${BMS_EXTRA_ARGS:-}" ]; then printf '%s\n' ${BMS_EXTRA_ARGS}; fi
}
args_csv ()  { run_args "$1" | paste -sd, - ; }
args_json () { run_args "$1" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().split()))' ; }

run_uri () {
  echo "https://run.googleapis.com/v2/projects/${PROJECT}/locations/${REGION}/jobs/$(job_name "$1"):run"
}

# Guard: these scripts only ever touch a BookMyStyle project. A stray
# PROJECT=foodguides in the shell would otherwise deploy into the wrong place.
case "$PROJECT" in
  *bookmystyle*) ;;
  *) if [ -z "${BMS_ANY_PROJECT:-}" ]; then
       echo "refusing: PROJECT=${PROJECT} doesn't look like a BookMyStyle project." >&2
       echo "set BMS_ANY_PROJECT=1 if that's really the one." >&2
       return 1 2>/dev/null || exit 1
     fi ;;
esac
