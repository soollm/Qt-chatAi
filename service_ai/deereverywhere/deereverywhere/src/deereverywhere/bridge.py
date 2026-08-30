"""供 Qt 客户端调用的 JSON Lines 标准输入输出桥。

设计边界：
1. 标准输入只接受一行一个 JSON 请求，标准输出只产生协议事件。
2. stderr 留给诊断信息，不能混入 Qt 用来解析事件的 stdout。
3. Python 进程常驻并复用 Agent、SQLite checkpointer 和记忆存储。
4. 请求由 Qt 串行发送，本模块仍保证每行只产生一个终止事件。

支持的请求：
- chat：运行一轮完整 Agent 对话。
- memory_state：只查询长期记忆开关和数量。
- session_list：读取轻量会话索引，不返回消息正文。
- session_history：读取指定 checkpoint 的可见历史消息。

支持的事件：
- status：Agent 或工具调用的非终止进度。
- memory：不含正文的长期记忆状态。
- sessions/history：会话索引或可展示历史。
- reply/error：一轮聊天的成功或失败终止事件。

安全约束：
- API key 只由 Settings 从本地环境加载，绝不进入协议。
- user_id 和 thread_id 必须满足字符白名单与长度上限。
- 工具消息、隐藏消息和网页载荷不会返回历史会话界面。
- 单次请求异常被转换为 error，不能导致常驻进程退出。
"""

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
    """校验一行客户端请求并返回规范字段。

    解析阶段同时验证请求类型、消息类型、长度以及两个标识符。
    可选字段会填入稳定默认值，字符串消息会移除首尾空白。
    函数不访问文件、数据库或网络，因此可用于协议边界的离线测试。

    Args:
        line: 从标准输入读取的单行 JSON 文本。
    Returns:
        只包含 type、message、user_id 和 thread_id 的规范字典。
    Raises:
        ValueError: JSON、请求类型、内容或标识符不符合协议。
        TypeError: message 存在但不是字符串。
    """
    # 先隔离 JSON 语法错误，避免把解析器内部异常直接暴露给 Qt。
    try:
        value = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ValueError("请求不是有效的 JSON") from exc
    # 类型白名单使未来新增请求必须显式实现对应的终止事件。
    supported_types = {"chat", "memory_state", "session_list", "session_history"}
    if not isinstance(value, dict) or value.get("type") not in supported_types:
        raise ValueError("请求类型无效")
    request_type = value["type"]
    message = value.get("message", "")
    user_id = value.get("user_id", "qt-client")
    thread_id = value.get("thread_id", f"qt-{user_id}")
    # chat 必须有正文；查询类请求允许使用空字符串占位。
    if not isinstance(message, str):
        raise TypeError("消息必须是字符串")
    if request_type == "chat" and not message.strip():
        raise ValueError("消息不能为空")
    if len(message) > 20_000:
        raise ValueError("消息过长，最多允许 20000 个字符")
    # 两个标识符会进入 SQLite configurable，必须拒绝控制字符和路径片段。
    if not isinstance(user_id, str) or not SAFE_ID.fullmatch(user_id):
        raise ValueError("user_id 格式无效")
    if not isinstance(thread_id, str) or not SAFE_ID.fullmatch(thread_id):
        raise ValueError("thread_id 格式无效")
    return {"type": request_type, "message": message.strip(), "user_id": user_id, "thread_id": thread_id}


def _memory_event(store: MemoryStore, user_id: str, *, enabled: bool, previous_count: int | None = None) -> dict:
    """生成不含记忆正文的状态事件。

    禁用记忆时不读取数据库并固定返回零条，避免界面误认为旧数据仍在使用。
    previous_count 省略时表示纯查询；提供时则用条目数量变化计算 changed。

    Args:
        store: 当前 SQLite 长期记忆存储。
        user_id: Settings 配置的记忆用户标识。
        enabled: 当前配置是否启用长期记忆中间件。
        previous_count: 本轮 Agent 执行前的可选条数。
    Returns:
        可直接序列化的 memory 协议事件。
    """
    count = len(store.list_facts(user_id)) if enabled else 0
    return {
        "type": "memory",
        "enabled": enabled,
        "count": count,
        "changed": previous_count is not None and count != previous_count,
    }


