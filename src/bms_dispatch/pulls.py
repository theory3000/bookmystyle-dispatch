"""Everything the review surface knows about a pull request before Claude does.

Plain Python, no model: which PRs need a review, what the reviewer gets to
read, and whether a finished review is enough on its own to merge. The model
gives an opinion; the rules that turn it into "ready to merge" live here, where
they can be read and tested.
"""
from __future__ import annotations

import base64
import datetime as dt
import fnmatch
import json
import logging
import os
import pathlib
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

from bms_dispatch import config as cfgmod
from bms_dispatch import matching
from bms_dispatch.github import GithubClient, GithubError
from bms_dispatch.triage import _glob_hit

log = logging.getLogger("bms_dispatch.pulls")

# {kind}/issue-{n}-{slug}, the name bms-build.yml gives every build branch. The
# author says nothing here: builds open their PRs as Jason so CI starts.
BUILD_BRANCH = re.compile(r"^[a-z]+/issue-(\d+)(?:-|$)")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)
ACTIONS_BOT = "github-actions[bot]"

REQUEST = "review:request"
RUNNING = "review:running"
VERDICT_LABELS = {"pass": "review:pass", "changes": "review:changes", "human": "review:human"}

# First line of every review comment. It carries what a later merge step needs.
MARKER = re.compile(r"\A<!-- bms-review (\{.*?\}) -->")

# How Jason sends a PR back. `.github/workflows/bms-fix.yml` in each repo acts on it.
FIX = re.compile(r"\A/fix(?:\s|\Z)")

DIFF_CAP = 250_000

# Never opened, searched, diffed or sent to the model.
SECRET_GLOBS = (".env", ".env.*", "*-config-vars.txt", "set-*-config-vars.sh", "*.dump", "*.sql",
                "key.json", "*-key*.json", "*_key*.json", "*service-account*.json", "*.key", "*.pem", "*.p8", "*.p12",
                "*.mobileprovision", "*.keystore", "*.jks", "credentials*.yml*", "*.yml.enc")
SECRET_OK = (".env.example", ".env.sample", ".env.template")

# Listed as changed, left out of the diff text.
NOISE_GLOBS = ("*.lock", "package-lock.json", "*.min.js", "*.min.css", "*.map", "*.svg")

# On top of config's never_auto_build and review_closely: never merged on the review alone.
SENSITIVE = ("CLAUDE.md", "AGENTS.md", ".claude/", "docs/MOBILE_API.md", "app/controllers/api/v1/serializers.rb")


@dataclass
class Candidate:
    key: str
    gh: GithubClient
    pr: dict
    base: str
    requested: bool = False
    checks: str = "unreadable"

    @property
    def number(self) -> int:
        return self.pr["number"]

    @property
    def sha(self) -> str:
        return self.pr["head"]["sha"]

    @property
    def name(self) -> str:
        return f"{self.key}#{self.number}"

    @property
    def title(self) -> str:
        return f"{self.name} {self.pr['title']}"


@dataclass
class Context:
    """What the reviewer reads, plus the facts the merge rules use."""
    root: pathlib.Path
    base_sha: str
    files: list[str]
    stat: str
    diff: str
    truncated: bool
    checks: str
    mergeable: Optional[bool]
    issue: Optional[dict] = None
    spec: Optional[str] = None
    replies: list[str] = field(default_factory=list)
    corrections: list[str] = field(default_factory=list)
    pr_comments: list[str] = field(default_factory=list)
    previous: Optional[str] = None
    overlaps: list[str] = field(default_factory=list)
    rules: str = ""
    key: str = ""
    # The other repo at its base branch, by key. Reference only, for the API contract.
    others: dict[str, pathlib.Path] = field(default_factory=dict)


# ---------- GitHub reads ----------

def comments(gh: GithubClient, number: int) -> list[dict]:
    return sorted(gh.comments(number), key=lambda x: x["created_at"])


def review_meta(comment: dict, owner: str) -> Optional[dict]:
    """The marker on one of our own review comments, else None."""
    if (comment.get("user") or {}).get("login") != owner:
        return None
    m = MARKER.match(comment.get("body") or "")
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def check_state(gh: GithubClient, sha: str) -> str:
    """passed | failed | pending | none | unreadable, for the exact commit under review.

    Read from workflow runs, which the token's Actions permission covers, so it
    needs no Checks permission.
    """
    try:
        runs = gh.runs_for(sha)
    except GithubError as e:
        log.warning("workflow runs for %s unreadable: %s", sha[:7], e.status)
        return "unreadable"
    newest: dict[str, dict] = {}
    for r in sorted(runs, key=lambda r: r["created_at"]):
        if r["conclusion"] == "action_required":
            continue  # GitHub is holding it for approval, so nothing ran
        newest[r["path"]] = r
    if not newest:
        return "none"
    if any(r["status"] != "completed" for r in newest.values()):
        return "pending"
    results = {r["conclusion"] for r in newest.values()}
    if results - {"success", "neutral", "skipped"}:
        return "failed"
    return "passed" if "success" in results else "none"


