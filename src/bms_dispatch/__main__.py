"""Entry point and the Cloud Run Job's ENTRYPOINT. Routes by --surface.

Each surface runs as its own job (bms-board, bms-triage, bms-approval,
bms-review) from one
image. The scheduler's override body sends the same args the job was deployed
with; both come from `run_args` in deploy/config.sh.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

SURFACES = {
    "board": "Trello cards with the dispatch label become GitHub issues.",
    "triage": "Draft or revise a spec for each issue that needs one.",
    "approval": "Thumbs to builds, pull requests to lanes, merges to Complete.",
    "review": "A second agent reads each build PR and posts a verdict. Never merges.",
}


class _JsonFormatter(logging.Formatter):
    """One JSON object per line, which Cloud Logging parses into fields."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"severity": record.levelname, "logger": record.name,
                           "message": record.getMessage()})


def _configure_logging() -> None:
    h = logging.StreamHandler()
    h.setFormatter(_JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[h])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="bms_dispatch", description="BookMyStyle engineering loop dispatcher.",
        epilog="surfaces:\n" + "\n".join(f"  {k:<9} {v}" for k, v in SURFACES.items()),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--surface", required=True, choices=list(SURFACES), help="Which pass to run.")
    p.add_argument("--dry-run", action="store_true",
                   help="Read everything, log every write, send nothing.")
    args = p.parse_args(argv)
    _configure_logging()

    if args.surface == "board":
        from bms_dispatch.board import run
    elif args.surface == "triage":
        from bms_dispatch.triage import run
    elif args.surface == "review":
        from bms_dispatch.review import run
    else:
        from bms_dispatch.approval import run
    summary = run(dry_run=args.dry_run)
    print(json.dumps(summary, indent=2, default=str))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
