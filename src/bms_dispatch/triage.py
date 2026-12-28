"""Triage surface: draft or revise a spec for each issue that needs one.

The split of work is deliberate:

- **Python decides and writes.** Candidate selection, the anti-loop guard,
  posting the comment, the labels and the Trello card are deterministic code
  here. The rules that set `do-not-auto-build` are enforced here too, after
  the model answers, so a model mistake can only make a ticket more cautious.
- **Claude reads and drafts.** It gets three read-only tools confined to a
  shallow clone of the base branch (`list_files`, `read_file`, `search`) and
  one way out, `submit_spec`. It holds no token and can't reach GitHub,
  Trello or the network. There is no bash tool: the job's service account can
  read Secret Manager, and a shell could ask the metadata server for its token.

Candidates, in priority order, at most `limits.triage_per_run`:
1. fresh issues that came from a Trello card,
2. issues at `spec:revise` (a thumbs down),
3. issues at `spec:proposed` whose newest comment is a human's (a reply),
4. other fresh issues.
A spec is never posted while the newest comment is already a spec.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import time
from typing import Any, Optional

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials, matching
from bms_dispatch.config import STATE_LABELS
from bms_dispatch.github import GithubClient
from bms_dispatch.report import Report
from bms_dispatch.skills import read as read_skill
from bms_dispatch.trello import TrelloClient

log = logging.getLogger("bms_dispatch.triage")

WORK_DIR = pathlib.Path(os.environ.get("BMS_TRIAGE_WORKDIR", "/tmp/bms-triage"))
MAX_TOOL_CHARS = 40_000
SKIP_DIRS = {".git", "node_modules", "tmp", "log", "vendor", "coverage", "Pods", "build", "public/assets"}

BUSY = {"spec:approved", "in-progress", "needs-review", "deployed"}


# ---------- candidate selection (pure) ----------

def classify_issue(issue: dict, comments: list[dict], cfg: dict[str, Any]) -> Optional[str]:
    """'fresh', 'revise', 'reply' or None (skip)."""
    names = matching.label_names(issue)
    marker, signoff = cfg["spec_marker"], cfg["bot_signoff"]
    if names & BUSY:
        return None
    latest = matching.latest_comment(comments)
    latest_is_spec = bool(latest and matching.is_spec_comment(latest, marker))
    if "spec:revise" in names:
        # A thumbs down sends it back even with no reply. One spec per thumbs
        # down: once revised, approval swaps the label back to spec:proposed.
        return "revise"
    if "spec:proposed" in names:
        if latest and not matching.is_bot_comment(latest, signoff, marker):
            return "reply"
        return None
    if names & set(STATE_LABELS):
        return None
    if latest_is_spec:
        return None  # labels were stripped by hand; don't respec on top of a spec
    return "fresh"


def priority(mode: str, issue: dict) -> int:
    from_card = bool(matching.TRELLO_MARKER.search(issue.get("body") or ""))
    if mode == "fresh" and from_card:
        return 0
    return {"revise": 1, "reply": 2, "fresh": 3}[mode]


# ---------- rules the dispatcher enforces after the model ----------

def _glob_hit(path: str, patterns: list[str]) -> bool:
    for p in patterns:
        if p.endswith("/") and path.startswith(p):
            return True
        if fnmatch.fnmatch(path, p) or fnmatch.fnmatch(pathlib.PurePosixPath(path).name, p):
            return True
    return False


def enforce_rules(spec: dict[str, Any], cfg: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Return the spec with flags the rules require, plus one reason per added flag.

    Two strengths. `do-not-auto-build` is a hard stop, kept for what a branch
    build can hurt before anyone reviews it (secrets, CI, dependency installs,
    deploy config, the schema) and for tickets still waiting on a person or
    another ticket. `review-closely` builds anyway: the PR is the gate, and the
    flag tells the reviewer where to look.
    """
    flags = set(spec["flags"])
    reasons: list[str] = []

    review: list[str] = []

    def need(flag: str, why: str) -> None:
        if flag == "review-closely":
            review.append(why)
        if flag not in flags:
            flags.add(flag)
            reasons.append(why)

    module = spec["module"]
    allow = cfg["modules"][module]["allow"]
    # removeprefix, not lstrip: lstrip("./") eats the dot off .github/ and .env.
    files = [f.strip().removeprefix("./") for f in spec.get("files") or []]

    repo_key = cfg["modules"][module]["repo"]

    if spec["tier"] == "tier:deep":
        need("review-closely", "sized deep")
    # BookMyStyle rules. There is no staging: bin/deploy migrates production Neon.
    if any(f.startswith("db/migrate/") or f in ("db/schema.rb", "db/structure.sql") for f in files):
        need("migration", "touches the schema")
    if "migration" in flags:
        need("do-not-auto-build", "migrations are human-led (no staging, bin/deploy migrates production)")
    if "api-contract" in flags and repo_key != "api":
        need("needs-api", "changes the /api/v1 contract")
    if "needs-api" in flags:
        need("do-not-auto-build", "the api ticket ships and serves first")
    if "needs-ryan" in flags:
        need("do-not-auto-build", "needs Ryan's call on the stylist workflow")
    if "native" in flags or any(f.startswith(("ios/", "android/")) for f in files):
        need("native", "touches the native projects")
        need("do-not-auto-build", "native changes are built and checked on a Mac")
    if "needs-design-doc" in flags:
        need("do-not-auto-build", "the design doc changes first")
    if cfg["modules"][module]["build_label"] is None:
        need("do-not-auto-build", f"{module} has no build workflow")
    if cfg["types"].get(spec["type"], {}).get("human_led"):
        need("do-not-auto-build", f"{spec['type']} is always human-led")
    blocked = [f for f in files if _glob_hit(f, cfg["never_auto_build"])]
    if blocked:
        need("do-not-auto-build", "touches never-auto-build paths: " + ", ".join(blocked[:4]))
    sensitive = [f for f in files if f not in blocked and _glob_hit(f, cfg.get("review_closely") or [])]
    if sensitive:
        need("review-closely", "touches " + ", ".join(sensitive[:4]))
    outside = [f for f in files if f not in blocked and allow and not any(f.startswith(a) for a in allow)]
    if outside:
        need("review-closely", f"changes files outside {module}'s usual paths: " + ", ".join(outside[:4]))
    spec["flags"] = sorted(flags)
    spec["review_reasons"] = review
    return spec, reasons


