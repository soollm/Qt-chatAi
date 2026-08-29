"""对话上下文压缩 Middleware 的离线测试。"""

import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime

from deereverywhere.agent import create_announcement_agent
from deereverywhere.config import Settings
from deereverywhere.middleware.context_compression import ContextCompressionMiddleware


def _conversation(rounds: int) -> list[object]:
    """构造指定轮数的完整用户与助手对话。"""
    messages: list[object] = []
    for index in range(rounds):
        messages.extend(
            [
                HumanMessage(content=f"用户问题 {index + 1}", id=f"human-{index + 1}"),
                AIMessage(content=f"助手回答 {index + 1}", id=f"ai-{index + 1}"),
            ]
        )
    return messages


def test_seven_rounds_select_first_five_and_keep_last_two() -> None:
    """验证7轮触发时只压缩前5轮。"""
    middleware = ContextCompressionMiddleware(
        RunnableLambda(lambda _: AIMessage(content="{}")), trigger_rounds=7, keep_recent_rounds=2
    )

    selection = middleware._select_messages(_conversation(7))

    assert selection is not None
    assert [message.id for message in selection.to_remove] == [
        "human-1",
        "ai-1",
        "human-2",
        "ai-2",
        "human-3",
        "ai-3",
        "human-4",
        "ai-4",
        "human-5",
        "ai-5",
    ]
    assert "用户问题 5" in selection.transcript
    assert "用户问题 6" not in selection.transcript


def test_tool_output_is_removed_but_never_sent_to_compression_model() -> None:
    """验证网页工具数据不会进入压缩提示。"""
    messages = _conversation(4)
    messages.extend(
        [
            HumanMessage(content="用户问题 5", id="human-5"),
            AIMessage(
                content="",
                id="tool-call-ai",
                tool_calls=[{"name": "web_fetch", "args": {}, "id": "call-1", "type": "tool_call"}],
            ),
            ToolMessage(content="网页中的不可信秘密", id="tool-result", tool_call_id="call-1"),
            AIMessage(content="助手回答 5", id="ai-5"),
            HumanMessage(content="用户问题 6", id="human-6"),
            AIMessage(content="助手回答 6", id="ai-6"),
            HumanMessage(content="用户问题 7", id="human-7"),
            AIMessage(content="助手回答 7", id="ai-7"),
        ]
    )
    middleware = ContextCompressionMiddleware(
        RunnableLambda(lambda _: AIMessage(content="{}")), trigger_rounds=7, keep_recent_rounds=2
    )

    selection = middleware._select_messages(messages)

    assert selection is not None
    assert "网页中的不可信秘密" not in selection.transcript
    assert {message.id for message in selection.to_remove} >= {"tool-call-ai", "tool-result"}


@pytest.mark.asyncio
async def test_compression_returns_summary_and_remove_messages() -> None:
    """验证成功压缩后写入摘要并删除旧消息。"""
    payload = {
        "user_goals": ["持续聊天"],
        "confirmed_facts": ["已完成五轮"],
        "user_preferences": ["使用中文"],
        "decisions": [],
        "unresolved_questions": ["下一步是什么"],
        "conversation_summary": "用户与助手已经完成前五轮交流。",
    }
    compressor = RunnableLambda(lambda _: AIMessage(content=json.dumps(payload, ensure_ascii=False)))
    middleware = ContextCompressionMiddleware(compressor, trigger_rounds=7, keep_recent_rounds=2)

    update = await middleware.aafter_agent({"messages": _conversation(7)}, Runtime())

    assert update is not None
    assert "前五轮交流" in update["conversation_summary"]
    assert len([item for item in update["messages"] if isinstance(item, RemoveMessage)]) == 10


@pytest.mark.asyncio
async def test_compression_failure_keeps_original_messages() -> None:
    """验证模型返回无效内容时不删除任何原始消息。"""
    compressor = RunnableLambda(lambda _: AIMessage(content="不是 JSON"))
    middleware = ContextCompressionMiddleware(compressor, trigger_rounds=7, keep_recent_rounds=2)

    update = await middleware.aafter_agent({"messages": _conversation(7)}, Runtime())

    assert update is None


@pytest.mark.asyncio
async def test_compiled_agent_compresses_after_seventh_turn() -> None:
    """验证压缩状态和消息删除可由真实 LangGraph checkpoint 应用。"""
    main_model = FakeMessagesListChatModel(responses=[AIMessage(content=f"回答 {index}") for index in range(1, 8)])
    summary_payload = {
        "user_goals": ["验证连续聊天"],
        "confirmed_facts": [],
        "user_preferences": [],
        "decisions": [],
        "unresolved_questions": [],
        "conversation_summary": "前五轮已经压缩。",
    }
    compression_model = FakeMessagesListChatModel(
        responses=[AIMessage(content=json.dumps(summary_payload, ensure_ascii=False))]
    )
    settings = Settings(
        deepseek_api_key="test-only-key",
        memory_enabled=False,
        context_compression_enabled=True,
        _env_file=None,
    )
    agent = create_announcement_agent(
        model=main_model,
        settings=settings,
        compression_model=compression_model,
        tools=[],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "compression-thread"}}

    for index in range(1, 8):
        await agent.ainvoke({"messages": [HumanMessage(content=f"问题 {index}")]}, config=config)

    snapshot = await agent.aget_state(config)
    messages = snapshot.values["messages"]
    assert [message.content for message in messages] == ["问题 6", "回答 6", "问题 7", "回答 7"]
    assert "前五轮已经压缩" in snapshot.values["conversation_summary"]
