"""config.py —— 配置默认值、加载、校验与路径解析。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any


class ConfigError(ValueError):
    """配置或路径校验失败（CLI 退出码 1）。"""


FIELD_TYPES = ("string", "enum", "list", "date")
_AUTO_DATE_RE = re.compile(r"^today(?:\+(\d+))?$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "nodes_subdir": "nodes",
    "index_file": "_index.md",
    "inbox_dir": "vault-update-inbox",
    "processed_subdir": "processed",
    "conflicts_subdir": "conflicts",
    "index_links": [],
    "frozen_paths": [],
    "frozen_markers": ["auto-generated", "改内容请改生成脚本", "请勿手改"],
    "frozen_ratio": 0.5,
    "ignore_dirs": [".obsidian", ".git", ".trash", "node_modules"],
    "maintenance_field": "maintenance",
    "link_field": "links",
    "link_policy": {"dangling": "conflict"},
    "index_columns": [],
    "links_heading": "Links",
    "entry_points_heading": "Entry points",
    "index_title": "Knowledge Index",
    "max_source_bytes": 1048576,
    "state_dir": "~/.vault-update/state",
}

DEFAULT_MANAGED_FIELDS: list[dict[str, Any]] = [
    {"name": "id", "type": "string", "required": True, "auto": "id"},
    {"name": "title", "type": "string", "required": True},
    {"name": "type", "type": "enum", "required": True, "values": ["note", "pitfall", "principle", "idea"]},
    {"name": "domains", "type": "list", "required": True, "vocabulary": ["area-a", "area-b"]},
    {"name": "status", "type": "enum", "required": True,
     "values": ["draft", "verified", "needs-review", "archived"], "default": "draft"},
    {"name": "confidence", "type": "enum", "required": False,
     "values": ["high", "medium", "low"], "default": "medium"},
    {"name": "source", "type": "string", "required": False},
    {"name": "updated", "type": "date", "required": False, "auto": "today"},
    {"name": "review_after", "type": "date", "required": False, "auto": "today+90"},
]


def resolve_config_path(explicit: str | None = None) -> Path:
    if explicit:
        p = Path(explicit).expanduser()
    elif os.environ.get("VAULT_UPDATE_CONFIG"):
        p = Path(os.environ["VAULT_UPDATE_CONFIG"]).expanduser()
    else:
        p = Path.home() / ".vault-update" / "config.json"
    return p


def _norm_rel(p: str) -> str:
    return PurePosixPath(p.replace("\\", "/")).as_posix()


def _is_safe_rel(p: Any) -> bool:
    if not isinstance(p, str) or not p.strip():
        return False
    raw = p.replace("\\", "/")
    if raw.startswith("/") or _DRIVE_RE.match(raw):
        return False
    parts = [x for x in raw.split("/") if x not in ("", ".")]
    if not parts:
        return False
    if any(x == ".." for x in parts):
        return False
    return True


def load_config(path: str | None = None) -> dict[str, Any]:
    cfg_path = resolve_config_path(path)
    if not cfg_path.is_file():
        raise ConfigError(
            f"配置文件不存在: {cfg_path}。请先把 config/config.example.json 复制为 {cfg_path} 并填写本机路径。"
        )
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"配置文件不是合法 JSON: {cfg_path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise ConfigError("配置文件根节点必须是 JSON 对象")
    cfg: dict[str, Any] = dict(DEFAULT_CONFIG)
    cfg.update(raw)
    lp = dict(DEFAULT_CONFIG["link_policy"])
    if isinstance(raw.get("link_policy"), dict):
        lp.update(raw["link_policy"])
    cfg["link_policy"] = lp
    errors = validate_config(cfg)
    if errors:
        raise ConfigError("配置校验失败:\n- " + "\n- ".join(errors))
    cfg["_config_path"] = str(cfg_path.resolve())
    return cfg


def validate_config(cfg: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    for key in ("vault_path", "knowledge_dir", "id_field", "title_field"):
        if not cfg.get(key) or not str(cfg.get(key)).strip():
            errs.append(f"缺少必填配置项: {key}")
    if cfg.get("knowledge_dir") and not _is_safe_rel(cfg["knowledge_dir"]):
        errs.append("knowledge_dir 必须是 Vault 内的安全相对路径（不能为绝对路径、不能含 ..）")
    for key in ("nodes_subdir", "processed_subdir", "conflicts_subdir"):
        if not _is_safe_rel(cfg.get(key)):
            errs.append(f"{key} 必须是安全相对路径: {cfg.get(key)!r}")
    index_file = cfg.get("index_file")
    if not isinstance(index_file, str) or not index_file.strip() or "/" in index_file or "\\" in index_file:
        errs.append("index_file 只能是文件名（不含目录分隔符）")
    try:
        ratio = float(cfg.get("frozen_ratio"))
        if not 0.0 <= ratio <= 1.0:
            errs.append("frozen_ratio 必须在 0 到 1 之间")
    except (TypeError, ValueError):
        errs.append("frozen_ratio 必须是数字")
    try:
        limit = int(cfg.get("max_source_bytes"))
        if limit <= 0:
            errs.append("max_source_bytes 必须大于 0")
    except (TypeError, ValueError):
        errs.append("max_source_bytes 必须是整数")
    lp = cfg.get("link_policy") or {}
    if not isinstance(lp, dict) or lp.get("dangling", "conflict") not in ("conflict", "drop", "allow"):
        errs.append("link_policy.dangling 只能是 conflict / drop / allow")
    for key in ("frozen_paths", "frozen_markers", "ignore_dirs", "index_links", "index_columns"):
        if not isinstance(cfg.get(key), list):
            errs.append(f"{key} 必须是数组")
    fields = cfg.get("managed_fields")
    names: list[str] = []
    if not isinstance(fields, list) or not fields:
        errs.append("managed_fields 必须是非空数组")
    else:
        for i, f in enumerate(fields):
            if not isinstance(f, dict):
                errs.append(f"managed_fields[{i}] 必须是对象")
                continue
            nm = f.get("name")
            if not isinstance(nm, str) or not nm.strip():
                errs.append(f"managed_fields[{i}] 缺少 name")
                continue
            if nm in names:
                errs.append(f"managed_fields 字段名重复: {nm}")
            names.append(nm)
            t = f.get("type")
            if t not in FIELD_TYPES:
                errs.append(f"字段 {nm} 的 type 非法: {t!r}")
            if t == "enum":
                vals = f.get("values")
                if not isinstance(vals, list) or not vals or not all(isinstance(v, str) and v.strip() for v in vals):
                    errs.append(f"enum 字段 {nm} 需要非空字符串数组 values")
            if t == "list" and "vocabulary" in f and not isinstance(f.get("vocabulary"), list):
                errs.append(f"list 字段 {nm} 的 vocabulary 必须是数组")
            auto = f.get("auto")
            if auto is not None and auto != "id" and not (isinstance(auto, str) and _AUTO_DATE_RE.match(auto)):
                errs.append(f"字段 {nm} 的 auto 非法: {auto!r}（仅 id / today / today+N）")
            if "required" in f and not isinstance(f["required"], bool):
                errs.append(f"字段 {nm} 的 required 必须是布尔值")
    if names:
        if cfg.get("id_field") not in names:
            errs.append("id_field 必须出现在 managed_fields 中")
        if cfg.get("title_field") not in names:
            errs.append("title_field 必须出现在 managed_fields 中")
        for col in cfg.get("index_columns") or []:
            if col not in names:
                errs.append(f"index_columns 引用了未定义字段: {col}")
    return errs


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def resolve_paths(cfg: dict[str, Any]) -> dict[str, Any]:
    vault = Path(os.path.expandvars(os.path.expanduser(str(cfg["vault_path"])))).resolve()
    if not vault.is_dir():
        raise ConfigError(f"vault_path 不存在或不是目录: {vault}")
    know_rel = _norm_rel(str(cfg["knowledge_dir"]))
    if know_rel in ("", "."):
        raise ConfigError("knowledge_dir 不能是 Vault 根目录")
    know_dir = vault / know_rel
    if not _is_within(know_dir, vault) or know_dir.resolve() == vault:
        raise ConfigError("knowledge_dir 解析后必须位于 Vault 内且不能等于 Vault 根")
    for fr in cfg.get("frozen_paths") or []:
        frp = _norm_rel(str(fr)).strip("/")
        if not frp:
            continue
        if know_rel == frp or know_rel.startswith(frp + "/") or frp.startswith(know_rel + "/"):
            raise ConfigError(f"knowledge_dir 与 frozen_paths 重叠: {know_rel} vs {frp}")

    inbox_raw = Path(os.path.expandvars(os.path.expanduser(str(cfg["inbox_dir"]))))
    inbox = inbox_raw if inbox_raw.is_absolute() else (vault / inbox_raw)
    inbox = inbox.resolve() if inbox.exists() else Path(os.path.abspath(str(inbox)))
    inbox_rel: str | None = None
    if _is_within(inbox, vault):
        inbox_rel = inbox.resolve().relative_to(vault).as_posix()
        if inbox_rel in ("", "."):
            raise ConfigError("inbox_dir 不能是 Vault 根目录")
    state_dir = Path(os.path.expandvars(os.path.expanduser(str(cfg.get("state_dir") or "~/.vault-update/state")))).resolve()
    if _is_within(state_dir, vault):
        raise ConfigError("state_dir 必须位于 Vault 之外，避免污染知识图谱")

    return {
        "vault": vault,
        "knowledge_rel": know_rel,
        "knowledge_dir": know_dir,
        "nodes_rel": f"{know_rel}/{cfg['nodes_subdir']}",
        "nodes_dir": know_dir / cfg["nodes_subdir"],
        "index_rel": f"{know_rel}/{cfg['index_file']}",
        "index_path": know_dir / cfg["index_file"],
        "inbox": inbox,
        "inbox_rel": inbox_rel,
        "processed": inbox / cfg["processed_subdir"],
        "conflicts": inbox / cfg["conflicts_subdir"],
        "state_dir": state_dir,
    }