# ---------- read-only tools ----------

def _safe(root: pathlib.Path, rel: str) -> pathlib.Path:
    p = (root / (rel or ".").lstrip("/")).resolve()
    if p != root and root not in p.parents:
        raise ValueError("path is outside the clone")
    return p


def tool_list_files(root: pathlib.Path, path: str = ".", depth: int = 2) -> str:
    base = _safe(root, path)
    if not base.exists():
        return f"{path}: does not exist on the base branch"
    out: list[str] = []
    depth = max(1, min(int(depth or 2), 6))
    for dirpath, dirnames, filenames in os.walk(base):
        rel = pathlib.Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        level = len(pathlib.Path(dirpath).relative_to(base).parts)
        if level >= depth:
            dirnames[:] = []
        for d in dirnames:
            out.append(f"{rel / d}/")
        for f in sorted(filenames):
            out.append(str(rel / f))
        if len(out) > 800:
            out.append("... (truncated; list a narrower path)")
            break
    return "\n".join(out) or "(empty)"


def tool_read_file(root: pathlib.Path, path: str, start: int = 1, end: int = 0) -> str:
    p = _safe(root, path)
    if not p.is_file():
        return f"{path}: not a file on the base branch"
    data = p.read_bytes()
    if b"\0" in data[:4096]:
        return f"{path}: binary file, {len(data)} bytes"
    lines = data.decode("utf-8", "replace").splitlines()
    start = max(1, int(start or 1))
    end = int(end or 0) or len(lines)
    body = "\n".join(f"{i}\t{l}" for i, l in enumerate(lines[start - 1:end], start))
    return body[:MAX_TOOL_CHARS] + (f"\n... (cut at {MAX_TOOL_CHARS} chars; read a line range)"
                                    if len(body) > MAX_TOOL_CHARS else "")


