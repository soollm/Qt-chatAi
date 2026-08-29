"""公告 Agent 的 LangGraph 装配入口。"""

from __future__ import annotations

from collections.abc import Sequence

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI

from deereverywhere.config import Settings
from deereverywhere.middleware import (
    AnnouncementIntentMiddleware,
    ContextCompressionMiddleware,
    DynamicContextMiddleware,
    InputSanitizationMiddleware,
    LoopDetectionMiddleware,
    MemoryMiddleware,
    SourcePolicyMiddleware,
    ToolErrorHandlingMiddleware,
    ToolOutputBudgetMiddleware,
)
from deereverywhere.prompts import SYSTEM_PROMPT
from deereverywhere.services.memory import MemoryStore
from deereverywhere.state import AnnouncementAgentState
from deereverywhere.tools.fetch import web_fetch
from deereverywhere.tools.search import web_search


def build_model(settings: Settings) -> ChatOpenAI:
    """根据配置创建唯一的聊天模型实例。"""
    # DeepSeek 与 OpenAI 都使用 OpenAI-compatible 接口，但密钥和地址严格按提供商选择。
    if settings.model_provider == "deepseek":
        api_key = settings.deepseek_api_key
        base_url = settings.deepseek_base_url
        model_name = settings.deepseek_model
    else:
        api_key = settings.openai_api_key
        base_url = settings.openai_base_url
        model_name = settings.openai_model

    # Settings 已校验当前提供商的 key；此断言只帮助类型检查器收窄 Optional 类型。
    assert api_key is not None
    return ChatOpenAI(
        api_key=api_key,
        base_url=str(base_url),
        model=model_name,
        timeout=settings.request_timeout_seconds,
        max_retries=2,
        temperature=0,
    )


def build_compression_model(settings: Settings) -> ChatOpenAI:
    """创建无工具权限、低随机性的专用对话压缩模型。"""
    if settings.model_provider == "deepseek":
        api_key = settings.deepseek_api_key
        base_url = settings.deepseek_base_url
        default_model = settings.deepseek_model
    else:
        api_key = settings.openai_api_key
        base_url = settings.openai_base_url
        default_model = settings.openai_model
    assert api_key is not None
    return ChatOpenAI(
        api_key=api_key,
        base_url=str(base_url),
        model=settings.context_compression_model or default_model,
        timeout=settings.request_timeout_seconds,
        max_retries=1,
        max_tokens=settings.context_compression_max_tokens,
        temperature=0,
    )


def build_tools() -> list[BaseTool]:
    """构建当前阶段可用的最小工具集。"""
    return [web_search, web_fetch]


def build_middlewares(
    settings: Settings,
    *,
    compression_model: BaseChatModel | None = None,
) -> list[AgentMiddleware]:
    """按安全边界的固定顺序构建 Middleware；列表首项是最外层。"""
    # 顺序：区分数据边界 -> 注入时间/记忆 -> 控制上下文 -> 限制来源 -> 收敛异常 -> 阻止循环。
    middlewares: list[AgentMiddleware] = [
        InputSanitizationMiddleware(),
        DynamicContextMiddleware(settings.default_timezone),
        AnnouncementIntentMiddleware(),
    ]
    # 压缩 Middleware 排在记忆之前，使反向 after_agent 阶段先提取长期记忆、再删除旧上下文。
    if settings.context_compression_enabled:
        middlewares.append(
            ContextCompressionMiddleware(
                compression_model or build_compression_model(settings),
                trigger_rounds=settings.context_compression_trigger_rounds,
                keep_recent_rounds=settings.context_compression_keep_recent_rounds,
                max_input_chars=settings.context_compression_max_input_chars,
            )
        )
    if settings.memory_enabled:
        memory_store = MemoryStore(settings.sqlite_path, max_facts=settings.memory_max_facts)
        middlewares.append(
            MemoryMiddleware(
                memory_store,
                user_id=settings.memory_user_id,
                max_injection_chars=settings.memory_max_injection_chars,
            )
        )
    middlewares.extend(
        [
            ToolOutputBudgetMiddleware(),
            SourcePolicyMiddleware(),
            ToolErrorHandlingMiddleware(),
            LoopDetectionMiddleware(max_calls=settings.max_tool_calls, repeat_limit=2),
        ]
    )
    return middlewares


def create_announcement_agent(
    model: BaseChatModel | None = None,
    *,
    settings: Settings | None = None,
    compression_model: BaseChatModel | None = None,
    tools: Sequence[BaseTool] | None = None,
    checkpointer=None,
):
    """使用 LangChain 工厂创建并编译公告 Agent 图。"""
    if model is None:
        if settings is None:
            raise ValueError("settings is required when model is not provided")
        model = build_model(settings)

    # 模型与工具之间的循环完全交给 create_agent 生成的 LangGraph 图处理。
    middlewares = build_middlewares(settings, compression_model=compression_model) if settings is not None else []
    return create_agent(
        model=model,
        tools=list(tools) if tools is not None else build_tools(),
        middleware=middlewares,
        system_prompt=SYSTEM_PROMPT,
        state_schema=AnnouncementAgentState,
        checkpointer=checkpointer,
        name="announcement_assistant",
    )
