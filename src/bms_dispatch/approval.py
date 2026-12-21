"""Approval surface: thumbs to builds, pull requests to lanes, merges to Complete.

Deterministic, no model. Per run:

1. **Verdicts.** For each `spec:proposed` issue, read only an approver's
   thumbs on the latest spec. Skip the issue if a human commented after it.
   Thumbs down: swap to `spec:revise`. Thumbs up: swap to `spec:approved`.
2. **Builds.** For each `spec:approved` issue not yet `in-progress`, check
   the holds: `do-not-auto-build`, a Mac-runner type before the Mac runner
   exists, another issue in the same `module:` in flight, or the open
   agent pull request cap. A held issue stays approved, is re-checked every
   run, and the report says why. Otherwise add `in-progress`, wait five
   seconds, then add the module's build label in a call of its own. Twelve
   seconds later read the newest workflow run: cancelled means remove and
   re-add the label once; cancelled again or failed is reported.
3. **Watch.** Each `in-progress` issue with a matching open pull request
   moves to `needs-review`, and its card to In Progress.
4. **Reconcile.** Each `needs-review` issue whose pull request merged gets
   `deployed`, is closed, and its card goes to Complete, but only after
   GitHub's compare says the merge commit is on the deploy branch, and, for a
   repo with a `deploy_check`, only once the serving Cloud Run revision's
   commit contains it. Merged is not done; serving is.
5. **Hand-closed.** Loop issues closed in the last seven days get their
   cards moved to Complete.
6. **Stalled.** In flight for more than `stall_hours` with no pull request
   and no live run: reported.

One reading call on the spec doc: it says to add `in-progress` with the
approval and then check holds. Here `in-progress` waits for the build label,
so a held issue doesn't read as stalled and holds clear on a later run.
"""
from __future__ import annotations

import datetime
import logging
import time
from typing import Any, Callable, Optional

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials, deploycheck, matching
from bms_dispatch.github import GithubClient, GithubError
from bms_dispatch.report import Report
from bms_dispatch.trello import TrelloClient

log = logging.getLogger("bms_dispatch.approval")

IN_FLIGHT = {"in-progress", "needs-review"}


