# The managed 30-minute loop

The standard for every card-to-engineering loop (BookMyStyle, Streetlights, Foodguides and any new one). Decided by Jason on 2026-12-21.

A person labels a card, reads a spec and gives it a 👍. Everything between those steps runs on a clock, and that clock is 30 minutes. The person is the gate, so the loop should never be what they're waiting on.

## The schedule

Four surfaces, each twice an hour. The first three are offset so one card can go from label to build inside a single half hour. Review picks up the build's PR after that.

| Surface | Cron (local time) | Finishes within |
|---|---|---|
| board | `7,37 * * * *` | 5 min |
| triage | `13,43 * * * *` | 25 min (stops taking new work at 12) |
| approval | `22,52 * * * *` | 10 min |
| review | `1,31 * * * *` | 29 min (starts no new review after 15) |

The build isn't scheduled. Approval adds the build label and GitHub Actions starts it right away.

A new loop keeps the same shape and moves the minutes a few places so two loops don't fire at the same instant.

## Rules

1. **No run reaches its own next start.** Every job's task timeout is under 30 minutes. Triage also has a time budget: once it's spent, the issue in hand finishes and the rest wait for the next run.
2. **Cap the model work per run.** Triage specs at most two issues a run. A backlog drains over a few runs instead of one long one.
3. **Every write is safe to repeat.** Board marks a card before it moves on. Triage re-reads the issue right before posting and skips it if a spec is already the newest comment. Approval's labels are idempotent, and the build workflow has a concurrency group per issue.
4. **Branches read like the work.** A build branch is `{kind}/issue-{n}-{first five words of the title}`, never a timestamp. Kind comes from the type label: `feature/`, `bugfix/`, `docs/`, `chore/`. `claude/` is reserved for work done by hand in a Claude session, so a branch list shows at a glance what the loop built and what a person asked for.
5. **Idle runs call no model.** A run with nothing to do reads Trello and GitHub and exits. This is what makes the fast clock cheap.

## What it costs

Model tokens are spent per ticket: one spec, one build, and one review per pushed commit. The same tickets cost the same on any schedule.

The clock itself only costs Cloud Run time. A full idle cycle is about 100 vCPU-seconds, so 48 cycles a day is roughly 144k vCPU-seconds a month. That sits inside Cloud Run's monthly free tier when nothing else on the billing account uses it, and costs a few dollars when something does. Cloud Scheduler is free for the first three jobs per billing account, then $0.10 per job per month.

The slow clock doesn't save money. It only makes a 👍 wait hours.

## Operating it

    ./deploy/job.sh triage          # after any change to code or resources
    ./deploy/schedulers.sh          # creates or updates all four; safe to re-run
    gcloud scheduler jobs pause bms-triage --location us-central1 --project bookmystyle-dev
