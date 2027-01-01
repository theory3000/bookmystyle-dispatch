# Putting the loop in place

Run from the repo root on your Mac. Each step is safe to re-run. Nothing here prints a secret.

## 0. Before you start (yours, about 20 minutes)

1. Get `ai-booking` `main` green. The loop leans on CI, and `main` has been red since #169.
2. GCP prep: `gcloud config configurations create bookmystyle`, `gcloud auth login` with the account that owns BMS billing, `gcloud projects create bookmystyle-dev`, link billing, a $25 budget alert, `gcloud config set project bookmystyle-dev`.
3. Make the credentials and save them in the vault's `.secrets/` (the scripts strip trailing newlines):
   - `bms-github-token.txt`: fine-grained token, repos `theory3000/ai-booking` and `theory3000/bookmystyle-mobile` only. Issues RW, Contents R, Pull requests RW, Actions RW.
   - `bms-anthropic-key.txt`: a BookMyStyle API key.
   - `bms-report-webhook.txt`: the Make report scenario URL. Optional at first; runs log and skip the email without it.
   Trello uses `ppp-trello.json` (only key and token are pushed).
4. ~~Board labels and GitHub labels.~~ Done 2026-12-20: the five loop labels are on BMS Tech / Ops with their ids in config, and the loop labels exist on both repos. `check` confirms them.

## 1. Prove it locally (dry, nothing writes)

    python3 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'
    pytest                                   # all pass
    export BMS_TRELLO_JSON="$(cat ~/Vaults/The\ Bad\ Manor/.secrets/ppp-trello.json)"
    export BMS_GITHUB_TOKEN="$(cat ~/Vaults/The\ Bad\ Manor/.secrets/bms-github-token.txt)"
    python -m bms_dispatch.check             # every id resolves; prints label ids and your member id
    python -m bms_dispatch --surface board --dry-run
    python -m bms_dispatch --surface approval --dry-run

Label ids and `approver_member_id` are already in config. Expected on the first local run: the deploy check FAILs (it only runs inside GCP, after the viewer grant), and `bms-build.yml` shows todo on api until ai-booking#172 merges.

## 2. Stand up the project

    ./deploy/00-enable-apis.sh
    ./deploy/secrets.sh
    ./deploy/10-service-account.sh           # also grants run.viewer on ai-booking-app-456507 if you can
    BMS_EXTRA_ARGS=--dry-run ./deploy/job.sh # builds the image, deploys all four jobs dry
    ./deploy/show.sh

Every script refuses to run unless PROJECT contains "bookmystyle", so a Foodguides or Streetlights shell can't deploy here by accident.

## 3. First live card (board surface)

1. Put "Dispatch to api" on one small docs card.
2. `gcloud run jobs execute bms-board --region us-central1 --wait` (dry). Read the log.
3. `./deploy/job.sh board` to redeploy live, run it again. One card becomes one issue; a second run changes nothing.

## 4. Triage, then approval

Same pattern: run dry with `gcloud run jobs execute`, read the spec it logged, then `./deploy/job.sh triage` live. Approval goes live once `bms-build.yml` is on a repo and its `ANTHROPIC_API_KEY` secret is set. `bookmystyle-mobile` ships the workflow with its seed PR; `ai-booking` needs it added.

## 4b. PR review

1. Edit the token behind `bms-github-token` on GitHub and set **Pull requests** to **Read and write**. The value doesn't change, so there's nothing to re-push. Without it the run fails before it calls Claude, and the email says so.
2. `./deploy/job.sh review && ./deploy/schedulers.sh review`
3. `/fix` needs `bms-fix.yml` on `main` in both repos. It uses the `ANTHROPIC_API_KEY` secret the builds already have.

To see what it would review first: `BMS_EXTRA_ARGS=--dry-run ./deploy/job.sh review`, then `gcloud run jobs execute bms-review --region us-central1 --wait`.

## 5. Schedulers (only after each surface has run live once)

    ./deploy/schedulers.sh
    ./deploy/show.sh                         # empty last attempt status means success

Pause any surface with `gcloud scheduler jobs pause bms-triage --location us-central1`.
