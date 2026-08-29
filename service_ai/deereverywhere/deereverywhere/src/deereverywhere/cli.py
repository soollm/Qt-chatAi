"""DeerEverywhere 单次查询与交互式命令行入口。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from deereverywhere.agent import create_announcement_agent
from deereverywhere.config import ConfigurationError, Settings, load_settings
from deereverywhere.services.markdown import ReportAnnouncement, ReportResult, write_report
from deereverywhere.services.memory import MemoryStore


@dataclass(frozen=True)
class SessionInfo:
    thread_id: str
    title: str
    updated_at: str


class SessionRegistry:
    """checkpoint 同库的轻量会话索引，不复制或记录消息正文。"""

    def __init__(self, db_path: Path) -> None:
        """初始化当前对象及其运行依赖。"""
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cli_sessions (thread_id TEXT PRIMARY KEY, title TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        """创建 SQLite 数据库连接。"""
        return sqlite3.connect(self.db_path, timeout=10)

    def list(self) -> list[SessionInfo]:
        """执行 list 对应的局部处理逻辑。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT thread_id, title, updated_at FROM cli_sessions ORDER BY updated_at DESC"
            ).fetchall()
        return [SessionInfo(*row) for row in rows]

    def touch(self, thread_id: str, title: str, updated_at: str) -> None:
        """执行 touch 对应的局部处理逻辑。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO cli_sessions VALUES (?, ?, ?) ON CONFLICT(thread_id) DO UPDATE SET updated_at=excluded.updated_at",
                (thread_id, title[:80], updated_at),
            )


def _is_exit_command(value: str) -> bool:
    """识别中英文退出命令，避免把关闭请求继续发送给模型。"""
    normalized = "".join(value.strip().casefold().split())
    return normalized in {"exit", "quit", "退出", "关闭ai", "关闭助手", "再见"}


def _show_sessions(sessions: list[SessionInfo]) -> None:
    """执行 _show_sessions 对应的局部处理逻辑。"""
    if not sessions:
        print("暂无历史会话。")
        return
    print("历史会话：")
    for index, session in enumerate(sessions, start=1):
        print(f"  {index}. {session.title} | {session.updated_at} | {session.thread_id}")


def _select_thread(sessions: list[SessionInfo]) -> str:
    """按当前规则选择最合适的结果。"""
    _show_sessions(sessions)
    if not sessions:
        return str(uuid.uuid4())
    choice = input("输入序号继续会话，直接回车创建新会话：").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(sessions):
        return sessions[int(choice) - 1].thread_id
    return str(uuid.uuid4())


def _parse_date(value: object) -> datetime | None:
    """解析输入内容并返回规范化结果。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _fetch_payload(messages: list[object]) -> dict | None:
    """优先选择证据完整的结果；证据不足时也保留已抓到正文的候选。"""
    candidates: list[tuple[bool, bool, float, int, dict]] = []
    for message in messages:
        if not isinstance(message, ToolMessage) or message.name != "web_fetch":
            continue
        if isinstance(message.artifact, dict):
            payload = message.artifact
        else:
            try:
                payload = json.loads(message.text)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if payload.get("status") == "success":
            published = _parse_date(payload.get("published_at_raw"))
            not_future = bool(published and published <= datetime.now(published.tzinfo))
            # 只要拿到正文即可生成部分报告；官方证据和可靠日期用于优先级与最新性说明。
            if payload.get("content_blocks"):
                candidates.append(
                    (
                        bool(payload.get("official_evidence")),
                        not_future,
                        published.timestamp() if not_future and published else 0,
                        len(candidates),
                        payload,
                    )
                )
    return max(candidates, default=(False, False, 0, 0, None), key=lambda item: item[:4])[4]


def _extractive_summary(payload: dict, *, max_chars: int = 400) -> str:
    """只从最终选中公告正文生成摘录，避免混入其他候选或模型推测。"""
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        text = "\n".join(
            str(block.get("value", "")) for block in payload.get("content_blocks") or () if block.get("kind") == "text"
        )
    compact = " ".join(text.split())
    if not compact:
        return "未提取到可用的正文摘要。"
    suffix = "……" if len(compact) > max_chars else ""
    return f"正文摘录：{compact[:max_chars]}{suffix}"


