from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import DEFAULT_MODELS, Config, load_config
from app.main import create_app


def _write_options(tmp_path, **options):
    (tmp_path / "options.json").write_text(json.dumps(options), encoding="utf-8")


def _dev_env(tmp_path, **extra):
    return {"MEALPLANNER_DEV": "1", "MEALPLANNER_DATA_DIR": str(tmp_path), **extra}


def test_defaults_without_options(tmp_path):
    cfg = load_config(_dev_env(tmp_path))
    assert cfg.dev_mode
    assert cfg.data_dir == tmp_path
    assert cfg.llm_provider == "openai"
    assert not cfg.ai_enabled
    assert cfg.effective_model == DEFAULT_MODELS["openai"]


def test_reads_options_json(tmp_path):
    _write_options(tmp_path, llm_provider="mistral", llm_api_key="sk-secret", llm_model="", log_level="debug")
    cfg = load_config(_dev_env(tmp_path))
    assert cfg.llm_provider == "mistral"
    assert cfg.ai_enabled
    assert cfg.effective_model == "mistral-small-latest"
    assert cfg.log_level == "debug"


def test_env_overrides_in_dev(tmp_path):
    _write_options(tmp_path, llm_model="a")
    cfg = load_config(_dev_env(tmp_path, MEALPLANNER_LLM_MODEL="b", MEALPLANNER_DEV_INGRESS="/fake-ingress/"))
    assert cfg.llm_model == "b"
    assert cfg.dev_ingress == "/fake-ingress"


def test_mock_llm_only_in_dev_without_key(tmp_path):
    assert load_config(_dev_env(tmp_path)).use_mock_llm
    assert not load_config(_dev_env(tmp_path, MEALPLANNER_NO_AI="1")).use_mock_llm
    assert not load_config(_dev_env(tmp_path, MEALPLANNER_LLM_API_KEY="sk-x")).use_mock_llm
    assert not load_config({}).use_mock_llm


def test_invalid_dev_ingress_ignored(tmp_path):
    cfg = load_config(_dev_env(tmp_path, MEALPLANNER_DEV_INGRESS="C:/Program Files/Git/fake-ingress"))
    assert cfg.dev_ingress == ""


def test_prod_ignores_dev_settings():
    cfg = load_config({"MEALPLANNER_DEV_INGRESS": "/fake", "MEALPLANNER_LLM_API_KEY": "sk-x"})
    assert not cfg.dev_mode
    assert cfg.dev_ingress == ""
    assert str(cfg.data_dir).replace("\\", "/") == "/data"


def test_api_key_not_in_repr(tmp_path):
    _write_options(tmp_path, llm_api_key="sk-very-secret")
    cfg = load_config(_dev_env(tmp_path))
    assert "sk-very-secret" not in repr(cfg)


def test_app_creates_db_on_startup(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path / "sub"))):
        pass
    assert (tmp_path / "sub" / "mealplanner.db").is_file()


def test_settings_tab_shows_mock_in_dev(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path, use_mock_llm=True))) as c:
        assert "Testovací AI" in c.get("/settings").text


def test_settings_tab_ai_info(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path))) as c:
        assert "AI vypnuto (chybí API klíč)" in c.get("/settings").text
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path, llm_api_key="sk-x"))) as c:
        html = c.get("/settings").text
        assert "gpt-4o-mini" in html
        assert "sk-x" not in html
