# bookmystyle-dispatch

The BookMyStyle dev loop's dispatcher. A card on BMS Tech / Ops becomes a GitHub issue in the right repo, the issue gets a spec, a thumbs up starts a build, and a change that's actually serving in production moves the card to Complete. A second agent reviews each pull request the builds open. One image, four Cloud Run Jobs, four schedulers, in the `bookmystyle-dev` GCP project.

Forked from `streetlights-dispatch` on 2026-12-20, with multi-repo handling borrowed from `foodguides-dispatch`. The plan lives in the Claude Doc "BookMyStyle Dev Loop: Plan and Build Spec" (which wins) and is mirrored in [Docs/Build-Spec.md](Docs/Build-Spec.md). [RUNBOOK.md](RUNBOOK.md) is the step list for putting it in place.

## Two repos, one board

| Key | Repo | Card prefix | Done means |
|---|---|---|---|
| `api` | `theory3000/ai-booking` (Rails, Cloud Run `ai-booking-web`) | `api#{n}` | The merge commit is in the commit on the revision taking 100% of traffic, read from its `commit` label (`bin/deploy` sets it) |
| `mobile` | `theory3000/bookmystyle-mobile` (React Native) | `mobile#{n}` | Merged to `main`. Store releases are a human step |

A card picks its repo with exactly one "Dispatch to api" or "Dispatch to mobile" label. A card with both is skipped and reported: that's a contract change, and it should be two cards, api first.

## Surfaces

| Surface | Job and scheduler | When (America/Chicago) | What it does |
|---|---|---|---|
| `board` | `bms-board` | `7,37 * * * *` | A dispatch-labelled card becomes an issue in its repo with no labels. The card is renamed `{key}#{n} {title}` and marked |
| `triage` | `bms-triage` | `13,43 * * * *` | Across both repos, with one cap: drafts a spec for new issues, revises on a thumbs down or a reply, labels the issue, mirrors the card, heals missing cards |
| `approval` | `bms-approval` | `22,52 * * * *` | Thumbs up starts a build unless a hold applies. Pull requests move cards to In Progress. A merge that's serving closes the issue and moves the card to Complete |
| `review` | `bms-review` | `1,31 * * * *` | Reads each build PR against its spec and posts one comment and one verdict label. Never merges |

This is the managed 30-minute loop, the standard for every card-to-engineering loop. See [Docs/Loop-Standard.md](Docs/Loop-Standard.md) for the timing rules and why it costs the same as a slow one.

Every surface takes `--dry-run`: it reads everything for real and logs each write instead of sending it.

    python -m bms_dispatch --surface board --dry-run
    python -m bms_dispatch.check          # every id in config resolves, and the deploy check reads

## The BMS rules

Triage applies these after the model answers, so a model mistake can only make a ticket more cautious. Every build lands on its own branch as a PR that Jason checks locally before merging, so the PR is the gate. There are two strengths of flag.

**`do-not-auto-build` holds the ticket.** Only for what a branch build can hurt before anyone reviews it, or a ticket that's waiting:

