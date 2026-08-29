"""使用 selectolax 清洗 HTML 并保留公告正文的内容顺序。"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

from selectolax.parser import HTMLParser, Node


@dataclass(frozen=True)
class ContentBlock:
    """正文中的文本或图片节点，供 Markdown 层按原顺序重建。"""

    kind: str
    value: str


@dataclass(frozen=True)
class ReadableDocument:
    title: str | None
    text: str
    blocks: tuple[ContentBlock, ...]
    image_urls: tuple[str, ...]


JUNK_SELECTORS = (
    "script",
    "style",
    "noscript",
    "svg",
    "nav",
    "footer",
    "header",
    "aside",
    "广告",
    ".ad",
    ".ads",
    ".advertisement",
    ".recommend",
    ".recommendation",
    ".share",
    ".comments",
)
ARTICLE_SELECTORS = ("article", "main", '[role="main"]', ".article", ".post-content", ".entry-content")


def _image_url(node: Node, base_url: str) -> str | None:
    """按懒加载常见属性顺序选择真实图片地址。"""
    for attribute in ("src", "data-src", "data-original", "data-lazy-src", "data-url"):
        value = (node.attributes.get(attribute) or "").strip()
        if value and not value.startswith("data:"):
            return urljoin(base_url, value)
    srcset = (node.attributes.get("srcset") or node.attributes.get("data-srcset") or "").strip()
    if srcset:
        return urljoin(base_url, srcset.split(",", 1)[0].strip().split(" ", 1)[0])
    return None


def _select_article_root(tree: HTMLParser) -> Node:
    """按当前规则选择最合适的结果。"""
    for selector in ARTICLE_SELECTORS:
        node = tree.css_first(selector)
        if node is not None:
            return node
    return tree.body or tree.root


def _walk_blocks(node: Node, base_url: str, blocks: list[ContentBlock], images: list[str]) -> None:
    """深度优先遍历正文树，文本和图片在列表中保持原始顺序。"""
    tag = node.tag
    if tag == "img":
        image_url = _image_url(node, base_url)
        if image_url:
            blocks.append(ContentBlock("image", image_url))
            images.append(image_url)
        return
    if tag in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre"}:
        text = node.text(separator=" ", strip=True)
        if text:
            blocks.append(ContentBlock("text", text))
    for child in node.iter():
        _walk_blocks(child, base_url, blocks, images)


def clean_html(html: str, *, base_url: str) -> ReadableDocument:
    """同步清洗 HTML；调用方应使用 `asyncio.to_thread`。"""
    tree = HTMLParser(html)
    title_node = tree.css_first("title")
    title = title_node.text(strip=True) if title_node is not None else None
    for selector in JUNK_SELECTORS:
        for node in tree.css(selector):
            node.decompose()
    root = _select_article_root(tree)
    blocks: list[ContentBlock] = []
    images: list[str] = []
    _walk_blocks(root, base_url, blocks, images)
    text = "\n\n".join(block.value for block in blocks if block.kind == "text")
    return ReadableDocument(title=title, text=text, blocks=tuple(blocks), image_urls=tuple(images))
