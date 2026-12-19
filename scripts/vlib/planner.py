"""planner.py —— 源文件解析、约束校验、字段/正文/链接合并与计划生成。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import frontmatter as fmmod
from . import nodefile
from .vault import sha256_text

ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_ID_LEN = 80
H1_RE = re.compile(r"^#\s+(.+?)\s*#*\s*$")
WIKILINK_RE = re.compile(r"!?\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|([^\]]*))?\]\]")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_AUTO_DATE_RE = re.compile(r"^today(?:\+(\d+))?$")

HINTS: dict[str, str] = {
    "SOURCE_UNREADABLE": "检查文件是否存在、是否被占用以及读取权限",
    "SOURCE_TOO_LARGE": "拆分源文件，或在配置中调高 max_source_bytes",
    "SOURCE_ENCODING": "把源文件另存为 UTF-8 后重新投放",
    "SOURCE_EMPTY": "源文件为空，补充内容后重试",
    "MANAGED_MARKER_IN_SOURCE": "源文件应只含内容，删除从节点抄来的 vault-update 标记",
    "INVALID_ID": "在 frontmatter 写合法 id（小写 ASCII kebab-case），或把文件改为 ASCII 文件名",
    "SCHEMA_MISSING_REQUIRED": "在源 frontmatter 补齐必填字段，或在配置里为该字段设置 default",
    "SCHEMA_INVALID_VALUE": "把值改为配置受控值（values / vocabulary / YYYY-MM-DD）；扩展词表需用户确认后改配置",
    "STEM_COLLISION": "换一个 id，避免与 Vault 内既有笔记同名（Obsidian 短链要求全库 stem 唯一）",
    "DUPLICATE_SOURCE_ID": "同一批里为其中一个源改 id",
    "FROZEN_TARGET": "检查 knowledge_dir / frozen_paths 配置；不要写入生成区",
    "MANUAL_EDIT": "人工合并受管区后再重跑；或在用户明确同意后加 --accept-manual-edits",
    "FIELD_VALUE_CONFLICT": "首次纳管：人工确认以哪边为准后重跑",
    "CONTENT_CONFLICT": "首次纳管且已有受管正文：人工合并后重跑，或经确认加 --accept-manual-edits",
    "DANGLING_LINK": "修正 links 目标名（须为 Vault 现有笔记 stem 或本批节点 id），或经确认调整 link_policy",
    "INVALID_LINK": "链接只写目标名与可选别名，不含 # 标题锚点、[] 或 | 等保留字符",
    "ROLLBACK_BLOCKED": "该文件在本次写入后又被修改或备份缺失，回滚已拒绝；先人工核对文件再决定是否手工恢复",
}


class SourceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class SourceDoc:
    path: Path
    name: str
    from_inbox: bool
    raw_text: str
    sha256: str
    id: str
    title: str
    fields: dict[str, Any] = field(default_factory=dict)
    links: list[Any] | None = None
    body: str = ""


def conflict(source: str, code: str, message: str, hint: str | None = None,
             source_path: str | None = None, **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"source": source, "code": code, "message": message}
    if hint:
        item["hint"] = hint
    if source_path is not None:
        item["source_path"] = source_path
    item.update(extra)
    return item


# ---------------------------------------------------------------- 源文件加载


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s[:MAX_ID_LEN].strip("-")


def decode_source(raw: bytes, cfg: dict[str, Any]) -> str:
    limit = int(cfg.get("max_source_bytes", 1048576))
    if len(raw) > limit:
        raise SourceError("SOURCE_TOO_LARGE", f"源文件大小 {len(raw)} 字节超过上限 {limit}")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceError("SOURCE_ENCODING", "源文件不是合法 UTF-8 编码") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load_source(path: Path, cfg: dict[str, Any], from_inbox: bool = False) -> SourceDoc:
    name = path.name
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SourceError("SOURCE_UNREADABLE", f"无法读取源文件: {exc}") from exc
    text = decode_source(raw, cfg)
    if not text.strip():
        raise SourceError("SOURCE_EMPTY", "源文件为空")

    fm_text, body = fmmod.split_document(text)
    fm_map = fmmod.to_map(fm_text) if fm_text is not None else {}

    title_raw = fm_map.get(cfg["title_field"])
    if isinstance(title_raw, (list, tuple)):
        title_raw = title_raw[0] if title_raw else None
    title = str(title_raw).strip() if title_raw is not None else ""
    if not title:
        for line in body.split("\n"):
            m = H1_RE.match(line.strip())
            if m:
                title = m.group(1).strip()
                break

    id_raw = fm_map.get(cfg["id_field"])
    if isinstance(id_raw, (list, tuple)):
        id_raw = id_raw[0] if id_raw else None
    id_raw = str(id_raw).strip() if id_raw is not None else ""
    if id_raw:
        if not ID_RE.match(id_raw) or len(id_raw) > MAX_ID_LEN:
            raise SourceError("INVALID_ID", f"标识不合法（需小写 ASCII slug，≤{MAX_ID_LEN} 字符）: {id_raw!r}")
        doc_id = id_raw
    else:
        doc_id = slugify(path.stem)
        if not doc_id:
            raise SourceError("INVALID_ID", "未提供标识且文件名无法规范化为 ASCII slug；请在 frontmatter 提供 id 或改用 ASCII 文件名")

    fields: dict[str, Any] = {}
    for defn in cfg["managed_fields"]:
        fn = defn["name"]
        if fn == cfg["id_field"]:
            fields[fn] = doc_id
        elif fn == cfg["title_field"]:
            if title:
                fields[fn] = title
        elif fn in fm_map:
            fields[fn] = fm_map[fn]
        # 注意：default 只在新建节点或既有节点缺失该字段时生效，不在此处注入，
        # 否则源的 default 会覆盖既有节点的合法值。

    links: list[Any] | None = None
    link_field = cfg.get("link_field", "links")
    if link_field in fm_map:
        raw_links = fm_map[link_field]
        if raw_links is None:
            raw_links = []
        if not isinstance(raw_links, (list, tuple)):
            raw_links = [raw_links]
        links = [str(x) for x in raw_links if x is not None and str(x).strip() != ""]

    if "<!-- vault-update:" in body:
        raise SourceError("MANAGED_MARKER_IN_SOURCE", "源文件正文包含 vault-update 受管标记")
    return SourceDoc(path=path, name=name, from_inbox=from_inbox, raw_text=text,
                     sha256=sha256_text(text), id=doc_id, title=title, fields=fields,
                     links=links, body=body.strip("\n"))


# ---------------------------------------------------------------- 字段规范化/校验


def _canon(v: Any) -> Any:
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    if v is None:
        return None
    s = str(v).strip()
    return s if s != "" else None


def _same(a: Any, b: Any) -> bool:
    return _canon(a) == _canon(b)


def _normalize_value(defn: dict[str, Any], raw: Any) -> Any:
    if raw is None:
        return None
    t = defn["type"]
    if t == "list":
        if isinstance(raw, (list, tuple)):
            items = [str(x).strip() for x in raw if x is not None and str(x).strip() != ""]
        else:
            s = str(raw).strip()
            items = [s] if s else []
        seen: set[str] = set()
        out: list[str] = []
        for x in items:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out
    if isinstance(raw, (list, tuple, dict)):
        raise ValueError("该字段期望单个值")
    s = str(raw).strip()
    return s if s != "" else None


def _validate_fields(cfg: dict[str, Any], raw_fields: dict[str, Any], source: str,
                     source_path: str) -> tuple[dict[str, Any], list[dict[str, Any]], set[str]]:
    norm: dict[str, Any] = {}
    conflicts: list[dict[str, Any]] = []
    invalid: set[str] = set()
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        auto = defn.get("auto")
        if auto and auto != "id":
            continue
        raw = raw_fields.get(name)
        try:
            val = _normalize_value(defn, raw)
        except ValueError as exc:
            invalid.add(name)
            conflicts.append(conflict(source, "SCHEMA_INVALID_VALUE", f"字段 {name} 类型不符: {exc}",
                                      HINTS["SCHEMA_INVALID_VALUE"], source_path))
            continue
        if val is not None:
            t = defn["type"]
            if t == "enum" and val not in defn["values"]:
                invalid.add(name)
                conflicts.append(conflict(source, "SCHEMA_INVALID_VALUE",
                                          f"字段 {name} 的值 {val!r} 不在受控值内: {', '.join(defn['values'])}",
                                          HINTS["SCHEMA_INVALID_VALUE"], source_path))
                continue
            if t == "list":
                vocab = defn.get("vocabulary")
                if vocab:
                    bad = [x for x in val if x not in vocab]
                    if bad:
                        invalid.add(name)
                        conflicts.append(conflict(source, "SCHEMA_INVALID_VALUE",
                                                  f"字段 {name} 的项不在受控词表内: {', '.join(bad)}",
                                                  HINTS["SCHEMA_INVALID_VALUE"], source_path))
                        continue
            if t == "date" and not _DATE_RE.match(val):
                invalid.add(name)
                conflicts.append(conflict(source, "SCHEMA_INVALID_VALUE",
                                          f"字段 {name} 不是 YYYY-MM-DD 日期: {val!r}",
                                          HINTS["SCHEMA_INVALID_VALUE"], source_path))
                continue
        norm[name] = val
    return norm, conflicts, invalid


def _auto_date(defn: dict[str, Any], today: str) -> str | None:
    auto = defn.get("auto")
    if not isinstance(auto, str) or auto == "id":
        return None
    m = _AUTO_DATE_RE.match(auto)
    if not m:
        return None
    base = _dt.date.fromisoformat(today)
    return (base + _dt.timedelta(days=int(m.group(1) or 0))).isoformat()


def _managed_digest(text: str, cfg: dict[str, Any]) -> str:
    fm_text, _ = fmmod.split_document(text)
    fm_map = fmmod.to_map(fm_text) if fm_text is not None else {}
    fields: dict[str, Any] = {}
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        if name in fm_map:
            try:
                fields[name] = _normalize_value(defn, fm_map[name])
            except ValueError:
                fields[name] = fm_map[name]
    c = nodefile.find_block(text, nodefile.CONTENT)
    l = nodefile.find_block(text, nodefile.LINKS)
    payload = {
        "fields": fields,
        "content": c["inner"] if c else None,
        "links": l["inner"] if l else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 链接处理


def _parse_link_item(item: Any) -> tuple[str, str]:
    s = str(item).strip()
    if s.startswith("[[") and "]]" in s:
        s = s[2:s.rindex("]]")]
    if "|" in s:
        target, label = s.split("|", 1)
    else:
        target, label = s, ""
    return target.strip(), label.strip()


def _render_link(target: str, label: str) -> str:
    return f"[[{target}|{label}]]" if label else f"[[{target}]]"


def canonical_links_text(links: list[tuple[str, str]], heading: str) -> str:
    lines: list[str] = []
    if heading:
        lines.extend([f"## {heading}", ""])
    if links:
        lines.extend("- " + _render_link(t, l) for t, l in links)
    else:
        lines.append("_none_")
    return "\n".join(lines)


def _parse_links_from_block(inner: str) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in WIKILINK_RE.finditer(inner):
        target = m.group(1).strip()
        label = (m.group(2) or "").strip()
        if target and target not in seen:
            seen.add(target)
            links.append((target, label))
    return links


def _normalize_incoming_links(raw_links: list[Any], doc_id: str, allowed_targets: set[str],
                              cfg: dict[str, Any], source: str,
                              source_path: str) -> tuple[list[tuple[str, str]], list[dict[str, Any]], list[str]]:
    links: list[tuple[str, str]] = []
    conflicts: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    policy = (cfg.get("link_policy") or {}).get("dangling", "conflict")
    for item in raw_links:
        target, label = _parse_link_item(item)
        if not target:
            continue
        if any(ch in target for ch in "[]|#\n\r") or target.startswith("!"):
            conflicts.append(conflict(source, "INVALID_LINK", f"链接目标含非法字符: {item!r}",
                                      HINTS["INVALID_LINK"], source_path))
            continue
        if target == doc_id:
            warnings.append(f"忽略指向自身的链接: {item!r}")
            continue
        known = target in allowed_targets
        if not known and policy == "conflict":
            conflicts.append(conflict(source, "DANGLING_LINK",
                                      f"链接目标不在 Vault 现有笔记或本批节点中: {target!r}",
                                      HINTS["DANGLING_LINK"], source_path))
            continue
        if not known and policy == "drop":
            warnings.append(f"悬空链接已丢弃: {target!r}")
            continue
        if target in seen:
            warnings.append(f"重复链接已去重: {target!r}")
            continue
        seen.add(target)
        links.append((target, label))
    return links, conflicts, warnings


# ---------------------------------------------------------------- 节点行与索引


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return str(v)


def _row_from_fields(doc_id: str, fields: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    title = _fmt(fields.get(cfg["title_field"])) or doc_id
    return {
        "id": doc_id,
        "title": title,
        "columns": [_fmt(fields.get(c)) for c in (cfg.get("index_columns") or [])],
    }


def _row_from_map(stem: str, fm_map: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    norm: dict[str, Any] = {}
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        if name in fm_map:
            try:
                norm[name] = _normalize_value(defn, fm_map[name])
            except ValueError:
                norm[name] = fm_map[name]
    return _row_from_fields(stem, norm, cfg)


def _replace_h1(body_text: str, old_title: str, new_title: str) -> str:
    lines = body_text.split("\n")
    for i, line in enumerate(lines):
        if line[:1] in (" ", "\t"):
            continue
        m = H1_RE.match(line.strip())
        if m and m.group(1).strip() == old_title:
            lines[i] = "# " + new_title
            break
    return "\n".join(lines)


def _render_node(fields: dict[str, Any], title: str, body: str, links: list[tuple[str, str]],
                 source_sha: str, cfg: dict[str, Any]) -> str:
    fm_lines: list[str] = []
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        if fields.get(name) is not None:
            fm_lines.append(fmmod.dump_entry(name, fields[name]))
    text = fmmod.compose("\n".join(fm_lines), "\n# " + title + "\n")
    text = nodefile.upsert_block(text, nodefile.CONTENT, body, source_sha)
    text = nodefile.upsert_block(text, nodefile.LINKS, canonical_links_text(links, cfg.get("links_heading", "Links")))
    text = text.rstrip("\n") + "\n\n<!-- handwritten area: content below this line is never modified by vault-update -->\n"
    return text


# ---------------------------------------------------------------- 计划主体


def build_plan(docs: list[SourceDoc], early_conflicts: list[dict[str, Any]], profile: dict[str, Any],
               cfg: dict[str, Any], paths: dict[str, Any], state: dict[str, Any], today: str,
               accept_manual_edits: bool = False) -> dict[str, Any]:
    conflicts: list[dict[str, Any]] = list(early_conflicts)
    pre: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}

    for doc in docs:
        spath = str(doc.path)
        c: list[dict[str, Any]] = []
        if doc.id in seen_ids:
            c.append(conflict(doc.name, "DUPLICATE_SOURCE_ID", f"同一批中已存在相同 id: {doc.id}",
                              HINTS["DUPLICATE_SOURCE_ID"], spath))
        else:
            seen_ids[doc.id] = doc.name
        norm, f_conf, invalid = _validate_fields(cfg, doc.fields, doc.name, spath)
        c.extend(f_conf)
        for defn in cfg["managed_fields"]:
            if not defn.get("required") or defn.get("auto"):
                continue
            name = defn["name"]
            if name in invalid:
                continue
            check_val = norm.get(name)
            if check_val is None and defn.get("default") is not None:
                check_val = _normalize_value(defn, defn["default"])
            if check_val in (None, "", []):
                c.append(conflict(doc.name, "SCHEMA_MISSING_REQUIRED", f"缺少必填字段: {name}",
                                  HINTS["SCHEMA_MISSING_REQUIRED"], spath))
        target_rel = f"{paths['nodes_rel']}/{doc.id}.md"
        if target_rel in profile.get("frozen_files", []):
            c.append(conflict(doc.name, "FROZEN_TARGET", f"目标路径位于冻结区: {target_rel}",
                              HINTS["FROZEN_TARGET"], spath))
        others = [p for p in profile["stems"].get(doc.id, []) if p != target_rel]
        if others:
            c.append(conflict(doc.name, "STEM_COLLISION",
                              f"id {doc.id!r} 与既有笔记同名: {', '.join(others[:3])}",
                              HINTS["STEM_COLLISION"], spath))
        pre.append({"doc": doc, "norm": norm, "conflicts": c, "target_rel": target_rel})

    ok_ids = {p["doc"].id for p in pre if not p["conflicts"]}
    allowed_targets = set(profile["stems"].keys()) | ok_ids

    actions: list[dict[str, Any]] = []
    rows: dict[str, dict[str, Any]] = {}
    for p in pre:
        doc = p["doc"]
        spath = str(doc.path)
        if p["conflicts"]:
            conflicts.extend(p["conflicts"])
            actions.append({"id": doc.id, "source": doc.name, "source_path": spath,
                            "kind": "blocked", "blocked": True, "write": False})
            continue
        res = _plan_doc(doc, p["norm"], p["target_rel"], allowed_targets, cfg, paths, state,
                        today, accept_manual_edits)
        if res["conflicts"]:
            conflicts.extend(res["conflicts"])
            actions.append({"id": doc.id, "source": doc.name, "source_path": spath,
                            "kind": "blocked", "blocked": True, "write": False})
            continue
        actions.append(res["action"])
        rows[doc.id] = res["row"]

    counts = {"create": 0, "update": 0, "noop": 0, "blocked": 0}
    for act in actions:
        kind = act.get("kind")
        if kind in counts:
            counts[kind] += 1
    return {"actions": actions, "conflicts": conflicts, "counts": counts, "rows": rows, "today": today}


def _plan_doc(doc: SourceDoc, incoming: dict[str, Any], target_rel: str, allowed_targets: set[str],
              cfg: dict[str, Any], paths: dict[str, Any], state: dict[str, Any], today: str,
              accept: bool) -> dict[str, Any]:
    vault = paths["vault"]
    target = vault / target_rel
    spath = str(doc.path)
    heading = cfg.get("links_heading", "Links")
    title_field = cfg["title_field"]
    conflicts: list[dict[str, Any]] = []
    warnings: list[str] = []

    new_links: list[tuple[str, str]] | None = None
    if doc.links is not None:
        new_links, l_conf, l_warn = _normalize_incoming_links(doc.links, doc.id, allowed_targets,
                                                              cfg, doc.name, spath)
        conflicts.extend(l_conf)
        warnings.extend(l_warn)
    if conflicts:
        return {"conflicts": conflicts, "action": None, "row": None}

    exists = target.is_file()
    if not exists:
        final: dict[str, Any] = {}
        for defn in cfg["managed_fields"]:
            name = defn["name"]
            if defn.get("auto") == "id":
                final[name] = doc.id
            elif defn.get("auto"):
                final[name] = _auto_date(defn, today)
            else:
                val = incoming.get(name)
                if val is None and defn.get("default") is not None:
                    val = _normalize_value(defn, defn["default"])
                final[name] = val
        for defn in cfg["managed_fields"]:
            if defn.get("required") and final.get(defn["name"]) in (None, "", []):
                conflicts.append(conflict(doc.name, "SCHEMA_MISSING_REQUIRED",
                                          f"缺少必填字段: {defn['name']}",
                                          HINTS["SCHEMA_MISSING_REQUIRED"], spath))
        if conflicts:
            return {"conflicts": conflicts, "action": None, "row": None}
        links = new_links or []
        text = _render_node(final, str(final[title_field]), doc.body, links, doc.sha256, cfg)
        changes = {"new_fields": {k: v for k, v in final.items() if v is not None},
                   "links": [t for t, _ in links]}
        return {
            "conflicts": [],
            "row": _row_from_fields(doc.id, final, cfg),
            "action": {
                "id": doc.id, "source": doc.name, "source_path": spath, "kind": "create",
                "path": target_rel, "write": True, "text": text, "fields_final": final,
                "source_sha256": doc.sha256, "changes": changes, "warnings": warnings,
            },
        }

    # ---- 既有节点：先检测受管区手工修改 ----
    existing_text = target.read_text(encoding="utf-8-sig", errors="replace")
    existing_text = existing_text.replace("\r\n", "\n").replace("\r", "\n")
    fm_text, existing_body = fmmod.split_document(existing_text)
    existing_map = fmmod.to_map(fm_text) if fm_text is not None else {}
    existing_norm: dict[str, Any] = {}
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        if name in existing_map:
            try:
                existing_norm[name] = _normalize_value(defn, existing_map[name])
            except ValueError:
                existing_norm[name] = existing_map[name]

    st = (state.get("nodes") or {}).get(target_rel)
    if st and st.get("managed_sha256") and not accept:
        if _managed_digest(existing_text, cfg) != st.get("managed_sha256"):
            conflicts.append(conflict(doc.name, "MANUAL_EDIT",
                                      "节点受管区块或受管字段在 Vault 内被手工修改，拒绝覆盖（确认后可加 --accept-manual-edits）",
                                      HINTS["MANUAL_EDIT"], spath))
            return {"conflicts": conflicts, "action": None, "row": None}

    final = {}
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        auto = defn.get("auto")
        if auto == "id":
            final[name] = doc.id
            continue
        if auto:
            final[name] = existing_norm.get(name)
            continue
        inc = incoming.get(name)
        if inc is not None:
            final[name] = inc
        elif existing_norm.get(name) is not None:
            final[name] = existing_norm[name]
        elif defn.get("default") is not None:
            final[name] = _normalize_value(defn, defn["default"])
        else:
            final[name] = None

    content_info = nodefile.find_block(existing_text, nodefile.CONTENT)
    links_info = nodefile.find_block(existing_text, nodefile.LINKS)

    if st is None and not accept:
        for defn in cfg["managed_fields"]:
            name = defn["name"]
            if defn.get("auto"):
                continue
            inc = incoming.get(name)
            old = existing_norm.get(name)
            if inc is not None and old is not None and not _same(inc, old):
                conflicts.append(conflict(doc.name, "FIELD_VALUE_CONFLICT",
                                          f"首次纳管：字段 {name} 现有值 {old!r} 与源 {inc!r} 不一致，拒绝覆盖",
                                          HINTS["FIELD_VALUE_CONFLICT"], spath))
        if content_info is not None and content_info["inner"] != doc.body:
            conflicts.append(conflict(doc.name, "CONTENT_CONFLICT",
                                      "首次纳管：既有受管正文与源正文不一致，拒绝覆盖",
                                      HINTS["CONTENT_CONFLICT"], spath))
    for defn in cfg["managed_fields"]:
        if defn.get("required") and final.get(defn["name"]) in (None, "", []):
            conflicts.append(conflict(doc.name, "SCHEMA_MISSING_REQUIRED",
                                      f"合并后仍缺少必填字段: {defn['name']}",
                                      HINTS["SCHEMA_MISSING_REQUIRED"], spath))
    if conflicts:
        return {"conflicts": conflicts, "action": None, "row": None}

    field_updates: dict[str, Any] = {}
    field_changes: dict[str, dict[str, Any]] = {}
    for defn in cfg["managed_fields"]:
        name = defn["name"]
        if defn.get("auto") and defn.get("auto") != "id":
            continue
        old = existing_norm.get(name)
        new = final.get(name)
        if new is None:
            continue
        if not _same(new, old):
            field_updates[name] = new
            field_changes[name] = {"from": old, "to": new}

    body_changed = content_info is None or content_info["inner"] != doc.body
    diff_added: list[str] = []
    diff_removed: list[str] = []
    links_changed = False
    links_final: list[tuple[str, str]] | None = None
    if new_links is not None:
        existing_link_list = _parse_links_from_block(links_info["inner"]) if links_info is not None else []
        existing_canonical = canonical_links_text(existing_link_list, heading) if links_info is not None else None
        new_canonical = canonical_links_text(new_links, heading)
        links_changed = (links_info is None) or (existing_canonical != new_canonical)
        existing_targets = {t for t, _ in existing_link_list}
        new_targets = {t for t, _ in new_links}
        diff_added = [t for t in new_targets if t not in existing_targets]
        diff_removed = [t for t in existing_targets if t not in new_targets]
        links_final = new_links

    changed = bool(field_updates) or body_changed or links_changed
    if not changed:
        return {
            "conflicts": [],
            "row": _row_from_fields(doc.id, existing_norm, cfg),
            "action": {
                "id": doc.id, "source": doc.name, "source_path": spath, "kind": "noop",
                "path": target_rel, "write": False, "fields_final": existing_norm,
                "source_sha256": doc.sha256, "changes": {}, "warnings": warnings,
            },
        }

    # 有变化：刷新自动日期字段
    for defn in cfg["managed_fields"]:
        auto = defn.get("auto")
        if not auto or auto == "id":
            continue
        new_date = _auto_date(defn, today)
        if new_date is None:
            continue
        old_date = existing_norm.get(defn["name"])
        if not _same(new_date, old_date):
            field_updates[defn["name"]] = new_date
            field_changes[defn["name"]] = {"from": old_date, "to": new_date}
        final[defn["name"]] = new_date

    old_title = existing_norm.get(title_field)
    new_title = final.get(title_field)
    body_part = existing_body
    if title_field in field_updates and old_title and new_title and not _same(old_title, new_title):
        body_part = _replace_h1(body_part, str(old_title), str(new_title))

    fm_new = fmmod.patch(fm_text, field_updates) if field_updates else (fm_text or "")
    text = fmmod.compose(fm_new, body_part)
    if body_changed:
        text = nodefile.upsert_block(text, nodefile.CONTENT, doc.body, doc.sha256)
    if links_changed and links_final is not None:
        text = nodefile.upsert_block(text, nodefile.LINKS, canonical_links_text(links_final, heading))

    changes: dict[str, Any] = {}
    if field_changes:
        changes["fields"] = field_changes
    if body_changed:
        changes["body"] = {
            "from_source_sha": content_info.get("sha") if content_info else None,
            "to_source_sha": doc.sha256,
        }
    if links_changed:
        changes["links"] = {"added": diff_added, "removed": diff_removed}

    return {
        "conflicts": [],
        "row": _row_from_fields(doc.id, final, cfg),
        "action": {
            "id": doc.id, "source": doc.name, "source_path": spath, "kind": "update",
            "path": target_rel, "write": True, "text": text, "fields_final": final,
            "source_sha256": doc.sha256, "changes": changes, "warnings": warnings,
        },
    }


# ---------------------------------------------------------------- 索引


def build_index(plan: dict[str, Any], cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    nodes_dir = paths["nodes_dir"]
    rows: dict[str, dict[str, Any]] = {}
    if nodes_dir.is_dir():
        for p in sorted(nodes_dir.glob("*.md")):
            if p.name.startswith("_"):
                continue
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            fm_text, _ = fmmod.split_document(text)
            fm_map = fmmod.to_map(fm_text) if fm_text is not None else {}
            rows[p.stem] = _row_from_map(p.stem, fm_map, cfg)
    for act in plan["actions"]:
        if act.get("blocked") or act.get("kind") == "blocked":
            continue
        rows[act["id"]] = _row_from_fields(act["id"], act["fields_final"], cfg)

    title = cfg.get("index_title", "Knowledge Index")
    columns = cfg.get("index_columns") or []
    entry_links = cfg.get("index_links") or []

    def cell(v: Any) -> str:
        return str(v).replace("|", "\\|").replace("\n", " ").strip()

    lines: list[str] = ["# " + title, "", "<!-- vault-update:index:begin -->", ""]
    if entry_links:
        lines.append("## " + cfg.get("entry_points_heading", "Entry points"))
        lines.append("")
        for t in entry_links:
            lines.append(f"- [[{t}]]")
        lines.append("")
    lines.append("| id | " + " | ".join([cfg["title_field"], *columns]) + " |")
    lines.append("|" + "---|" * (2 + len(columns)))
    for nid in sorted(rows):
        r = rows[nid]
        cells = [f"[[{nid}]]", r["title"], *r["columns"]]
        lines.append("| " + " | ".join(cell(c) for c in cells) + " |")
    lines += ["", "<!-- vault-update:index:end -->", ""]
    fm_text = "\n".join([
        fmmod.dump_entry(cfg["title_field"], title),
        fmmod.dump_entry("type", "index"),
        fmmod.dump_entry(cfg.get("maintenance_field", "maintenance"), "vault-update (auto-generated)"),
    ])
    text = fmmod.compose(fm_text, "\n" + "\n".join(lines))

    index_path = paths["index_path"]
    existing: str | None = None
    if index_path.is_file():
        existing = index_path.read_text(encoding="utf-8-sig", errors="replace")
        existing = existing.replace("\r\n", "\n").replace("\r", "\n")
    return {
        "path": paths["index_rel"],
        "write": existing != text,
        "text": text,
        "exists": index_path.is_file(),
    }
