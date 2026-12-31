import os
import subprocess
import sys

import pytest

from config.settings import (
    AppSettings,
    MissingCredentialsError,
    build_model,
    load_settings,
    resolve_settings,
    save_settings,
)


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    original = AppSettings(api_key="sk-123", api_url="https://example.test", model_name="deepseek-chat", last_workspace="D:\\proj")
    save_settings(original, path)
    assert load_settings(path) == original


def test_missing_file_returns_defaults(tmp_path):
    settings = load_settings(tmp_path / "nope.json")
    assert settings.api_key == ""
    assert settings.model_name == "deepseek-flash"


def test_corrupt_json_falls_back_to_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ not json", encoding="utf-8")
    settings = load_settings(path)
    assert settings.api_key == ""
    assert settings.model_name == "deepseek-flash"


def test_resolve_prefers_saved_over_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
    monkeypatch.setenv("DEEPSEEK_API_URL", "https://env.test")
    path = tmp_path / "config.json"
    save_settings(AppSettings(api_key="saved-key", api_url=""), path)
    resolved = resolve_settings(path)
    assert resolved.api_key == "saved-key"
    assert resolved.api_url == "https://env.test"  # 保存为空则回退环境变量


def test_resolve_env_fallback_when_no_saved_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
    monkeypatch.setenv("DEEPSEEK_API_URL", "https://env.test")
    resolved = resolve_settings(tmp_path / "missing.json")
    assert resolved.api_key == "env-key"
    assert resolved.api_url == "https://env.test"


def test_resolve_empty_without_saved_or_env(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_URL", raising=False)
    monkeypatch.chdir(tmp_path)  # 避开项目 .env
    resolved = resolve_settings(tmp_path / "missing.json")
    assert resolved.api_key == ""


def test_build_model_without_key_raises():
    with pytest.raises(MissingCredentialsError):
        build_model(AppSettings(api_key=""))


def test_build_model_uses_saved_values():
    model = build_model(AppSettings(api_key="sk-test", api_url="https://api.deepseek.com", model_name="deepseek-chat"))
    assert getattr(model, "model_name", None) == "deepseek-chat"
    dumped = model.model_dump()
    assert (dumped.get("api_base") or dumped.get("openai_api_base")) == "https://api.deepseek.com"


def test_importing_config_modules_does_not_require_api_key():
    env = dict(os.environ)
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("DEEPSEEK_API_URL", None)
    env["PYTHONPATH"] = os.getcwd()
    proc = subprocess.run(
        [sys.executable, "-c", "import config.config, config.settings; print('imported')"],
        capture_output=True,
        text=True,
        env=env,
        cwd=os.getcwd(),
    )
    assert proc.returncode == 0, proc.stderr
    assert "imported" in proc.stdout


def test_preferences_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    original = AppSettings(
        api_key="sk-1",
        recent_workspaces=["D:\\proj-a", "D:\\proj-b"],
        theme="dark",
        approval_mode="workspace",
    )
    save_settings(original, path)
    loaded = load_settings(path)
    assert loaded.recent_workspaces == ["D:\\proj-a", "D:\\proj-b"]
    assert loaded.theme == "dark"
    assert loaded.approval_mode == "workspace"
    assert loaded == original


def test_legacy_config_seeds_recent_workspaces_and_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"api_key": "sk-old", "model_name": "deepseek-chat", "last_workspace": "D:\\\\old"}',
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.recent_workspaces == ["D:\\old"]
    assert loaded.theme == "system"
    assert loaded.approval_mode == "ask"


def test_invalid_preference_values_fall_back_to_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"api_key": "sk-1", "theme": "neon", "approval_mode": "yolo", "recent_workspaces": "not-a-list"}',
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.theme == "system"
    assert loaded.approval_mode == "ask"
    assert loaded.recent_workspaces == []


def test_explicit_empty_recent_workspaces_is_not_reseeded(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"last_workspace": "D:\\\\old", "recent_workspaces": []}', encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.recent_workspaces == []


def test_resolve_keeps_preferences(tmp_path):
    path = tmp_path / "config.json"
    save_settings(AppSettings(recent_workspaces=["D:\\a"], theme="light", approval_mode="auto"), path)
    resolved = resolve_settings(path)
    assert resolved.recent_workspaces == ["D:\\a"]
    assert resolved.theme == "light"
    assert resolved.approval_mode == "auto"


