from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from deereverywhere.config import PROJECT_ROOT, ConfigurationError, Settings, load_settings, print_config_summary


def test_missing_api_key_has_clear_safe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(ConfigurationError, match="缺少 DEEPSEEK_API_KEY"):
        load_settings(env_file=None)


def test_complete_config_prints_redacted_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env"
    # 测试值仅用于确认摘要不会泄露输入，不是真实 API key。
    secret = "test-only-secret-value"
    env_file.write_text(f"DEEPSEEK_API_KEY={secret}\n", encoding="utf-8")

    settings = load_settings(env_file=env_file)
    print_config_summary(settings)
    output = capsys.readouterr().out

    assert secret not in output
    assert '"model_provider": "deepseek"' in output
    assert '"model_api_key": "configured"' in output
    assert '"model_name": "deepseek-chat"' in output
    assert '"default_timezone": "Asia/Shanghai"' in output


def test_openai_provider_requires_openai_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("MODEL_PROVIDER=openai\n", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="缺少 OPENAI_API_KEY"):
        load_settings(env_file=env_file)


def test_openai_provider_prints_redacted_gpt_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env"
    secret = "test-only-openai-secret"
    env_file.write_text(
        f"MODEL_PROVIDER=openai\nOPENAI_API_KEY={secret}\nOPENAI_MODEL=gpt-5\n",
        encoding="utf-8",
    )

    settings = load_settings(env_file=env_file)
    print_config_summary(settings)
    output = capsys.readouterr().out

    assert secret not in output
    assert '"model_provider": "openai"' in output
    assert '"model_base_url": "https://api.openai.com/v1"' in output
    assert '"model_name": "gpt-5"' in output


def test_runtime_paths_resolve_inside_project() -> None:
    settings = Settings(deepseek_api_key="test-only-secret", _env_file=None)

    assert settings.sqlite_path == PROJECT_ROOT / ".runtime/deereverywhere.sqlite3"
    assert settings.output_dir == PROJECT_ROOT / "outputs"


def test_runtime_path_cannot_escape_project() -> None:
    with pytest.raises(ValidationError):
        Settings(deepseek_api_key="test-only-secret", sqlite_path="../outside.sqlite3", _env_file=None)


def test_sqlite_path_must_stay_in_project_runtime_directory() -> None:
    with pytest.raises(ValidationError, match="SQLITE_PATH must stay inside"):
        Settings(deepseek_api_key="test-only-secret", sqlite_path="outputs/chat.sqlite3", _env_file=None)


def test_context_compression_rounds_keep_recent_less_than_trigger() -> None:
    """验证压缩保留轮数必须小于触发轮数。"""
    with pytest.raises(ValidationError, match="KEEP_RECENT_ROUNDS"):
        Settings(
            deepseek_api_key="test-only-secret",
            context_compression_trigger_rounds=7,
            context_compression_keep_recent_rounds=7,
            _env_file=None,
        )
