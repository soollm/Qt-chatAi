"""将单条公告及正文图片安全保存为 Markdown 报告。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from deereverywhere.tools.fetch import Resolver, resolve_public_addresses, validate_public_url

ImageValidator = Callable[[str], Awaitable[None]]
_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}


@dataclass(frozen=True)
class ReportAnnouncement:
    title: str
    published_at: str | None
    source_name: str
    source_url: str
    official_evidence: tuple[str, ...] = ()
    summary: str = ""
    content_blocks: tuple[dict[str, str], ...] = ()
    queried_at: str = ""
    verification_note: str = "已核验官方来源和发布时间"


@dataclass(frozen=True)
class ReportResult:
    path: Path
    partial: bool
    image_warnings: tuple[str, ...] = field(default_factory=tuple)


def safe_title(value: str, max_length: int = 60) -> str:
    """执行 safe_title 对应的局部处理逻辑。"""
    normalized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", " ".join(value.split())).strip(" .-")
    return (normalized or "公告")[:max_length]


def _trusted_image_host(image_url: str, article_url: str, extra_hosts: set[str]) -> bool:
    """执行 _trusted_image_host 对应的局部处理逻辑。"""
    image_host = (urlsplit(image_url).hostname or "").lower()
    article_host = (urlsplit(article_url).hostname or "").lower()
    # 默认只信任原站及其子域；站点适配器可显式加入可信 CDN 域名。
    return bool(
        image_host
        and (image_host == article_host or image_host.endswith(f".{article_host}") or image_host in extra_hosts)
    )


async def _download_image(
    url: str,
    *,
    client: httpx.AsyncClient,
    max_bytes: int,
    resolver: Resolver,
) -> tuple[bytes, str]:
    """在安全边界内下载并校验资源。"""
    await validate_public_url(url, resolver=resolver)
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        if content_type not in _IMAGE_TYPES:
            raise ValueError("unsupported image content type")
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > max_bytes:
            raise ValueError("image exceeds size limit")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise ValueError("image exceeds size limit")
            chunks.append(chunk)
    return b"".join(chunks), _IMAGE_TYPES[content_type]


async def write_report(
    announcement: ReportAnnouncement,
    *,
    output_dir: Path,
    max_image_bytes: int,
    timeout_seconds: float,
    trusted_image_hosts: set[str] | None = None,
    client: httpx.AsyncClient | None = None,
    resolver: Resolver = resolve_public_addresses,
) -> ReportResult:
    """只写入单条公告；图片失败时保留原 URL 和失败说明。"""
    root = output_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.fromisoformat(announcement.queried_at).strftime("%Y%m%d-%H%M%S")
    report_dir = (root / f"{timestamp}-{safe_title(announcement.title)}").resolve()
    if not report_dir.is_relative_to(root):
        raise ValueError("report path escapes output directory")
    report_dir.mkdir(parents=True, exist_ok=True)
    images_dir = report_dir / "images"
    own_client = client is None
    active_client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds), follow_redirects=False)
    image_paths: dict[str, str] = {}
    hashes: dict[str, str] = {}
    warnings: list[str] = []
    try:
        image_index = 0
        for block in announcement.content_blocks:
            if block.get("kind") != "image":
                continue
            url = block.get("value", "")
            if url in image_paths:
                continue
            if urlsplit(url).scheme not in {"http", "https"} or not _trusted_image_host(
                url, announcement.source_url, trusted_image_hosts or set()
            ):
                warnings.append(f"图片未下载（来源不受信任）：{url}")
                continue
            try:
                body, extension = await _download_image(
                    url, client=active_client, max_bytes=max_image_bytes, resolver=resolver
                )
                digest = hashlib.sha256(body).hexdigest()
                if digest in hashes:
                    image_paths[url] = hashes[digest]
                    continue
                image_index += 1
                images_dir.mkdir(exist_ok=True)
                filename = f"{image_index:03d}-{digest[:12]}{extension}"
                path = images_dir / filename
                path.write_bytes(body)
                relative = f"images/{filename}"
                hashes[digest] = relative
                image_paths[url] = relative
            except (httpx.HTTPError, OSError, TimeoutError, ValueError) as exc:
                warnings.append(f"图片下载失败（{type(exc).__name__}）：{url}")
    finally:
        if own_client:
            await active_client.aclose()

    lines = [
        f"# {announcement.title}",
        "",
        f"- 发布日期：{announcement.published_at or '未知'}",
        f"- 来源：{announcement.source_name}",
        f"- 官方证据：{'；'.join(announcement.official_evidence) or '官方身份未确认'}",
        f"- 核验状态：{announcement.verification_note}",
        f"- 原文 URL：{announcement.source_url}",
        f"- 查询时间：{announcement.queried_at}",
        "",
        "## 摘要",
        "",
        announcement.summary or "无",
        "",
        "## 完整正文",
        "",
    ]
    for block in announcement.content_blocks:
        value = block.get("value", "").strip()
        if not value:
            continue
        if block.get("kind") == "image":
            if value in image_paths:
                lines.extend([f"![正文图片]({image_paths[value]})", ""])
            else:
                lines.extend([f"![正文图片下载失败]({value})", ""])
        elif block.get("kind") == "text":
            lines.extend([value, ""])
    if warnings:
        lines.extend(["## 图片说明", "", *(f"- {warning}" for warning in warnings), ""])
    report_path = report_dir / "公告.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return ReportResult(report_path.resolve(), bool(warnings), tuple(warnings))
