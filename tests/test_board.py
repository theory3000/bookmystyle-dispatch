from bms_dispatch.board import build_issue_body, card_type_of, select_candidates


def card(i, labels=(), name=None, activity="2026-12-0%d"):
    return {"id": f"c{i}", "shortLink": f"s{i}", "shortUrl": f"https://trello.com/c/s{i}",
            "name": name or f"Card {i}", "idLabels": list(labels), "desc": "As a player...",
            "dateLastActivity": activity % i if "%d" in activity else activity}


def test_body_shape():
    body = build_issue_body(card(1), [], [], [], card_type="type:code",
                            tz_name="America/Chicago", repo_key="api")
    lines = body.splitlines()
    assert lines[0] == "<!-- trello-card: s1 -->"
    assert lines[1] == "<!-- card-type: type:code -->"
    assert "## Checklists" not in body and "## Discussion" not in body
    assert "https://trello.com/c/s1" in body
    assert "\u2014" not in body


def test_body_sections_when_present():
    comments = [{"date": "2026-12-14T16:00:00.000Z", "memberCreator": {"fullName": "Jason"},
                 "data": {"text": "keep the buffer at 15"}}]
    checklists = [{"name": "Done when", "checkItems": [
        {"name": "spec passes", "state": "complete", "pos": 2},
        {"name": "ci green", "state": "incomplete", "pos": 1}]}]
    atts = [{"name": "booking.png", "mimeType": "image/png", "bytes": 2048,
             "url": "https://trello.com/x", "isUpload": True}]
    body = build_issue_body(card(1), comments, checklists, atts, card_type=None,
                            tz_name="America/Chicago", repo_key="api")
    assert "card-type" not in body
    assert body.index("- [ ] ci green") < body.index("- [x] spec passes")
    assert "Dec 14 2026 10:00 AM CST" in body
    assert "booking.png" in body and "Trello-hosted" in body


def labelled(cfg):
    L = cfg["board"]["labels"]
    L["dispatch"] = {"api": "La", "mobile": "Lm"}
    L["in_triage"] = "Lt"
    cfg["board"]["type_labels"] = {"type:docs": "Td", "type:code": "Tc"}
    return L


def test_candidates_guards_and_cap(cfg):
    L = labelled(cfg)
    cfg["limits"]["dispatch_per_run"] = 2
    cards = [
        card(1, ["La"]),
        card(2, ["La", "Lt"]),
        card(3, ["La"], name="api#9 Already out"),
        card(4, []),
        card(5, ["Lm"]),
        card(6, ["La"]),
    ]
    picked, skips = select_candidates(cards, cfg)
    assert [(c["id"], k) for c, k in picked] == [("c1", "api"), ("c5", "mobile")]
    assert [s["card"]["id"] for s in skips] == ["c6"]


def test_card_on_two_repos_is_split_not_guessed(cfg):
    labelled(cfg)
    picked, skips = select_candidates([card(1, ["La", "Lm"])], cfg)
    assert picked == []
    assert "api first" in skips[0]["reason"]


def test_already_dispatched_to_mobile_is_skipped(cfg):
    labelled(cfg)
    picked, _ = select_candidates([card(1, ["Lm"], name="mobile#3 Push opt in")], cfg)
    assert picked == []


def test_card_type_only_when_unambiguous(cfg):
    labelled(cfg)
    T = cfg["board"]["type_labels"]
    assert card_type_of(card(1, [T["type:docs"]]), cfg) == "type:docs"
    assert card_type_of(card(1, [T["type:docs"], T["type:code"]]), cfg) is None


def test_text_uploads_are_copied_in():
    atts = [{"id": "a1", "name": "calendar.md", "fileName": "calendar.md", "mimeType": "text/markdown",
             "bytes": 40, "url": "https://trello.com/a1", "isUpload": True},
            {"id": "a2", "name": "mock.png", "mimeType": "image/png", "bytes": 9,
             "url": "https://trello.com/a2", "isUpload": True}]
    got = {"a1": b"# Calendar\n~~~~ not a fence end\n"}
    body = build_issue_body(card(1), [], [], atts, card_type=None, tz_name="America/Chicago",
                            repo_key="mobile", fetch=lambda a: got.get(a["id"]))
    assert "### Attachment: calendar.md" in body and "# Calendar" in body
    assert "~~~~~\n# Calendar" in body
    assert "mock.png" in body and "not a text file" in body
    assert "Triage inlines" not in body


def test_text_upload_that_fails_to_fetch_stays_a_link():
    atts = [{"id": "a1", "name": "big.md", "mimeType": "text/markdown", "bytes": 10,
             "url": "https://trello.com/a1", "isUpload": True}]
    body = build_issue_body(card(1), [], [], atts, card_type=None, tz_name="America/Chicago",
                            repo_key="api", fetch=lambda a: None)
    assert "### Attachment" not in body and "couldn't be copied in" in body
