import pathlib

import pytest

from conftest import comment, issue
from bms_dispatch import triage

M = "## PROPOSED SPEC"


def test_classify(cfg):
    assert triage.classify_issue(issue(1), [], cfg) == "fresh"
    assert triage.classify_issue(issue(1, ["spec:revise"]), [comment(1, M, "1")], cfg) == "revise"
    spec, reply = comment(1, M, "2026-12-01"), comment(2, "make the buffer 15", "2026-12-02")
    assert triage.classify_issue(issue(1, ["spec:proposed"]), [spec, reply], cfg) == "reply"
    assert triage.classify_issue(issue(1, ["spec:proposed"]), [spec], cfg) is None
    for busy in ("spec:approved", "in-progress", "needs-review", "deployed"):
        assert triage.classify_issue(issue(1, [busy, "spec:revise"]), [reply], cfg) is None
    # labels stripped by hand but a spec is newest: don't stack another one
    assert triage.classify_issue(issue(1), [spec], cfg) is None


def test_priority_puts_card_issues_first():
    from_card = issue(1, body="<!-- trello-card: abc -->\n")
    assert triage.priority("fresh", from_card) < triage.priority("revise", issue(2)) \
        < triage.priority("reply", issue(3)) < triage.priority("fresh", issue(4))


def spec(**kw):
    base = {"summary": "s", "type": "type:code", "module": "module:api", "tier": "tier:standard",
            "flags": [], "files": ["app/models/booking.rb"],
            "spec_markdown": "**Goal**\n" + "x" * 300 + "\n**Acceptance checks**\n- builds",
            "what_changed": ""}
    base.update(kw)
    return base


def test_rules_only_add_caution(cfg):
    s, why = triage.enforce_rules(spec(), cfg)
    assert s["flags"] == [] and why == []
    s, _ = triage.enforce_rules(spec(tier="tier:deep"), cfg)
    assert s["flags"] == ["review-closely"]
    s, _ = triage.enforce_rules(spec(type="type:setup"), cfg)
    assert s["flags"] == []
    s, why = triage.enforce_rules(spec(files=["app/models/a.rb", "config/plans.yml"]), cfg)
    assert s["flags"] == ["review-closely"] and "config/plans.yml" in why[0]
    s, why = triage.enforce_rules(spec(files=["config/routes.rb"]), cfg)
    assert s["flags"] == ["review-closely"] and "config/routes.rb" in why[0]
    s, why = triage.enforce_rules(spec(files=["config/environments/production.rb"]), cfg)
    assert s["flags"] == ["review-closely"] and "usual paths" in why[0]
    s, _ = triage.enforce_rules(spec(module="module:billing", files=["app/services/billing/plan.rb"]), cfg)
    assert s["flags"] == ["review-closely"]


def test_hard_stops_still_hold(cfg):
    for path in ("Gemfile", "yarn.lock", ".github/workflows/ci.yml", "config/credentials.yml.enc",
                 ".env.production", "bin/deploy", "Dockerfile", "db/schema.rb"):
        s, why = triage.enforce_rules(spec(files=["app/models/a.rb", path]), cfg)
        assert "do-not-auto-build" in s["flags"], path
        # a hard-stopped path isn't also reported as merely outside the module
        assert not any("usual paths" in w for w in why), path


def test_issue_175_health_fix_builds(cfg):
    # The spec read config/routes.rb but changes only these two.
    s, why = triage.enforce_rules(spec(type="type:bug", tier="tier:light", files=[
        "app/controllers/api/v1/health_controller.rb", "spec/requests/api/v1/health_spec.rb"]), cfg)
    assert s["flags"] == [] and why == []


def test_bms_rules(cfg):
    s, why = triage.enforce_rules(spec(files=["db/migrate/20261220_add_buffer.rb"]), cfg)
    assert {"migration", "do-not-auto-build"} <= set(s["flags"])
    assert any("human-led" in w for w in why)
    s, _ = triage.enforce_rules(spec(module="module:mobile", files=["src/features/a.ts"],
                                     flags=["api-contract"]), cfg)
    assert {"needs-api", "do-not-auto-build"} <= set(s["flags"])
    s, _ = triage.enforce_rules(spec(flags=["api-contract"]), cfg)
    assert "needs-api" not in s["flags"]  # the api side of a contract change can build
    s, _ = triage.enforce_rules(spec(flags=["needs-ryan"]), cfg)
    assert "do-not-auto-build" in s["flags"]
    s, _ = triage.enforce_rules(spec(module="module:mobile", files=["ios/Podfile"]), cfg)
    assert {"native", "do-not-auto-build"} <= set(s["flags"])


def test_validate_spec(cfg):
    assert triage.validate_spec(spec(), cfg, "fresh", "api") is None
    assert "what_changed" in triage.validate_spec(spec(), cfg, "revise", "api")
    assert "module" in triage.validate_spec(spec(module="module:nope"), cfg, "fresh", "api")
    assert "dashes" in triage.validate_spec(spec(spec_markdown=spec()["spec_markdown"] + " \u2014 "), cfg, "fresh", "api")
    assert "thin" in triage.validate_spec(spec(spec_markdown="Goal"), cfg, "fresh", "api")


def test_comment_starts_with_marker_and_signs(cfg):
    s, why = triage.enforce_rules(spec(tier="tier:deep"), cfg)
    body = triage.compose_comment(s, "fresh", why, cfg)
    assert body.startswith(M + "\n")
    assert "Review closely" in body and "sized deep" in body and "BookMyStyleBot triage" in body
    s, why = triage.enforce_rules(spec(files=["Gemfile", "config/routes.rb"]), cfg)
    body = triage.compose_comment(s, "fresh", why, cfg)
    assert "Human-led" in body and "Gemfile" in body and "Review closely" not in body
    rev = triage.compose_comment(spec(what_changed="- now 2v2"), "reply", [], cfg)
    assert rev.startswith(M + " (revised)") and "**What changed**" in rev