def _latest_ai_text(messages: list[object]) -> str | None:
    """取得当前轮最后一条可展示的模型文本。

    Agent 可能先产生带 tool_calls 的 AIMessage，再产生最终总结。
    倒序查找能稳定选中最终答案，同时避免把空工具规划显示给用户。

    Args:
        messages: 仅属于当前轮次的 LangChain 消息序列。
    Returns:
        去除首尾空白的最终文本；没有可展示消息时返回 None。
    """
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text.strip():
            return message.text.strip()
    return None


def _visible_history(messages: list[object], *, limit: int = 100) -> list[dict[str, str]]:
    """把 checkpoint 消息转换为 Qt 可展示的安全历史。

    仅保留真实 HumanMessage 和不含工具调用的最终 AIMessage。
    hide_from_ui 标记的记忆注入、压缩上下文等内部消息必须被排除。
    ToolMessage 可能包含完整网页载荷，因此永远不能进入界面历史。

    Args:
        messages: 从 LangGraph checkpoint 读取的完整消息列表。
        limit: 最多返回的最近消息数，防止一次加载阻塞 Qt。
    Returns:
        role/text 结构组成的按时间排序列表。
    """
    history: list[dict[str, str]] = []
    for message in messages:
        # 中间件注入的数据只供模型使用，不属于用户真实聊天记录。
        if getattr(message, "additional_kwargs", {}).get("hide_from_ui"):
            continue
        if isinstance(message, HumanMessage) and message.text.strip():
            history.append({"role": "user", "text": message.text.strip()})
        # 带工具调用的 AIMessage 是内部规划，最终回答才进入历史。
        elif isinstance(message, AIMessage) and not message.tool_calls and message.text.strip():
            history.append({"role": "assistant", "text": message.text.strip()})
    return history[-limit:]


