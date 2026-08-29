"""供 Qt 客户端调用的 JSON Lines 标准输入输出桥。"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from deereverywhere.agent import create_announcement_agent
from deereverywhere.cli import SessionRegistry, _hit_tool_limit, _save_latest_report
from deereverywhere.config import ConfigurationError, Settings, load_settings
from deereverywhere.services.memory import MemoryStore

EventSink = Callable[[dict[str, Any]], Awaitable[None]]
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def parse_request(line: str) -> dict[str, str]:
    """校验一行客户端请求并返回规范字段。"""
    try:
        value = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ValueError("请求不是有效的 JSON") from exc
    if not isinstance(value, dict) or value.get("type") != "chat":
        raise ValueError("仅支持 type=chat 的请求")
    message = value.get("message")
    user_id = value.get("user_id", "qt-client")
    thread_id = value.get("thread_id", f"qt-{user_id}")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("消息不能为空")
    if len(message) > 20_000:
        raise ValueError("消息过长，最多允许 20000 个字符")
    if not isinstance(user_id, str) or not SAFE_ID.fullmatch(user_id):
        raise ValueError("user_id 格式无效")
    if not isinstance(thread_id, str) or not SAFE_ID.fullmatch(thread_id):
        raise ValueError("thread_id 格式无效")
    return {"message": message.strip(), "user_id": user_id, "thread_id": thread_id}


def _latest_ai_text(messages: list[object]) -> str | None:
    """取得当前轮最后一条不含工具调用的模型文本。"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text.strip():
            return message.text.strip()
    return None


async def _memory_reply(message: str, store: MemoryStore, user_id: str) -> str | None:
    """处理 Qt 端可用的长期记忆管理命令。"""
    if message == "/memory":
        facts = store.list_facts(user_id)
        if not facts:
            return "暂无长期记忆。"
        return "长期记忆：\n" + "\n".join(f"{fact.id} | {fact.category} | {fact.content}" for fact in facts)
    if message.startswith("/forget "):
        fact_id = message.removeprefix("/forget ").strip()
        return "已删除。" if fact_id and store.delete(user_id, fact_id) else "未找到该记忆。"
    if message == "/memory-clear":
        return f"已清空 {store.clear(user_id)} 条长期记忆。"
    return None


async def process_chat(
    agent: Any,
    request: dict[str, str],
    settings: Settings,
    registry: SessionRegistry,
    memory_store: MemoryStore,
    emit: EventSink,
) -> None:
    """运行一轮 Agent，并将进度及最终答复发送给 Qt。"""
    message = request["message"]
    user_id = request["user_id"]
    thread_id = request["thread_id"]
    memory_text = await _memory_reply(message, memory_store, user_id)
    if memory_text is not None:
        await emit({"type": "reply", "text": memory_text})
        return

    config = {"configurable": {"thread_id": thread_id, "user_id": user_id}}
    before = await agent.aget_state(config)
    previous_count = len(before.values.get("messages", [])) if before.values else 0
    await emit({"type": "status", "text": "DeerEverywhere 正在思考……"})
    async for update in agent.astream(
        {"messages": [HumanMessage(content=message)]}, config=config, stream_mode="updates"
    ):
        for node, value in update.items():
            messages = value.get("messages", []) if isinstance(value, dict) else []
            for item in messages:
                if isinstance(item, AIMessage) and item.tool_calls:
                    names = "、".join(call["name"] for call in item.tool_calls)
                    await emit({"type": "status", "text": f"正在调用工具：{names}"})
                elif isinstance(item, ToolMessage):
                    status = "失败，继续尝试" if item.status == "error" else "完成"
                    await emit({"type": "status", "text": f"工具 {item.name or node}：{status}"})

    snapshot = await agent.aget_state(config)
    round_messages = list(snapshot.values.get("messages", []))[previous_count:]
    now = datetime.now(ZoneInfo(settings.default_timezone)).isoformat()
    registry.touch(thread_id, message, now)
    report_messages = list(snapshot.values.get("messages", [])) if _hit_tool_limit(round_messages) else round_messages
    report = await _save_latest_report(report_messages, settings)
    answer = _latest_ai_text(round_messages)
    if report is not None:
        status = "部分核实" if report.partial else "核实完成"
        report_text = f"{status}，报告已保存至：\n{report.path}"
        answer = f"{answer}\n\n{report_text}" if answer else report_text
    elif any(isinstance(item, ToolMessage) for item in round_messages) and not answer:
        answer = "本次检索没有得到可展示的结果，请换个关键词再试。"
    await emit({"type": "reply", "text": answer or "DeerEverywhere 未返回文本内容。"})


async def run_bridge() -> int:
    """持续消费标准输入中的 JSON 行，直到客户端关闭管道。"""
    try:
        base_settings = load_settings()
    except ConfigurationError as exc:
        print(json.dumps({"type": "error", "message": str(exc)}, ensure_ascii=False), flush=True)
        return 2

    async def emit(event: dict[str, Any]) -> None:
        """以单行 UTF-8 JSON 输出一个桥接事件。"""
        print(json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)

    agent = None
    active_user_id = ""
    async with AsyncSqliteSaver.from_conn_string(str(base_settings.sqlite_path)) as checkpointer:
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                request = parse_request(line)
                if agent is None:
                    active_user_id = request["user_id"]
                    settings = base_settings.model_copy(update={"memory_user_id": active_user_id})
                    registry = SessionRegistry(settings.sqlite_path)
                    memory_store = MemoryStore(settings.sqlite_path, max_facts=settings.memory_max_facts)
                    agent = create_announcement_agent(settings=settings, checkpointer=checkpointer)
                elif request["user_id"] != active_user_id:
                    raise ValueError("同一桥接进程不能切换登录用户，请重启客户端")
                await process_chat(agent, request, settings, registry, memory_store, emit)
            except Exception as exc:  # noqa: BLE001 - 协议边界必须隔离单次 Agent/网络失败，保持进程可用。
                await emit({"type": "error", "message": str(exc) or type(exc).__name__})
    return 0


def main() -> int:
    """设置 UTF-8 管道并启动异步桥接主循环。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    return asyncio.run(run_bridge())


if __name__ == "__main__":
    raise SystemExit(main())
