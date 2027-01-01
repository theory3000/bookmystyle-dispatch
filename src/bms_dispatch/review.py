"""Review surface: a second agent reads each build PR before Jason does.

The last step of the loop: board, triage, approval, build, review. It never
merges, approves or edits code. It posts one comment per commit reviewed and
one label with the verdict.

Design choices, called out because they are load-bearing:

- **The reviewer holds no credentials and has no shell.** A PR's contents are
  written by another agent from text other people typed. Claude gets three
  read-only tools inside the checkout, and this module does every GitHub write.

- **It can read the other repo too.** A mobile PR is checked against the real
  `/api/v1` code on ai-booking's main, and an api PR against what the app reads.

- **One review per commit.** The marker on the comment records the commit, so
  an unchanged PR never costs a second model call. A push gets a new review.
  The `review:request` label asks for one by hand, on any open PR.

- **A comment and labels, not a GitHub review.** The bot posts with Jason's
  token, so a formal approval would read as Jason's approval and would count
  toward branch protection.

- **The write path is proven before the model runs.** The `review:running`
  label goes on first. If the token can't write, the run stops there instead
  of paying for a review it can't post, every half hour.

- **The merge rules are code.** See `pulls.merge_blockers`.
"""
from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import time
import urllib.parse
from typing import Any, Callable, Optional

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials, matching, pulls
from bms_dispatch.github import GithubClient
from bms_dispatch.pulls import Candidate, Context
from bms_dispatch.report import Report
from bms_dispatch.skills import read as read_skill

log = logging.getLogger("bms_dispatch.review")

WORK_DIR = pathlib.Path(os.environ.get("BMS_REVIEW_WORKDIR", "/tmp/bms-review"))
TOOL_CAP = 40_000
READ_LINES = 600

LABELS = {
    "review:pass": ("2F855A", "Agent review found nothing that blocks a merge"),
    "review:changes": ("B7791F", "Agent review found something to fix before merging"),
    "review:human": ("2B6CB0", "Agent review needs a person to decide"),
    pulls.RUNNING: ("CBD5E0", "Agent review in progress"),
    pulls.REQUEST: ("6B46C1", "Add this to ask for an agent review on any PR"),
}


# ---------- read-only tools ----------

def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


STR = {"type": "string"}
INT = {"type": "integer"}
REPO = {"type": "string", "description": "Leave out for the PR's own checkout. `api` or `mobile` reads the "
                                         "other repo at its main branch, for reference."}