async def _memory_reply(message: str, store: MemoryStore, user_id: str) -> str | None:
    """处理与 CLI 一致的长期记忆管理命令。

    该函数不调用模型，命令可以快速完成且不会写入聊天 checkpoint。
    普通文本返回 None，调用方随后继续进入完整 Agent 流程。

    Args:
        message: 已清理首尾空白的用户输入。
        store: 当前长期记忆存储。
        user_id: 配置的记忆用户标识。
    Returns:
        命令执行结果；输入不是记忆命令时返回 None。
    """
    # 查看命令主动返回正文；状态事件本身始终不包含记忆内容。
    if message == "/memory":
        facts = store.list_facts(user_id)
        if not facts:
            return "暂无长期记忆。"
        return "长期记忆：\n" + "\n".join(f"{fact.id} | {fact.category} | {fact.content}" for fact in facts)
    # 单条删除要求显式提供不可猜测的记忆 ID。
    if message.startswith("/forget "):
        fact_id = message.removeprefix("/forget ").strip()
        return "已删除。" if fact_id and store.delete(user_id, fact_id) else "未找到该记忆。"
    # 全量清空只作用于当前 memory_user_id，不影响其他用户。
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
    *,
    memory_user_id: str,
) -> None:
    """运行一轮 Agent，并发送进度、记忆状态与最终答复。

    函数先处理无需模型的记忆命令，再读取 checkpoint 的原消息数量。
    astream 的 updates 模式只用于生成进度，最终结果仍从持久状态快照读取。
    当前轮消息通过执行前后的数量差切片，避免把旧答案重复返回给 Qt。

    Args:
        agent: 已绑定模型、中间件、工具和 SQLite checkpointer 的 Agent。
        request: parse_request 返回的规范 chat 请求。
        settings: 已完成安全校验的 DeerEverywhere 配置。
        registry: 与 checkpoint 同库的轻量会话索引。
        memory_store: 当前长期记忆存储。
        emit: 异步 JSON 协议事件发送函数。
        memory_user_id: CLI 与 Qt 共用的长期记忆用户标识。
    """
    message = request["message"]
    thread_id = request["thread_id"]
    previous_memory_count = len(memory_store.list_facts(memory_user_id)) if settings.memory_enabled else 0
    # 本地管理命令不需要启动模型或工具循环。
    memory_text = await _memory_reply(message, memory_store, memory_user_id)
    if memory_text is not None:
        await emit(
            _memory_event(
                memory_store,
                memory_user_id,
                enabled=settings.memory_enabled,
                previous_count=previous_memory_count,
            )
        )
        await emit({"type": "reply", "text": memory_text})
        return

    # thread_id 决定短期会话，memory_user_id 决定跨线程长期事实。
    config = {"configurable": {"thread_id": thread_id, "user_id": memory_user_id}}
    before = await agent.aget_state(config)
    previous_count = len(before.values.get("messages", [])) if before.values else 0
    await emit({"type": "status", "text": "DeerEverywhere 正在思考……"})
    # 流式 updates 只抽取可读进度，不把原始模型或工具载荷发给 Qt。
    async for update in agent.astream(
        {"messages": [HumanMessage(content=message)]}, config=config, stream_mode="updates"
    ):
        for node, value in update.items():
            messages = value.get("messages", []) if isinstance(value, dict) else []
            for item in messages:
                # 工具规划仅公开名称，参数可能包含长查询或不可信 URL。
                if isinstance(item, AIMessage) and item.tool_calls:
                    names = "、".join(call["name"] for call in item.tool_calls)
                    await emit({"type": "status", "text": f"正在调用工具：{names}"})
                # 工具完成事件只公开状态，不公开抓取正文和 artifact。
                elif isinstance(item, ToolMessage):
                    status = "失败，继续尝试" if item.status == "error" else "完成"
                    await emit({"type": "status", "text": f"工具 {item.name or node}：{status}"})

    # Agent 完成后以 SQLite 状态为准，保证进度流遗漏不会影响最终答案。
    snapshot = await agent.aget_state(config)
    round_messages = list(snapshot.values.get("messages", []))[previous_count:]
    now = datetime.now(ZoneInfo(settings.default_timezone)).isoformat()
    registry.touch(thread_id, message, now)
    # 达到工具上限时复用线程内已有证据，否则报告只读取当前轮结果。
    report_messages = list(snapshot.values.get("messages", [])) if _hit_tool_limit(round_messages) else round_messages
    report = await _save_latest_report(report_messages, settings)
    answer = _latest_ai_text(round_messages)
    # 公告场景把确定生成的报告路径附在模型最终文本之后。
    if report is not None:
        status = "部分核实" if report.partial else "核实完成"
        report_text = f"{status}，报告已保存至：\n{report.path}"
        answer = f"{answer}\n\n{report_text}" if answer else report_text
    elif any(isinstance(item, ToolMessage) for item in round_messages) and not answer:
        answer = "本次检索没有得到可展示的结果，请换个关键词再试。"
    # reply 前先报告记忆条数变化，Qt 可按事件顺序更新进度。
    await emit(
        _memory_event(
            memory_store,
            memory_user_id,
            enabled=settings.memory_enabled,
            previous_count=previous_memory_count,
        )
    )
    await emit({"type": "reply", "text": answer or "DeerEverywhere 未返回文本内容。"})


