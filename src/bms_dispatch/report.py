"""The run report: one email per run, only when something changed.

Grouped by what happened, in this order: dispatched, specs posted, approved,
held, built, reviewed, merged, stalled, errors. Each surface adds lines to a `Report`
and calls `send()` once at the end.

Delivery is the webhook in `bms-report-webhook` (a Make scenario that emails
the subject and HTML body). The call carries a browser User-Agent: a
Cloudflare-fronted webhook answers the default python-requests one with a
bare 403 that reads like a bad credential.
"""
from __future__ import annotations

import datetime
import html
import logging
import zoneinfo
from dataclasses import dataclass, field
from typing import Optional

import requests

from bms_dispatch import credentials

log = logging.getLogger("bms_dispatch.report")

GROUPS = (
    ("dispatched", "Dispatched"),
    ("specs", "Specs posted"),
    ("approved", "Approved"),
    ("held", "Held"),
    ("built", "Built"),
    ("review_changes", "Needs changes"),
    ("review_human", "Needs your call"),
    ("review_pass", "Passed review"),
    ("merged", "Merged"),
    ("stalled", "Stalled"),
    ("errors", "Errors"),
)

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.6 Safari/605.1.15")

# BookMyStyle skin: ink card, amethyst headers (the app tokens).
INK = "#2D2A32"
MUTED = "#8A8794"
ACCENT = "#6366F1"
RULE = "#E8E8ED"


@dataclass
class Item:
    title: str
    detail: str = ""
    url: str = ""


@dataclass
class Report:
    surface: str
    tz: str = "America/Chicago"
    items: dict[str, list[Item]] = field(default_factory=dict)

    def add(self, group: str, title: str, detail: str = "", url: str = "") -> None:
        if group not in dict(GROUPS):
            raise ValueError(f"unknown report group {group}")
        self.items.setdefault(group, []).append(Item(title, detail, url))
        log.info("report %s: %s %s", group, title, detail)

    def changed(self) -> bool:
        return any(self.items.values())

    def counts(self) -> dict[str, int]:
        return {g: len(self.items.get(g, [])) for g, _ in GROUPS if self.items.get(g)}

    def date_str(self) -> str:
        return datetime.datetime.now(zoneinfo.ZoneInfo(self.tz)).strftime("%A, %B %-d, %Y")

    def subject(self) -> str:
        parts = [f"{n} {dict(GROUPS)[g].lower()}" for g, n in self.counts().items()]
        return f"BookMyStyle loop, {self.surface}: {', '.join(parts)}"

    def html(self) -> str:
        e = html.escape
        out = [f'<div style="max-width:640px;background:#FFFFFF;border:1px solid {RULE};'
               f'border-radius:14px;padding:24px;font-family:Inter,-apple-system,Segoe UI,'
               f'sans-serif;color:{INK};">']
        out.append(f'<div style="font-size:13px;color:{MUTED};">{e(self.date_str())} · '
                   f'{e(self.surface)} run</div>')
        for g, label in GROUPS:
            rows = self.items.get(g)
            if not rows:
                continue
            out.append(f'<div style="margin-top:20px;padding-left:10px;border-left:3px solid '
                       f'{ACCENT};font-weight:600;color:{ACCENT};">{e(label)} · {len(rows)}</div>')
            for it in rows:
                title = e(it.title)
                if it.url.startswith("https://"):
                    title = f'<a href="{e(it.url)}" style="color:{INK};">{title}</a>'
                out.append(f'<div style="margin:8px 0 0 13px;color:{INK};">{title}</div>')
                if it.detail:
                    out.append(f'<div style="margin:2px 0 0 13px;font-size:13px;color:{MUTED};">'
                               f'{e(it.detail)}</div>')
        out.append(f'<div style="margin-top:24px;font-size:12px;color:{MUTED};">BookMyStyleBot · '
                   f'dev loop · America/Chicago</div></div>')
        return "".join(out)

    def send(self, *, dry_run: bool, webhook: Optional[str] = None) -> Optional[int]:
        if not self.changed():
            log.info("report: nothing changed, no email")
            return None
        if dry_run:
            log.info("[dry-run] report would send: %s", self.subject())
            return None
        url = webhook if webhook is not None else credentials.report_webhook()
        if not url:
            log.warning("report: bms-report-webhook is not set, email skipped")
            return None
        try:
            r = requests.post(url, json={"subject": self.subject(), "htmlBody": self.html()},
                              headers={"User-Agent": BROWSER_UA}, timeout=30)
        except requests.RequestException as e:
            log.warning("report webhook failed: %s", type(e).__name__)
            return None
        if r.status_code >= 300:
            log.warning("report webhook returned %s", r.status_code)
        return r.status_code
