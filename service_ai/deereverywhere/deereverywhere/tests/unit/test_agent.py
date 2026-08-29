from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool

import deereverywhere.agent as agent_module
from deereverywhere.agent import build_compression_model, build_model, build_tools, create_announcement_agent
from deereverywhere.config import Settings
from deereverywhere.tools.echo import echo


class ToolCallingFakeModel(FakeMessagesListChatModel):
    """固定返回工具调用的测试模型，不会发起任何网络请求。"""

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable:
        # create_agent 在图内部绑定工具；假模型只需接受绑定并按固定响应运行。
        del tools, tool_choice, kwargs
        return self


def test_echo_tool_returns_input() -> None:
    assert echo.invoke({"text": "路由测试"}) == "路由测试"


def test_build_model_uses_deepseek_compatible_settings() -> None:
    settings = Settings(
        model_provider="deepseek",
        deepseek_api_key="test-only-key",
        deepseek_base_url="https://api.deepseek.example/v1",
        deepseek_model="deepseek-chat",
        _env_file=None,
    )

    model = build_model(settings)

    assert model.model_name == "deepseek-chat"
    assert str(model.openai_api_base) == "https://api.deepseek.example/v1"
    assert "test-only-key" not in repr(model)


def test_build_compression_model_uses_independent_model_and_budget() -> None:
    """验证压缩模型可独立配置且不绑定任何工具。"""
    settings = Settings(
        deepseek_api_key="test-only-key",
        context_compression_model="deepseek-chat",
        context_compression_max_tokens=1234,
        _env_file=None,
    )

    model = build_compression_model(settings)

    assert model.model_name == "deepseek-chat"
    assert model.max_tokens == 1234


def test_create_agent_routes_llm_to_tool_and_back_to_llm() -> None:
    model = ToolCallingFakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "echo",
                        "args": {"text": "来自模型的工具参数"},
                        "id": "echo-call-1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="echo 工具已执行，流程结束。"),
        ]
    )
    agent = create_announcement_agent(model=model, tools=[echo])

    result = agent.invoke({"messages": [HumanMessage(content="请调用 echo 工具")]})

    messages = result["messages"]
    assert [type(message) for message in messages] == [HumanMessage, AIMessage, ToolMessage, AIMessage]
    assert messages[1].tool_calls[0]["name"] == "echo"
    assert messages[2].name == "echo"
    assert messages[2].tool_call_id == "echo-call-1"
    assert messages[2].content == "来自模型的工具参数"
    assert messages[3].content == "echo 工具已执行，流程结束。"
    assert model.i == 0  # 两次模型调用后，假模型的响应索引按列表长度回绕。


def test_agent_can_chat_without_calling_tools() -> None:
    model = ToolCallingFakeModel(responses=[AIMessage(content="你好！今天想聊什么？")])
    agent = create_announcement_agent(model=model, tools=[echo])

    result = agent.invoke({"messages": [HumanMessage(content="你好")]})

    assert [type(message) for message in result["messages"]] == [HumanMessage, AIMessage]
    assert result["messages"][-1].content == "你好！今天想聊什么？"


def test_echo_is_not_exposed_by_production_toolset() -> None:
    assert [tool.name for tool in build_tools()] == ["web_search", "web_fetch"]


def test_agent_module_does_not_implement_a_manual_while_loop() -> None:
    source = inspect.getsource(agent_module)
    tree = ast.parse(source)

    assert not any(isinstance(node, ast.While) for node in ast.walk(tree))
