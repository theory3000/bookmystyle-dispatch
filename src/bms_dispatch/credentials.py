"""Reading secrets, and refusing to run on a malformed one.

Secret Manager in Cloud Run, environment variables for local runs.

`gcloud secrets create --data-file=key.txt` stores the newline the file ends
with. That value becomes an HTTP header, h11 refuses a header ending in
whitespace, and the SDK reports it as a connection error. So:

- `read()` strips, so transport stays clean whatever is stored.
- `require()` and `load_json()` refuse to run when stripping changed the value,
  because a guard that quietly repairs a bad secret leaves it bad for the
  next reader.

| Secret              | Env var for local runs | Shape                   |
|---------------------|------------------------|-------------------------|
| `bms-trello`         | `BMS_TRELLO_JSON`       | {"key": .., "token": ..}|
| `bms-github-token`   | `BMS_GITHUB_TOKEN`      | fine-grained token      |
| `bms-anthropic-key`  | `BMS_ANTHROPIC_KEY`     | API key (triage, review)   |
| `bms-report-webhook` | `BMS_REPORT_WEBHOOK`    | the report scenario URL |

No value from this module is ever logged.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

log = logging.getLogger("bms_dispatch.credentials")


class CredentialError(RuntimeError):
    """A secret is missing, empty, stored with whitespace, or shaped wrong."""


def read_raw(name: str, env: str) -> Optional[str]:
    if os.environ.get(env):
        return os.environ[env]
    project = os.environ.get("GCP_PROJECT")
    if not project:
        return None
    try:
        from google.cloud import secretmanager
        c = secretmanager.SecretManagerServiceClient()
        path = f"projects/{project}/secrets/{name}/versions/latest"
        return c.access_secret_version(name=path).payload.data.decode()
    except Exception as e:  # noqa: BLE001
        log.warning("secret %s unavailable: %s", name, type(e).__name__)
        return None


def read(name: str, env: str) -> Optional[str]:
    """Stripped scalar, or None when missing. Warns when stripping changed it."""
    raw = read_raw(name, env)
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    if raw != value:
        log.warning("secret %s is stored with surrounding whitespace; re-push "
                    "it with deploy/secrets.sh", name)
    return value


def require(name: str, env: str) -> str:
    """Scalar that must exist and be stored clean."""
    raw = read_raw(name, env)
    if raw is None:
        raise CredentialError(
            f"{name} is missing. Set {env} for a local run, or run "
            f"deploy/secrets.sh then deploy/10-service-account.sh.")
    value = raw.strip()
    if not value:
        raise CredentialError(f"{name} is empty.")
    if raw != value:
        raise CredentialError(
            f"{name} is stored with surrounding whitespace, almost certainly a "
            f"trailing newline. Re-push it with deploy/secrets.sh.")
    return value


def load_json(name: str, env: str, required_keys: tuple[str, ...]) -> dict[str, Any]:
    value = require(name, env)
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as e:
        raise CredentialError(f"{name} is not valid JSON (line {e.lineno})")
    if not isinstance(parsed, dict):
        raise CredentialError(f"{name} is JSON but not an object")
    for k in required_keys:
        v = parsed.get(k)
        if v is None or (isinstance(v, str) and not v.strip()):
            raise CredentialError(f"{name} is missing or empty required key: {k}")
    return parsed


def load_trello() -> dict[str, Any]:
    return load_json("bms-trello", "BMS_TRELLO_JSON", ("key", "token"))


def github_token() -> str:
    return require("bms-github-token", "BMS_GITHUB_TOKEN")


def anthropic_key() -> str:
    return require("bms-anthropic-key", "BMS_ANTHROPIC_KEY")


def report_webhook() -> Optional[str]:
    """Optional: a run with no report scenario still does its work and logs."""
    return read("bms-report-webhook", "BMS_REPORT_WEBHOOK")
