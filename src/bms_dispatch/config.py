"""Load `config/bookmystyle.json`: ids and rules, never secrets.

Where it comes from:
- `BMS_CONFIG` when set (the image sets it to /app/config/bookmystyle.json).
- Otherwise `config/bookmystyle.json` at the repo root, for local runs and tests.

`load()` validates the shape once at startup, so a bad edit fails with the
name of the key instead of a KeyError three calls into a run.
"""
from __future__ import annotations

import functools
import json
import os
import pathlib
import re
from typing import Any

STATE_LABELS = (
    "spec:proposed", "spec:revise", "spec:approved",
    "in-progress", "needs-review", "deployed",
)


class ConfigError(RuntimeError):
    pass


def _default_path() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[2] / "config" / "bookmystyle.json"


def validate(cfg: dict[str, Any]) -> dict[str, Any]:
    def need(path: str) -> Any:
        node: Any = cfg
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                raise ConfigError(f"config is missing {path}")
            node = node[part]
        return node

    for key in ("timezone", "repo_owner", "repos", "approvers", "spec_marker",
                "bot_signoff", "board.id", "board.lists.planning",
                "board.lists.in_progress", "board.lists.complete",
                "board.labels.dispatch", "board.labels.in_triage",
                "board.labels.loop", "limits", "modules", "tiers", "types",
                "flags", "never_auto_build", "contracts", "triage.model",
                "review.model", "review.effort", "review.max_turns", "review.per_run",
                "review.start_by_seconds", "review.settle_minutes", "review.ci_wait_minutes"):
        need(key)
    if not cfg["repos"]:
        raise ConfigError("config.repos is empty")
    for key, r in cfg["repos"].items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", key):
            # The key is the card prefix (`api#12 `), so it has to read cleanly.
            raise ConfigError(f"repo key {key!r} must be lowercase letters, digits and dashes")
        for k in ("name", "base_branch", "build_workflow"):
            if k not in r:
                raise ConfigError(f"repos.{key} is missing {k}")
        dc = r.get("deploy_check")
        if dc is not None:
            if dc.get("kind") != "cloud_run":
                raise ConfigError(f"repos.{key}.deploy_check.kind must be 'cloud_run' or the check null")
            for k in ("project", "region", "service", "commit_label"):
                if not dc.get(k):
                    raise ConfigError(f"repos.{key}.deploy_check is missing {k}")
    dispatch = cfg["board"]["labels"]["dispatch"]
    if not isinstance(dispatch, dict) or set(dispatch) != set(cfg["repos"]):
        raise ConfigError("board.labels.dispatch needs exactly one label id per repo key")
    if not cfg["approvers"]:
        raise ConfigError("config.approvers is empty: nobody could approve a spec")
    for name, mod in cfg["modules"].items():
        if not name.startswith("module:"):
            raise ConfigError(f"module key {name!r} must start with 'module:'")
        if "allow" not in mod or "build_label" not in mod or "repo" not in mod:
            raise ConfigError(f"{name} needs 'repo', 'allow' and 'build_label'")
        if mod["repo"] not in cfg["repos"]:
            raise ConfigError(f"{name}.repo {mod['repo']!r} is not a repo key")
    for name in cfg["tiers"]:
        if not name.startswith("tier:"):
            raise ConfigError(f"tier key {name!r} must start with 'tier:'")
    for name, t in cfg["types"].items():
        if not name.startswith("type:"):
            raise ConfigError(f"type key {name!r} must start with 'type:'")
        if t.get("runner") not in ("hosted", "mac"):
            raise ConfigError(f"{name}.runner must be 'hosted' or 'mac'")
    return cfg


@functools.lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    path = pathlib.Path(os.environ.get("BMS_CONFIG") or _default_path())
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config at {path}")
    return validate(cfg)


def repo_keys(cfg: dict[str, Any]) -> list[str]:
    return list(cfg["repos"])


def repo(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    return cfg["repos"][key]


def deploy_branch(cfg: dict[str, Any], key: str) -> str:
    r = repo(cfg, key)
    return r.get("deploy_branch") or r["base_branch"]


def modules_for(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    """The modules a ticket in this repo may be classified into."""
    return {n: m for n, m in cfg["modules"].items() if m["repo"] == key}
