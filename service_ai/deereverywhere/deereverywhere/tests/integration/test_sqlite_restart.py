from __future__ import annotations

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from deereverywhere.agent import create_announcement_agent
from deereverywhere.cli import SessionRegistry


@pytest.mark.asyncio
async def test_temporary_sqlite_lists_and_restores_thread_after_restart(tmp_path):
    database = tmp_path / "process-restart.sqlite3"
    config = {"configurable": {"thread_id": "integration-thread"}}
    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        agent = create_announcement_agent(
            model=FakeMessagesListChatModel(responses=[AIMessage(content="初次回答")]),
            tools=[],
            checkpointer=saver,
        )
        await agent.ainvoke({"messages": [HumanMessage(content="初次问题")]}, config=config)
    SessionRegistry(database).touch("integration-thread", "集成测试会话", "2026-08-21T12:00:00+08:00")

    assert SessionRegistry(database).list()[0].thread_id == "integration-thread"
    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        restarted = create_announcement_agent(
            model=FakeMessagesListChatModel(responses=[AIMessage(content="重启后回答")]),
            tools=[],
            checkpointer=saver,
        )
        result = await restarted.ainvoke({"messages": [HumanMessage(content="重启后追问")]}, config=config)
    assert [message.content for message in result["messages"]] == ["初次问题", "初次回答", "重启后追问", "重启后回答"]