async def run_bridge() -> int:
    """持续消费标准输入，维护单用户常驻 Agent 服务。

    配置只加载一次，缺失密钥时产生一个安全 error 后以代码 2 退出。
    第一条有效请求到达后再构建 Agent，后续请求复用模型和 SQLite 连接。
    同一进程禁止切换登录用户，防止队列中的会话选择跨用户泄漏。
    每个请求异常在最外层转换为 error，下一行请求仍可继续执行。

    Returns:
        管道正常关闭时返回 0，初始配置错误时返回 2。
    """
    # 配置异常信息已经由 config 模块脱敏，可以安全返回给 Qt。
    try:
        base_settings = load_settings()
    except ConfigurationError as exc:
        print(json.dumps({"type": "error", "message": str(exc)}, ensure_ascii=False), flush=True)
        return 2

    async def emit(event: dict[str, Any]) -> None:
        """以单行 UTF-8 JSON 输出一个协议事件。

        ensure_ascii=False 保留中文可读性，紧凑分隔符降低管道开销。
        flush=True 是常驻进程实时进度的必要条件，不能依赖缓冲区自动刷新。
        """
        print(json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)

    # Agent 延迟创建，但 checkpointer 在整个标准输入循环期间保持打开。
    agent = None
    active_user_id = ""
    async with AsyncSqliteSaver.from_conn_string(str(base_settings.sqlite_path)) as checkpointer:
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                request = parse_request(line)
                # 第一条请求确定进程所属用户，并初始化共享运行依赖。
                if agent is None:
                    active_user_id = request["user_id"]
                    settings = base_settings
                    registry = SessionRegistry(settings.sqlite_path)
                    memory_store = MemoryStore(settings.sqlite_path, max_facts=settings.memory_max_facts)
                    agent = create_announcement_agent(settings=settings, checkpointer=checkpointer)
                elif request["user_id"] != active_user_id:
                    raise ValueError("同一桥接进程不能切换登录用户，请重启客户端")
                # 状态查询不返回正文，并用 terminal 明确结束当前 Qt 队列项。
                if request["type"] == "memory_state":
                    event = _memory_event(
                        memory_store,
                        settings.memory_user_id,
                        enabled=settings.memory_enabled,
                    )
                    event["terminal"] = True
                    await emit(event)
                    continue
                # 会话列表只来自轻量索引，不反序列化所有 checkpoint。
                if request["type"] == "session_list":
                    await emit(
                        {
                            "type": "sessions",
                            "sessions": [
                                {
                                    "thread_id": session.thread_id,
                                    "title": session.title,
                                    "updated_at": session.updated_at,
                                }
                                for session in registry.list()
                            ],
                            "terminal": True,
                        }
                    )
                    continue
                # 单个会话历史经过可见性过滤后才允许进入 Qt。
                if request["type"] == "session_history":
                    config = {
                        "configurable": {
                            "thread_id": request["thread_id"],
                            "user_id": settings.memory_user_id,
                        }
                    }
                    snapshot = await agent.aget_state(config)
                    messages = list(snapshot.values.get("messages", [])) if snapshot.values else []
                    await emit(
                        {
                            "type": "history",
                            "thread_id": request["thread_id"],
                            "messages": _visible_history(messages),
                            "terminal": True,
                        }
                    )
                    continue
                # 其余合法类型只有 chat，进入完整 Agent 工作流。
                await process_chat(
                    agent,
                    request,
                    settings,
                    registry,
                    memory_store,
                    emit,
                    memory_user_id=settings.memory_user_id,
                )
            except Exception as exc:  # noqa: BLE001 - 协议边界必须隔离单次 Agent/网络失败，保持进程可用。
                await emit({"type": "error", "message": str(exc) or type(exc).__name__})
    return 0


def main() -> int:
    """设置 Windows UTF-8 管道并启动异步桥接循环。

    reconfigure 仅在解释器支持时调用，兼容测试替换的标准流对象。
    errors=replace 防止第三方网页标题中的非法字符使整个服务退出。

    Returns:
        run_bridge 返回的进程退出码。
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    return asyncio.run(run_bridge())


if __name__ == "__main__":
    raise SystemExit(main())
