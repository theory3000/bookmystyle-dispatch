"""Board surface: a Trello card with the dispatch label becomes a GitHub issue.

Per run:
1. List the board's open cards once.
2. Candidates carry exactly one "Dispatch to {repo}" label, don't carry
   "In engineering triage", and aren't already named `{repo}#{n} `.
   At most `limits.dispatch_per_run`, oldest activity first.
3. Pack each card into an issue body: the card's short link in an HTML comment
   on line one, then description, checklists, comments and attachments.
4. Create the issue with no labels. Triage owns labels.
5. Mark the card: rename to `{repo}#{n} {title}`, add the approver, add the
   loop label, add "In engineering triage", comment the issue link. The
   dispatch label stays.
6. Report only when something was dispatched.

A card's `type:` label rides along in a second HTML comment so triage can
apply the matching GitHub label. The issue itself is still created bare.
"""
from __future__ import annotations

import re

import datetime
import logging
import zoneinfo
from typing import Any, Callable, Optional

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials, matching
from bms_dispatch.github import GithubClient
from bms_dispatch.report import Report
from bms_dispatch.trello import TrelloClient

log = logging.getLogger("bms_dispatch.board")


def _fmt_bytes(n: int | None) -> str:
    if n is None:
        return "?"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


def _fmt_local(iso: str, tz: zoneinfo.ZoneInfo) -> str:
    try:
        dt = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.astimezone(tz).strftime("%b %-d %Y %-I:%M %p %Z")
    except ValueError:
        return iso


# Text uploads on a card are copied into the issue so triage can read them.
# Anything else stays a link. The cap keeps the issue under GitHub's 65,536 limit.
TEXT_ATTACHMENT_SUFFIXES = (".md", ".markdown", ".txt")
MAX_ATTACHMENT_BYTES = 50_000
MAX_INLINED_BYTES = 50_000


def is_text_attachment(att: dict) -> bool:
    name = (att.get("fileName") or att.get("name") or "").lower()
    return bool(att.get("isUpload")) and name.endswith(TEXT_ATTACHMENT_SUFFIXES)


def build_issue_body(card: dict, comments: list[dict], checklists: list[dict],
                     attachments: list[dict], *, card_type: str | None,
                     tz_name: str, repo_key: str,
                     fetch: Optional[Callable[[dict], Optional[bytes]]] = None) -> str:
    """`fetch(att)` returns a text upload's bytes, or None. Without it, every
    attachment is listed as a link."""
    tz = zoneinfo.ZoneInfo(tz_name)
    parts = [f"<!-- trello-card: {card['shortLink']} -->"]
    if card_type:
        parts.append(f"<!-- card-type: {card_type} -->")
    parts += ["", "## Card", ""]
    desc = (card.get("desc") or "").strip()
    parts.append(desc or "_The card has no description. See Discussion below for context._")
    parts.append("")

    if checklists:
        parts += ["## Checklists", ""]
        for cl in checklists:
            parts.append(f"### {cl['name']}")
            for item in sorted(cl.get("checkItems") or [], key=lambda i: i.get("pos", 0)):
                box = "x" if item.get("state") == "complete" else " "
                parts.append(f"- [{box}] {item['name']}")
            parts.append("")

    if comments:
        parts += ["## Discussion", ""]
        for a in sorted(comments, key=lambda a: a.get("date", "")):
            mc = a.get("memberCreator") or {}
            author = mc.get("fullName") or mc.get("username") or "Unknown"
            text = ((a.get("data") or {}).get("text")) or ""
            parts += [f"**{author}, {_fmt_local(a.get('date', ''), tz)}:**", text, ""]

    if attachments:
        parts += ["## Attachments", ""]
        inlined, budget = [], MAX_INLINED_BYTES
        for att in attachments:
            mime = att.get("mimeType") or "link"
            name = att.get("name") or "(unnamed)"
            parts.append(f"- **{name}** ({mime}, {_fmt_bytes(att.get('bytes'))}): {att.get('url')}")
            data = fetch(att) if fetch and is_text_attachment(att) else None
            if data is not None and len(data) <= budget:
                budget -= len(data)
                inlined.append((name, data.decode("utf-8", "replace")))
                parts.append("  Copied in full below.")
            elif att.get("isUpload"):
                why = ("couldn't be copied in (over 50 KB, or the download failed)" if is_text_attachment(att) else "not a text file")
                parts.append(f"  Trello-hosted and {why}, so neither triage nor the build can open it. "
                             "Paste what matters into a comment.")
        parts.append("")
        for name, text in inlined:
            # A fence longer than any run of tildes in the file, so the file can't close it.
            fence = "~" * max(4, max((len(m) for m in re.findall(r"~+", text)), default=0) + 1)
            parts += [f"### Attachment: {name}", "", fence, text.rstrip("\n"), fence, ""]

    parts += ["---", "",
              f"_From [this Trello card]({card['shortUrl']}) by the board run · "
              f"{repo_key} · BookMyStyleBot board_"]
    return "\n".join(parts)


