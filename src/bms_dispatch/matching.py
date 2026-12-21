"""Pure matching rules shared by the three surfaces. No network, all tested.

Each one exists because a looser version already broke something:
- card names match on `{key}#{n} ` with the trailing space, so issue 1 never
  claims issue 14's card;
- a pull request matches an issue on its branch `issue-{n}-...` or a trailing
  `issue-{n}`, or on `#{n}` at a token boundary in its title or body, so
  issue 14 never moves issue 141's card;
- only the latest spec counts, and never while a human reply is pending.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from bms_dispatch.config import STATE_LABELS

TRELLO_MARKER = re.compile(r"<!--\s*trello-card:\s*([A-Za-z0-9]+)\s*-->")
TYPE_MARKER = re.compile(r"<!--\s*card-type:\s*(type:[a-z-]+)\s*-->")


def card_prefix(key: str, n: int) -> str:
    return f"{key}#{n} "


def dispatched_prefix_re(key: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(key)}#\d+ ")


def cards_for_issue(cards: Iterable[dict], key: str, n: int) -> list[dict]:
    p = card_prefix(key, n)
    return [c for c in cards if (c.get("name") or "").startswith(p)]


def card_for_issue(cards: Iterable[dict], key: str, n: int,
                   prefer_list: Optional[str] = None) -> Optional[dict]:
    """The canonical card: one already in the target lane, else the oldest."""
    hits = cards_for_issue(cards, key, n)
    if not hits:
        return None
    if prefer_list:
        for c in hits:
            if c.get("idList") == prefer_list:
                return c
    # Trello ids start with a timestamp, so the smallest id is the oldest card.
    return min(hits, key=lambda c: c["id"])


def label_names(issue: dict) -> set[str]:
    return {(l["name"] if isinstance(l, dict) else l) for l in issue.get("labels") or []}


def is_loop_issue(issue: dict) -> bool:
    names = label_names(issue)
    return bool(names & set(STATE_LABELS)) or bool(TRELLO_MARKER.search(issue.get("body") or ""))


def is_spec_comment(comment: dict, marker: str) -> bool:
    return (comment.get("body") or "").lstrip().startswith(marker)


def is_bot_comment(comment: dict, signoff: str, marker: str) -> bool:
    """Every comment comes from the token's owner, so read content, not author."""
    body = comment.get("body") or ""
    return is_spec_comment(comment, marker) or signoff in body


def latest_spec(comments: list[dict], marker: str) -> Optional[dict]:
    specs = [c for c in comments if is_spec_comment(c, marker)]
    return max(specs, key=lambda c: c["created_at"]) if specs else None


def human_after(comments: list[dict], after: dict, signoff: str, marker: str) -> list[dict]:
    return [c for c in comments
            if c["created_at"] > after["created_at"]
            and not is_bot_comment(c, signoff, marker)]


def latest_comment(comments: list[dict]) -> Optional[dict]:
    return max(comments, key=lambda c: c["created_at"]) if comments else None


def approver_verdict(reactions: list[dict], approvers: Iterable[str]) -> Optional[str]:
    """'up', 'down' or None, from the newest approver thumb on the spec."""
    allowed = {a.lower() for a in approvers}
    thumbs = [r for r in reactions
              if (r.get("user") or {}).get("login", "").lower() in allowed
              and r.get("content") in ("+1", "-1")]
    if not thumbs:
        return None
    newest = max(thumbs, key=lambda r: r.get("created_at") or "")
    return "up" if newest["content"] == "+1" else "down"


def _branch_matches(ref: str, n: int) -> bool:
    # Loop branches carry a kind prefix (bugfix/issue-{n}-<slug>, feature/...).
    tail = ref.rsplit("/", 1)[-1]
    return tail.startswith(f"issue-{n}-") or tail == f"issue-{n}"


def _text_mentions(text: str, n: int) -> bool:
    return re.search(rf"(?<![\w/])#{n}(?!\d)", text or "") is not None


def pr_matches_issue(pr: dict, n: int) -> bool:
    ref = ((pr.get("head") or {}).get("ref")) or ""
    if _branch_matches(ref, n):
        return True
    return _text_mentions(pr.get("title") or "", n) or _text_mentions(pr.get("body") or "", n)


def prs_for_issue(prs: Iterable[dict], n: int) -> list[dict]:
    return [p for p in prs if pr_matches_issue(p, n)]


def is_agent_pr(pr: dict) -> bool:
    return (((pr.get("head") or {}).get("ref")) or "").rsplit("/", 1)[-1].startswith("issue-")


def labels_of_kind(names: Iterable[str], prefix: str) -> set[str]:
    return {n for n in names if n.startswith(prefix)}


def card_type_from_body(body: str) -> Optional[str]:
    m = TYPE_MARKER.search(body or "")
    return m.group(1) if m else None


def lane_for(names: set[str]) -> str:
    """Which board lane an issue's labels call for: planning, in_progress or complete."""
    if "deployed" in names:
        return "complete"
    if names & {"in-progress", "needs-review"}:
        return "in_progress"
    return "planning"

