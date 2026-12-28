# bookmystyle-dispatch

The BookMyStyle dev loop's dispatcher. A card on BMS Tech / Ops becomes a GitHub issue in the right repo, the issue gets a spec, a thumbs up starts a build, and a change that's actually serving in production moves the card to Complete. One image, three Cloud Run Jobs, three schedulers, in the `bookmystyle-dev` GCP project.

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

## How triage stays safe

Python decides and writes. Claude only reads and drafts. The model gets three read-only tools on a shallow clone of the issue's repo (`list_files`, `read_file`, `search`) and `submit_spec`. It holds no token, has no shell and no network. The model is `claude-opus-5-5` at medium effort with adaptive thinking and server-side refusal fallback on (`fallbacks: "default"`).

## Layout

    config/bookmystyle.json     repos, board ids, modules, rules. No secrets
    src/bms_dispatch/
      board.py triage.py approval.py   the three surfaces
      deploycheck.py                    which commit is serving on Cloud Run
      matching.py                       card, comment and PR matching rules
      credentials.py config.py          secrets and config, strict on load
      trello.py github.py report.py     thin clients and the run email
      check.py                          the id and access check
      skills/triage.SKILL.md            the triage system prompt
    deploy/                     config.sh is the one source of truth
    tests/

## Secrets

| Secret | Holds | Read by |
|---|---|---|
| `bms-trello` | `{"key", "token"}` for the PPP Trello account that owns BMS Tech / Ops | all |
| `bms-github-token` | Fine-grained token on `ai-booking` and `bookmystyle-mobile` only: issues RW, contents R, pull requests R, actions RW | all |
| `bms-anthropic-key` | API key for spec drafting | triage |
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
