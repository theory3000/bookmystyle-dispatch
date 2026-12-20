from conftest import comment, issue
from bms_dispatch import approval
from bms_dispatch.github import GithubError
from bms_dispatch.report import Report

M = "## PROPOSED SPEC"


class FakeGH:
    def __init__(self, comments=None, reactions=None, compare=None, runs=None):
        self._comments = comments or {}
        self._reactions = reactions or {}
        self._compare = compare or {}
        self._runs = runs or []
        self.writes = []

    def comments(self, n):
        return self._comments.get(n, [])

    def comment_reactions(self, cid):
        return self._reactions.get(cid, [])

    def compare(self, base, head):
        st = self._compare.get(head)
        if st is None:
            raise GithubError(404, "compare", "")
        return {"status": st}

    def workflow_runs(self, wf, limit=10):
        return self._runs

    def add_labels(self, n, labels):
        self.writes.append(("add", n, tuple(labels)))
        return 200, None

    def remove_label(self, n, label):
        self.writes.append(("remove", n, label))
        return 200, None

    def comment(self, n, body):
        self.writes.append(("comment", n, body[:20]))
        return 201, {}

    def close_issue(self, n):
        self.writes.append(("close", n))
        return 200, None


class FakeTR:
    def __init__(self):
        self.writes = []

    def move_card(self, cid, lid):
        self.writes.append(("move", cid, lid))
        return 200, None

    def comment(self, cid, text):
        self.writes.append(("comment", cid))
        return 200, None


def mk(cfg, gh, cards=(), key="api", serving="live"):
    sleeps = []
    a = approval.Approval(gh, FakeTR(), cfg, Report("approval"), key, dry_run=False,
                          sleep=sleeps.append, serving=lambda check: serving)
    a.cards = list(cards)
    return a, sleeps


def thumbs(content):
    return [{"user": {"login": "theory3000"}, "content": content, "created_at": "2026-12-05"}]


def test_thumbs_up_on_latest_spec_approves(cfg):
    gh = FakeGH(comments={1: [comment(10, M, "2026-12-01")]}, reactions={10: thumbs("+1")})
    a, _ = mk(cfg, gh)
    i = issue(1, ["spec:proposed", "module:docs", "tier:light", "type:docs"])
    a.verdicts([i])
    assert ("add", 1, ("spec:approved",)) in gh.writes
    assert "spec:approved" in {l["name"] for l in i["labels"]}


def test_thumbs_down_sends_back(cfg):
    gh = FakeGH(comments={1: [comment(10, M, "2026-12-01")]}, reactions={10: thumbs("-1")})
    a, _ = mk(cfg, gh)
    a.verdicts([issue(1, ["spec:proposed"])])
    assert ("add", 1, ("spec:revise",)) in gh.writes


def test_reply_pending_blocks_a_thumb(cfg):
    cs = [comment(10, M, "2026-12-01"), comment(11, "wait, 2v2", "2026-12-02")]
    gh = FakeGH(comments={1: cs}, reactions={10: thumbs("+1")})
    a, _ = mk(cfg, gh)
    a.verdicts([issue(1, ["spec:proposed"])])
    assert gh.writes == []


def test_build_label_goes_on_alone_and_second_ticket_waits(cfg):
    gh = FakeGH(runs=[{"created_at": "2999-01-01T00:00:00Z", "status": "queued", "conclusion": None}])
    a, sleeps = mk(cfg, gh)
    first = issue(1, ["spec:approved", "module:docs", "type:docs"])
    second = issue(2, ["spec:approved", "module:docs", "type:docs"])
    a.just_approved = {1, 2}
    a.builds([first, second], open_prs=[])
    adds = [w for w in gh.writes if w[0] == "add"]
    assert adds[0] == ("add", 1, ("in-progress",))
    assert adds[1] == ("add", 1, ("build:claude",))
    assert sleeps[:2] == [5, 12]
    assert not any(w[1] == 2 for w in gh.writes)
    assert "#1 already holds module:docs" in a.rep.items["held"][0].detail


def test_holds(cfg):
    base = ["spec:approved", "module:api", "type:code"]
    assert "human-led" in approval.hold_reason(issue(1, base + ["do-not-auto-build"]), [], [], cfg)
    assert approval.hold_reason(issue(1, ["spec:approved", "module:api", "type:setup"]), [], [], cfg) is None
    assert approval.hold_reason(issue(1, base + ["review-closely"]), [], [], cfg) is None
    prs = [{"head": {"ref": f"issue-{k}-x"}} for k in (7, 8)]
    assert approval.hold_reason(issue(1, base), [], prs, cfg) is None
    assert "cap 3" in approval.hold_reason(issue(1, base), [], prs, cfg, pending=1)
    assert approval.hold_reason(issue(1, ["spec:approved", "module:billing", "type:code"]), [], [], cfg) is None


