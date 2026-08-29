import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from deereverywhere.agent import create_announcement_agent
from deereverywhere.cli import (
    SessionRegistry,
    _extractive_summary,
    _fetch_payload,
    _final_chat_text,
    _handle_memory_command,
    _hit_tool_limit,
    _is_exit_command,
    _select_thread,
    _stream_query,
)
from deereverywhere.services.memory import MemoryStore


def test_session_registry_persists_and_orders_history(tmp_path):
    path = tmp_path / "runtime.sqlite3"
    registry = SessionRegistry(path)
    registry.touch("one", "第一个会话", "2025-01-01T00:00:00+08:00")
    registry.touch("two", "第二个会话", "2025-01-02T00:00:00+08:00")
    sessions = SessionRegistry(path).list()
    assert [item.thread_id for item in sessions] == ["two", "one"]
    assert sessions[0].title == "第二个会话"


def test_cli_can_select_history_or_create_new(monkeypatch):
    sessions = [type("Session", (), {"thread_id": "existing", "title": "历史", "updated_at": "now"})()]
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")
    assert _select_thread(sessions) == "existing"
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert _select_thread(sessions) != "existing"


def test_cli_accepts_chinese_and_english_exit_commands():
    for command in ("exit", "EXIT", "quit", " Quit ", "退出", "关闭AI", "关闭 ai", "再见"):
        assert _is_exit_command(command)
    assert not _is_exit_command("退出登录的方法")


def test_cli_memory_commands_are_user_scoped(tmp_path, capsys):
    store = MemoryStore(tmp_path / "runtime.sqlite3")
    fact = store.remember("alice", "摘要简短", category="preference")
    store.remember("bob", "摘要详细", category="preference")

    assert _handle_memory_command("/memory", store, "alice")
    assert "摘要简短" in capsys.readouterr().out
    assert _handle_memory_command(f"/forget {fact.id}", store, "alice")
    assert store.list_facts("alice") == []
    assert _handle_memory_command("/memory-clear", store, "bob")
    assert store.list_facts("bob") == []


def test_cli_only_prints_chat_text_when_no_web_tool_was_used():
    chat = [HumanMessage(content="你好"), AIMessage(content="你好，很高兴见到你。")]
    assert _final_chat_text(chat) == "你好，很高兴见到你。"

    announcement = [
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {}, "id": "1", "type": "tool_call"}]),
        ToolMessage(content="{}", name="web_search", tool_call_id="1"),
        AIMessage(content="公告结果"),
    ]
    assert _final_chat_text(announcement) is None


def test_cli_detects_tool_limit_for_history_report_fallback():
    assert _hit_tool_limit([AIMessage(content="已触发 DeerEverywhere 本地工具循环限制")])
    assert _hit_tool_limit([ToolMessage(content='{"code":"tool_loop_limit"}', name="web_search", tool_call_id="1")])
    assert not _hit_tool_limit([AIMessage(content="普通聊天")])


@pytest.mark.asyncio
async def test_cli_streams_two_chat_turns_in_the_same_thread(capsys):
    agent = create_announcement_agent(
        model=FakeMessagesListChatModel(
            responses=[AIMessage(content="你好！"), AIMessage(content="我们刚才打过招呼。")]
        ),
        tools=[],
        checkpointer=InMemorySaver(),
    )

    first = await _stream_query(agent, "你好", "chat-thread")
    second = await _stream_query(agent, "我们刚才聊了什么？", "chat-thread")

    assert first[-1].content == "你好！"
    assert second[-1].content == "我们刚才打过招呼。"
    output = capsys.readouterr().out
    assert "助手：你好！" in output
    assert "助手：我们刚才打过招呼。" in output


def test_fetch_payload_selects_newest_valid_date_not_last_call():
    newer = {
        "status": "success",
        "title": "新",
        "published_at_raw": "2025-01-02T00:00:00+08:00",
        "content_blocks": [{"kind": "text", "value": "正文"}],
        "official_evidence": ["平台官网认证；UID=1"],
    }
    older = {
        "status": "success",
        "title": "旧",
        "published_at_raw": "2025-01-01T00:00:00+08:00",
        "content_blocks": [{"kind": "text", "value": "正文"}],
        "official_evidence": ["平台官网认证；UID=1"],
    }
    messages = [
        ToolMessage(content="limited", artifact=newer, name="web_fetch", tool_call_id="1"),
        ToolMessage(content="limited", artifact=older, name="web_fetch", tool_call_id="2"),
    ]
    assert _fetch_payload(messages)["title"] == "新"