def tool_search(root: pathlib.Path, pattern: str, path: str = ".", glob: str = "") -> str:
    base = _safe(root, path)
    cmd = ["rg", "-n", "--max-count", "20", "--max-columns", "300"]
    for d in SKIP_DIRS:
        cmd += ["-g", f"!{d}/"]
    if glob:
        cmd += ["-g", glob]
    cmd += ["-e", pattern, str(base)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        return "search unavailable: ripgrep is not installed"
    except subprocess.TimeoutExpired:
        return "search timed out; narrow the path or pattern"
    out = p.stdout.replace(str(root) + "/", "")
    if p.returncode == 1:
        return "no matches"
    if p.returncode > 1:
        return f"search error: {p.stderr[:300]}"
    return out[:MAX_TOOL_CHARS]


def tool_specs(cfg: dict[str, Any], key: str) -> list[dict[str, Any]]:
    s = {"type": "string"}
    modules = sorted(cfgmod.modules_for(cfg, key))
    # Every repo the dispatcher knows is readable, so a mobile ticket can read the
    # API's docs and code and an api ticket can read the app. `repo` defaults to
    # the issue's own repo.
    repo = {"type": "string", "enum": sorted(cfgmod.repo_keys(cfg)),
            "description": f"Which repo's clone to read. Defaults to `{key}`, the issue's repo."}
    return [
        {"name": "list_files", "description": "List files and folders under a path in a clone, to a depth (default 2, max 6).",
         "input_schema": {"type": "object", "additionalProperties": False, "required": ["path"],
                          "properties": {"path": s, "depth": {"type": "integer"}, "repo": repo}}},
        {"name": "read_file", "description": "Read a text file from a clone with line numbers. Optional start and end lines.",
         "input_schema": {"type": "object", "additionalProperties": False, "required": ["path"],
                          "properties": {"path": s, "start": {"type": "integer"}, "end": {"type": "integer"},
                                         "repo": repo}}},
        {"name": "search", "description": "Search a clone for a regular expression (ripgrep). Optional path and file glob.",
         "input_schema": {"type": "object", "additionalProperties": False, "required": ["pattern"],
                          "properties": {"pattern": s, "path": s, "glob": s, "repo": repo}}},
        {"name": "submit_spec",
         "description": "Hand the finished spec to the dispatcher. Call once, when the spec is ready.",
         "strict": True,
         "input_schema": {
             "type": "object", "additionalProperties": False,
             "required": ["summary", "type", "module", "tier", "flags", "files",
                          "spec_markdown", "what_changed"],
             "properties": {
                 "summary": {"type": "string", "description": "One sentence for the Trello card."},
                 "type": {"type": "string", "enum": sorted(cfg["types"])},
                 "module": {"type": "string", "enum": modules},
                 "tier": {"type": "string", "enum": sorted(cfg["tiers"])},
                 "flags": {"type": "array", "items": {"type": "string", "enum": cfg["flags"]}},
                 "files": {"type": "array", "items": {"type": "string"},
                           "description": "Every repo path the build will change or create, relative "
                                          "to the root. Leave out files it only reads."},
                 "spec_markdown": {"type": "string",
                                   "description": "The spec sections, starting at Goal. No heading line, no sign-off."},
                 "what_changed": {"type": "string",
                                  "description": "Revisions: 1 to 3 Markdown bullets. Fresh specs: empty string."},
             }}},
    ]


def validate_spec(args: dict[str, Any], cfg: dict[str, Any], mode: str, key: str) -> Optional[str]:
    if args.get("type") not in cfg["types"]:
        return f"type must be one of {sorted(cfg['types'])}"
    modules = cfgmod.modules_for(cfg, key)
    if args.get("module") not in modules:
        return f"module must be one of {sorted(modules)} for the {key} repo"
    if args.get("tier") not in cfg["tiers"]:
        return f"tier must be one of {sorted(cfg['tiers'])}"
    bad = [f for f in args.get("flags") or [] if f not in cfg["flags"]]
    if bad:
        return f"unknown flags {bad}"
    body = (args.get("spec_markdown") or "").strip()
    if len(body) < 200 or "Acceptance" not in body:
        return "spec_markdown is too thin: it needs every section, including Acceptance checks"
    if mode != "fresh" and not (args.get("what_changed") or "").strip():
        return "this is a revision: what_changed must answer the newest human comments"
    if "\u2014" in body or "\u2013" in body:
        return "rewrite without em or en dashes"
    return None


# ---------- the model loop ----------

def _issue_message(issue: dict, comments: list[dict], mode: str, cfg: dict[str, Any]) -> str:
    marker, signoff = cfg["spec_marker"], cfg["bot_signoff"]
    lines = [f"Mode: {'fresh spec' if mode == 'fresh' else 'revision'}"
             + {"revise": " (the approver gave the latest spec a thumbs down)",
                "reply": " (a human replied after the latest spec)"}.get(mode, ""),
             f"Issue #{issue['number']}: {issue['title']}",
             f"Labels: {', '.join(sorted(matching.label_names(issue))) or '(none)'}",
             "", "Body:", issue.get("body") or "(empty)", "", "Comments, oldest first:"]
    if not comments:
        lines.append("(none)")
    for c in sorted(comments, key=lambda c: c["created_at"]):
        kind = "SPEC (yours)" if matching.is_spec_comment(c, marker) else (
            "bot" if signoff in (c.get("body") or "") else "HUMAN")
        lines += [f"--- {kind} at {c['created_at']}", c.get("body") or ""]
    return "\n".join(lines)


def _system_prompt(cfg: dict[str, Any], key: str) -> str:
    rules = {k: cfg.get(k) for k in ("types", "tiers", "flags", "never_auto_build", "review_closely", "contracts")}
    rules["modules"] = cfgmod.modules_for(cfg, key)
    repo = cfgmod.repo(cfg, key)
    return (read_skill("triage.SKILL.md")
            + f"\n\n## This run\n\nThe issue is in the `{key}` repo, "
              f"`{cfg['repo_owner']}/{repo['name']}`. The clone is its `{repo['base_branch']}` branch.\n"
            + "".join(f"\nAlso readable, with `repo: \"{k}\"`: `{cfg['repo_owner']}/{cfgmod.repo(cfg, k)['name']}` "
                      f"at `{cfgmod.repo(cfg, k)['base_branch']}`. Reference only: the build can't see it.\n"
                      for k in cfgmod.repo_keys(cfg) if k != key)
            + "\n## Dispatcher config\n\n```json\n" + json.dumps(rules, indent=2) + "\n```\n")


def draft_spec(client: Any, issue: dict, comments: list[dict], mode: str,
               cfg: dict[str, Any], root: "pathlib.Path | dict[str, pathlib.Path]",
               key: str) -> tuple[Optional[dict], str]:
    """Run the read-only loop for one issue. Returns (spec, note).

    `root` is the issue's clone, or a dict of clones by repo key so the model can
    read the other repo too. The issue's own repo is the default."""
    roots = root if isinstance(root, dict) else {key: root}
    tcfg = cfg["triage"]
    tools = tool_specs(cfg, key)
    system = [{"type": "text", "text": _system_prompt(cfg, key), "cache_control": {"type": "ephemeral"}}]
    messages: list[dict[str, Any]] = [{"role": "user", "content": _issue_message(issue, comments, mode, cfg)}]
    nudged = False

    for turn in range(int(tcfg.get("max_turns", 40))):
        resp = client.beta.messages.create(
            model=tcfg["model"],
            max_tokens=16000,
            thinking={"type": "adaptive"},
            output_config={"effort": tcfg.get("effort", "medium")},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            # Every turn resends the whole history. Without this, only the system
            # prompt is cached and each turn pays full price for every file read
            # so far. The marker on `system` stays: it's shared across issues.
            cache_control={"type": "ephemeral"},
            system=system,
            tools=tools,
            messages=messages,
        )
        u = resp.usage
        log.info(json.dumps({"event": "turn", "issue": issue["number"], "turn": turn,
                             "stop": resp.stop_reason, "model": resp.model,
                             "in": u.input_tokens, "out": u.output_tokens,
                             "cache_read": getattr(u, "cache_read_input_tokens", 0),
                             "cache_write": getattr(u, "cache_creation_input_tokens", 0)}))
        if resp.stop_reason == "refusal":
            return None, "the model declined this issue"
        if resp.stop_reason == "max_tokens":
            return None, "the model ran out of output room"

        # Append the whole content, thinking blocks included, unchanged.
        messages.append({"role": "assistant", "content": resp.content})
        uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        if not uses:
            if nudged:
                return None, "the model stopped without submitting a spec"
            nudged = True
            messages.append({"role": "user", "content": "Call submit_spec with the finished spec."})
            continue

        results, done = [], None
        for b in uses:
            args = b.input if isinstance(b.input, dict) else {}
            try:
                if b.name == "submit_spec":
                    err = validate_spec(args, cfg, mode, key)
                    if err:
                        results.append({"type": "tool_result", "tool_use_id": b.id,
                                        "content": err, "is_error": True})
                    else:
                        done = args
                        results.append({"type": "tool_result", "tool_use_id": b.id, "content": "received"})
                    continue
                which = args.get("repo") or key
                if b.name in ("list_files", "read_file", "search") and which not in roots:
                    raise ValueError(f"repo must be one of {sorted(roots)}")
                if b.name == "list_files":
                    out = tool_list_files(roots[which], args.get("path", "."), args.get("depth", 2))
                elif b.name == "read_file":
                    out = tool_read_file(roots[which], args["path"], args.get("start", 1), args.get("end", 0))
                elif b.name == "search":
                    out = tool_search(roots[which], args["pattern"], args.get("path", "."), args.get("glob", ""))
                else:
                    out = f"unknown tool {b.name}"
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
            except (KeyError, ValueError, OSError) as e:
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": f"{type(e).__name__}: {e}", "is_error": True})
        messages.append({"role": "user", "content": results})
        if done:
            return done, f"{turn + 1} turns"
    return None, "hit the turn cap without a spec"


# ---------- composing and applying ----------

def compose_comment(spec: dict[str, Any], mode: str, reasons: list[str], cfg: dict[str, Any]) -> str:
    head = cfg["spec_marker"] + (" (revised)" if mode != "fresh" else "")
    parts = [head, ""]
    if mode != "fresh":
        parts += ["**What changed**", "", spec["what_changed"].strip(), ""]
    parts += [spec["spec_markdown"].strip(), ""]
    review = spec.get("review_reasons") or []
    pills = [spec["type"], spec["module"], spec["tier"], *spec["flags"]]
    parts.append("**Classification:** " + " · ".join(f"`{p}`" for p in pills))
    if "do-not-auto-build" in spec["flags"]:
        why = "; ".join(r for r in reasons if r not in review) or "see the spec"
        parts += ["", f"**Human-led.** This ticket won't auto-build ({why})."]
    elif "review-closely" in spec["flags"]:
        why = "; ".join(review) or "see the spec"
        parts += ["", f"**Review closely.** It builds, and the PR will say so ({why})."]
    parts += ["", "---",
              f"_👍 this comment to approve and build · 👎 to send it back · reply to change it · "
              f"{cfg['bot_signoff']} triage_"]
    return "\n".join(parts)


def sync_labels(gh: GithubClient, issue: dict, spec: dict[str, Any], mode: str) -> None:
    n = issue["number"]
    have = matching.label_names(issue)
    want = {"spec:proposed", spec["type"], spec["module"], spec["tier"], *spec["flags"]}
    # Classification labels follow the latest spec. Flags are add-only: a
    # person may have set do-not-auto-build, and only a person removes it.
    for prefix in ("type:", "module:", "tier:"):
        for old in matching.labels_of_kind(have, prefix) - want:
            gh.remove_label(n, old)
    if mode == "revise":
        gh.remove_label(n, "spec:revise")
    gh.add_labels(n, sorted(want - have))


def mirror_card(tr: TrelloClient, cards: list[dict], issue: dict, spec: dict[str, Any],
                comment_url: str, cfg: dict[str, Any], mode: str, key: str) -> str:
    board = cfg["board"]
    n = issue["number"]
    planning = board["lists"]["planning"]
    type_id = (board.get("type_labels") or {}).get(spec["type"])
    human = "do-not-auto-build" in spec["flags"]
    card = matching.card_for_issue(cards, key, n, prefer_list=planning)
    if card is None:
        labels = [l for l in [board["labels"].get("loop")] if l] + ([type_id] if type_id else []) + (
            [board["labels"]["human_led"]] if human and board["labels"].get("human_led") else [])
        members = [board["approver_member_id"]] if board.get("approver_member_id") else []
        s, b = tr.create_card(list_id=planning, name=f"{key}#{n} {issue['title']}",
                              desc=f"**GitHub:** {issue['html_url']}\n\n**Summary:** {spec['summary']}\n\n"
                                   f"_{cfg['bot_signoff']} triage_",
                              label_ids=labels, member_ids=members)
        if isinstance(b, dict) and b.get("id"):
            cards.append(b)
        return "card created in Planning"
    # On Deck is a person's call that a card is next up, so a new or revised
    # spec leaves it there. From anywhere else the card goes back to Planning.
    if card.get("idList") not in (planning, board["lists"].get("on_deck")):
        tr.move_card(card["id"], planning)
    for lid in [board["labels"].get("loop"), type_id] + ([board["labels"].get("human_led")] if human else []):
        if lid and lid not in (card.get("idLabels") or []):
            tr.add_label(card["id"], lid)
    verb = "Revised spec" if mode != "fresh" else "Spec"
    tr.comment(card["id"], f"{verb} posted: {comment_url} . {spec['summary']} {cfg['bot_signoff']} triage")
    return "card updated"


def heal_board(tr: TrelloClient, cards: list[dict], issues: list[dict], touched: set[int],
               cfg: dict[str, Any], rep: Report, key: str) -> int:
    board = cfg["board"]
    made = 0
    for issue in issues:
        n = issue["number"]
        if n in touched or not matching.is_loop_issue(issue):
            continue
        if matching.cards_for_issue(cards, key, n):
            continue
        names = matching.label_names(issue)
        lane = board["lists"][matching.lane_for(names)]
        type_ids = [board["type_labels"][t] for t in matching.labels_of_kind(names, "type:")
                    if t in (board.get("type_labels") or {})]
        s, b = tr.create_card(list_id=lane, name=f"{key}#{n} {issue['title']}",
                              desc=f"**GitHub:** {issue['html_url']}\n\n_Restored by the "
                                   f"{cfg['bot_signoff']} triage heal sweep_",
                              label_ids=[l for l in [board["labels"].get("loop")] if l] + type_ids,
                              member_ids=[board["approver_member_id"]] if board.get("approver_member_id") else [])
        if isinstance(b, dict) and b.get("id"):
            cards.append(b)
        rep.add("specs", f"{key}#{n} {issue['title']}", "card was missing; restored", issue["html_url"])
        made += 1
    return made


def clone(token: str, owner: str, name: str, branch: str, key: str = "repo") -> pathlib.Path:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    root = WORK_DIR / key
    if root.exists():
        shutil.rmtree(root)
    url = f"https://x-access-token:{token}@github.com/{owner}/{name}.git"
    p = subprocess.run(["git", "clone", "--depth", "1", "--branch", branch, "--quiet", url, str(root)],
                       capture_output=True, text=True, timeout=600,
                       env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0"})
    if p.returncode != 0:
        raise RuntimeError("clone failed: " + re.sub(r"x-access-token:[^@]+@", "", p.stderr)[:300])
    # Leave no token on disk for the model's tools to find.
    subprocess.run(["git", "-C", str(root), "remote", "set-url", "origin",
                    f"https://github.com/{owner}/{name}.git"], check=True)
    return root.resolve()


def run(*, dry_run: bool = False) -> dict[str, Any]:
    cfg = cfgmod.load()
    token = credentials.github_token()
    tr_secret = credentials.load_trello()
    tr = TrelloClient(tr_secret["key"], tr_secret["token"], dry_run=dry_run)
    rep = Report("triage", cfg["timezone"])

    clients: dict[str, GithubClient] = {}
    open_by_repo: dict[str, list[dict]] = {}
    picked: list[tuple[int, str, str, str, dict, list[dict]]] = []
    for key in cfgmod.repo_keys(cfg):
        gh = clients[key] = GithubClient(token, cfg["repo_owner"], cfgmod.repo(cfg, key)["name"],
                                         dry_run=dry_run)
        issues = open_by_repo[key] = gh.open_issues()
        for issue in issues:
            comments = gh.comments(issue["number"]) if issue.get("comments") else []
            mode = classify_issue(issue, comments, cfg)
            if mode:
                picked.append((priority(mode, issue), issue.get("updated_at") or "", key, mode, issue, comments))
    # One cap across both repos, so a busy api backlog can't starve mobile forever:
    # priority first, then oldest update.
    picked.sort(key=lambda t: (t[0], t[1]))
    cap = cfg["limits"]["triage_per_run"]
    log.info("candidates %d across %s, taking %d", len(picked), ", ".join(clients), min(cap, len(picked)))

    cards = tr.board_cards(cfg["board"]["id"])
    touched: dict[str, set[int]] = {k: set() for k in clients}
    results = []
    roots: dict[str, pathlib.Path] = {}
    clone_failed: set[str] = set()

    if picked:
        from anthropic import Anthropic
        client = Anthropic(api_key=credentials.anthropic_key())
        # The managed 30-minute loop: a run must end before the next one starts,
        # so stop picking new issues once the budget is spent. The issue in hand
        # finishes; the rest wait for the next run.
        budget = cfg["limits"].get("triage_budget_seconds")
        started = time.monotonic()
        for _, _, key, mode, issue, comments in picked[:cap]:
            if budget and time.monotonic() - started > budget:
                log.info("budget of %ss spent; leaving %s#%d for the next run", budget, key, issue["number"])
                break
            gh = clients[key]
            n = issue["number"]
            # Clone every repo once per run: the issue's own, plus the others as
            # read-only reference. A clone that fails leaves that repo unreadable,
            # not the run broken, unless it's the issue's own.
            for k in cfgmod.repo_keys(cfg):
                if k in roots or k in clone_failed:
                    continue
                r = cfgmod.repo(cfg, k)
                try:
                    roots[k] = clone(token, cfg["repo_owner"], r["name"], r["base_branch"], k)
                except RuntimeError as e:
                    if k == key:
                        raise
                    clone_failed.add(k)
                    log.warning("reference clone of %s failed: %s", k, e)
            spec, note = draft_spec(client, issue, comments, mode, cfg, dict(roots), key)
            if spec is None:
                rep.add("errors", f"{key}#{n} {issue['title']}", note, issue["html_url"])
                continue
            spec, reasons = enforce_rules(spec, cfg)
            body = compose_comment(spec, mode, reasons, cfg)
            if dry_run:
                log.info("[dry-run] spec for %s#%d (%s):\n%s", key, n, note, body)
                results.append({"repo": key, "issue": n, "mode": mode, "flags": spec["flags"]})
                continue
            # Anti-loop: re-read right before posting. If a spec is already the
            # newest comment, someone (or an overlapping run) beat us to it.
            latest = matching.latest_comment(gh.comments(n))
            if latest and matching.is_spec_comment(latest, cfg["spec_marker"]) and mode != "revise":
                log.info("skip %s#%d: newest comment is already a spec", key, n)
                continue
            s, posted = gh.comment(n, body)
            if s not in (200, 201):
                rep.add("errors", f"{key}#{n} {issue['title']}", f"spec comment failed [{s}]", issue["html_url"])
                continue
            sync_labels(gh, issue, spec, mode)
            card_note = mirror_card(tr, cards, issue, spec, posted["html_url"], cfg, mode, key)
            touched[key].add(n)
            rep.add("specs", f"{key}#{n} {issue['title']}",
                    f"{'revised' if mode != 'fresh' else 'new'} · {spec['module']} · {spec['tier']}"
                    + (" · human-led" if "do-not-auto-build" in spec["flags"] else "") + f" · {card_note}",
                    posted["html_url"])
            results.append({"repo": key, "issue": n, "mode": mode, "flags": spec["flags"]})

    healed = sum(heal_board(tr, cards, open_by_repo[k], touched[k], cfg, rep, k) for k in clients)
    rep.send(dry_run=dry_run)
    return {"ok": True, "dry_run": dry_run, "candidates": len(picked),
            "specs": results, "cards_healed": healed}