def swap_local(issue: dict, remove: str | None, add: str | None) -> None:
    """Keep the in-memory issue in step with the labels we just wrote."""
    keep = [l for l in issue.get("labels") or []
            if (l.get("name") if isinstance(l, dict) else l) != remove]
    issue["labels"] = keep + ([{"name": add}] if add else [])


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def parse_ts(s: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------- pure decisions ----------

def verdict_for(comments: list[dict], reactions_of: Callable[[int], list[dict]],
                cfg: dict[str, Any]) -> tuple[Optional[str], Optional[dict], str]:
    """('up' | 'down' | None, latest spec, why)."""
    marker, signoff = cfg["spec_marker"], cfg["bot_signoff"]
    spec = matching.latest_spec(comments, marker)
    if spec is None:
        return None, None, "no spec comment"
    if matching.human_after(comments, spec, signoff, marker):
        return None, spec, "a reply is pending; triage answers it first"
    return matching.approver_verdict(reactions_of(spec["id"]), cfg["approvers"]), spec, ""


def hold_reason(issue: dict, all_open: list[dict], open_prs: list[dict],
                cfg: dict[str, Any], pending: int = 0) -> Optional[str]:
    """Why an approved issue can't build yet, or None. `pending` counts builds
    fired earlier in this run whose pull requests don't exist yet."""
    names = matching.label_names(issue)
    if "do-not-auto-build" in names:
        return "do-not-auto-build: human-led"
    modules = matching.labels_of_kind(names, "module:")
    if len(modules) != 1:
        return f"needs exactly one module: label, has {len(modules)}"
    module = next(iter(modules))
    if module not in cfg["modules"]:
        return f"{module} is not in config"
    if not cfg["modules"][module]["build_label"]:
        return f"{module} has no build workflow"
    for t in matching.labels_of_kind(names, "type:"):
        tcfg = cfg["types"].get(t, {})
        if tcfg.get("human_led"):
            return f"{t} is human-led"
        if tcfg.get("runner") == "mac" and not cfg.get("mac_runner_ready"):
            return f"{t} builds on the Mac runner, which isn't set up yet"
    for other in all_open:
        if other["number"] == issue["number"]:
            continue
        on = matching.label_names(other)
        if module in on and on & IN_FLIGHT:
            return f"#{other['number']} already holds {module}"
    agent_prs = len([p for p in open_prs if matching.is_agent_pr(p)]) + pending
    if agent_prs >= cfg["limits"]["open_agent_prs"]:
        return f"{agent_prs} agent pull requests open or building (cap {cfg['limits']['open_agent_prs']})"
    return None


def label_added_at(events: list[dict], label: str) -> Optional[datetime.datetime]:
    hits = [e for e in events if e.get("event") == "labeled"
            and (e.get("label") or {}).get("name") == label]
    return parse_ts(max(hits, key=lambda e: e["created_at"])["created_at"]) if hits else None


def reached(gh: GithubClient, branch: str, sha: str) -> bool:
    """True only when GitHub says `sha` is on `branch`. Any error means no."""
    try:
        status = gh.compare(branch, sha).get("status")
    except GithubError as e:
        log.warning("compare %s...%s failed: %s", branch, sha[:7], e.status)
        return False
    return status in ("identical", "behind")


# ---------- the run ----------

class Approval:
    def __init__(self, gh: GithubClient, tr: TrelloClient, cfg: dict[str, Any], rep: Report,
                 key: str, *, dry_run: bool, sleep: Callable[[float], None] = time.sleep,
                 serving: Callable[[dict[str, Any]], Optional[str]] = deploycheck.serving_commit):
        self.gh, self.tr, self.cfg, self.rep = gh, tr, cfg, rep
        self.dry_run = dry_run
        self.sleep = sleep
        self.key = key
        self.repo = cfgmod.repo(cfg, key)
        self._serving_fn = serving
        self._serving: Optional[str] = None
        self._serving_read = False
        self.cards: list[dict] = []
        self.just_approved: set[int] = set()
        self.fired = 0

    def serving_commit(self) -> Optional[str]:
        """Read once per run: the commit the deploy check says is live."""
        if not self._serving_read:
            self._serving_read = True
            self._serving = self._serving_fn(self.repo["deploy_check"])
        return self._serving

    def title(self, issue: dict) -> str:
        return f"{self.key}#{issue['number']} {issue['title']}"

    # --- trello helpers ---
    def move(self, n: int, lane: str, note: str) -> None:
        lists = self.cfg["board"]["lists"]
        card = matching.card_for_issue(self.cards, self.key, n, prefer_list=lists[lane])
        if card is None:
            log.info("no card for #%d; triage's heal sweep restores it", n)
            return
        if card.get("idList") != lists[lane]:
            self.tr.move_card(card["id"], lists[lane])
            card["idList"] = lists[lane]
        if note:
            self.tr.comment(card["id"], f"{note} {self.cfg['bot_signoff']} approval")

    # --- steps ---
    def verdicts(self, issues: list[dict]) -> None:
        for issue in issues:
            names = matching.label_names(issue)
            if "spec:proposed" not in names:
                continue
            n = issue["number"]
            comments = self.gh.comments(n)
            verdict, spec, why = verdict_for(comments, self.gh.comment_reactions, self.cfg)
            if verdict is None:
                if why:
                    log.info("#%d: %s", n, why)
                continue
            if verdict == "down":
                self.gh.remove_label(n, "spec:proposed")
                self.gh.add_labels(n, ["spec:revise"])
                swap_local(issue, "spec:proposed", "spec:revise")
                self.rep.add("approved", self.title(issue), "thumbs down: back to triage", spec["html_url"])
                continue
            self.gh.remove_label(n, "spec:proposed")
            self.gh.add_labels(n, ["spec:approved"])
            swap_local(issue, "spec:proposed", "spec:approved")
            self.just_approved.add(n)
            self.rep.add("approved", self.title(issue), "thumbs up", spec["html_url"])

    def builds(self, issues: list[dict], open_prs: list[dict]) -> None:
        workflow = self.repo.get("build_workflow", "bms-build.yml")
        for issue in sorted(issues, key=lambda i: i["number"]):
            names = matching.label_names(issue)
            if "spec:approved" not in names or names & IN_FLIGHT or "deployed" in names:
                continue
            n = issue["number"]
            why = hold_reason(issue, issues, open_prs, self.cfg, self.fired)
            if why:
                # Report a hold once, on the run that approved it. Later runs
                # re-check quietly, so the email doesn't repeat every half hour.
                log.info("#%d held: %s", n, why)
                if n in self.just_approved:
                    self.rep.add("held", self.title(issue), why, issue["html_url"])
                continue
            module = next(iter(matching.labels_of_kind(names, "module:")))
            build_label = self.cfg["modules"][module]["build_label"]
            self.gh.add_labels(n, ["in-progress"])
            swap_local(issue, None, "in-progress")
            self.fired += 1
            # The build label goes on alone. Added with the state labels, the
            # workflow's concurrency group cancels the run before it starts.
            self.sleep(5)
            started = now_utc()
            self.gh.add_labels(n, [build_label])
            self.gh.comment(n, f"Approved. Build started with `{build_label}`. "
                               f"{self.cfg['bot_signoff']} approval")
            self.move(n, "in_progress", "Approved and building.")
            if self.dry_run:
                self.rep.add("built", self.title(issue), f"would add {build_label}", issue["html_url"])
                continue
            outcome = self.check_run(workflow, started)
            if outcome == "cancelled":
                self.gh.remove_label(n, build_label)
                self.sleep(5)
                started = now_utc()
                self.gh.add_labels(n, [build_label])
                outcome = self.check_run(workflow, started)
            if outcome in ("cancelled", "failure"):
                self.rep.add("errors", self.title(issue), f"build run {outcome}", issue["html_url"])
            else:
                self.rep.add("built", self.title(issue), f"{build_label} added, run {outcome}",
                              issue["html_url"])
            # One build per module per run: the in-flight hold covers the rest.

    def check_run(self, workflow: str, since: datetime.datetime) -> str:
        self.sleep(12)
        try:
            runs = self.gh.workflow_runs(workflow, limit=10)
        except GithubError as e:
            return f"unknown ({e.status})"
        fresh = [r for r in runs if parse_ts(r["created_at"]) >= since - datetime.timedelta(seconds=5)]
        if not fresh:
            return "not seen yet"
        newest = max(fresh, key=lambda r: r["created_at"])
        return newest.get("conclusion") or newest.get("status") or "unknown"

    def watch(self, issues: list[dict], open_prs: list[dict]) -> None:
        for issue in issues:
            names = matching.label_names(issue)
            if "in-progress" not in names or "needs-review" in names:
                continue
            n = issue["number"]
            prs = matching.prs_for_issue(open_prs, n)
            if not prs:
                continue
            pr = min(prs, key=lambda p: p["number"])
            self.gh.remove_label(n, "in-progress")
            self.gh.add_labels(n, ["needs-review"])
            swap_local(issue, "in-progress", "needs-review")
            self.move(n, "in_progress", f"Pull request ready for review: {pr['html_url']} .")
            self.rep.add("built", self.title(issue), f"PR #{pr['number']} is ready for review",
                         pr["html_url"])

    def reconcile(self, issues: list[dict], closed_prs: list[dict]) -> None:
        branch = cfgmod.deploy_branch(self.cfg, self.key)
        check = self.repo.get("deploy_check")
        for issue in issues:
            names = matching.label_names(issue)
            if "needs-review" not in names or "deployed" in names:
                continue
            n = issue["number"]
            merged = [p for p in matching.prs_for_issue(closed_prs, n)
                      if p.get("merged_at") and p.get("merge_commit_sha")]
            if not merged:
                continue
            pr = max(merged, key=lambda p: p["merged_at"])
            if not reached(self.gh, branch, pr["merge_commit_sha"]):
                log.info("#%d: PR #%d merged but not on %s yet", n, pr["number"], branch)
                continue
            where = branch
            if check:
                live = self.serving_commit()
                if not live or not reached(self.gh, live, pr["merge_commit_sha"]):
                    log.info("%s#%d: PR #%d merged, not serving yet (live %s)", self.key, n,
                             pr["number"], live or "unreadable")
                    continue
                where = f"{check['service']} (serving {live})"
            self.gh.add_labels(n, ["deployed"])
            for l in ("needs-review", "in-progress", "spec:approved"):
                if l in names:
                    self.gh.remove_label(n, l)
            if issue.get("state") == "open":
                self.gh.close_issue(n)
            self.move(n, "complete", f"Merged in PR #{pr['number']} and live on {where}.")
            self.rep.add("merged", self.title(issue), f"PR #{pr['number']} is live on {where}",
                         pr["html_url"])

    def hand_closed(self, closed: list[dict]) -> None:
        complete = self.cfg["board"]["lists"]["complete"]
        cutoff = now_utc() - datetime.timedelta(days=self.cfg["limits"]["hand_closed_days"])
        for issue in closed:
            if not issue.get("closed_at") or parse_ts(issue["closed_at"]) < cutoff:
                continue
            if not matching.is_loop_issue(issue):
                continue
            card = matching.card_for_issue(self.cards, self.key, issue["number"], prefer_list=complete)
            if card and card.get("idList") != complete:
                self.move(issue["number"], "complete", "Issue closed on GitHub.")

    def stalled(self, issues: list[dict], open_prs: list[dict], runs: list[dict]) -> None:
        limit = datetime.timedelta(hours=self.cfg["limits"]["stall_hours"])
        live_titles = {r.get("display_title") for r in runs if r.get("status") in ("queued", "in_progress")}
        for issue in issues:
            names = matching.label_names(issue)
            if "in-progress" not in names:
                continue
            n = issue["number"]
            if matching.prs_for_issue(open_prs, n) or issue["title"] in live_titles:
                continue
            since = label_added_at(self.gh.issue_events(n), "in-progress")
            if since and now_utc() - since > limit:
                hours = int((now_utc() - since).total_seconds() // 3600)
                self.rep.add("stalled", self.title(issue),
                             f"in flight {hours}h with no pull request and no live run", issue["html_url"])


def run(*, dry_run: bool = False) -> dict[str, Any]:
    cfg = cfgmod.load()
    tr_secret = credentials.load_trello()
    token = credentials.github_token()
    tr = TrelloClient(tr_secret["key"], tr_secret["token"], dry_run=dry_run)
    rep = Report("approval", cfg["timezone"])
    cards = tr.board_cards(cfg["board"]["id"])
    since = (now_utc() - datetime.timedelta(days=cfg["limits"]["hand_closed_days"])).isoformat()

    for key in cfgmod.repo_keys(cfg):
        repo = cfgmod.repo(cfg, key)
        gh = GithubClient(token, cfg["repo_owner"], repo["name"], dry_run=dry_run)
        a = Approval(gh, tr, cfg, rep, key, dry_run=dry_run)
        a.cards = cards

        issues = gh.open_issues()
        open_prs = gh.pulls("open")
        a.verdicts(issues)
        a.builds(issues, open_prs)
        a.watch(issues, open_prs)

        closed_prs = gh.pulls("closed", limit=200)
        a.reconcile(issues, closed_prs)
        closed = gh.closed_issues_since(since)
        a.reconcile(closed, closed_prs)  # merged PR closed the issue before we saw needs-review
        a.hand_closed(closed)
        try:
            runs = gh.workflow_runs(repo.get("build_workflow", "bms-build.yml"), limit=30)
        except GithubError:
            runs = []  # the workflow isn't on that repo's main yet
        a.stalled(issues, open_prs, runs)

    rep.send(dry_run=dry_run)
    return {"ok": True, "dry_run": dry_run, "report": rep.counts()}
