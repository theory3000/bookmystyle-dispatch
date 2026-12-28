<!-- Mirror of the Claude Doc "BookMyStyle Dev Loop: Plan and Build Spec" (https://claude.ai/artifact/PjDCbseH2rMh4GA5LyZbAa), rev 7, 2026-12-20. The doc wins; change it there first. -->

# BookMyStyle Dev Loop: Plan and Build Spec

2026-12-19 · Jason · Version 0.1, draft for review

The plan for `bookmystyle-dispatch`: the scheduled service that runs the BMS engineering loop, from a card on BMS Tech / Ops to a GitHub issue to a spec to a thumbs up to a pull request to production. Same premise as Foodguides and Streetlights. This doc is written to become `Docs/Build-Spec.md` in the new repo once it’s agreed.

## The call

**Fork `streetlights-dispatch`, not `foodguides-dispatch`.** Streetlights is the Foodguides loop with a year of lessons folded in, and it was scaffolded this morning, so it’s the freshest copy of the pattern. Foodguides stays the reference for mechanics it has proven in production (multi-repo iteration, card naming per repo key, the staging review branch).

What BMS adds on top, in one line each:

- **Two repos, one board.** `api` (Rails, `theory3000/ai-booking`) and `mobile` (React Native, `bookmystyle-mobile`). Streetlights is single-repo, so multi-repo is the main code change, borrowed from Foodguides.
- **A cross-repo contract.** Any change to an `/api/v1` response shape splits into an api ticket and a mobile ticket, api first.
- **No staging, so migrations are human-led.** `bin/deploy` runs `db:migrate` straight against production Neon. Foodguides lets migrations auto-build because staging QA catches them. BMS has no such net.
- **Done means serving, not merged.** BMS deploys by hand with `bin/deploy`, which labels each Cloud Run revision with its commit. Approval reads the serving revision and only moves a card to Complete when the merge is actually live.
- **CI is already Tier 1.** `ai-booking` runs Brakeman, RuboCop, `yarn audit` and the full RSpec suite on every PR. No new check workflow needed on the api side.

## What the two reference stacks look like today

|  | Foodguides (`foodguides-dispatch`) | Streetlights (`streetlights-dispatch`) |
|---|---|---|
| State | In production since 11/14. Board and triage shipped; README still lists approval as pending even though builds are firing (main#490 shipped 12/16), so the README is stale | Scaffolded 12/19. 40 tests, every Trello id filled, `approver_member_id` still blank. GCP project, secrets, deploy and live runs not done. Build workflow (Milestone 6) not on the game repo yet |
| Runtime | Cloud Run Jobs in `foodguides`, one per surface | Cloud Run Jobs in `streetlights-dev`, one per surface |
| Repos | Three (`recipes`, `main`, `theme`), card prefix `{key}#{n}` | One (`streetlights`) |
| Triage safety | Claude runs a bash tool with tokens on disk | Python decides and writes. Claude gets `list_files`, `read_file`, `search`, `submit_spec` on a shallow clone. No token, no shell, no network. `enforce_rules` can only add `do-not-auto-build` |
| Config | IDs inlined in the SKILL and code | `config/streetlights.json`, checked by `check.py` |
| Holds | Implicit | Explicit: `do-not-auto-build`, one in-flight ticket per module, max 3 open agent PRs |
| Done | Merged to `main` (theme: one more hop to `release`) | Merge commit reachable from deploy branch via compare |
| Model | Opus 4.7 | `claude-opus-5-5`, medium effort, refusal fallback on |

What to keep from each:

- From Streetlights: the read-only triage design, JSON config plus `check.py`, explicit holds, the jittered schedules, the traps list, the milestone-with-exit-test cadence.
- From Foodguides: per-repo iteration with a global per-run cap, per-repo card prefixes, card dedup and legacy rename, the per-repo test-plan lanes in the spec shape.

## Where BMS stands

**`theory3000/ai-booking`** (reachable). Rails 7.1, PostGIS, nine-agent mesh, Cloud Run `ai-booking-web` in `ai-booking-app-456507`. Only `main`; no staging branch or environment. Last push 10/08 (Stripe phase 1, PR #171). Redesign phases 0 to 7b merged; 7c onward, Stripe 9/10 and calendar import open. No `CLAUDE.md` or `AGENTS.md`. 55 migrations. CI failed on #169 and #170 per the 10/03 debrief, and needs to be green before the loop can lean on it.

**`bookmystyle-mobile`** (new, not yet visible). Jason created `theory3000/bookmystyle-mobile` on 2026-12-19 as a fresh React Native repo and installed the Claude GitHub app on it. The old native iOS repo `book-my-style-mobile` is reference only. As of 2026-12-20 the new repo still isn’t visible to agent sessions, most likely the app’s repository selection. This blocks the mobile half of the loop and is the first thing to settle.

**BMS Tech / Ops board** (`7LPchRjL`, not reachable from here). The Trello connector is signed into the MCC account, which doesn’t see it. Streetlights uses `ppp-trello.json`, so BMS likely lives under PPP too. From the 9/27 audit: 8 lists (4 empty), house card format with Acceptance Criteria checklists, priority labels `🔴 P1` / `🟠 P2` / `🔵 P3` / `⚪ Unranked`, categorical labels (Stylist, Engineering, Ops, Customer, Agent Mesh, Marketing, User Stories, From Captain’s Log). Zero board moves in the last 48 hours per today’s Priorities.

**Retire the July GCF spec.** `Product Engineering Loop - GCF Spec` (gateway plus three Pub/Sub watchers in the prod project) is superseded by the Cloud Run Jobs pattern both other loops now run. The one idea worth keeping is the natural-language intake gateway, which can come back later as a card writer in front of the board surface.

## Names

| Thing | Name |
|---|---|
| Service repo | `theory3000/bookmystyle-dispatch` |
| Package | `bms_dispatch` |
| Repo keys and card prefixes | `api` → `theory3000/ai-booking`; `mobile` → `theory3000/bookmystyle-mobile` (created 2026-12-19) |
| Card name | `api#{n} {title}`, `mobile#{n} {title}` |
| GCP project | `bookmystyle-dev` (recommended, see Decisions) |
| Jobs and schedulers | `bms-board`, `bms-triage`, `bms-approval` |
| Runner SA | `bms-dispatch-runner` |
| Custom role | `bmsJobRunner` (`run.jobs.run`, `run.jobs.runWithOverrides`) |
| Secrets | `bms-trello`, `bms-github-token`, `bms-anthropic-key`, `bms-report-webhook` |
| Bot sign-off and marker | `BookMyStyleBot`, `## PROPOSED SPEC` |
| Build workflow | `bms-build.yml` in each repo, concurrency group `bms-eng-{issue}` |
| Issue branch | `{kind}/issue-{n}-{first five words of the title}`, kind from the type label: `feature/`, `bugfix/`, `docs/`, `chore/` (renamed from the action's timestamped branch before the PR opens). `claude/` is for hand work in a Claude session |

Schedules, America/Chicago: the managed 30-minute loop ([Loop-Standard.md](Loop-Standard.md)). Board `7,37 * * * *`, triage `13,43 * * * *`, approval `22,52 * * * *`. Changed from hourly/4-hourly on 2026-12-21.

## Config sketch

`config/bookmystyle.json`, no secrets. Module paths below were checked against `ai-booking` `main` today; mobile paths come from the vault’s scaffold note and need checking once the repo is reachable.

`
{
  "timezone": "America/Chicago",
  "repo_owner": "theory3000",
  "repos": {
    "api":    {"name": "ai-booking", "base_branch": "main", "deploy": "cloud_run", "build_workflow": "bms-build.yml"},
    "mobile": {"name": "bookmystyle-mobile", "base_branch": "main", "deploy": null, "build_workflow": "bms-build.yml"}
  },
  "deploy_check": {"project": "ai-booking-app-456507", "region": "us-central1", "service": "ai-booking-web", "commit_label": "commit"},
  "approvers": ["theory3000"],
  "modules": {
    "module:api":    {"repo": "api", "allow": ["app/controllers/api/", "app/serializers/", "spec/requests/api/", "docs/MOBILE_API.md"]},
    "module:agents": {"repo": "api", "allow": ["app/agents/", "app/services/ai/", "spec/agents/"]},
    "module:domain": {"repo": "api", "allow": ["app/models/", "app/services/", "app/jobs/", "spec/models/", "spec/services/"]},
    "module:web":    {"repo": "api", "allow": ["app/views/", "app/javascript/", "app/assets/stylesheets/", "app/helpers/", "app/controllers/", "spec/requests/"]},
    "module:docs":   {"repo": "api", "allow": ["docs/", "README.md"]},
    "module:app":    {"repo": "mobile", "allow": ["src/", "__tests__/"]},
    "module:billing": {"repo": "api", "allow": [], "build_label": null}
  },
  "tiers": {"tier:light": "sonnet", "tier:standard": "opus", "tier:deep": "opus"},
  "flags": ["do-not-auto-build", "contract:api-v1", "needs-ryan", "migration"],
  "never_auto_build": [
    "db/migrate/", "db/schema.rb", "config/credentials", "config/environments/production.rb",
    "bin/deploy", "Dockerfile", ".github/workflows/", "app/services/billing", "app/services/billing.rb",
    "ios/", "android/", "Podfile", "*.xcodeproj", ".env"
  ],
  "contracts": ["/api/v1 response envelope", "app/controllers/api/v1/serializers.rb", "src/shared/types/api"],
  "limits": {"dispatch_per_run": 5, "triage_per_run": 2, "triage_budget_seconds": 720, "open_agent_prs": 3, "stall_hours": 24}
}
`

`module:domain` and `module:web` overlap `app/services/` and `app/controllers/` on purpose: the allowlist bounds the diff, and the specific modules (`api`, `agents`, `billing`) win when triage classifies. Billing has no build label, so a Stripe ticket can only ever be human-led.

## The three surfaces, BMS deltas only

Everything Streetlights’ Build Spec says about each surface holds. These are the changes.

**board**

1. Two dispatch labels, `Dispatch to api` and `Dispatch to mobile`. Exactly one per card or the card is skipped and reported.
2. Order candidates by priority label first (`🔴 P1` before `🟠 P2` before `🔵 P3` before none), then oldest activity. The board already carries a ranking; the loop should respect it.
3. Pack the card’s Acceptance Criteria checklist into the issue as its own section, since the house format puts the real definition of done there.

**triage**

1. Iterate both repos with one global cap of 3 specs per run, the Foodguides way.
2. Read `docs/REDESIGN_BUILD_PLAN.md` on every api ticket. It’s the build authority and the one surface that’s been current throughout. A ticket that contradicts it gets flagged, not built.
3. Classification rules new for BMS:

| If the ticket | Then |
|---|---|
| Adds or changes a migration | `migration` and `do-not-auto-build`. Split the code slice off if it can run on today’s schema |
| Changes an `/api/v1` response shape or the envelope | `contract:api-v1`. Split into `api#` (first) and `mobile#` (depends on it). The mobile ticket holds until the api one is serving |
| Touches Stripe, billing or payouts | `module:billing`, human-led, always |
| Changes how stylists work, not how it’s built (booking rules, onboarding flow, what a card says) | `needs-ryan` and `do-not-auto-build`. The spec names the decision Ryan has to make |
| Touches native iOS or Android config, signing or store submission | Human-led, Foodguides `recipes` rule |
| Is sized large or restructures the agent mesh | `tier:deep` and `do-not-auto-build` |

1. Per-repo test-plan lanes in the spec: api names the endpoint or page and the `bundle exec rspec` paths; mobile names the screen, the platform, and whether it needs a native rebuild.

**approval**

1. Holds as Streetlights, plus a fourth: a `mobile#` ticket that depends on an `api#` ticket holds until that one is serving.
2. Reconcile for `api` checks production, not just `main`. Read the serving revision of `ai-booking-web`, take its commit label, and compare `{serving_sha}...{merge_sha}`. `identical` or `behind` means it’s live: add `deployed`, close the issue, move the card to Complete. Merged but not serving gets `merged`, stays in In Progress, and shows in the report as “merged, waiting on bin/deploy”. A failed read closes nothing.
3. Reconcile for `mobile` is merge to `main` for now. When TestFlight builds come into the loop, it becomes a config change.

**report.** One email per run, BMS skin, same Make webhook pattern and browser User-Agent. Adds a standing line: merged but not deployed, with age. That line is the thing most likely to go quiet on this project.

## Repo-side changes

One human-led PR per repo, because both touch workflows.

**`ai-booking`**

| File | What it does |
|---|---|
| `CLAUDE.md` | New. The operating contract: stack, layout, the redesign build plan as authority, no-staging rule, migration rule, the envelope contract, how to run specs |
| `AGENTS.md` | Points at `CLAUDE.md` |
| `scripts/setup-labels.sh` | Every loop label, safe to re-run |
| `.github/workflows/bms-build.yml` | Fires on `build:claude` from an allowlisted actor, runs Claude Code on an issue branch, guard step fails on any path outside the module allowlist or in `never_auto_build`, opens the PR |
| `bin/deploy` | Confirm it writes the commit label the reconcile reads. If the label key differs, the config follows the script, not the other way round |

Existing `ci.yml` is Tier 1 as is. It has to be green on `main` first.

**`bookmystyle-mobile`**: the same `CLAUDE.md`, `AGENTS.md`, labels and build workflow, plus a `ci.yml` (it has none that the vault mentions): `tsc --noEmit`, ESLint, Jest. No native build in CI yet; the PR comment says plainly that nothing was compiled for a device, the same honesty rule Streetlights uses for Tier 2.

## Decisions for Jason

| Decision | Recommendation | Why |
|---|---|---|
| GCP home | New project `bookmystyle-dev`, with one cross-project grant: `roles/run.viewer` on `ai-booking-web` only | Keeps the loop’s tokens and Anthropic key out of the prod project. Streetlights did the same. Putting it in `ai-booking-app-456507` saves a billing link and nothing else |
| Mobile repo | Confirm the name and install the Claude GitHub App on it | It’s invisible to this session today |
| Trello account | Confirm BMS Tech / Ops is under PPP and reuse `ppp-trello.json`, as Streetlights does | One key for both personal-product loops |
| Lane mapping | Planning, Doing, Done become Planning, In Progress, Complete for the loop. Ideas and Design stay human-only | Matches the other two loops without renaming your lists |
| Who dispatches | Jason only to start. Ryan can add cards, not the dispatch label | Ryan shapes the stylist side. `needs-ryan` is how her calls get asked for |
| Staging | Not in this build. Revisit once Phase 10 payments is real | A staging env is the thing that would let migrations auto-build. Worth it later, not a blocker now |

## Milestones

| # | Work | Exit test |
|---|---|---|
| 0 | Read and compare. Settle the decisions above. Get `ai-booking` CI green on `main`. Make the mobile repo reachable | Inputs table filled; CI green; both repos visible |
| 1 | Scaffold `bookmystyle-dispatch` from `streetlights-dispatch`. Generalize to multi-repo using the Foodguides iteration | Tests pass, `--help` lists three surfaces |
| 2 | Board labels and lanes, ids into config, label script on both repos | `check.py` resolves every id |
| 3 | GCP project, SA, custom role, secrets, the cross-project viewer grant, jobs deployed dry | `show.sh` reports jobs, args and bindings |
| 4 | Board surface, dry then live | One card makes one issue; second run changes nothing |
| 5 | Triage, dry then live, BMS rules in | Right labels; a reply revises; a contract ticket splits in two |
| 6 | `CLAUDE.md` and build workflow on `ai-booking`, then on mobile | Hand-labeled docs issue opens a PR and CI passes |
| 7 | Approval with the production check | A thumbs up builds; a merged, undeployed PR stays In Progress; after `bin/deploy` the card reaches Complete |
| 8 | Schedulers | `show.sh` shows each last fire succeeded |
| 9 | Walk one card per repo, touching only the thumbs up, the merge and `bin/deploy` | Both cards reach Complete |
| 10 | Operational Debrief, mirror docs, update the vault project page | Debrief filed |

## Good first cards to walk the loop

Small, contained, and already true needs. Pick from these once Milestone 6 lands:

- **api:** fix whatever broke CI on #169 and #170, if it isn’t already fixed in Milestone 0. Docs-only alternative: write `docs/REDESIGN_BUILD_PLAN.md`’s status table forward from 2026-09-28.
- **mobile:** the `apiClient` reads `process.env.API_BASE_URL`, which doesn’t work in the RN bundle; switch it to `appConfig.apiBaseUrl`. Flagged in the vault since 5/09.

## Traps already paid for

Everything on the Streetlights list carries over (trailing-newline secrets, scheduler 403s, args drift between job and scheduler, build label in the same call as state labels, Trello search, substring issue matching, thumbs up on a stale spec, closing on an unverified reach, crons on the hour). Two more for BMS:

- `bin/deploy` uses `--set-env-vars` and `--set-secrets`, so anything the loop’s PRs need in production has to land in the script, never the console.
- Every `gcloud` call passes `--project` explicitly. A call that used the active config is what left the 9/23 deploy half-finished, and this machine now has three loop projects on it.