def _enum(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


REVIEW_SCHEMA = _obj({
    "verdict": _enum("pass", "changes", "human"),
    "risk": _enum("low", "medium", "high"),
    "summary": STR,
    "findings": {"type": "array", "items": _obj({
        "severity": _enum("blocking", "should_fix", "minor"),
        "file": STR, "line": INT, "title": STR, "detail": STR},
        ["severity", "file", "title", "detail"])},
    "spec_coverage": {"type": "array", "items": _obj({
        "requirement": STR, "status": _enum("met", "partial", "missing", "unverified"),
        "evidence": STR}, ["requirement", "status", "evidence"])},
    "existing_features": {"type": "array", "items": _obj({
        "feature": STR, "status": _enum("intact", "broken", "at_risk", "unverified"),
        "evidence": STR}, ["feature", "status", "evidence"])},
    "check_by_hand": {"type": "array", "items": STR},
    "spec_correction": STR,
}, ["verdict", "risk", "summary", "findings", "spec_coverage", "existing_features", "check_by_hand",
    "spec_correction"])

TOOLS = [
    {"name": "read_file",
     "description": (f"Read a file from the PR's checkout with line numbers, {READ_LINES} lines at a time. "
                     "Set version to 'base' for the file as it was before this PR."),
     "input_schema": _obj({"path": STR, "start_line": INT, "version": _enum("head", "base"),
                           "repo": REPO}, ["path"])},
    {"name": "search",
     "description": ("Search the PR's checkout with a ripgrep regular expression. "
                     "Optionally limit it to one file or folder."),
     "input_schema": _obj({"pattern": STR, "path": STR, "repo": REPO}, ["pattern"])},
    {"name": "list_dir", "description": "List one folder in the PR's checkout. Use '.' for the root.",
     "input_schema": _obj({"path": STR, "repo": REPO}, ["path"])},
    {"name": "submit_review", "description": "Submit the finished review. Call it exactly once, at the end.",
     "input_schema": REVIEW_SCHEMA},
]


class ToolError(Exception):
    """Goes back to the model as an error result."""


def _inside(root: pathlib.Path, path: str) -> pathlib.Path:
    """Resolve a path the model gave, refusing anything outside the checkout or holding secrets."""
    root = root.resolve()
    full = (root / path).resolve()
    if not full.is_relative_to(root):
        raise ToolError("that path is outside the checkout")
    rel = full.relative_to(root)
    if ".git" in rel.parts or pulls.is_secret(str(rel)) or pulls.is_secret(path):
        raise ToolError("that file is off limits because it can hold credentials")
    return full


def _root(ctx: Context, repo: str) -> pathlib.Path:
    """The PR's checkout, or the other repo's. The PR's own key means the PR's checkout."""
    if not repo or repo == ctx.key:
        return ctx.root
    if repo not in ctx.others:
        raise ToolError(f"the {repo} repo isn't readable in this run")
    return ctx.others[repo]


def read_file(ctx: Context, path: str, start_line: int = 1, version: str = "head", repo: str = "") -> str:
    root = _root(ctx, repo)
    full = _inside(root, path)
    if version == "base":
        if root != ctx.root:
            raise ToolError("the other repo is already at its main branch; leave version out")
        rel = os.path.normpath(path)
        try:
            text = pulls.git(ctx.root, "show", f"{ctx.base_sha}:{rel}")
        except RuntimeError:
            raise ToolError("that file does not exist on the base commit") from None
    elif not full.is_file():
        raise ToolError("no such file")
    else:
        text = full.read_text(errors="replace")
    lines = text.splitlines()
    start = max(start_line, 1)
    part = lines[start - 1:start - 1 + READ_LINES]
    body = "\n".join(f"{n}\t{line[:2000]}" for n, line in enumerate(part, start))[:TOOL_CAP]
    return f"{path}, {len(lines)} lines in total\n{body}"


def search(ctx: Context, pattern: str, path: str = ".", repo: str = "") -> str:
    root = _root(ctx, repo)
    target = _inside(root, path).relative_to(root.resolve())
    cmd = ["rg", "--no-config", "--no-ignore", "--line-number", "--no-heading", "--with-filename", "--hidden",
           "--max-count", "40", "--max-columns", "300", "--sort", "path", "--glob-case-insensitive"]
    for g in (".git", *pulls.SECRET_GLOBS):
        cmd += ["--glob", f"!{g}"]
    p = subprocess.run([*cmd, "--regexp", pattern, "--", f"./{target}"], cwd=root, text=True,
                       errors="replace", capture_output=True, timeout=60, env=pulls.clean_env())
    if p.returncode > 1:
        raise ToolError(p.stderr.strip()[:500])
    if len(p.stdout) > TOOL_CAP:
        return p.stdout[:TOOL_CAP] + "\n[cut off, narrow the search]"
    return p.stdout or "no matches"


def list_dir(ctx: Context, path: str, repo: str = "") -> str:
    full = _inside(_root(ctx, repo), path)
    if not full.is_dir():
        raise ToolError("no such folder")
    return "\n".join(sorted(x.name + ("/" if x.is_dir() else "") for x in full.iterdir()
                            if x.name != ".git"))[:TOOL_CAP]


READERS = {"read_file": read_file, "search": search, "list_dir": list_dir}


def problems(value: Any, schema: dict, at: str = "input") -> list[str]:
    """Check a tool input against the small part of JSON Schema used above."""
    kind = {"object": dict, "array": list, "string": str, "integer": int}[schema["type"]]
    if not isinstance(value, kind) or isinstance(value, bool):
        return [f"{at} must be {schema['type']}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{at} must be one of {', '.join(schema['enum'])}"]
    if kind is list:
        return [e for i, x in enumerate(value) for e in problems(x, schema["items"], f"{at}[{i}]")]
    if kind is dict:
        out = [f"{at} is missing {k}" for k in schema["required"] if k not in value]
        out += [f"{at} has an unknown field {k}" for k in value if k not in schema["properties"]]
        return out + [e for k, x in value.items() if k in schema["properties"]
                      for e in problems(x, schema["properties"][k], f"{at}.{k}")]
    return []


# ---------- the agent ----------

def _section(title: str, body: Optional[str]) -> str:
    return f"\n\n===== {title} =====\n{(body or '').strip() or '(none)'}"


def brief(c: Candidate, ctx: Context) -> str:
    pr = c.pr
    issue = f"#{ctx.issue['number']} {ctx.issue['title']}\n\n{ctx.issue.get('body') or ''}" if ctx.issue else None
    diff = ctx.diff + ("\n[The diff was cut off here. Read the remaining changed files with your tools.]"
                       if ctx.truncated else "")
    return (
        f"Review pull request #{c.number} in {c.gh.full} (`{c.key}`), into `{pr['base']['ref']}`."
        + _section("REPO RULES (CLAUDE.md on the base branch)", ctx.rules)
        + _section("ISSUE", issue)
        + _section("APPROVED SPEC", ctx.spec or "(none found, so review against the issue and the PR description)")
        + _section("REPLIES AFTER THE SPEC", "\n\n---\n\n".join(ctx.replies))
        + _section("JASON'S /fix REQUESTS ON THIS PR, OLDEST FIRST", "\n\n---\n\n".join(ctx.corrections))
        + _section("PR TITLE AND DESCRIPTION", f"{pr['title']}\n\n{pr.get('body') or ''}")
        + _section("PR COMMENTS", "\n\n---\n\n".join(ctx.pr_comments[-10:]))
        + _section("PREVIOUS AGENT REVIEW OF AN EARLIER COMMIT", ctx.previous)
        + _section("AUTOMATED CHECKS ON THIS COMMIT", ctx.checks)
        + _section("OTHER REPO YOU CAN READ, AT ITS MAIN BRANCH", ", ".join(f"`{k}`" for k in ctx.others))
        + _section("OTHER OPEN PRS THAT CHANGE THE SAME FILES", "\n".join(ctx.overlaps))
        + _section("FILES CHANGED (lockfiles and files that can hold credentials are listed here only)", ctx.stat)
        + _section("DIFF", diff)
        + "\n\n===== END =====\nReview it now, then call submit_review."
    )


def ask(client: Any, c: Candidate, ctx: Context, rcfg: dict[str, Any]) -> Optional[dict]:
    """Run the reviewer. None means it stopped without a usable review."""
    messages: list[dict[str, Any]] = [{"role": "user", "content": brief(c, ctx)}]
    nudged = False
    for turn in range(rcfg["max_turns"]):
        r = client.beta.messages.create(
            model=rcfg["model"],
            max_tokens=16000,          # thinking counts toward this
            thinking={"type": "adaptive"},
            output_config={"effort": rcfg["effort"]},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            cache_control={"type": "ephemeral"},
            system=read_skill("review.SKILL.md"),
            tools=TOOLS,
            messages=messages,
        )
        log.info(json.dumps({
            "event": "agent_turn", "pr": c.name, "turn": turn, "model": r.model, "stop_reason": r.stop_reason,
            "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
            "cache_read_input_tokens": r.usage.cache_read_input_tokens,
            "cache_creation_input_tokens": r.usage.cache_creation_input_tokens}))
        messages.append({"role": "assistant", "content": r.content})

        if r.stop_reason == "end_turn" and not nudged:
            nudged = True
            messages.append({"role": "user", "content": "Call submit_review with your finished review."})
            continue
        if r.stop_reason != "tool_use":
            # A refusal or a cut-off turn can leave half a tool call behind. Run none of it.
            log.warning("%s: reviewer stopped early: %s", c.name, r.stop_reason)
            return None

        results = []
        for b in r.content:
            if b.type != "tool_use":
                continue
            schema = next((t["input_schema"] for t in TOOLS if t["name"] == b.name), None)
            wrong = problems(b.input, schema) if schema else [f"unknown tool {b.name}"]
            if b.name == "submit_review" and not wrong:
                return dict(b.input)
            text, failed = "; ".join(wrong), bool(wrong)
            if not wrong:
                log.info(json.dumps({"event": "tool_use", "pr": c.name, "tool": b.name, "input": str(b.input)[:300]}))
                try:
                    text = READERS[b.name](ctx, **b.input)
                except (ToolError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                    text, failed = str(e) or type(e).__name__, True
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": text or "(empty)",
                            "is_error": failed})
        if turn >= rcfg["max_turns"] - 4:
            results.append({"type": "text", "text": "You're nearly out of turns. Call submit_review now with what "
                                                    "you have, and use `human` if that isn't enough to judge."})
        messages.append({"role": "user", "content": results})
    log.warning("%s: hit max_turns=%d without a review", c.name, rcfg["max_turns"])
    return None


