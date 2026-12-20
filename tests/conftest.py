import copy
import json
import pathlib

import pytest

from bms_dispatch import config as cfgmod

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg():
    return cfgmod.validate(copy.deepcopy(json.loads((ROOT / "config" / "bookmystyle.json").read_text())))


def issue(n, labels=(), title=None, body="", state="open", comments=0, **kw):
    return {"number": n, "title": title or f"Issue {n}", "labels": [{"name": l} for l in labels],
            "body": body, "state": state, "comments": comments,
            "html_url": f"https://github.com/theory3000/ai-booking/issues/{n}", **kw}


def comment(cid, body, at):
    return {"id": cid, "body": body, "created_at": at,
            "html_url": f"https://github.com/theory3000/ai-booking/issues/1#issuecomment-{cid}"}
