#!/usr/bin/env bash
# Push the loop's four secrets into Secret Manager, with no trailing newline.
# Safe to re-run: an existing secret gets a new version.
#
#     ./deploy/secrets.sh                 all four
#     ./deploy/secrets.sh bms-trello       just one
#
# Where each value comes from, first hit wins:
#   1. an env var: BMS_TRELLO_JSON, BMS_GITHUB_TOKEN, BMS_ANTHROPIC_KEY, BMS_REPORT_WEBHOOK
#   2. a file in $SECRETS_DIR (default: the vault's .secrets folder):
#        bms-trello.json (falls back to ppp-trello.json, key and token only),
#        bms-github-token.txt, bms-anthropic-key.txt, bms-report-webhook.txt
#   3. a hidden prompt
# Nothing is echoed. Values go through printf '%s' into --data-file=-, because
# --data-file=file keeps the file's newline and that fails later as a
# connection error.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/config.sh

SECRETS_DIR="${SECRETS_DIR:-$HOME/Vaults/The Bad Manor/.secrets}"

put () {
  local name="$1" value="$2"
  if [ -z "$value" ]; then echo "skip ${name}: empty"; return; fi
  if gcloud secrets describe "$name" --project "$PROJECT" &>/dev/null; then
    printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- --project "$PROJECT" >/dev/null
    echo "ok   new version of ${name}"
  else
    printf '%s' "$value" | gcloud secrets create "$name" --replication-policy=automatic \
      --data-file=- --project "$PROJECT" >/dev/null
    echo "ok   created ${name}"
  fi
}

strip () { python3 -c 'import sys; print(sys.stdin.read().strip(), end="")'; }

value_for () {          # name env file
  local name="$1" env="$2" file="$3" v=""
  if [ -n "${!env:-}" ]; then v="$(printf '%s' "${!env}" | strip)"
  elif [ -r "${SECRETS_DIR}/${file}" ]; then v="$(strip < "${SECRETS_DIR}/${file}")"
  else read -rsp "value for ${name} (hidden): " v; echo >&2; v="$(printf '%s' "$v" | strip)"
  fi
  printf '%s' "$v"
}

trello_value () {
  local src=""
  if [ -n "${BMS_TRELLO_JSON:-}" ]; then printf '%s' "$BMS_TRELLO_JSON" | strip; return; fi
  for f in bms-trello.json ppp-trello.json; do
    if [ -r "${SECRETS_DIR}/${f}" ]; then src="${SECRETS_DIR}/${f}"; break; fi
  done
  if [ -z "$src" ]; then echo "no Trello credential in ${SECRETS_DIR}" >&2; return 1; fi
  # Keep only key and token: the loop needs nothing else from that file.
  python3 - "$src" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
missing = [k for k in ("key", "token") if not str(d.get(k, "")).strip()]
if missing:
    sys.exit(f"refusing: {sys.argv[1]} has no {', '.join(missing)}")
print(json.dumps({"key": d["key"].strip(), "token": d["token"].strip()}), end="")
PY
}

want="${1:-$ALL_SECRETS}"
for S in $want; do
  case "$S" in
    bms-trello)         put "$S" "$(trello_value)" ;;
    bms-github-token)   put "$S" "$(value_for "$S" BMS_GITHUB_TOKEN bms-github-token.txt)" ;;
    bms-anthropic-key)  put "$S" "$(value_for "$S" BMS_ANTHROPIC_KEY bms-anthropic-key.txt)" ;;
    bms-report-webhook) put "$S" "$(value_for "$S" BMS_REPORT_WEBHOOK bms-report-webhook.txt)" ;;
    *) echo "unknown secret ${S}"; exit 2 ;;
  esac
done
echo
echo "next: ./deploy/10-service-account.sh (grants the runner access; safe to re-run)"