# ---------- the comment ----------

HEADLINE = {"pass": "✅ Agent review: passed", "changes": "🔧 Agent review: needs changes",
            "human": "👀 Agent review: needs your call"}
STATUS = {"met": "✅", "partial": "🟡", "missing": "❌", "unverified": "👀",
          "intact": "✅", "at_risk": "🟡", "broken": "❌"}
FEATURE_ORDER = ("broken", "at_risk", "unverified", "intact")


def tidy(text: str) -> str:
    """House style, and no accidental pings: GitHub notifies whoever an @name in a comment belongs to."""
    text = re.sub(r"(?<=\d)\s*[\u2013\u2014]\s*(?=\d)", "-", text)
    text = re.sub(r"\s*[\u2013\u2014]\s*", ", ", text)
    text = text.replace("<!--", "&lt;!--")
    return re.sub(r"(?<![\w`/.])@(?=\w)", "@\u200b", text).strip()


def _where(c: Candidate, f: dict) -> str:
    if not f["file"].strip():
        return ""
    line = f.get("line") or 0
    label = f["file"] + (f":{line}" if line > 0 else "")
    url = (f"https://github.com/{c.gh.full}/blob/{c.sha}/{urllib.parse.quote(f['file'])}"
           + (f"#L{line}" if line > 0 else ""))
    return f" ([`{label}`]({url}))"


