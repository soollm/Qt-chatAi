"""DeerEverywhere 的最小 LangGraph 会话状态。"""

from __future__ import annotations

import operator
from collections.abc import Iterable
from typing import Annotated, NotRequired

from langchain.agents import AgentState


def merge_unique_urls(current: Iterable[str] | None, update: Iterable[str] | None) -> list[str]:
    """按首次出现顺序合并 URL，并去除节点间的重复结果。"""
    # reducer 不修改输入列表，避免 LangGraph 分支共享同一可变对象时互相污染。
    merged: list[str] = []
    seen: set[str] = set()
    for url in (*tuple(current or ()), *tuple(update or ())):
        normalized = url.strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            merged.append(normalized)
    return merged


class AnnouncementAgentState(AgentState):
    """公告 Agent 中确实需要跨图节点保存的状态。"""

    # 搜索节点可以分批追加候选，去重 reducer 防止后一次更新覆盖已有 URL。
    candidate_urls: NotRequired[Annotated[list[str], merge_unique_urls]]
    # 已访问 URL 同样按首次访问顺序保留，便于循环检测和结果核验。
    visited_urls: NotRequired[Annotated[list[str], merge_unique_urls]]
    # 每个节点只提交本次新增调用数，由 reducer 汇总整轮调用次数。
    tool_call_count: NotRequired[Annotated[int, operator.add]]
    # 当前线程早期对话的结构化摘要；与跨线程长期记忆分开保存。
    conversation_summary: NotRequired[str]
