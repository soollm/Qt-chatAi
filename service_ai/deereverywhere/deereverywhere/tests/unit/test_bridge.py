import json

import pytest
from langchain_core.messages import AIMessage

from deereverywhere.bridge import _latest_ai_text, parse_request


def test_parse_request_accepts_qt_chat() -> None:
    request = parse_request(json.dumps({"type": "chat", "message": " 你好 ", "user_id": "wxchat-7"}))
    assert request == {"message": "你好", "user_id": "wxchat-7", "thread_id": "qt-wxchat-7"}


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
    with pytest.raises(ValueError):
        parse_request(json.dumps(payload, ensure_ascii=False))


def test_latest_ai_text_ignores_tool_call_message() -> None:
    messages = [
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {}, "id": "1"}]),
        AIMessage(content="最终回答"),
    ]
    assert _latest_ai_text(messages) == "最终回答"
