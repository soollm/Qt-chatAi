"""仅用于验证 LangGraph 工具路由的测试工具。"""

from langchain_core.tools import tool


@tool
def echo(text: str) -> str:
    """原样返回输入文本，用于验证模型到工具节点的路由。"""
    return text
