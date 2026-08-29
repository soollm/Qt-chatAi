"""从本地环境加载并校验应用配置。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AnyHttpUrl, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = PROJECT_ROOT / ".runtime"
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


class ConfigurationError(RuntimeError):
    """可以安全展示给用户的配置错误，不包含密钥原文。"""


def _project_path(value: Path, field_name: str) -> Path:
    # 相对路径统一锚定项目根目录，避免启动目录变化时把运行数据写到别处。
    """执行 _project_path 对应的局部处理逻辑。"""
    candidate = value if value.is_absolute() else PROJECT_ROOT / value
    resolved = candidate.resolve()
    # SQLite、输出文件等运行数据必须留在 deereverywhere 目录内。
    if not resolved.is_relative_to(PROJECT_ROOT):
        raise ValueError(f"{field_name} must stay inside {PROJECT_ROOT}")
    return resolved


class Settings(BaseSettings):
    """DeerEverywhere 运行时配置。"""

    # 固定从项目自己的 .env 读取配置，同时允许系统环境变量覆盖本地值。
    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    model_provider: Literal["deepseek", "openai"] = "deepseek"
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: AnyHttpUrl = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    openai_api_key: SecretStr | None = None
    openai_base_url: AnyHttpUrl = "https://api.openai.com/v1"
    openai_model: str = "gpt-5"

    search_provider: Literal["ddgs"] = "ddgs"
    browser_cookie_enabled: bool = True
    request_timeout_seconds: float = Field(default=30, gt=0, le=120)
    max_candidates: int = Field(default=10, ge=2, le=50)
    max_tool_calls: int = Field(default=8, ge=1, le=50)
    max_body_bytes: int = Field(default=2_000_000, ge=1_024, le=20_000_000)
    max_image_bytes: int = Field(default=10_000_000, ge=1_024, le=50_000_000)
    sqlite_path: Path = Path(".runtime/deereverywhere.sqlite3")
    output_dir: Path = Path("outputs")
    default_timezone: str = "Asia/Shanghai"
    memory_enabled: bool = True
    memory_user_id: str = Field(default="local-cli", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    memory_max_facts: int = Field(default=100, ge=1, le=1_000)
    memory_max_injection_chars: int = Field(default=4_000, ge=200, le=20_000)
    context_compression_enabled: bool = True
    context_compression_model: str | None = None
    context_compression_trigger_rounds: int = Field(default=7, ge=3, le=50)
    context_compression_keep_recent_rounds: int = Field(default=2, ge=1, le=20)
    context_compression_max_tokens: int = Field(default=1_500, ge=200, le=8_000)
    context_compression_max_input_chars: int = Field(default=20_000, ge=1_000, le=100_000)

    @field_validator("deepseek_api_key", "openai_api_key", mode="before")
    @classmethod
    def normalize_api_key(cls, value: object) -> object:
        # 空字符串视为未配置，后续只校验当前启用的模型提供商。
        """校验并规范化输入参数。"""
        if value is None:
            return None
        if not isinstance(value, (str, SecretStr)):
            raise TypeError("API key must be a string")
        raw_value = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not raw_value.strip():
            return None
        return value

    @field_validator("deepseek_model", "openai_model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        """校验并规范化输入参数。"""
        if not value:
            raise ValueError("model name cannot be empty")
        return value

    @model_validator(mode="after")
    def validate_provider_api_key(self) -> Settings:
        # 未选中的提供商可以不配置密钥，避免用户被迫同时配置两套服务。
        """校验并规范化输入参数。"""
        if self.model_provider == "deepseek" and self.deepseek_api_key is None:
            raise ValueError("DEEPSEEK_API_KEY is required for MODEL_PROVIDER=deepseek")
        if self.model_provider == "openai" and self.openai_api_key is None:
            raise ValueError("OPENAI_API_KEY is required for MODEL_PROVIDER=openai")
        if self.context_compression_keep_recent_rounds >= self.context_compression_trigger_rounds:
            raise ValueError("CONTEXT_COMPRESSION_KEEP_RECENT_ROUNDS must be less than trigger rounds")
        return self

    @field_validator("context_compression_model", mode="before")
    @classmethod
    def normalize_optional_model(cls, value: object) -> object:
        """把空压缩模型名转换为跟随主模型的默认配置。"""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("sqlite_path")
    @classmethod
    def validate_sqlite_path(cls, value: Path) -> Path:
        """校验并规范化输入参数。"""
        resolved = _project_path(value, "SQLITE_PATH")
        # CLI checkpoint 和会话索引必须集中在本项目的 .runtime，避免污染源码或写到仓库外。
        if not resolved.is_relative_to(RUNTIME_DIR):
            raise ValueError(f"SQLITE_PATH must stay inside {RUNTIME_DIR}")
        return resolved

    @field_validator("output_dir")
    @classmethod
    def validate_output_dir(cls, value: Path) -> Path:
        """校验并规范化输入参数。"""
        return _project_path(value, "OUTPUT_DIR")

    @field_validator("default_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        """校验并规范化输入参数。"""
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    def sanitized_summary(self) -> dict[str, str | bool | float | int]:
        """返回可安全打印的配置摘要。"""
        # 摘要只展示当前提供商，且绝不读取或返回 SecretStr 的原始值。
        if self.model_provider == "deepseek":
            model_base_url = self.deepseek_base_url
            model_name = self.deepseek_model
        else:
            model_base_url = self.openai_base_url
            model_name = self.openai_model
        return {
            "model_provider": self.model_provider,
            "model_api_key": "configured",
            "model_base_url": str(model_base_url),
            "model_name": model_name,
            "search_provider": self.search_provider,
            "browser_cookie_enabled": self.browser_cookie_enabled,
            "request_timeout_seconds": self.request_timeout_seconds,
            "max_candidates": self.max_candidates,
            "max_tool_calls": self.max_tool_calls,
            "max_body_bytes": self.max_body_bytes,
            "max_image_bytes": self.max_image_bytes,
            "sqlite_path": str(self.sqlite_path),
            "output_dir": str(self.output_dir),
            "default_timezone": self.default_timezone,
            "memory_enabled": self.memory_enabled,
            "memory_user_id": self.memory_user_id,
            "memory_max_facts": self.memory_max_facts,
            "memory_max_injection_chars": self.memory_max_injection_chars,
            "context_compression_enabled": self.context_compression_enabled,
            "context_compression_model": self.context_compression_model or "same-as-main-model",
            "context_compression_trigger_rounds": self.context_compression_trigger_rounds,
            "context_compression_keep_recent_rounds": self.context_compression_keep_recent_rounds,
            "context_compression_max_tokens": self.context_compression_max_tokens,
            "context_compression_max_input_chars": self.context_compression_max_input_chars,
        }


def load_settings(*, env_file: str | Path | None = DEFAULT_ENV_FILE) -> Settings:
    """加载配置，并将校验失败转换成可安全展示的错误。"""
    try:
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        # 不直接输出 Pydantic 原始异常，防止未来某个字段的输入值被带入日志。
        invalid_fields = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
        error_messages = {str(error["msg"]) for error in exc.errors()}
        if any("DEEPSEEK_API_KEY" in message for message in error_messages):
            raise ConfigurationError(
                f"缺少 DEEPSEEK_API_KEY：请在本地配置文件 {DEFAULT_ENV_FILE} 中填写有效密钥。"
            ) from None
        if any("OPENAI_API_KEY" in message for message in error_messages):
            raise ConfigurationError(
                f"缺少 OPENAI_API_KEY：请在本地配置文件 {DEFAULT_ENV_FILE} 中填写有效密钥。"
            ) from None
        fields = ", ".join(sorted(invalid_fields)) or "unknown"
        raise ConfigurationError(f"配置校验失败，请检查这些字段：{fields}") from None


def print_config_summary(settings: Settings) -> None:
    """以 JSON 格式打印不含敏感信息的配置摘要。"""
    print(json.dumps(settings.sanitized_summary(), ensure_ascii=False, indent=2))


def main() -> int:
    """解析入口参数并返回进程退出码。"""
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    print_config_summary(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