def marker(sha: str, verdict: str, merge_ready: bool) -> str:
    return "<!-- bms-review " + json.dumps(
        {"sha": sha, "verdict": verdict, "merge_ready": merge_ready}, separators=(",", ":")) + " -->"


def comment(c: Candidate, review: dict, verdict: str, blockers: list[str]) -> str:
    out = [marker(c.sha, verdict, not blockers), f"## {HEADLINE[verdict]}", "", tidy(review["summary"]), ""]
    out.append("**Ready to merge on this review alone:** " +
               ("yes." if not blockers else "no, because " + "; ".join(blockers) + "."))
    for severity, title in (("blocking", "Fix before merging"), ("should_fix", "Worth fixing"),
                            ("minor", "Minor")):
        rows = [f for f in review["findings"] if f["severity"] == severity]
        if rows:
            out += ["", f"### {title}"]
            out += [f"{n}. **{tidy(f['title'])}**{_where(c, f)}<br>{tidy(f['detail'])}"
                    for n, f in enumerate(rows, 1)]
    features = sorted(review["existing_features"], key=lambda x: FEATURE_ORDER.index(x["status"]))
    if features:
        out += ["", "### Effect on existing features"]
        out += [f"- {STATUS[x['status']]} **{tidy(x['feature'])}** {tidy(x['evidence'])}" for x in features]
    if review["check_by_hand"]:
        out += ["", "### Check by hand"] + [f"- [ ] {tidy(x)}" for x in review["check_by_hand"]]
    if review["spec_coverage"]:
        cover = review["spec_coverage"]
        met = sum(s["status"] == "met" for s in cover)
        out += ["", f"<details><summary>Spec coverage: {met} of {len(cover)} confirmed in the code</summary>", ""]
        out += [f"- {STATUS[s['status']]} **{tidy(s['requirement'])}** {tidy(s['evidence'])}" for s in cover]
        out += ["", "</details>"]
    out += send_back(review, verdict)
    out += ["", "---", f"<sub>BookMyStyleBot review of `{c.sha[:7]}`, {review['risk']} risk. It read the code and "
                       f"didn't run it. A new push gets a new review, or add `{pulls.REQUEST}` to ask for one.</sub>"]
    return "\n".join(out)