async def _stream_query(agent, query: str, thread_id: str, *, user_id: str = "local-cli") -> list[object]:
    # 预留稳定 user_id，未来扩展多用户时无需改变 checkpoint 的 configurable 形态。
    """执行 _stream_query 对应的局部处理逻辑。"""
    config = {"configurable": {"thread_id": thread_id, "user_id": user_id}}
    before = await agent.aget_state(config)
    previous_count = len(before.values.get("messages", [])) if before.values else 0
    print("正在检索并核验……")
    async for update in agent.astream(
        {"messages": [HumanMessage(content=query)]}, config=config, stream_mode="updates"
    ):
        for node, value in update.items():
            messages = value.get("messages", []) if isinstance(value, dict) else []
            for message in messages:
                if isinstance(message, AIMessage) and message.tool_calls:
                    print("调用工具：" + "、".join(call["name"] for call in message.tool_calls))
                elif isinstance(message, ToolMessage):
                    status = "失败，可继续尝试其他候选" if message.status == "error" else "完成"
                    print(f"工具 {message.name or node}：{status}")
    snapshot = await agent.aget_state(config)
    messages = list(snapshot.values.get("messages", []))[previous_count:]
    chat_text = _final_chat_text(messages)
    if chat_text:
        print(f"助手：{chat_text}")
    return messages


def _final_chat_text(messages: list[object]) -> str | None:
    """普通聊天显示最终模型文本；公告工具链仍只在完成时显示报告路径。"""
    if any(isinstance(message, ToolMessage) and message.name in {"web_search", "web_fetch"} for message in messages):
        return None
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text.strip():
            return message.text.strip()
    return None


def _hit_tool_limit(messages: list[object]) -> bool:
    """判断当前轮是否因本地工具循环限制而需要复用线程内已有证据。"""
    for message in messages:
        if isinstance(message, AIMessage) and "本地工具循环限制" in message.text:
            return True
        if isinstance(message, ToolMessage) and "tool_loop_limit" in message.text:
            return True
    return False


def _handle_memory_command(command: str, store: MemoryStore, user_id: str) -> bool:
    """处理本地记忆管理命令；返回是否已经消费该输入。"""
    if command == "/memory":
        facts = store.list_facts(user_id)
        if not facts:
            print("暂无长期记忆。")
        else:
            print("长期记忆：")
            for fact in facts:
                print(f"  {fact.id} | {fact.category} | {fact.content}")
        return True
    if command.startswith("/forget "):
        fact_id = command.removeprefix("/forget ").strip()
        print("已删除。" if fact_id and store.delete(user_id, fact_id) else "未找到该记忆。")
        return True
    if command == "/memory-clear":
        count = store.clear(user_id)
        print(f"已清空 {count} 条长期记忆。")
        return True
    return False


