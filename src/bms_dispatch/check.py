"""Milestone 2's exit test: print every id in config and confirm it resolves.

    python -m bms_dispatch.check

Read-only. Needs the Trello and GitHub credentials (env vars locally, Secret
Manager in GCP). Also prints the Trello member id of the token's owner, which
is the value for `board.approver_member_id` when it's empty.
"""
from __future__ import annotations

import sys

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials
from bms_dispatch.github import GithubClient, GithubError
from bms_dispatch.trello import TrelloClient

from bms_dispatch import deploycheck

STATE_AND_BUILD = [
    "spec:proposed", "spec:revise", "spec:approved", "in-progress", "needs-review",
    "deployed", "build:claude",
]


def main() -> int:
    cfg = cfgmod.load()
    bad = 0

    def line(ok: bool, what: str, detail: str = "") -> None:
        nonlocal bad
        bad += 0 if ok else 1
        print(f"{'ok  ' if ok else 'FAIL'} {what}{'  ' + detail if detail else ''}")

    t = credentials.load_trello()
    tr = TrelloClient(t["key"], t["token"])
    me = tr.me()
    print(f"trello token owner: {me.get('username')} (member id {me.get('id')})")
    b = cfg["board"]
    try:
        board = tr.board(b["id"])
        line(True, f"board {b['id']}", board.get("name", ""))
    except RuntimeError as e:
        line(False, f"board {b['id']}", str(e)[:120])
        return 1
    lists = {l["id"]: l["name"] for l in tr.board_lists(b["id"])}
    labels = {l["id"]: l["name"] for l in tr.board_labels(b["id"])}
    members = {m["id"]: m["username"] for m in tr.board_members(b["id"])}
    for k, v in b["lists"].items():
        line(v in lists, f"list {k}", lists.get(v, v))
    flat = {f"dispatch {k}": v for k, v in b["labels"]["dispatch"].items()}
    flat.update({k: v for k, v in b["labels"].items() if k != "dispatch"})
    flat.update(b.get("type_labels") or {})
    for k, v in flat.items():
        if v:
            line(v in labels, f"label {k}", labels.get(v, v))
        else:
            print(f"todo label {k} has no id in config yet")
    if not all(flat.values()):
        print("board labels, to fill config from:")
        for lid, name in sorted(labels.items(), key=lambda kv: kv[1]):
            print(f"     {name or '(no name)'}: {lid}")
    if b.get("approver_member_id"):
        line(b["approver_member_id"] in members, "approver member",
             members.get(b["approver_member_id"], b["approver_member_id"]))
    else:
        print(f"note approver_member_id is empty; the token owner's id is {me.get('id')}")

    token = credentials.github_token()
    for key in cfgmod.repo_keys(cfg):
        repo = cfgmod.repo(cfg, key)
        gh = GithubClient(token, cfg["repo_owner"], repo["name"])
        try:
            r = gh.get_repo()
            line(True, f"{key}: repo {gh.full}", f"default branch {r.get('default_branch')}")
        except GithubError as e:
            line(False, f"{key}: repo {gh.full}", f"status {e.status}")
            continue
        have = {l["name"] for l in gh._pages(gh._r("/labels"))}
        mods = cfgmod.modules_for(cfg, key)
        want = STATE_AND_BUILD + cfg["flags"] + sorted(mods) + sorted(cfg["tiers"]) + sorted(cfg["types"])
        missing = [l for l in want if l not in have]
        line(not missing, f"{key}: labels", "missing: " + ", ".join(missing) if missing else f"{len(want)} present")
        for name, mod in mods.items():
            for path in mod["allow"]:
                exists = gh.file_exists(path.rstrip("/"), repo["base_branch"])
                print(f"{'ok  ' if exists else 'todo'} {key}: {name} path {path}"
                      f"{'' if exists else '  (not on ' + repo['base_branch'] + ' yet)'}")
        wf = repo.get("build_workflow", "bms-build.yml")
        try:
            gh.workflow_runs(wf, limit=1)
            print(f"ok   {key}: workflow {wf} exists")
        except GithubError:
            print(f"todo {key}: workflow {wf} is not on the default branch yet")
        if repo.get("deploy_check"):
            live = deploycheck.serving_commit(repo["deploy_check"])
            line(bool(live), f"{key}: serving commit on {repo['deploy_check']['service']}",
                 live or "unreadable (needs the cross-project viewer grant, and runs only inside GCP)")
    print(f"\n{bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
