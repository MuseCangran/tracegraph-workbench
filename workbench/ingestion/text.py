"""UTF-8 text/Markdown parser with original line ranges and atomic code blocks."""

import re
from dataclasses import dataclass

PARSER_VERSION = "text-lines-v2"


@dataclass(frozen=True)
class Block:
    kind: str
    text: str
    line_start: int | None
    line_end: int | None
    heading_path: list[str]
    source_locator: dict | None = None
    extraction_method: str = "original_text"
    quality_status: str | None = None


def parse_text(data: bytes, markdown: bool = False) -> list[Block]:
    text = data.decode("utf-8-sig")
    if "\x00" in text or any(ord(c) < 32 and c not in "\n\r\t" for c in text):
        raise ValueError("只支持 UTF-8 纯文本，文件包含二进制控制字符")
    if not text.strip():
        raise ValueError("文档没有可解析文字")
    lines = text.splitlines()
    blocks: list[Block] = []
    headings: list[str] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    start = 1
    kind = "paragraph"
    fence: str | None = None

    def flush(end):
        nonlocal buffer
        if buffer:
            blocks.append(Block(kind, "\n".join(buffer), start, end, list(headings)))
            buffer = []

    for number, line in enumerate(lines, 1):
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line) if markdown else None
        if fence:
            buffer.append(line)
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= len(fence)
                and not line.strip()[len(marker[1]) :].strip()
            ):
                flush(number)
                fence = None
                kind = "paragraph"
            continue
        if marker:
            flush(number - 1)
            fence = marker[1]
            kind, start, buffer = "code", number, [line]
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line) if markdown else None
        if heading:
            flush(number - 1)
            level = len(heading[1])
            heading_stack = [(n, title) for n, title in heading_stack if n < level]
            heading_stack.append((level, heading[2].strip()))
            headings = [title for _, title in heading_stack]
            kind, start, buffer = "heading", number, [line]
            flush(number)
            kind = "paragraph"
            continue
        if not line.strip():
            flush(number - 1)
            continue
        next_kind = "table" if markdown and "|" in line else "paragraph"
        if buffer and next_kind != kind:
            flush(number - 1)
        # Keep code and Markdown tables intact. Split long paragraphs at lines.
        if (
            buffer
            and kind == "paragraph"
            and sum(len(s) for s in buffer) + len(line) > 1800
        ):
            flush(number - 1)
        if not buffer:
            start, kind = number, next_kind
        buffer.append(line)
    flush(len(lines))
    return blocks


def chunk_blocks(blocks: list[Block], limit: int = 2400) -> list[tuple[str, list[int]]]:
    chunks: list[tuple[str, list[int]]] = []
    group: list[int] = []
    size = 0
    for index, block in enumerate(blocks):
        if group and (
            size + len(block.text) > limit or block.kind in {"code", "table", "heading"}
        ):
            chunks.append(("\n\n".join(blocks[i].text for i in group), group))
            group, size = [], 0
        group.append(index)
        size += len(block.text) + 2
        if block.kind in {"code", "table"}:
            chunks.append((block.text, group))
            group, size = [], 0
    if group:
        chunks.append(("\n\n".join(blocks[i].text for i in group), group))
    return chunks


@dataclass(frozen=True)
class ChunkDraft:
    text: str
    retrieval_text: str
    spans: list[tuple[int, int, int]]


def _build_character_chunks(blocks: list[Block], limit: int = 2400) -> list[ChunkDraft]:
    """Prefer structural/line boundaries; split long prose without losing spans.

    Prefixes/fences are retrieval formatting only. Excerpts are reconstructed
    exclusively from source spans. Overlong code/table rows fail explicitly.
    """
    if limit < 64:
        raise ValueError("chunk_limit_too_small")
    result = []
    pending = []

    def make(spans, derived=""):
        text = "\n\n".join(blocks[i].text[a:b] for i, a, b in spans)
        prefix = " > ".join(blocks[spans[0][0]].heading_path)
        retrieval = ("[标题路径] " + prefix + "\n" if prefix else "") + derived + text
        return ChunkDraft(text, retrieval, spans)

    def flush():
        if pending:
            result.append(make(list(pending)))
            pending.clear()

    for i, block in enumerate(blocks):
        if len(block.text) <= limit:
            size = sum(b - a + 2 for _, a, b in pending)
            if pending and (
                size + len(block.text) > limit
                or block.kind in {"code", "table", "heading"}
            ):
                flush()
            pending.append((i, 0, len(block.text)))
            if block.kind in {"code", "table"}:
                flush()
            continue
        flush()
        if block.kind == "paragraph":
            start = 0
            while start < len(block.text):
                end = min(start + limit, len(block.text))
                if end < len(block.text):
                    # Prefer the last complete line; otherwise choose a sentence
                    # or whitespace boundary in the latter half of the window.
                    boundary = block.text.rfind("\n", start, end)
                    if boundary >= start:
                        end = boundary + 1
                    else:
                        tail = block.text[start + limit // 2 : end]
                        stops = list(re.finditer(r"[。！？；.!?;]\s*|\s+", tail))
                        if stops:
                            end = start + limit // 2 + stops[-1].end()
                result.append(make([(i, start, end)]))
                start = end
            continue
        lines = block.text.splitlines(keepends=True)
        header_end = (
            sum(map(len, lines[:2]))
            if block.kind == "table"
            and len(lines) >= 2
            and re.match(r"^[\s|:\-]+$", lines[1])
            else 0
        )
        if header_end >= limit:
            raise ValueError("table_header_exceeds_chunk_limit")
        prefix = []
        start = 0
        if header_end:
            prefix = [(i, 0, header_end)]
            start = header_end
        end = start
        for line in block.text[start:].splitlines(keepends=True):
            capacity = limit - header_end - (2 if header_end else 0)
            if len(line) > capacity:
                raise ValueError("single_line_exceeds_chunk_limit")
            if end > start and end - start + len(line) > capacity:
                result.append(
                    make(
                        prefix + [(i, start, end)],
                        "[代码续段]\n" if block.kind == "code" else "",
                    )
                )
                start = end
            end += len(line)
        if end > start:
            result.append(
                make(
                    prefix + [(i, start, end)],
                    "[代码续段]\n" if block.kind == "code" else "",
                )
            )
    flush()
    return result


def build_chunks(blocks: list[Block], limit: int | None = None) -> list[ChunkDraft]:
    """Current retrieval leaves; explicit character limits retain the legacy API."""
    if limit is not None:
        return _build_character_chunks(blocks, limit)
    from workbench.ingestion.chunking import build_chunk_families

    return [child for family in build_chunk_families(blocks) for child in family.children]