async def _save_latest_report(messages: list[object], settings: Settings) -> ReportResult | None:
    """执行 _save_latest_report 对应的局部处理逻辑。"""
    payload = _fetch_payload(messages)
    if payload is None:
        return None
    queried_at = datetime.now(ZoneInfo(settings.default_timezone)).isoformat()
    source_url = payload.get("final_url") or payload.get("requested_url")
    published = _parse_date(payload.get("published_at_raw"))
    valid_published = bool(published and published <= datetime.now(published.tzinfo))
    verified = bool(payload.get("official_evidence")) and valid_published
    report = ReportAnnouncement(
        title=payload.get("title") or "未命名公告",
        published_at=payload.get("published_at_raw"),
        source_name=payload.get("source_name") or (urlsplit(source_url).hostname or "未知来源"),
        source_url=source_url,
        official_evidence=tuple(payload.get("official_evidence") or ()),
        # 报告证据只取确定性选中的抓取结果；模型回答不作为事实来源写回报告。
        summary=_extractive_summary(payload),
        content_blocks=tuple(payload.get("content_blocks") or ()),
        queried_at=queried_at,
        verification_note=(
            "已核验官方来源和发布时间" if verified else "最新性未完全核实；已按当前成功抓取的原文生成部分报告"
        ),
    )
    trusted_image_hosts: set[str] = set()
    if (urlsplit(source_url).hostname or "").endswith("bilibili.com"):
        for image_url in payload.get("image_urls") or ():
            image_host = (urlsplit(image_url).hostname or "").lower()
            if image_host == "hdslb.com" or image_host.endswith(".hdslb.com"):
                trusted_image_hosts.add(image_host)
    if (urlsplit(source_url).hostname or "").endswith("mihoyo.com"):
        for image_url in payload.get("image_urls") or ():
            image_host = (urlsplit(image_url).hostname or "").lower()
            if image_host == "mihoyo.com" or image_host.endswith(".mihoyo.com"):
                trusted_image_hosts.add(image_host)
    result = await write_report(
        report,
        output_dir=settings.output_dir,
        max_image_bytes=settings.max_image_bytes,
        timeout_seconds=settings.request_timeout_seconds,
        trusted_image_hosts=trusted_image_hosts,
    )
    # 日期或官方身份证据缺失时报告仍落盘，但必须标记为部分成功。
    if not verified:
        return ReportResult(result.path, True, result.image_warnings)
    return result


async def run(query: str | None = None) -> int:
    """运行命令行会话主流程。"""
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    registry = SessionRegistry(settings.sqlite_path)
    memory_store = MemoryStore(settings.sqlite_path, max_facts=settings.memory_max_facts)
    sessions = registry.list()
    if query is None:
        thread_id = _select_thread(sessions)
    else:
        _show_sessions(sessions)
        thread_id = str(uuid.uuid4())

    async with AsyncSqliteSaver.from_conn_string(str(settings.sqlite_path)) as checkpointer:
        agent = create_announcement_agent(settings=settings, checkpointer=checkpointer)
        first_query = True
        while True:
            if query is None:
                user_query = (await asyncio.to_thread(input, "你：")).strip()
                if _is_exit_command(user_query):
                    print("已退出 DeerEverywhere。")
                    break
                if not user_query:
                    continue
                if _handle_memory_command(user_query, memory_store, settings.memory_user_id):
                    continue
            else:
                user_query = query
            messages = await _stream_query(
                agent,
                user_query,
                thread_id,
                user_id=settings.memory_user_id,
            )
            now = datetime.now(ZoneInfo(settings.default_timezone)).isoformat()
            registry.touch(thread_id, user_query if first_query else "继续会话", now)
            first_query = False
            report_messages = messages
            if _hit_tool_limit(messages):
                # 达到限制时模型会基于上一轮证据总结；报告层也应读取同一线程的历史抓取结果。
                config = {
                    "configurable": {
                        "thread_id": thread_id,
                        "user_id": settings.memory_user_id,
                    }
                }
                snapshot = await agent.aget_state(config)
                report_messages = list(snapshot.values.get("messages", []))
            result = await _save_latest_report(report_messages, settings)
            if result is None:
                used_web_tool = any(
                    isinstance(message, ToolMessage) and message.name in {"web_search", "web_fetch"}
                    for message in messages
                )
                if used_web_tool:
                    print("未生成报告：最新性未完全核实（缺少带正文和日期证据的可核验公告原文）。")
            else:
                status = "部分成功" if result.partial else "成功"
                print(f"{status}：报告已保存至 {result.path}")
            if query is not None:
                break
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows 传统 GBK 终端无法表示部分网页标题；统一 UTF-8，避免报告已生成却在打印路径时崩溃。
    """解析入口参数并返回进程退出码。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="中文聊天与网络公告检索助手")
    parser.add_argument("query", nargs="*", help="单次查询；省略时进入交互模式")
    args = parser.parse_args(argv)
    query = " ".join(args.query).strip() or None
    return asyncio.run(run(query))


if __name__ == "__main__":
    raise SystemExit(main())
