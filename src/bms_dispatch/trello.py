"""Thin Trello REST client. One session per run, key and token on every call.

Every write goes through `_write`, which in dry-run logs the call and returns
(0, None) without sending it. Reads always go out, so a dry run sees the real
board.

Lookups never use /1/search: it ranks by relevance and splits prefixes, so
`api#1` can match `api#14`. List the board once and match
locally (see `matching.card_for_issue`).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import requests

log = logging.getLogger("bms_dispatch.trello")

UA = "bms-dispatch/0.1 (+https://github.com/theory3000/bookmystyle-dispatch)"


class TrelloClient:
    def __init__(self, key: str, token: str, *, dry_run: bool = False,
                 base: str = "https://api.trello.com"):
        self.key = key
        self.token = token
        self.base = base
        self.dry_run = dry_run
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": UA})

    def _call(self, method: str, path: str, *, params: Optional[dict] = None,
              json: Optional[dict] = None, timeout: float = 30.0) -> tuple[int, Any]:
        q = {"key": self.key, "token": self.token}
        if params:
            q.update({k: v for k, v in params.items() if v is not None})
        r = self.s.request(method, f"{self.base}{path}", params=q, json=json, timeout=timeout)
        body: Any = None
        if r.content:
            body = r.json() if "json" in r.headers.get("Content-Type", "") else r.text
        return r.status_code, body

    def _write(self, method: str, path: str, **kw: Any) -> tuple[int, Any]:
        if self.dry_run:
            log.info("[dry-run] trello %s %s %s", method, path,
                     {k: v for k, v in (kw.get("params") or {}).items()} or kw.get("json") or "")
            return 0, None
        s, b = self._call(method, path, **kw)
        if s >= 400:
            log.warning("trello %s %s -> %s %s", method, path, s, str(b)[:160])
        return s, b

    def _get(self, path: str, **params: Any) -> Any:
        s, b = self._call("GET", path, params=params)
        if s != 200:
            raise RuntimeError(f"trello GET {path}: {s} {str(b)[:200]}")
        return b

    # --- reads ---
    def me(self) -> dict:
        return self._get("/1/members/me", fields="id,username,fullName")

    def board(self, board_id: str) -> dict:
        return self._get(f"/1/boards/{board_id}", fields="id,name,shortUrl")

    def board_lists(self, board_id: str) -> list[dict]:
        return self._get(f"/1/boards/{board_id}/lists", fields="id,name")

    def board_labels(self, board_id: str) -> list[dict]:
        return self._get(f"/1/boards/{board_id}/labels", fields="id,name,color", limit="1000")

    def board_members(self, board_id: str) -> list[dict]:
        return self._get(f"/1/boards/{board_id}/members", fields="id,username,fullName")

    def board_cards(self, board_id: str) -> list[dict]:
        return self._get(f"/1/boards/{board_id}/cards", filter="open",
                         fields="id,name,idList,idLabels,idMembers,shortLink,shortUrl,desc,dateLastActivity")

    def card_comments(self, card_id: str) -> list[dict]:
        return self._get(f"/1/cards/{card_id}/actions", filter="commentCard", limit="100")

    def card_checklists(self, card_id: str) -> list[dict]:
        return self._get(f"/1/cards/{card_id}/checklists")

    def card_attachments(self, card_id: str) -> list[dict]:
        return self._get(f"/1/cards/{card_id}/attachments")

    def attachment_bytes(self, card_id: str, att: dict, max_bytes: int) -> Optional[bytes]:
        """Download a Trello-hosted upload, or None if it's too big or the fetch fails.

        Uploads need the OAuth header, not the key and token in the query string."""
        if not att.get("isUpload") or (att.get("bytes") or 0) > max_bytes:
            return None
        url = f"{self.base}/1/cards/{card_id}/attachments/{att['id']}/download/{att.get('fileName') or att.get('name')}"
        try:
            r = self.s.get(url, timeout=30, stream=True, headers={
                "Authorization": f'OAuth oauth_consumer_key="{self.key}", oauth_token="{self.token}"'})
            if r.status_code != 200:
                log.warning("trello attachment %s -> %s", att.get("name"), r.status_code)
                return None
            data = r.raw.read(max_bytes + 1, decode_content=True)
        except requests.RequestException as e:
            log.warning("trello attachment %s: %s", att.get("name"), e)
            return None
        return None if len(data) > max_bytes else data

    # --- writes ---
    def create_card(self, *, list_id: str, name: str, desc: str,
                    label_ids: list[str], member_ids: list[str]) -> tuple[int, Any]:
        return self._write("POST", "/1/cards", json={
            "idList": list_id, "name": name, "desc": desc, "pos": "top",
            "idLabels": ",".join(label_ids), "idMembers": ",".join(member_ids),
        })

    def rename_card(self, card_id: str, name: str) -> tuple[int, Any]:
        return self._write("PUT", f"/1/cards/{card_id}", params={"name": name})

    def move_card(self, card_id: str, list_id: str) -> tuple[int, Any]:
        return self._write("PUT", f"/1/cards/{card_id}", params={"idList": list_id, "pos": "top"})

    def add_member(self, card_id: str, member_id: str) -> tuple[int, Any]:
        return self._write("POST", f"/1/cards/{card_id}/idMembers", params={"value": member_id})

    def add_label(self, card_id: str, label_id: str) -> tuple[int, Any]:
        return self._write("POST", f"/1/cards/{card_id}/idLabels", params={"value": label_id})

    def remove_label(self, card_id: str, label_id: str) -> tuple[int, Any]:
        return self._write("DELETE", f"/1/cards/{card_id}/idLabels/{label_id}")

    def comment(self, card_id: str, text: str) -> tuple[int, Any]:
        return self._write("POST", f"/1/cards/{card_id}/actions/comments", params={"text": text})