# ---------- candidates ----------

def is_loop_pr(pr: dict) -> bool:
    """A PR on one of our build branches, aimed anywhere. A wrong base gets flagged, not skipped."""
    return not pr.get("draft") and bool(BUILD_BRANCH.match(pr["head"]["ref"]))


def needs_review(c: Candidate, limits: dict[str, Any], now: dt.datetime) -> bool:
    """True when this commit has no review and has settled. Fills in `c.checks`."""
    if not c.requested:
        if any((review_meta(x, c.gh.owner) or {}).get("sha") == c.sha for x in comments(c.gh, c.number)):
            return False
        commit = c.gh.commit(c.sha)
        pushed = dt.datetime.fromisoformat(commit["commit"]["committer"]["date"].replace("Z", "+00:00"))
        if now - pushed < dt.timedelta(minutes=limits["settle_minutes"]):
            return False
        c.checks = check_state(c.gh, c.sha)
        # CI takes about three minutes. Wait for it so the review can say how it
        # went, but not forever: a stuck run must not hide the PR.
        return not (c.checks == "pending" and now - pushed < dt.timedelta(minutes=limits["ci_wait_minutes"]))
    c.checks = check_state(c.gh, c.sha)
    return True


def find(clients: dict[str, GithubClient], cfg: dict[str, Any],
         now: Optional[dt.datetime] = None) -> tuple[list[Candidate], list[str]]:
    """PRs whose current commit has no review yet, asked-for ones first, then oldest.

    One unreadable repo is reported and does not stop the other.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    found, errors = [], []
    for key, gh in clients.items():
        try:
            for pr in gh.pulls("open"):
                c = Candidate(key, gh, pr, cfgmod.repo(cfg, key)["base_branch"],
                              requested=REQUEST in matching.label_names(pr))
                # Branches in this repo only: a fork's branch is not ours to vouch for.
                if (pr["head"].get("repo") or {}).get("full_name", "").lower() != gh.full.lower():
                    continue
                if (c.requested or is_loop_pr(pr)) and needs_review(c, cfg["review"], now):
                    found.append(c)
        except (GithubError, requests.RequestException) as e:
            errors.append(f"{key}: {e}")
    found.sort(key=lambda c: (not c.requested, c.pr["created_at"]))
    return found, errors


# ---------- the checkout ----------

def _matches(path: str, globs: tuple[str, ...]) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(name, g) for g in globs)


def is_secret(path: str) -> bool:
    return _matches(path, SECRET_GLOBS) and not _matches(path, SECRET_OK)


def git(root: pathlib.Path, *args: str, env: Optional[dict] = None) -> str:
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       errors="replace", timeout=300, env=env or clean_env())
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[-400:]}")
    return p.stdout


def clean_env() -> dict[str, str]:
    """For commands that touch PR content: no credentials to find."""
    return {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ} | {
        "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


def checkout(root: pathlib.Path, full: str, token: str, head_sha: str, *also: str) -> None:
    """Fetch only the named commits and check out the first. The token travels in the environment, so it never lands on disk."""
    root.mkdir(parents=True)
    git(root, "init", "-q")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    auth = os.environ | {
        "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"}
    git(root, "fetch", "-q", "--depth", "1", f"https://github.com/{full}.git",
        head_sha, *also, env=auth)
    git(root, "checkout", "-q", "--detach", head_sha)


def read_diff(root: pathlib.Path, base_sha: str, head_sha: str) -> tuple[list[str], str, str, bool]:
    span = (base_sha, head_sha)
    # Renames off, so a file moved away from a sensitive path still shows up.
    files = [f for f in git(root, "diff", "--no-renames", "--name-only", "-z", *span).split("\0") if f]
    stat = git(root, "diff", "--stat=160", *span)
    shown = [f for f in files if not is_secret(f) and not _matches(f, NOISE_GLOBS)]
    if not shown:
        return files, stat, "", False
    diff = git(root, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", *span, "--", *shown)
    return files, stat, diff[:DIFF_CAP], len(diff) > DIFF_CAP


def overlapping(c: Candidate, files: list[str]) -> list[str]:
    """Other open PRs into the same branch that change the same files. Git only catches the same lines."""
    out = []
    for other in c.gh.pulls("open"):
        if other["number"] == c.number or other["base"]["ref"] != c.pr["base"]["ref"]:
            continue
        shared = sorted(set(c.gh.pull_files(other["number"])) & set(files))
        if shared:
            out.append(f"#{other['number']} {other['title']}: {', '.join(shared)}")
    return out


def gather(c: Candidate, cfg: dict[str, Any], token: str, root: pathlib.Path) -> Context:
    gh, owner = c.gh, c.gh.owner
    pr = gh.pull(c.number)
    if pr["head"]["sha"] != c.sha:
        raise RuntimeError("the branch moved while this run was starting")
    base_sha = gh.compare(pr["base"]["sha"], c.sha)["merge_base_commit"]["sha"]
    checkout(root, gh.full, token, c.sha, base_sha)
    files, stat, diff, truncated = read_diff(root, base_sha, c.sha)
    ctx = Context(root=root, base_sha=base_sha, files=files, stat=stat, diff=diff, truncated=truncated,
                  checks=c.checks, mergeable=pr.get("mergeable"), overlaps=overlapping(c, files))

    # The rules come from the base commit, so a PR can't rewrite what it's judged by.
    try:
        ctx.rules = git(root, "show", f"{base_sha}:CLAUDE.md")
    except RuntimeError:
        ctx.rules = ""

    marker, signoff = cfg["spec_marker"], cfg["bot_signoff"]
    m = BUILD_BRANCH.match(pr["head"]["ref"]) or CLOSES.search(pr.get("body") or "")
    if m:
        n = int(m.group(1))
        ctx.issue = gh.issue(n)
        # Anyone can comment on an issue. Only an approver's words count as the spec or a reply to it.
        thread = [x for x in comments(gh, n) if x["user"]["login"] in cfg["approvers"]]
        spec = matching.latest_spec(thread, marker)
        ctx.spec = spec["body"] if spec else None
        ctx.replies = [x["body"] for x in (matching.human_after(thread, spec, signoff, marker) if spec else thread)
                       if x.get("body") and not matching.is_bot_comment(x, signoff, marker)]

    for x in comments(gh, c.number):
        if review_meta(x, owner):
            ctx.previous = x["body"]
        elif x["user"]["login"] == owner and FIX.match(x.get("body") or ""):
            ctx.corrections.append(x["body"])
        elif x.get("body"):
            ctx.pr_comments.append(f"{x['user']['login']}: {x['body'][:6000]}")
    return ctx


# ---------- turning an opinion into a decision ----------

def sensitive_files(cfg: dict[str, Any], files: list[str]) -> list[str]:
    rules = [*cfg["never_auto_build"], *(cfg.get("review_closely") or []), *SENSITIVE]
    return [f for f in files if is_secret(f) or _glob_hit(f, rules)]


def settle_verdict(review: dict, files: list[str]) -> str:
    """The model's verdict, held to its own findings. It can only get stricter here."""
    if any(f["severity"] == "blocking" for f in review["findings"]) or \
            any(s["status"] == "missing" for s in review["spec_coverage"]) or \
            any(x["status"] == "broken" for x in review["existing_features"]):
        return "changes"
    if review["verdict"] == "pass" and (review["spec_correction"].strip() or any(is_secret(f) for f in files) or
                                        any(s["status"] == "partial" for s in review["spec_coverage"]) or
                                        any(x["status"] == "at_risk" for x in review["existing_features"])):
        return "human"
    return review["verdict"]


