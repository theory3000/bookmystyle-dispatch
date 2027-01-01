"""Thin GitHub REST client for one repo. Each surface makes one per repo key.

The token is fine-grained and scoped to `theory3000/ai-booking` and
`theory3000/bookmystyle-mobile` only:
issues read and write, contents read, pull requests read and write (the review
surface labels and comments on them), actions read and write. Every write goes through `_write`, which logs and skips in dry-run.

Paging is explicit (`per_page=100&page=N`), never Link-header following.
"""
from __future__ import annotations

import logging
from typing import Any, Iterator, Optional
from urllib.parse import quote

import requests

log = logging.getLogger("bms_dispatch.github")

UA = "bms-dispatch/0.1 (+https://github.com/theory3000/bookmystyle-dispatch)"


class GithubError(RuntimeError):
    def __init__(self, status: int, what: str, body: Any):
        super().__init__(f"github {what}: {status} {str(body)[:200]}")
        self.status = status


class GithubClient:
    def __init__(self, token: str, owner: str, repo: str, *, dry_run: bool = False,
                 base: str = "https://api.github.com"):
        self.owner = owner
        self.repo = repo
        self.base = base
        self.dry_run = dry_run
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": UA,
        })

    @property
    def full(self) -> str:
        return f"{self.owner}/{self.repo}"

    def _call(self, method: str, path: str, *, params: Optional[dict] = None,
              json: Optional[dict] = None, timeout: float = 45.0) -> tuple[int, Any]:
        url = path if path.startswith("http") else f"{self.base}{path}"
        r = self.s.request(method, url, params=params, json=json, timeout=timeout)
        body: Any = None
        if r.content:
            body = r.json() if "json" in r.headers.get("Content-Type", "") else r.text
        return r.status_code, body

    def _get(self, path: str, **params: Any) -> Any:
        s, b = self._call("GET", path, params=params or None)
        if s != 200:
            raise GithubError(s, f"GET {path}", b)
        return b

    def _pages(self, path: str, *, key: Optional[str] = None, limit: int = 1000,
               **params: Any) -> Iterator[dict]:
        page, seen = 1, 0
        while seen < limit:
            b = self._get(path, per_page=100, page=page, **params)
            items = b[key] if key else b
            if not items:
                return
            for it in items:
                yield it
                seen += 1
            if len(items) < 100:
                return
            page += 1

    def _write(self, method: str, path: str, *, json: Optional[dict] = None,
               ok: tuple[int, ...] = (200, 201, 204)) -> tuple[int, Any]:
        if self.dry_run:
            log.info("[dry-run] github %s %s %s", method, path, json or "")
            return 0, None
        s, b = self._call(method, path, json=json)
        if s not in ok:
            log.warning("github %s %s -> %s %s", method, path, s, str(b)[:160])
        return s, b

    def _r(self, rest: str = "") -> str:
        return f"/repos/{self.owner}/{self.repo}{rest}"

    # --- reads ---
    def whoami(self) -> dict:
        return self._get("/user")

    def get_repo(self) -> dict:
        return self._get(self._r())

    def open_issues(self) -> list[dict]:
        return [i for i in self._pages(self._r("/issues"), state="open")
                if "pull_request" not in i]

    def closed_issues_since(self, since_iso: str) -> list[dict]:
        return [i for i in self._pages(self._r("/issues"), state="closed", since=since_iso)
                if "pull_request" not in i]

    def issue(self, n: int) -> dict:
        return self._get(self._r(f"/issues/{n}"))

    def comments(self, n: int) -> list[dict]:
        return list(self._pages(self._r(f"/issues/{n}/comments")))

    def comment_reactions(self, comment_id: int) -> list[dict]:
        return list(self._pages(self._r(f"/issues/comments/{comment_id}/reactions")))

    def issue_events(self, n: int) -> list[dict]:
        return list(self._pages(self._r(f"/issues/{n}/events")))

    def pulls(self, state: str = "open", limit: int = 300) -> list[dict]:
        return list(self._pages(self._r("/pulls"), state=state, sort="updated",
                                direction="desc", limit=limit))

    def pull(self, n: int) -> dict:
        return self._get(self._r(f"/pulls/{n}"))

    def pull_files(self, n: int) -> list[str]:
        return [f["filename"] for f in self._pages(self._r(f"/pulls/{n}/files"), limit=3000)]

    def commit(self, sha: str) -> dict:
        return self._get(self._r(f"/commits/{sha}"))

    def branch_sha(self, branch: str) -> str:
        return self._get(self._r(f"/branches/{quote(branch, safe='')}"))["commit"]["sha"]

    def labels(self) -> list[dict]:
        return list(self._pages(self._r("/labels")))

    def compare(self, base: str, head: str) -> dict:
        return self._get(self._r(f"/compare/{quote(base, safe='')}...{quote(head, safe='')}"))

    def workflow_runs(self, workflow: str, limit: int = 30) -> list[dict]:
        return list(self._pages(self._r(f"/actions/workflows/{workflow}/runs"),
                                key="workflow_runs", limit=limit))

    def runs_for(self, sha: str) -> list[dict]:
        """Every workflow run on one commit."""
        return list(self._pages(self._r("/actions/runs"), key="workflow_runs", head_sha=sha))

    def file_exists(self, path: str, ref: str) -> bool:
        s, _ = self._call("GET", self._r(f"/contents/{quote(path)}"), params={"ref": ref})
        return s == 200

    # --- writes ---
    def create_issue(self, title: str, body: str) -> tuple[int, Any]:
        return self._write("POST", self._r("/issues"), json={"title": title, "body": body})

    def comment(self, n: int, body: str) -> tuple[int, Any]:
        return self._write("POST", self._r(f"/issues/{n}/comments"), json={"body": body})

    def add_labels(self, n: int, labels: list[str]) -> tuple[int, Any]:
        return self._write("POST", self._r(f"/issues/{n}/labels"), json={"labels": labels})

    def create_label(self, name: str, color: str, description: str) -> tuple[int, Any]:
        return self._write("POST", self._r("/labels"),
                           json={"name": name, "color": color, "description": description})

    def remove_label(self, n: int, label: str) -> tuple[int, Any]:
        # 404 means it was not there, which is the outcome we wanted.
        return self._write("DELETE", self._r(f"/issues/{n}/labels/{quote(label, safe='')}"),
                           ok=(200, 204, 404))

    def close_issue(self, n: int) -> tuple[int, Any]:
        return self._write("PATCH", self._r(f"/issues/{n}"),
                           json={"state": "closed", "state_reason": "completed"})
