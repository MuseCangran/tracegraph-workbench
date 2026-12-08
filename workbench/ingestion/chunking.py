"""Offline token-budgeted structural chunks with exact parent/child source spans."""

import gzip
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from tokenizers import Tokenizer

from workbench.ingestion.text import Block, ChunkDraft

ASSETS = Path(__file__).with_name("assets")


@lru_cache(maxsize=4)
def load_tokenizer(path: str):
    source = Path(path)
    raw = source.read_bytes()
    if source.suffix == ".gz":
        raw = gzip.decompress(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if source == ASSETS / "bge-m3-tokenizer.json.gz":
        expected = json.loads((ASSETS / "bge-m3-tokenizer.meta.json").read_text())
        if digest != expected["sha256"]:
            raise ValueError("chunk_tokenizer_checksum_mismatch")
    tokenizer = Tokenizer.from_str(raw.decode())
    # Budgets must measure the entire text, never a silently truncated encoding.
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer, digest


@dataclass(frozen=True)
class ChunkingConfig:
    child_tokens: int = 1024
    parent_tokens: int = 3072
    child_bytes: int = 8000
    parent_bytes: int = 16000
    tokenizer_path: str = str(ASSETS / "bge-m3-tokenizer.json.gz")

    def __post_init__(self):
        if not 64 <= self.child_tokens <= self.parent_tokens:
            raise ValueError("chunk_tokens_require_64_le_child_le_parent")
        if not 256 <= self.child_bytes <= self.parent_bytes:
            raise ValueError("chunk_bytes_require_256_le_child_le_parent")

    @classmethod
    def from_env(cls):
        values = {
            name: int(os.getenv("WORKBENCH_CHUNK_" + name.upper(), str(default)))
            for name, default in asdict(cls()).items()
            if name != "tokenizer_path"
        }
        return cls(
            **values,
            tokenizer_path=os.getenv("WORKBENCH_CHUNK_TOKENIZER_PATH")
            or cls().tokenizer_path,
        )

    def public(self):
        _, digest = load_tokenizer(self.tokenizer_path)
        return {
            "chunker": "structure-tokens-parent-child-v1",
            **{k: v for k, v in asdict(self).items() if k != "tokenizer_path"},
            "tokenizer_sha256": digest,
            "overlap_tokens": 0,
            "heading_prefix_tokens": min(64, self.child_tokens // 4),
            "heading_prefix_bytes": min(512, self.child_bytes // 4),
        }

    def count(self, text):
        tokenizer, _ = load_tokenizer(self.tokenizer_path)
        return len(tokenizer.encode(text, add_special_tokens=True).ids)


@dataclass(frozen=True)
class ChunkFamily:
    parent: ChunkDraft
    children: list[ChunkDraft]


def _prefix(block, config):
    if not block.heading_path:
        return ""
    text = "[标题路径] " + " > ".join(block.heading_path)
    # Derived display metadata is bounded; complete headings remain in blocks.
    token_limit = min(64, config.child_tokens // 4)
    byte_limit = min(512, config.child_bytes // 4)
    end = min(len(text), byte_limit)
    while end and (
        config.count(text[:end] + "…\n") > token_limit
        or len((text[:end] + "…\n").encode()) > byte_limit
    ):
        end //= 2
    return text[:end] + ("…" if end < len(text) else "") + "\n"


def _split(blocks, spans, config, token_limit, byte_limit):
    result, pending = [], []
    headings = {i: _prefix(blocks[i], config) for i, _, _ in spans}
    headers = {}
    for i, start, stop in spans:
        if blocks[i].kind != "table" or start != 0:
            continue
        lines = blocks[i].text[:stop].splitlines(keepends=True)
        if len(lines) >= 2 and re.fullmatch(r"[\s|:\-]+", lines[1]):
            end = len(lines[0]) + len(lines[1])
            value = blocks[i].text[:end]
            if (
                config.count(value) <= token_limit // 3
                and len(value.encode()) <= byte_limit // 3
            ):
                headers[i] = end

    def make(parts):
        text = "\n\n".join(blocks[i].text[a:b] for i, a, b in parts)
        prefix = headings[parts[0][0]]
        return ChunkDraft(text, prefix + text, list(parts))

    def fits(parts):
        value = make(parts).retrieval_text
        return len(value.encode()) <= byte_limit and config.count(value) <= token_limit

    def flush():
        if pending:
            result.append(make(pending))
            pending.clear()

    def fragment(index, start, stop, header=()):
        block = blocks[index]
        while start < stop:
            # No scan of an unbounded paragraph or pathological single line.
            end = min(stop, start + byte_limit)
            if not fits([*header, (index, start, end)]):
                lo, hi = start + 1, end
                best = start
                while lo <= hi:
                    mid = (lo + hi) // 2
                    if fits([*header, (index, start, mid)]):
                        best, lo = mid, mid + 1
                    else:
                        hi = mid - 1
                end = best
            if end <= start:
                raise ValueError("chunk_budget_cannot_fit_source_character")
            if end < stop:
                # Prefer complete lines, then sentences, then words. A hard
                # Unicode-character cut is the final lossless fallback.
                half = start + (end - start) // 2
                tail = block.text[half:end]
                for pattern in (r"\n", r"[。！？；.!?;](?:\s+|$)|[。！？；]", r"\s+"):
                    boundaries = list(re.finditer(pattern, tail))
                    if boundaries:
                        candidate = half + boundaries[-1].end()
                        if fits([*header, (index, start, candidate)]):
                            end = candidate
                            break
            parts = [*header, (index, start, end)]
            # Token counts can change at a new word boundary; validate final text.
            assert fits(parts)
            result.append(make(parts))
            start = end

    for position, (i, start, stop) in enumerate(spans):
        block = blocks[i]
        header_end = headers.get(i, 0)
        if (
            start == 0
            and stop == header_end
            and any(j == i and a >= stop for j, a, _ in spans[position + 1 :])
        ):
            # The next body span carries the same real header, not a header-only leaf.
            continue
        header = [(i, 0, header_end)] if header_end and start >= header_end else []
        part = [*header, (i, start, stop)]
        if pending and (
            block.kind in {"code", "table", "heading"}
            or blocks[pending[0][0]].heading_path != block.heading_path
            or not fits([*pending, *part])
        ):
            flush()
        if fits(part):
            pending.extend(part)
            if block.kind in {"code", "table"}:
                flush()
            continue
        flush()
        if start == 0 and header_end and header_end < stop:
            header = [(i, 0, header_end)]
            start = header_end
        fragment(i, start, stop, header)
    flush()
    return result


def build_chunk_families(blocks: list[Block], config=None) -> list[ChunkFamily]:
    config = config or ChunkingConfig.from_env()
    parents = _split(
        blocks,
        [(i, 0, len(b.text)) for i, b in enumerate(blocks) if b.text],
        config,
        config.parent_tokens,
        config.parent_bytes,
    )
    families = []
    for parent in parents:
        children = _split(
            blocks, parent.spans, config, config.child_tokens, config.child_bytes
        )
        families.append(ChunkFamily(parent, children))
    return families
