from __future__ import annotations

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph

import deereverywhere.state as state_module
from deereverywhere.state import AnnouncementAgentState, merge_unique_urls


def test_merge_unique_urls_preserves_order_without_mutating_inputs() -> None:
    current = ["https://example.com/first", "https://example.com/shared"]
    update = ["https://example.com/shared", "https://example.com/second"]

    result = merge_unique_urls(current, update)

    assert result == [
        "https://example.com/first",
        "https://example.com/shared",
        "https://example.com/second",
    ]
    assert current == ["https://example.com/first", "https://example.com/shared"]
    assert update == ["https://example.com/shared", "https://example.com/second"]


def test_state_graph_reducers_merge_cross_node_updates() -> None:
    def discover(_: AnnouncementAgentState) -> dict[str, object]:
        return {
            "candidate_urls": ["https://example.com/a", "https://example.com/shared"],
            "visited_urls": ["https://example.com/search"],
            "tool_call_count": 1,
        }

    def verify(_: AnnouncementAgentState) -> dict[str, object]:
        return {
            "candidate_urls": ["https://example.com/shared", "https://example.com/b"],
            "visited_urls": ["https://example.com/search", "https://example.com/a"],
            "tool_call_count": 2,
        }

    builder = StateGraph(AnnouncementAgentState)
    builder.add_node("discover", discover)
    builder.add_node("verify", verify)
    builder.add_edge(START, "discover")
    builder.add_edge("discover", "verify")
    builder.add_edge("verify", END)

    result = builder.compile().invoke({"messages": []})

    assert result["candidate_urls"] == [
        "https://example.com/a",
        "https://example.com/shared",
        "https://example.com/b",
    ]
    assert result["visited_urls"] == ["https://example.com/search", "https://example.com/a"]
    assert result["tool_call_count"] == 3


def test_state_round_trips_through_langgraph_serializer() -> None:
    state: AnnouncementAgentState = {
        "messages": [],
        "candidate_urls": ["https://example.com/announcement"],
        "visited_urls": ["https://example.com"],
        "tool_call_count": 2,
    }
    serializer = JsonPlusSerializer()

    serialized = serializer.dumps_typed(state)
    restored = serializer.loads_typed(serialized)

    assert restored == state


def test_state_module_has_no_mutable_session_globals() -> None:
    # 会话数据只能存在于 LangGraph state 中，模块级列表或字典会造成线程串话。
    mutable_globals = {
        name: value
        for name, value in vars(state_module).items()
        if not name.startswith("__") and isinstance(value, (dict, list, set))
    }

    assert mutable_globals == {}
