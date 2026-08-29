"""需要显式启用的 DeepSeek 最小联网验收。"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI

from deereverywhere.agent import build_model, create_announcement_agent
from deereverywhere.config import load_settings
from deereverywhere.tools.echo import echo

pytestmark = pytest.mark.live


async def _close_model(model: ChatOpenAI) -> None:
    """显式释放客户端，避免 Windows 解释器退出时遗留网络资源。"""
    await model.root_async_client.close()
    model.root_client.close()


@pytest.mark.asyncio
async def test_deepseek_returns_text_and_completes_echo_tool_route() -> None:
    settings = load_settings()
    assert settings.model_provider == "deepseek"
    model = build_model(settings)
    agent = create_announcement_agent(model=model, tools=[echo])

    try:
        plain_response = await model.ainvoke("只回答：联网测试成功")
        result = await agent.ainvoke(
            {
                "messages": [
                    HumanMessage(
                        content=(
                            "你必须调用 echo 工具一次，参数 text 必须是“DeepSeek 工具联网测试”；"
                            "收到工具结果后用一句话确认完成。"
                        )
                    )
                ]
            }
        )
    finally:
        await _close_model(model)

    assert isinstance(plain_response, AIMessage)
    assert plain_response.text.strip()
    messages = result["messages"]
    tool_messages = [message for message in messages if isinstance(message, ToolMessage)]
    assert tool_messages
    assert tool_messages[0].name == "echo"
    assert tool_messages[0].content == "DeepSeek 工具联网测试"
    assert isinstance(messages[-1], AIMessage)
    assert messages[-1].text.strip()
