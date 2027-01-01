import pytest

from bms_dispatch import __main__ as cli
from bms_dispatch import report as rmod


def test_groups_in_order_and_escaped():
    r = rmod.Report("approval")
    r.add("merged", "#5 <b>court</b>", "on main", "https://github.com/x")
    r.add("dispatched", "#6 new", "", "javascript:alert(1)")
    h = r.html()
    assert h.index("Dispatched") < h.index("Merged")
    assert "&lt;b&gt;" in h and "javascript:" not in h
    assert r.subject() == "BookMyStyle loop, approval: 1 dispatched, 1 merged"
    with pytest.raises(ValueError):
        r.add("nonsense", "x")


def test_send_is_silent_when_nothing_changed_or_dry():
    assert rmod.Report("board").send(dry_run=False, webhook="https://h") is None
    r = rmod.Report("board")
    r.add("errors", "x")
    assert r.send(dry_run=True, webhook="https://h") is None


def test_send_uses_a_browser_user_agent(monkeypatch):
    seen = {}

    class Resp:
        status_code = 200

    def fake_post(url, json, headers, timeout):
        seen.update(url=url, ua=headers["User-Agent"], keys=sorted(json))
        return Resp()

    monkeypatch.setattr(rmod.requests, "post", fake_post)
    r = rmod.Report("triage")
    r.add("specs", "#1 x")
    assert r.send(dry_run=False, webhook="https://hook.example/abc") == 200
    assert seen["ua"].startswith("Mozilla/5.0") and seen["keys"] == ["htmlBody", "subject"]


def test_help_lists_every_surface(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    for s in ("board", "triage", "approval", "review"):
        assert s in out
