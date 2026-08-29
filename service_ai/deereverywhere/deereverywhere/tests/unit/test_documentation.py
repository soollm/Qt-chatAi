"""锁定源码函数中文说明覆盖率。"""

import ast
from pathlib import Path


def test_every_source_function_has_chinese_explanation() -> None:
    """确保每个函数有说明，且中文说明覆盖率不低于 30%。"""
    root = Path(__file__).resolve().parents[2] / "src" / "deereverywhere"
    functions: list[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    missing: list[str] = []
    chinese_count = 0
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            functions.append((path, node))
            docstring = ast.get_docstring(node)
            if not docstring:
                missing.append(f"{path.relative_to(root)}:{node.lineno}:{node.name}")
            elif any("\u4e00" <= char <= "\u9fff" for char in docstring):
                chinese_count += 1

    assert not missing, "缺少函数说明：" + ", ".join(missing)
    assert functions and chinese_count / len(functions) >= 0.3