def test_cancelled_run_retries_once(cfg):
    gh = FakeGH(runs=[{"created_at": "2999-01-01T00:00:00Z", "status": "completed", "conclusion": "cancelled"}])
    a, _ = mk(cfg, gh)
    a.builds([issue(1, ["spec:approved", "module:docs", "type:docs"])], open_prs=[])
    assert ("remove", 1, "build:claude") in gh.writes
    assert sum(1 for w in gh.writes if w == ("add", 1, ("build:claude",))) == 2
    assert "cancelled" in a.rep.items["errors"][0].detail


def test_watch_moves_to_review(cfg):
    lists = cfg["board"]["lists"]
    card = {"id": "c1", "name": "api#14 Buffer minutes", "idList": lists["planning"]}
    gh = FakeGH()
    a, _ = mk(cfg, gh, [card])
    prs = [{"number": 30, "head": {"ref": "issue-141-x"}, "title": "", "body": "", "html_url": "u141"},
           {"number": 31, "head": {"ref": "issue-14-buffer"}, "title": "", "body": "", "html_url": "u14"}]
    a.watch([issue(14, ["in-progress", "module:docs"])], prs)
    assert ("add", 14, ("needs-review",)) in gh.writes
    assert ("move", "c1", lists["in_progress"]) in a.tr.writes


def test_reconcile_needs_a_verified_reach(cfg):
    lists = cfg["board"]["lists"]
    cards = [{"id": "c1", "name": "api#5 x", "idList": lists["in_progress"]},
             {"id": "c2", "name": "api#6 y", "idList": lists["in_progress"]}]
    merged = [{"number": 40, "head": {"ref": "issue-5-a"}, "merged_at": "2026-12-10", "merge_commit_sha": "aaa", "html_url": "p"},
              {"number": 41, "head": {"ref": "issue-6-b"}, "merged_at": "2026-12-10", "merge_commit_sha": "bbb", "html_url": "p"}]
    gh = FakeGH(compare={"aaa": "behind"})  # bbb errors: not reached
    a, _ = mk(cfg, gh, cards, serving="live1")
    a.reconcile([issue(5, ["needs-review"]), issue(6, ["needs-review"])], merged)
    assert ("close", 5) in gh.writes and ("add", 5, ("deployed",)) in gh.writes
    assert not any(w[1] == 6 for w in gh.writes if len(w) > 1)
    assert ("move", "c1", lists["complete"]) in a.tr.writes


def _merged_on_main(cfg, serving):
    lists = cfg["board"]["lists"]
    cards = [{"id": "c1", "name": "api#5 x", "idList": lists["in_progress"]}]
    merged = [{"number": 40, "head": {"ref": "issue-5-a"}, "merged_at": "2026-12-10",
               "merge_commit_sha": "aaa", "html_url": "p"}]
    gh = FakeGH(compare={"aaa": "behind"})
    a, _ = mk(cfg, gh, cards, serving=serving)
    a.reconcile([issue(5, ["needs-review"])], merged)
    return gh, a


def test_merged_but_not_serving_stays_open(cfg):
    gh, a = _merged_on_main(cfg, serving=None)  # revision label unreadable
    assert gh.writes == [] and a.tr.writes == []


def test_serving_commit_is_named_on_the_card(cfg):
    gh, a = _merged_on_main(cfg, serving="abc1234")
    assert ("add", 5, ("deployed",)) in gh.writes
    assert "ai-booking-web (serving abc1234)" in a.rep.items["merged"][0].detail


def test_mobile_has_no_deploy_check_so_main_is_enough(cfg):
    lists = cfg["board"]["lists"]
    cards = [{"id": "c1", "name": "mobile#5 x", "idList": lists["in_progress"]}]
    merged = [{"number": 40, "head": {"ref": "issue-5-a"}, "merged_at": "2026-12-10",
               "merge_commit_sha": "aaa", "html_url": "p"}]
    gh = FakeGH(compare={"aaa": "behind"})
    a, _ = mk(cfg, gh, cards, key="mobile", serving=None)
    a.reconcile([issue(5, ["needs-review"])], merged)
    assert ("add", 5, ("deployed",)) in gh.writes