def send_back(review: dict, verdict: str) -> list[str]:
    """What to type to hand the PR back to the engineering agent."""
    fix = tidy(review["spec_correction"]).replace("```", "")
    if fix:
        return ["", "### Send it back", "The approved spec is part of the problem. If you agree, post this as a comment, "
                "edited however you like. It overrules the spec:", "", "```", f"/fix {fix}", "```"]
    if verdict == "pass":
        return []
    return ["", "### Send it back", "Comment `/fix` to have the engineering agent fix what's listed above, on this "
            "branch. Anything you write after it is an instruction, like `/fix skip number 2`."]


def unfinished(c: Candidate) -> str:
    return "\n".join([
        marker(c.sha, "human", False), "## 👀 Agent review: didn't finish", "",
        "The reviewer stopped before it reached a verdict, so nothing here has been checked. "
        f"Review this one yourself, or add the `{pulls.REQUEST}` label to try again.",
        "", "---", f"<sub>BookMyStyleBot review of `{c.sha[:7]}`</sub>"])


# ---------- GitHub writes ----------

def must(result: tuple[int, Any], what: str) -> None:
    """Raise unless a write worked. Removing a label that isn't there counts as working."""
    status, body = result
    if status in (200, 201, 204) or (status == 404 and what.startswith("remove ")):
        return
    hint = " (bms-github-token needs Pull requests: Read and write)" if status == 403 else ""
    raise RuntimeError(f"{what} returned {status}{hint}: {str(body)[:200]}")


def ensure_labels(c: Candidate) -> None:
    have = {x["name"] for x in c.gh.labels()}
    for name, (color, description) in LABELS.items():
        if name not in have:
            must(c.gh.create_label(name, color, description), f"create label {name}")


def add_label(c: Candidate, name: str) -> None:
    must(c.gh.add_labels(c.number, [name]), f"label {c.name} {name}")


def drop_label(c: Candidate, name: str) -> None:
    must(c.gh.remove_label(c.number, name), f"remove {name} from {c.name}")


def publish(c: Candidate, body: str, verdict: str) -> None:
    try:
        must(c.gh.comment(c.number, body), f"comment on {c.name}")
    except Exception:
        log.error("could not post the review of %s, so here it is: %s", c.name, json.dumps(body))
        raise
    want = pulls.VERDICT_LABELS[verdict]
    for name in sorted({*pulls.VERDICT_LABELS.values(), pulls.REQUEST} - {want}):
        if name in matching.label_names(c.pr):
            drop_label(c, name)
    add_label(c, want)


# ---------- the run ----------

def fetch_others(clients: dict[str, GithubClient], cfg: dict[str, Any], token: str,
                 key: str, cache: dict[str, Optional[pathlib.Path]]) -> dict[str, pathlib.Path]:
    """The other repo's main branch, fetched once a run. One that can't be read is left out."""
    for k, gh in clients.items():
        if k == key or k in cache:
            continue
        root = WORK_DIR / f"ref-{k}"
        shutil.rmtree(root, ignore_errors=True)
        try:
            pulls.checkout(root, gh.full, token, gh.branch_sha(cfgmod.repo(cfg, k)["base_branch"]))
            cache[k] = root
        except Exception as e:  # noqa: BLE001 - reference only, the review still runs without it
            log.warning("reference checkout of %s failed: %s", k, e)
            cache[k] = None
    return {k: r for k, r in cache.items() if r and k != key}


