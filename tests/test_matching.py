from bms_dispatch import matching

M, S = "## PROPOSED SPEC", "BookMyStyleBot"


def test_card_prefix_needs_the_space():
    cards = [{"id": "b", "name": "api#14 Big one", "idList": "L"},
             {"id": "a", "name": "api#1 Small one", "idList": "L"}]
    assert [c["id"] for c in matching.cards_for_issue(cards, "api", 1)] == ["a"]
    assert matching.card_for_issue(cards, "api", 141) is None


def test_canonical_card_prefers_target_lane_then_oldest():
    cards = [{"id": "2", "name": "api#3 x", "idList": "planning"},
             {"id": "1", "name": "api#3 x", "idList": "complete"}]
    assert matching.card_for_issue(cards, "api", 3, prefer_list="planning")["id"] == "2"
    assert matching.card_for_issue(cards, "api", 3)["id"] == "1"


def pr(ref, title="", body=""):
    return {"head": {"ref": ref}, "title": title, "body": body}


def test_pr_for_14_never_matches_141():
    assert matching.pr_matches_issue(pr("issue-14-fix-court"), 14)
    assert not matching.pr_matches_issue(pr("issue-141-other"), 14)
    assert matching.pr_matches_issue(pr("feature", body="Closes #14."), 14)
    assert not matching.pr_matches_issue(pr("feature", body="Closes #141"), 14)
    assert not matching.pr_matches_issue(pr("feature", body="see theory3000/x#14"), 14)
    assert matching.pr_matches_issue(pr("bot/issue-14"), 14)


def test_latest_spec_and_pending_reply():
    cs = [{"id": 1, "body": M + "\nold", "created_at": "2026-12-01T00:00:00Z"},
          {"id": 2, "body": M + " (revised)\nnew", "created_at": "2026-12-02T00:00:00Z"},
          {"id": 3, "body": "Can we make it 3v3?", "created_at": "2026-12-03T00:00:00Z"}]
    spec = matching.latest_spec(cs, M)
    assert spec["id"] == 2
    assert [c["id"] for c in matching.human_after(cs, spec, S, M)] == [3]


def test_bot_notes_are_not_human_replies():
    cs = [{"id": 1, "body": M, "created_at": "2026-12-01T00:00:00Z"},
          {"id": 2, "body": "Approved. Build started. BookMyStyleBot approval", "created_at": "2026-12-02T00:00:00Z"}]
    assert matching.human_after(cs, cs[0], S, M) == []


def test_only_approvers_count_and_newest_wins():
    r = [{"user": {"login": "felix"}, "content": "+1", "created_at": "2026-12-03"},
         {"user": {"login": "theory3000"}, "content": "-1", "created_at": "2026-12-01"},
         {"user": {"login": "Theory3000"}, "content": "+1", "created_at": "2026-12-02"}]
    assert matching.approver_verdict(r, ["theory3000"]) == "up"
    assert matching.approver_verdict(r[:1], ["theory3000"]) is None


def test_lane_for():
    assert matching.lane_for({"spec:proposed"}) == "planning"
    assert matching.lane_for({"needs-review"}) == "in_progress"
    assert matching.lane_for({"deployed", "needs-review"}) == "complete"


def test_prefixed_build_branch_matches():
    from bms_dispatch import matching
    pr = {"head": {"ref": "claude/issue-174-20261220-2041"}, "title": "README", "body": ""}
    assert matching.pr_matches_issue(pr, 174) and not matching.pr_matches_issue(pr, 17)
    assert matching.is_agent_pr(pr)