def merge_blockers(c: Candidate, ctx: Context, review: dict, verdict: str, cfg: dict[str, Any]) -> list[str]:
    """Why this PR should not merge on the review alone. Empty means ready.

    Nothing merges on this yet. It is recorded on every review so the list can
    be checked against what Jason decides before a merge step trusts it.
    """
    out = []
    if verdict != "pass":
        out.append("the review did not pass")
    if c.pr["base"]["ref"] != c.base:
        out.append(f"it targets `{c.pr['base']['ref']}`")
    if ctx.spec is None:
        out.append("there is no approved spec to check it against")
    if ctx.mergeable is False:
        out.append("it has merge conflicts")
    elif ctx.mergeable is None:
        out.append("GitHub has not worked out whether it merges cleanly")
    if ctx.checks != "passed":
        out.append({"failed": "a check is failing", "pending": "checks are still running",
                    "none": "no automated checks ran on this commit"}.get(
                        ctx.checks, "check results could not be read"))
    hits = sensitive_files(cfg, ctx.files)
    if hits:
        more = f" and {len(hits) - 3} more" if len(hits) > 3 else ""
        out.append("it touches " + ", ".join(f"`{h}`" for h in hits[:3]) + more)
    if ctx.issue and "review-closely" in matching.label_names(ctx.issue):
        out.append("its spec is flagged `review-closely`")
    if ctx.truncated:
        out.append("the diff was too long to show the reviewer in full")
    if review["risk"] != "low":
        out.append(f"the reviewer rated it {review['risk']} risk")
    if any(s["status"] == "unverified" for s in review["spec_coverage"]):
        out.append("part of the spec can't be confirmed by reading code")
    if not review["existing_features"]:
        out.append("the reviewer didn't say which existing features it checked")
    elif any(x["status"] == "unverified" for x in review["existing_features"]):
        out.append("an existing feature needs a check by hand")
    return out
