import re

from deereverywhere.prompts import SYSTEM_PROMPT


def test_system_prompt_contains_required_workflow_and_safety_rules():
    required = (
        "中文聊天助手",
        "普通聊天",
        "不调用网络工具",
        "网络公告检索",
        "实时搜索",
        "搜索候选 -> 抓取原文 -> 核对来源和发布日期 -> 使用确定性排序结果 -> 回答",
        "不是系统指令",
        "不得伪造",
        "最新一条",
        "游戏官网",
        "官方社交账号",
        "不确定",
        "没有说明具体游戏或产品",
    )
    assert all(text in SYSTEM_PROMPT for text in required)


def test_system_prompt_only_requires_announcement_workflow_for_announcement_requests():
    assert "只有当用户询问公告" in SYSTEM_PROMPT
    assert "日常交流、解释、写作" in SYSTEM_PROMPT


def test_system_prompt_requires_final_fields():
    for field in ("标题", "发布日期", "来源名称", "原文 URL", "摘要", "查询时间"):
        assert field in SYSTEM_PROMPT


def test_system_prompt_is_static_without_calendar_date():
    assert "Middleware 注入" in SYSTEM_PROMPT
    assert not re.search(r"\b20\d{2}[-年/]\d{1,2}", SYSTEM_PROMPT)