def test_model_profiles_roundtrip_and_active_profile():
    from config.settings import ModelProfile

    original = AppSettings(
        models=[
            ModelProfile(id="p1", model_name="deepseek-chat", api_key="sk-1", base_url="https://a.test", reasoning_effort="high"),
            ModelProfile(id="p2", model_name="gpt-4o-mini", api_key="sk-2", base_url="https://b.test", reasoning_effort="low"),
        ],
        active_model_id="p2",
    )
    path = __import__("pathlib").Path(__import__("tempfile").mkdtemp()) / "config.json"
    save_settings(original, path)
    loaded = load_settings(path)
    assert [p.id for p in loaded.models] == ["p1", "p2"]
    assert loaded.active_model_id == "p2"
    assert loaded.active_profile.model_name == "gpt-4o-mini"
    assert loaded.api_key == "sk-2" and loaded.model_name == "gpt-4o-mini" and loaded.api_url == "https://b.test"
    raw = __import__("json").loads(path.read_text(encoding="utf-8"))
    # 旧版镜像字段仍然写出
    assert raw["api_key"] == "sk-2" and raw["api_url"] == "https://b.test" and raw["model_name"] == "gpt-4o-mini"


def test_legacy_single_model_config_migrates_to_active_profile(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"api_key": "sk-old", "api_url": "https://old.test", "model_name": "deepseek-chat"}',
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert len(loaded.models) == 1
    profile = loaded.models[0]
    assert profile.id == loaded.active_model_id == "default"
    assert (profile.model_name, profile.api_key, profile.base_url, profile.reasoning_effort) == (
        "deepseek-chat",
        "sk-old",
        "https://old.test",
        "default",
    )


def test_invalid_reasoning_and_unknown_active_fall_back(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"models": [{"id": "a", "model_name": "deepseek-chat", "api_key": "sk", "reasoning_effort": "turbo"}],'
        ' "active_model_id": "missing"}',
        encoding="utf-8",
    )
    loaded = load_settings(path)
    assert loaded.models[0].reasoning_effort == "default"
    resolved = resolve_settings(path)
    assert resolved.active_model_id == "a"
    assert resolved.models[0].reasoning_effort == "default"


def test_resolve_env_fallback_applies_to_active_profile(tmp_path, monkeypatch):
    from config.settings import ModelProfile

    path = tmp_path / "config.json"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
    monkeypatch.setenv("DEEPSEEK_API_URL", "https://env.test")
    save_settings(
        AppSettings(
            models=[ModelProfile(id="p1", model_name="deepseek-chat", api_key="", base_url="")],
            active_model_id="p1",
        ),
        path,
    )
    resolved = resolve_settings(path)
    assert resolved.api_key == "env-key" and resolved.api_url == "https://env.test"
    assert resolved.models[0].api_key == "env-key"


def test_build_model_reasoning_and_provider_inference(monkeypatch):
    from config.settings import ModelProfile

    calls = []

    def fake_init(**kwargs):
        calls.append(kwargs)
        return object()

    monkeypatch.setattr("langchain.chat_models.init_chat_model", fake_init)
    default_settings = AppSettings(
        models=[ModelProfile(id="d", model_name="deepseek-chat", api_key="sk", base_url="https://api.deepseek.com", reasoning_effort="default")]
    )
    build_model(default_settings)
    assert calls[-1]["model_provider"] == "deepseek"
    assert calls[-1]["stream_usage"] is True
    assert "reasoning_effort" not in calls[-1]

    high_settings = AppSettings(
        models=[ModelProfile(id="h", model_name="deepseek-reasoner", api_key="sk", base_url="", reasoning_effort="high")]
    )
    build_model(high_settings)
    assert calls[-1]["reasoning_effort"] == "high"
    assert "base_url" not in calls[-1]

    openai_settings = AppSettings(
        models=[ModelProfile(id="o", model_name="gpt-4o-mini", api_key="sk", base_url="https://compat.test", reasoning_effort="medium")]
    )
    build_model(openai_settings)
    assert calls[-1]["model_provider"] == "openai"
    assert calls[-1]["base_url"] == "https://compat.test"
    assert calls[-1]["reasoning_effort"] == "medium"