- **Schema** (`db/migrate/`, `db/schema.rb`): no staging, and `bin/deploy` migrates production Neon. Adds `migration` too.
- **Secrets** (`config/credentials*`, `config/master.key`, `.env*`).
- **CI** (`.github/`): a branch's workflows run with the repo's secrets before review.
- **Dependencies** (`Gemfile`, lockfiles, `package.json`, `patches/`): CI installs them on the branch, with secrets, before review.
- **Deploy and build config** (`bin/`, `Dockerfile`, `cloudbuild*`, `app.json`).
- **Native** (`ios/`, `android/`): no Mac runner, so CI can't build or check them.
- **Waiting**: `needs-api` (the api ticket serves first), `needs-ryan` (Ryan's call), `needs-design-doc`.

**`review-closely` builds anyway** and says where to look: billing code and `config/plans.yml`, `config/routes.rb`, `config/initializers/`, any changed file outside the module's usual paths, and anything sized `tier:deep`.

`files` in a spec is only what the build changes or creates. A file the spec reads doesn't count.

## How PR review works

Ported from `foodguides-dispatch`. Each run looks for open PRs on a build branch (`{kind}/issue-{n}-...`) whose latest commit has no review. It waits for CI to finish, up to 45 minutes. With nothing to review, the run ends without calling Claude.

For each PR, up to three a run, Claude reads the approved spec, Jason's later replies, the diff and the repo's `CLAUDE.md`, and can open any file in the PR's checkout. It can also read the other repo at `main`, so a mobile PR is checked against the real `/api/v1` code. Every review lists the existing features the change can reach and says whether each is intact, broken, at risk or needs a check by hand. The reviewer has no shell and no credentials, and can't run code. `review.py` then posts:

- **One comment** with what to fix, what to check by hand, and whether the PR is ready to merge on the review alone.
- **One label**: `review:pass`, `review:changes` or `review:human`.
- **The run email**, grouped by verdict.

A new push gets a new review. To ask for one on any open PR, add `review:request`.

**Sending a PR back.** Jason comments `/fix` on the PR. `bms-fix.yml` in that repo gives the engineering agent the spec, the latest review and his comment. It commits to the same branch, starts CI and replies, and the new commit gets a new review. Anything after `/fix` is an instruction and overrules the spec. Nothing sends a PR back automatically. It runs from the repo's `main`, and it can't push a change to a never-auto-build path.

**It never merges or approves.** The first line of each comment carries `merge_ready`, so a later merge step can read it. The rules are `merge_blockers()` in `pulls.py`: a pass, green CI on that exact commit, low risk, no conflicts, and nothing from `never_auto_build`, `review_closely` or the API contract.

Settings are in `review` in the config: model, effort, PRs per run, and the two waits. What it looks for is in `skills/review.SKILL.md`.

## How triage stays safe

Python decides and writes. Claude only reads and drafts. The model gets three read-only tools on a shallow clone of the issue's repo (`list_files`, `read_file`, `search`) and `submit_spec`. It holds no token, has no shell and no network. The model is `claude-opus-5-5` at medium effort with adaptive thinking and server-side refusal fallback on (`fallbacks: "default"`).

## Layout

    config/bookmystyle.json     repos, board ids, modules, rules. No secrets
    src/bms_dispatch/
      board.py triage.py approval.py   the first three surfaces
      review.py pulls.py                the PR review: the agent and comment, the PR facts and merge rules
      deploycheck.py                    which commit is serving on Cloud Run
      matching.py                       card, comment and PR matching rules
      credentials.py config.py          secrets and config, strict on load
      trello.py github.py report.py     thin clients and the run email
      check.py                          the id and access check
      skills/                           the triage and review system prompts
    deploy/                     config.sh is the one source of truth
    tests/

## Secrets

| Secret | Holds | Read by |
|---|---|---|
| `bms-trello` | `{"key", "token"}` for the PPP Trello account that owns BMS Tech / Ops | board, triage, approval |
| `bms-github-token` | Fine-grained token on `ai-booking` and `bookmystyle-mobile` only: issues RW, contents R, pull requests RW (review labels and comments on them), actions RW | all |
| `bms-anthropic-key` | API key for specs and PR reviews | triage, review |
| `bms-report-webhook` | The report scenario's URL. Optional: without it runs log and skip the email | all |

Locally each one comes from an env var of the same name in caps with dashes as underscores (`BMS_TRELLO_JSON` for `bms-trello`) when `GCP_PROJECT` is unset.

The deploy check needs no secret. It runs as the job's service account, which needs `roles/run.viewer` on `ai-booking-app-456507`. Without that grant, api cards stop at merged and the run email says so.

## Where this differs from streetlights-dispatch

- Multi-repo: every surface loops over `repos`, one GitHub client per repo, one per-run cap across both.
- Done means serving for `api`, through `deploycheck.py`. Streetlights stops at reachable from the deploy branch.
- The BMS rules above replace the Unreal ones. There's no Mac runner type; native work holds instead.
- An On Deck lane sits between Planning and Doing: next up, and not waiting on anything in Planning. A person moves cards into it. Triage leaves them there when it posts a spec, and approval moves them to Doing when the build starts.

## Tests

    pip install -e '.[dev]' && pytest
