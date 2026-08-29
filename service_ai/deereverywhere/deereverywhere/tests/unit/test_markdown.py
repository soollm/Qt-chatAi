import ipaddress
from datetime import UTC, datetime

import httpx
import pytest

from deereverywhere.services.markdown import ReportAnnouncement, safe_title, write_report


async def public_resolver(_hostname, _port):
    return {ipaddress.ip_address("93.184.216.34")}


@pytest.mark.asyncio
async def test_report_keeps_full_blocks_and_downloads_images_in_place(tmp_path):
    async def handler(request):
        if request.url.path.endswith("bad.png"):
            return httpx.Response(200, headers={"content-type": "text/html"}, text="not image")
        if request.url.path.endswith("large.png"):
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"x" * 101)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"same-image")

    report = ReportAnnouncement(
        title="最新公告:测试/安全",
        published_at="2025-01-01T10:00:00+08:00",
        source_name="游戏官网",
        source_url="https://game.example.com/news/1",
        official_evidence=("官网域名",),
        summary="这是摘要",
        content_blocks=(
            {"kind": "text", "value": "第一段完整正文"},
            {"kind": "image", "value": "https://game.example.com/a.png"},
            {"kind": "text", "value": "第二段完整正文"},
            {"kind": "image", "value": "https://game.example.com/copy.png"},
            {"kind": "image", "value": "https://game.example.com/bad.png"},
            {"kind": "image", "value": "https://game.example.com/large.png"},
        ),
        queried_at=datetime(2025, 1, 2, tzinfo=UTC).isoformat(),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await write_report(
            report,
            output_dir=tmp_path / "outputs",
            max_image_bytes=100,
            timeout_seconds=5,
            client=client,
            resolver=public_resolver,
        )
    text = result.path.read_text(encoding="utf-8")
    assert result.partial
    assert text.index("第一段完整正文") < text.index("images/001-") < text.index("第二段完整正文")
    assert "这是摘要" in text and "游戏官网" in text and "官网域名" in text
    assert len(list((result.path.parent / "images").iterdir())) == 1
    assert result.path.is_relative_to((tmp_path / "outputs").resolve())


def test_safe_title_removes_windows_path_characters():
    value = safe_title('  测试<>:"/\\|?* 标题  ')
    assert value == "测试--------- 标题"
