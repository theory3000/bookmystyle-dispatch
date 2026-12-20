"""Done means serving: which commit is live on Cloud Run right now.

ai-booking deploys by hand with `bin/deploy`, which labels every Cloud Run
revision `commit=<short sha>` and then checks that 100% of traffic is on it.
So a merged pull request isn't done until the serving revision's commit
contains the merge. This module reads that label.

It runs as the job's service account through the metadata server, so it needs
`run.services.get` and `run.revisions.get` on the ai-booking project (a
cross-project viewer grant) and nothing else. Any failure returns None, and
the caller treats None as "not live yet", never as "live".
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

import requests

log = logging.getLogger("bms_dispatch.deploycheck")

METADATA_TOKEN = ("http://metadata.google.internal/computeMetadata/v1/"
                  "instance/service-accounts/default/token")
RUN_API = "https://run.googleapis.com/v2"


def _metadata_token(session: requests.Session) -> str:
    r = session.get(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"}, timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


def serving_commit(check: dict[str, Any], *, session: Optional[requests.Session] = None,
                   token_fn: Optional[Callable[[requests.Session], str]] = None) -> Optional[str]:
    """The commit label on the revision taking all traffic, or None if it can't be read
    or traffic is split across revisions (a deploy in progress)."""
    s = session or requests.Session()
    try:
        token = (token_fn or _metadata_token)(s)
        h = {"Authorization": f"Bearer {token}"}
        svc_url = f"{RUN_API}/projects/{check['project']}/locations/{check['region']}/services/{check['service']}"
        svc = s.get(svc_url, headers=h, timeout=15)
        svc.raise_for_status()
        return commit_from_service(svc.json(), check["commit_label"], s, h)
    except (requests.RequestException, KeyError, ValueError) as e:
        log.warning("serving commit for %s unreadable: %s", check.get("service"), type(e).__name__)
        return None


def commit_from_service(svc: dict[str, Any], label: str, s: requests.Session,
                        headers: dict[str, str]) -> Optional[str]:
    live = [t for t in svc.get("trafficStatuses") or [] if (t.get("percent") or 0) > 0]
    if len(live) != 1 or live[0].get("percent") != 100:
        log.info("traffic is split across %d revisions; not calling anything live", len(live))
        return None
    rev_name = live[0].get("revision")
    if not rev_name:
        # "latest ready revision" traffic carries no name; resolve it.
        rev_name = (svc.get("latestReadyRevision") or "").rsplit("/", 1)[-1]
    if not rev_name:
        return None
    base = svc["name"].rsplit("/services/", 1)[0]
    rev = s.get(f"{RUN_API}/{base}/services/{svc['name'].rsplit('/', 1)[-1]}/revisions/{rev_name}",
                headers=headers, timeout=15)
    rev.raise_for_status()
    return (rev.json().get("labels") or {}).get(label) or None
