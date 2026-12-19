"""nodefile.py —— 节点文档的受管区块（content / links）定位与替换。"""
from __future__ import annotations

import re

CONTENT = "content"
LINKS = "links"

CONTENT_BEGIN_RE = re.compile(r"^<!-- vault-update:content:begin(?: source-sha256=([0-9a-f]{64}))? -->$")
CONTENT_END = "<!-- vault-update:content:end -->"
LINKS_BEGIN_RE = re.compile(r"^<!-- vault-update:links:begin -->$")
LINKS_END = "<!-- vault-update:links:end -->"


def _spec(kind: str) -> tuple[re.Pattern[str], str]:
    if kind == CONTENT:
        return CONTENT_BEGIN_RE, CONTENT_END
    if kind == LINKS:
        return LINKS_BEGIN_RE, LINKS_END
    raise ValueError(f"unknown block kind: {kind}")


def find_block(text: str, kind: str) -> dict | None:
    """返回 {start, end, inner, sha}（start/end 为行号，闭区间），未找到返回 None。"""
    begin_re, end_line = _spec(kind)
    lines = text.split("\n")
    start: int | None = None
    sha: str | None = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if start is None:
            m = begin_re.match(stripped)
            if m:
                start = i
                sha = m.group(1) if kind == CONTENT else None
        elif stripped == end_line:
            return {"start": start, "end": i, "inner": "\n".join(lines[start + 1:i]), "sha": sha}
    return None


def _block_lines(kind: str, inner: str, sha: str | None) -> list[str]:
    inner_lines = inner.split("\n") if inner != "" else []
    if kind == CONTENT:
        head = (
            f"<!-- vault-update:content:begin source-sha256={sha} -->"
            if sha
            else "<!-- vault-update:content:begin -->"
        )
        return [head, *inner_lines, CONTENT_END]
    if kind == LINKS:
        return [LINKS_BEGIN_RE.pattern.strip("^$"), *inner_lines, LINKS_END]
    raise ValueError(f"unknown block kind: {kind}")


def upsert_block(text: str, kind: str, inner: str, sha: str | None = None) -> str:
    """替换已有受管区块，或追加到文档末尾。区块外内容保持不变。"""
    block = _block_lines(kind, inner, sha)
    info = find_block(text, kind)
    if info is not None:
        lines = text.split("\n")
        lines[info["start"]:info["end"] + 1] = block
        return "\n".join(lines)
    base = text.rstrip("\n")
    if base:
        base += "\n\n"
    return base + "\n".join(block) + "\n"