def review_one(client: Any, token: str, c: Candidate, cfg: dict[str, Any],
               others: Callable[[], dict[str, pathlib.Path]] = dict) -> Optional[dict]:
    """Review one PR and post it. None when the PR moved on while we were reading."""
    ensure_labels(c)
    add_label(c, pulls.RUNNING)
    root = WORK_DIR / f"{c.key}-{c.number}"
    try:
        shutil.rmtree(root, ignore_errors=True)
        ctx = pulls.gather(c, cfg, token, root)
        ctx.key, ctx.others = c.key, others()
        review = ask(client, c, ctx, cfg["review"])
        now = c.gh.pull(c.number)
        if now["state"] != "open" or now["head"]["sha"] != c.sha:
            log.info("%s changed during the review, leaving it for the next run", c.name)
            return None
        c.pr = now
        ctx.mergeable = now.get("mergeable")  # GitHub works this out lazily, after the first read
        if review is None:
            publish(c, unfinished(c), "human")
            return {"pr": c, "verdict": "human", "ready": False,
                    "summary": "The reviewer didn't finish, so this one is unreviewed."}
        verdict = pulls.settle_verdict(review, ctx.files)
        blockers = pulls.merge_blockers(c, ctx, review, verdict, cfg)
        publish(c, comment(c, review, verdict, blockers), verdict)
        return {"pr": c, "verdict": verdict, "ready": not blockers, "summary": tidy(review["summary"])}
    finally:
        shutil.rmtree(root, ignore_errors=True)
        try:
            drop_label(c, pulls.RUNNING)
        except Exception as e:  # noqa: BLE001 - never hide the real error
            log.warning("could not remove %s from %s: %s", pulls.RUNNING, c.name, e)


def run(*, dry_run: bool = False) -> dict[str, Any]:
    """One review pass. A dry run lists what it would review and never calls Claude."""
    started = time.monotonic()
    cfg = cfgmod.load()
    token = credentials.github_token()
    rep = Report("review", cfg["timezone"])
    clients = {k: GithubClient(token, cfg["repo_owner"], cfgmod.repo(cfg, k)["name"], dry_run=dry_run)
               for k in cfgmod.repo_keys(cfg)}
    found, errors = pulls.find(clients, cfg)
    todo = found[:cfg["review"]["per_run"]]
    log.info("waiting for review: %s", ", ".join(c.name for c in found) or "none")
    for e in errors:
        rep.add("errors", "Couldn't read pull requests", e)

    done: list[dict] = []
    if todo and not dry_run:
        from anthropic import Anthropic
        client = Anthropic(api_key=credentials.anthropic_key())
        cache: dict[str, Optional[pathlib.Path]] = {}
        for c in todo:
            if time.monotonic() - started > cfg["review"]["start_by_seconds"]:
                log.info("out of time, leaving %s for the next run", c.name)
                break
            try:
                result = review_one(client, token, c, cfg,
                                    lambda key=c.key: fetch_others(clients, cfg, token, key, cache))
            except Exception as e:  # noqa: BLE001 - one bad PR doesn't stop the rest
                log.exception("review of %s failed", c.name)
                errors.append(f"{c.name}: {e}")
                rep.add("errors", c.title, f"review failed: {e}", c.pr["html_url"])
                continue
            if result:
                done.append(result)
                ready = " Ready to merge on the review alone." if result["ready"] else ""
                rep.add(f"review_{result['verdict']}", c.title, result["summary"] + ready, c.pr["html_url"])

    rep.send(dry_run=dry_run)
    return {"ok": not errors, "dry_run": dry_run, "waiting": [c.name for c in found],
            "reviewed": [{"pr": d["pr"].name, "verdict": d["verdict"], "merge_ready": d["ready"]} for d in done],
            "errors": errors}
