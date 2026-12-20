import pytest

from bms_dispatch import config as cfgmod
from bms_dispatch import credentials


def test_shipped_config_is_valid(cfg):
    assert cfgmod.repo_keys(cfg) == ["api", "mobile"]
    assert cfgmod.deploy_branch(cfg, "api") == "main"
    assert cfgmod.repo(cfg, "api")["deploy_check"]["commit_label"] == "commit"
    assert cfgmod.repo(cfg, "mobile")["deploy_check"] is None
    assert {m for m in cfgmod.modules_for(cfg, "mobile")} == {"module:mobile"}
    assert cfg["board"]["id"] and all(cfg["board"]["lists"].values())


def test_config_refuses_missing_key(cfg):
    del cfg["board"]["lists"]["planning"]
    with pytest.raises(cfgmod.ConfigError, match="board.lists.planning"):
        cfgmod.validate(cfg)


def test_config_refuses_empty_approvers(cfg):
    cfg["approvers"] = []
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.validate(cfg)


def test_deploy_branch_follows_config(cfg):
    cfg["repos"]["api"]["deploy_branch"] = "release"
    assert cfgmod.deploy_branch(cfg, "api") == "release"
    assert cfgmod.deploy_branch(cfg, "mobile") == "main"


def test_config_needs_one_dispatch_label_per_repo(cfg):
    del cfg["board"]["labels"]["dispatch"]["mobile"]
    with pytest.raises(cfgmod.ConfigError, match="dispatch"):
        cfgmod.validate(cfg)


def test_config_refuses_module_on_unknown_repo(cfg):
    cfg["modules"]["module:mobile"]["repo"] = "web"
    with pytest.raises(cfgmod.ConfigError, match="repo"):
        cfgmod.validate(cfg)


def test_require_refuses_trailing_newline(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.setenv("BMS_GITHUB_TOKEN", "github_pat_abc\n")
    with pytest.raises(credentials.CredentialError, match="whitespace"):
        credentials.github_token()


def test_read_strips_and_treats_blank_as_missing(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.setenv("BMS_REPORT_WEBHOOK", "   ")
    assert credentials.report_webhook() is None
    monkeypatch.setenv("BMS_REPORT_WEBHOOK", " https://hook.example/x ")
    assert credentials.report_webhook() == "https://hook.example/x"


def test_trello_json_shape(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.setenv("BMS_TRELLO_JSON", '{"key": "k"}')
    with pytest.raises(credentials.CredentialError, match="token"):
        credentials.load_trello()
    monkeypatch.setenv("BMS_TRELLO_JSON", '{"key": "k", "token": "t"}')
    assert credentials.load_trello()["token"] == "t"


def test_missing_secret_names_itself(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("BMS_ANTHROPIC_KEY", raising=False)
    with pytest.raises(credentials.CredentialError, match="bms-anthropic-key"):
        credentials.anthropic_key()