def test_fetch_payload_filters_newer_unverified_account():
    unverified = {
        "status": "success",
        "title": "普通账号的新内容",
        "published_at_raw": "2025-01-03T00:00:00+08:00",
        "content_blocks": [{"kind": "text", "value": "搬运正文"}],
        "official_evidence": [],
    }
    verified = {
        "status": "success",
        "title": "官方公告",
        "published_at_raw": "2025-01-02T00:00:00+08:00",
        "content_blocks": [{"kind": "text", "value": "官方正文"}],
        "official_evidence": ["Bilibili 平台认证；UID=42"],
    }
    messages = [
        ToolMessage(content="limited", artifact=unverified, name="web_fetch", tool_call_id="1"),
        ToolMessage(content="limited", artifact=verified, name="web_fetch", tool_call_id="2"),
    ]
    assert _fetch_payload(messages)["title"] == "官方公告"


def test_fetch_payload_keeps_unverified_body_as_partial_candidate():
    payload = {
        "status": "success",
        "title": "同名普通账号",
        "published_at_raw": "2025-01-02T00:00:00+08:00",
        "content_blocks": [{"kind": "text", "value": "正文"}],
        "official_evidence": [],
    }
    messages = [ToolMessage(content="limited", artifact=payload, name="web_fetch", tool_call_id="1")]
    assert _fetch_payload(messages)["title"] == "同名普通账号"


def test_extractive_summary_only_uses_selected_body():
    payload = {
        "text": "第一段正文。\n第二段正文。",
        "content_blocks": [{"kind": "text", "value": "不应重复"}],
    }
    summary = _extractive_summary(payload)
    assert summary == "正文摘录：第一段正文。 第二段正文。"
    assert "接口失败" not in summary


@pytest.mark.asyncio
async def test_sqlite_checkpoint_restores_same_thread_after_reopen(tmp_path):
    path = tmp_path / "checkpoint.sqlite3"
    config = {"configurable": {"thread_id": "recover-me"}}
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        first = create_announcement_agent(
            model=FakeMessagesListChatModel(responses=[AIMessage(content="第一次回答")]),
            tools=[],
            checkpointer=saver,
        )
        await first.ainvoke({"messages": [HumanMessage(content="第一次问题")]}, config=config)

    SessionRegistry(path).touch("recover-me", "可恢复会话", "2025-01-01T00:00:00+08:00")
    assert SessionRegistry(path).list()[0].thread_id == "recover-me"

    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        resumed = create_announcement_agent(
            model=FakeMessagesListChatModel(responses=[AIMessage(content="继续回答")]),
            tools=[],
            checkpointer=saver,
        )
        result = await resumed.ainvoke({"messages": [HumanMessage(content="继续追问")]}, config=config)
    assert [message.content for message in result["messages"]] == ["第一次问题", "第一次回答", "继续追问", "继续回答"]


@pytest.mark.asyncio
async def test_two_thread_ids_do_not_share_messages(tmp_path):
    path = tmp_path / "isolated.sqlite3"
    first_config = {"configurable": {"thread_id": "thread-one"}}
    second_config = {"configurable": {"thread_id": "thread-two"}}
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        agent = create_announcement_agent(
            model=FakeMessagesListChatModel(responses=[AIMessage(content="一号回答"), AIMessage(content="二号回答")]),
            tools=[],
            checkpointer=saver,
        )
        first = await agent.ainvoke({"messages": [HumanMessage(content="一号问题")]}, config=first_config)
        second = await agent.ainvoke({"messages": [HumanMessage(content="二号问题")]}, config=second_config)
    assert [message.content for message in first["messages"]] == ["一号问题", "一号回答"]
    assert [message.content for message in second["messages"]] == ["二号问题", "二号回答"]


def test_unit_agent_accepts_in_memory_checkpointer():
    agent = create_announcement_agent(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="完成")]),
        tools=[],
        checkpointer=InMemorySaver(),
    )
    result = agent.invoke(
        {"messages": [HumanMessage(content="测试")]},
        config={"configurable": {"thread_id": "memory-test"}},
    )
    assert result["messages"][-1].content == "完成"
