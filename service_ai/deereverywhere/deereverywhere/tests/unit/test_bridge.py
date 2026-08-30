"""Qt JSON Lines 桥接协议的离线单元测试。

测试只覆盖确定性的协议校验、历史过滤和记忆状态组装，
不启动真实模型、不访问网络，也不读取项目的正式 SQLite。
每个用例使用最小输入验证一个边界，失败时容易定位协议回归。
"""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from deereverywhere.bridge import _latest_ai_text, _memory_event, _visible_history, parse_request
from deereverywhere.services.memory import MemoryStore


def test_parse_request_accepts_qt_chat() -> None:
    """聊天请求应清理正文，并按用户生成默认 thread_id。

    该行为保证 Qt 没有显式选择历史会话时仍能稳定续接默认线程。
    """
    request = parse_request(json.dumps({"type": "chat", "message": " 你好 ", "user_id": "wxchat-7"}))
    assert request == {
        "type": "chat",
        "message": "你好",
        "user_id": "wxchat-7",
        "thread_id": "qt-wxchat-7",
    }


def test_parse_memory_state_request() -> None:
    """记忆状态查询不需要消息正文，但仍应保留规范公共字段。

    空 message 是协议占位，不会被当作一轮聊天发送给模型。
    """
    request = parse_request(json.dumps({"type": "memory_state", "user_id": "wxchat-7"}))
    assert request["type"] == "memory_state"
    assert request["message"] == ""


def test_parse_session_history_request() -> None:
    """历史加载请求必须原样保留已通过白名单校验的 thread_id。

    Qt 后续会用同一个标识继续该 checkpoint 会话。
    """
    request = parse_request(json.dumps({"type": "session_history", "user_id": "wxchat-7", "thread_id": "cli-thread-1"}))
    assert request["thread_id"] == "cli-thread-1"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"type": "other", "message": "你好"},
        {"type": "chat", "message": ""},
        {"type": "chat", "message": "你好", "user_id": "非法 用户"},
    ],
)
def test_parse_request_rejects_invalid_payload(payload: dict) -> None:
    """协议边界应拒绝缺失类型、未知类型、空聊天和非法用户标识。

    参数化用例确保不同错误入口都不会被默认为普通 chat 请求。
    """
    with pytest.raises(ValueError):
        parse_request(json.dumps(payload, ensure_ascii=False))


def test_latest_ai_text_ignores_tool_call_message() -> None:
    """最终文本提取必须跳过仅包含工具规划的 AIMessage。

    用户界面只应收到 Agent 完成工具循环后的自然语言答案。
    """
    messages = [
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {}, "id": "1"}]),
        AIMessage(content="最终回答"),
    ]
    assert _latest_ai_text(messages) == "最终回答"


def test_visible_history_excludes_tools_and_tool_call_messages() -> None:
    """历史转换只保留真实用户消息与最终助手答案。

    工具规划不应作为空白助手气泡暴露到 Qt 会话历史。
    """
    messages = [
        HumanMessage(content="问题"),
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {}, "id": "1"}]),
        AIMessage(content="答案"),
    ]
    assert _visible_history(messages) == [
        {"role": "user", "text": "问题"},
        {"role": "assistant", "text": "答案"},
    ]


def test_memory_event_reports_count_and_change(tmp_path) -> None:
    """记忆事件应返回当前用户条数并识别本轮数量变化。

    临时 SQLite 保证测试不会读取或修改开发者的真实长期记忆。
    """
    store = MemoryStore(tmp_path / "memory.sqlite3")
    store.remember("wxchat-7", "偏好官方网站")
    assert _memory_event(store, "wxchat-7", enabled=True, previous_count=0) == {
        "type": "memory",
        "enabled": True,
        "count": 1,
        "changed": True,
    }