def test_tools_stay_inside_the_clone(tmp_path):
    root = tmp_path.resolve()
    (root / "Docs").mkdir()
    (root / "Docs" / "Spec.md").write_text("line one\nBookingRules here\n")
    (root / "bin.uasset").write_bytes(b"\0\1\2")
    assert "Docs/Spec.md" in triage.tool_list_files(root, ".")
    assert "2\tBookingRules here" in triage.tool_read_file(root, "Docs/Spec.md")
    assert "binary" in triage.tool_read_file(root, "bin.uasset")
    with pytest.raises(ValueError):
        triage.tool_read_file(root, "../../etc/passwd")
    with pytest.raises(ValueError):
        triage.tool_list_files(root, "/../")


def test_submit_spec_schema_is_strict(cfg):
    sub = [t for t in triage.tool_specs(cfg, "api") if t["name"] == "submit_spec"][0]
    assert sub["strict"] is True
    sch = sub["input_schema"]
    assert sch["additionalProperties"] is False
    assert set(sch["required"]) == set(sch["properties"])


class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Resp:
    def __init__(self, content, stop="tool_use"):
        self.content, self.stop_reason, self.model = content, stop, "claude-opus-5-5"
        self.usage = _Block(input_tokens=1, output_tokens=1, cache_read_input_tokens=0)


class _Client:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.beta = _Block(messages=_Block(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        return self.script.pop(0)


def test_loop_reads_then_retries_a_rejected_submit(cfg, tmp_path):
    (tmp_path / "CLAUDE.md").write_text("# rules\n")
    bad = spec(module="module:nope")
    script = [
        _Resp([_Block(type="thinking", thinking=""),
               _Block(type="tool_use", id="t1", name="read_file", input={"path": "CLAUDE.md"})]),
        _Resp([_Block(type="tool_use", id="t2", name="submit_spec", input=bad)]),
        _Resp([_Block(type="tool_use", id="t3", name="submit_spec", input=spec())]),
    ]
    client = _Client(script)
    got, note = triage.draft_spec(client, issue(1), [], "fresh", cfg, tmp_path.resolve(), "api")
    assert got["module"] == "module:api" and note == "3 turns"
    first = client.calls[0]
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default"
    assert first["thinking"] == {"type": "adaptive"}
    # The growing history is cached on every turn, not just the system prompt.
    assert all(c["cache_control"] == {"type": "ephemeral"} for c in client.calls)
    assert "tool_choice" not in first
    # The history is append-only: user, read, result, bad submit, rejection, ...
    msgs = client.calls[-1]["messages"]
    assert "rules" in msgs[2]["content"][0]["content"]
    results = msgs[4]["content"]
    assert results[0]["is_error"] is True and "module" in results[0]["content"]


def test_loop_stops_on_refusal(cfg, tmp_path):
    client = _Client([_Resp([], stop="refusal")])
    got, note = triage.draft_spec(client, issue(1), [], "fresh", cfg, tmp_path.resolve(), "api")
    assert got is None and "declined" in note


def test_loop_reads_the_other_repo(cfg, tmp_path):
    api, mobile = tmp_path / "api", tmp_path / "mobile"
    api.mkdir(); mobile.mkdir()
    (api / "docs").mkdir()
    (api / "docs" / "MOBILE_API.md").write_text("GET /api/v1/stylist/calendar\n")
    script = [
        _Resp([_Block(type="tool_use", id="t1", name="read_file",
                      input={"path": "docs/MOBILE_API.md", "repo": "api"}),
               _Block(type="tool_use", id="t2", name="read_file",
                      input={"path": "x", "repo": "dispatch"})]),
        _Resp([_Block(type="tool_use", id="t3", name="submit_spec",
                      input=spec(module="module:mobile"))]),
    ]
    client = _Client(script)
    roots = {"api": api.resolve(), "mobile": mobile.resolve()}
    triage.draft_spec(client, issue(1), [], "fresh", cfg, roots, "mobile")
    results = client.calls[1]["messages"][2]["content"]
    assert "stylist/calendar" in results[0]["content"]
    assert results[1]["is_error"] is True and "repo must be one of" in results[1]["content"]
    assert "Also readable" in client.calls[0]["system"][0]["text"]


def test_read_tools_offer_every_repo(cfg):
    read = [t for t in triage.tool_specs(cfg, "mobile") if t["name"] == "read_file"][0]
    assert read["input_schema"]["properties"]["repo"]["enum"] == ["api", "mobile"]


class _Trello:
    def __init__(self):
        self.moves = []

    def move_card(self, cid, lid):
        self.moves.append((cid, lid))
        return 200, None

    def add_label(self, cid, lid):
        return 200, None

    def comment(self, cid, text):
        return 200, None


@pytest.mark.parametrize("lane,moves", [("on_deck", False), ("planning", False), ("in_progress", True)])
def test_a_spec_leaves_an_on_deck_card_in_place(cfg, lane, moves):
    lists = cfg["board"]["lists"]
    card = {"id": "c1", "name": "api#14 Buffer minutes", "idList": lists[lane], "idLabels": []}
    tr = _Trello()
    note = triage.mirror_card(tr, [card], issue(14), spec(), "https://x", cfg, "fresh", "api")
    assert note == "card updated"
    assert tr.moves == ([("c1", lists["planning"])] if moves else [])
