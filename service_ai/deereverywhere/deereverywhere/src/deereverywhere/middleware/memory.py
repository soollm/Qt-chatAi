"""参照 DeerFlow 的用户级记忆注入与对话后更新 Middleware。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain.agents.middleware.types import ModelResponse
from langgraph.config import get_config
from langgraph.runtime import Runtime

from deereverywhere.services.memory import MemoryStore


class MemoryMiddleware(AgentMiddleware):
    """请求前注入用户记忆，Agent 完成后只学习显式偏好和纠正。"""

    def __init__(self, store: MemoryStore, *, user_id: str, max_injection_chars: int = 4_000) -> None:
        """初始化当前对象及其运行依赖。"""
        self.store = store
        self.user_id = user_id
        self.max_injection_chars = max_injection_chars

    def _inject(self, request: ModelRequest) -> ModelRequest:
        """执行 _inject 对应的局部处理逻辑。"""
        memory = self.store.render(self.user_id, max_chars=self.max_injection_chars)
        if not memory:
            return request
        prompt = f"{request.system_prompt}\n\n{memory}" if request.system_prompt else memory
        return request.override(system_prompt=prompt)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        """包装同步模型调用并应用当前中间件规则。"""
        return handler(self._inject(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        """包装异步模型调用并应用当前中间件规则。"""
        memory = await asyncio.to_thread(self.store.render, self.user_id, max_chars=self.max_injection_chars)
        if memory:
            prompt = f"{request.system_prompt}\n\n{memory}" if request.system_prompt else memory
            request = request.override(system_prompt=prompt)
        return await handler(request)

    @staticmethod
    def _thread_id() -> str | None:
        """执行 _thread_id 对应的局部处理逻辑。"""
        try:
            return get_config().get("configurable", {}).get("thread_id")
        except RuntimeError:
            return None

    def after_agent(self, state: dict[str, Any], runtime: Runtime) -> dict[str, Any] | None:
        """在 Agent 完成后同步更新长期记忆。"""
        self.store.learn(self.user_id, state.get("messages", []), source_thread_id=self._thread_id())
        return None

    async def aafter_agent(self, state: dict[str, Any], runtime: Runtime) -> dict[str, Any] | None:
        """在 Agent 完成后异步更新长期记忆。"""
        await asyncio.to_thread(
            self.store.learn,
            self.user_id,
            state.get("messages", []),
            source_thread_id=self._thread_id(),
        )
        return None
