"""frontmatter.py - dependency-free YAML subset parser, serializer and minimal patcher.

Only covers the types this tool reads and writes: strings, string lists, date strings.
Unmanaged fields are preserved line by line; they are never parsed or reordered.
"""
from __future__ import annotations

import json
import re
from typing import Any

FM_DELIM = "---"
_TOP_KEY_RE = re.compile(r"^([^\s#][^:]*):(.*)$")
_LIST_ITEM_RE = re.compile(r"^\s*-\s?(.*)$")


def split_document(text: str) -> tuple[str | None, str]:
    """Split a document into (frontmatter text | None, body). Callers must normalize to LF first."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != FM_DELIM:
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip() == FM_DELIM:
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def _entry_spans(fm_text: str) -> tuple[list[tuple[str, int, int]], list[str]]:
    """Split top-level keys into [start, end) line spans. Indented lines, blanks and comments belong to the previous key."""
    lines = fm_text.split("\n") if fm_text else []
    spans: list[tuple[str, int, int]] = []
    cur: tuple[str, int] | None = None
    for i, line in enumerate(lines):
        if line[:1] in (" ", "\t") or line.strip() == "" or line.lstrip().startswith("#"):
            continue
        if line.startswith("- "):
            continue
        m = _TOP_KEY_RE.match(line)
        if m:
            if cur is not None:
                spans.append((cur[0], cur[1], i))
            cur = (m.group(1).strip(), i)
    if cur is not None:
        spans.append((cur[0], cur[1], len(lines)))
    return spans, lines


def _split_inline_list(inner: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in inner:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            item = "".join(buf).strip()
            if item:
                out.append(item)
            buf = []
        else:
            buf.append(ch)
    item = "".join(buf).strip()
    if item:
        out.append(item)
    return out


def _parse_scalar(s: str) -> Any:
    s = s.strip()
    if s == "":
        return None
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("null", "~"):
        return None
    # Everything else (numbers, true/false, dates) stays a string and is left to field type validation
    return s


def parse_entry_value(raw_lines: list[str]) -> Any:
    if not raw_lines:
        return None
    m = _TOP_KEY_RE.match(raw_lines[0])
    rest = (m.group(2) if m else "").strip()
    cont = [ln for ln in raw_lines[1:] if ln.strip() != ""]
    if rest == "":
        if not cont:
            return None
        items: list[Any] = []
        all_list = True
        for ln in cont:
            mm = _LIST_ITEM_RE.match(ln)
            if mm:
                items.append(_parse_scalar(mm.group(1)))
            else:
                all_list = False
                break
        if all_list:
            return items
        # Block scalar / unsupported structure: fold into a string (conservative read-only handling)
        return "\n".join(ln.strip() for ln in cont)
    if rest.startswith("[") and rest.endswith("]") and len(rest) >= 2:
        inner = rest[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(p) for p in _split_inline_list(inner)]
    return _parse_scalar(rest)


def to_map(fm_text: str | None) -> dict[str, Any]:
    if not fm_text:
        return {}
    spans, lines = _entry_spans(fm_text)
    return {key: parse_entry_value(lines[s:e]) for key, s, e in spans}


def _needs_quote(s: str) -> bool:
    if s == "":
        return True
    if s[0] in "-?:,[]{}#&*!|>'\"%@` ":
        return True
    if s != s.strip():
        return True
    if ": " in s or " #" in s or "\n" in s or "\t" in s:
        return True
    if any(ch in s for ch in "[]{}"):
        return True
    if s.lower() in ("null", "~", "true", "false"):
        return True
    return False


def dump_scalar(v: Any) -> str:
    if v is None:
        return '""'
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v)
    if _needs_quote(s):
        return json.dumps(s, ensure_ascii=False)
    return s


def dump_entry(key: str, value: Any) -> str:
    if isinstance(value, (list, tuple)):
        if not value:
            return f"{key}: []"
        lines = [f"{key}:"]
        for item in value:
            lines.append(f"  - {dump_scalar(item)}")
        return "\n".join(lines)
    return f"{key}: {dump_scalar(value)}"


def patch(fm_text: str | None, updates: dict[str, Any]) -> str:
    """Replace or append only the keys in updates; every other line stays as is."""
    base = fm_text or ""
    spans, lines = _entry_spans(base)
    new_lines = list(lines)
    present = {k for k, _, _ in spans}
    for key, s, e in reversed(spans):
        if key not in updates:
            continue
        end = e
        while end > s + 1 and lines[end - 1].strip() == "":
            end -= 1
        new_lines[s:end] = dump_entry(key, updates[key]).split("\n")
    extra: list[str] = []
    for key, val in updates.items():
        if key not in present:
            extra.extend(dump_entry(key, val).split("\n"))
    if extra:
        while new_lines and new_lines[-1].strip() == "":
            new_lines.pop()
        new_lines.extend(extra)
    return "\n".join(new_lines)


def compose(fm_text: str | None, body: str) -> str:
    """Reassemble frontmatter and body into a full document (keeps the original newline convention)."""
    fm = (fm_text or "").strip("\n")
    if fm == "":
        return body
    return "---\n" + fm + "\n---\n" + body