def select_candidates(cards: list[dict], cfg: dict[str, Any]) -> tuple[list[tuple[dict, str]], list[dict]]:
    """Returns ([(card, repo_key)], skips). Pure, so the guards are testable.

    A card names its repo with exactly one "Dispatch to {repo}" label. Two of them,
    say api and mobile on one card, is a contract change that should be two cards,
    so the card is skipped and reported rather than guessed at.
    """
    labels = cfg["board"]["labels"]
    dispatch_ids = {lid: key for key, lid in labels["dispatch"].items() if lid}
    triage_id = labels["in_triage"]
    prefixes = [matching.dispatched_prefix_re(k) for k in cfg["repos"]]
    out: list[tuple[dict, str]] = []
    skips: list[dict] = []
    for c in cards:
        ids = c.get("idLabels") or []
        hits = [dispatch_ids[i] for i in ids if i in dispatch_ids]
        name = c.get("name") or ""
        if not hits or (triage_id and triage_id in ids) or any(p.match(name) for p in prefixes):
            continue
        if len(set(hits)) > 1:
            skips.append({"card": c, "reason": "carries two dispatch labels; split it into one card per repo, api first"})
            continue
        out.append((c, hits[0]))
    out.sort(key=lambda t: t[0].get("dateLastActivity") or "")
    cap = cfg["limits"]["dispatch_per_run"]
    for c, _ in out[cap:]:
        skips.append({"card": c, "reason": f"over the {cap}-per-run cap; goes next run"})
    return out[:cap], skips


def card_type_of(card: dict, cfg: dict[str, Any]) -> str | None:
    by_id = {v: k for k, v in (cfg["board"].get("type_labels") or {}).items()}
    found = [by_id[i] for i in card.get("idLabels") or [] if i in by_id]
    return found[0] if len(found) == 1 else None


def run(*, dry_run: bool = False) -> dict[str, Any]:
    cfg = cfgmod.load()
    tr_secret = credentials.load_trello()
    tr = TrelloClient(tr_secret["key"], tr_secret["token"], dry_run=dry_run)
    token = credentials.github_token()
    clients = {k: GithubClient(token, cfg["repo_owner"], cfgmod.repo(cfg, k)["name"], dry_run=dry_run)
               for k in cfgmod.repo_keys(cfg)}
    rep = Report("board", cfg["timezone"])

    who = next(iter(clients.values())).whoami()
    log.info("github authenticated as %s", who.get("login"))

    board = cfg["board"]
    cards = tr.board_cards(board["id"])
    candidates, skips = select_candidates(cards, cfg)
    log.info("open cards %d, candidates %d, skipped %d", len(cards), len(candidates), len(skips))
    for s in skips:
        rep.add("errors", s["card"].get("name") or "(no name)", s["reason"], s["card"].get("shortUrl", ""))

    dispatched = []
    for c, key in candidates:
        gh = clients[key]
        title = (c.get("name") or "").strip()
        body = build_issue_body(
            c, tr.card_comments(c["id"]), tr.card_checklists(c["id"]),
            tr.card_attachments(c["id"]), card_type=card_type_of(c, cfg),
            tz_name=cfg["timezone"], repo_key=key,
            fetch=lambda a, cid=c["id"]: tr.attachment_bytes(cid, a, MAX_ATTACHMENT_BYTES))

        s, resp = gh.create_issue(title, body)
        if dry_run:
            log.info("[dry-run] would dispatch %s to %s as an issue of %d bytes", c["shortLink"], key, len(body))
            dispatched.append({"card": c["shortLink"], "repo": key, "issue": None})
            continue
        if s not in (200, 201):
            why = {401: "token rejected", 403: "token lacks issues write",
                   404: "token can't see the repo"}.get(s, f"create failed [{s}]")
            rep.add("errors", title, f"{key}: {why}", c.get("shortUrl", ""))
            continue

        n, url = resp["number"], resp["html_url"]
        # Order matters: the rename is what stops a second run re-dispatching.
        tr.rename_card(c["id"], f"{key}#{n} {title}")
        if board.get("approver_member_id"):
            tr.add_member(c["id"], board["approver_member_id"])
        if board["labels"].get("loop"):
            tr.add_label(c["id"], board["labels"]["loop"])
        if board["labels"].get("in_triage"):
            tr.add_label(c["id"], board["labels"]["in_triage"])
        tr.comment(c["id"], f"Dispatched to {gh.full} as #{n}: {url} . Triage drafts the "
                            f"spec on its next run. {cfg['bot_signoff']} board")
        rep.add("dispatched", f"{key}#{n} {title}", "issue created, card marked", url)
        dispatched.append({"card": c["shortLink"], "repo": key, "issue": n})

    rep.send(dry_run=dry_run)
    return {"ok": True, "dry_run": dry_run, "open_cards": len(cards),
            "dispatched": dispatched, "skipped": len(skips)}
