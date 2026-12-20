"""config.py - configuration defaults, loading, validation and path resolution."""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any


class ConfigError(ValueError):
    """Configuration or path validation failure (CLI exit code 1)."""


FIELD_TYPES = ("string", "enum", "list", "date")
_AUTO_DATE_RE = re.compile(r"^today(?:\+(\d+))?$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# Added in v2: native graph presets (graph bookmarks of the core Bookmarks plugin).
# Old configs without this key fall back to the defaults below, and update/rollback
# behavior is unchanged; only an explicit graph subcommand reads or writes bookmarks config.
DEFAULT_GRAPH_CONFIG: dict[str, Any] = {
    "mode": "strong",                # initial mode; runtime choice is stored in state.graph.mode
    "category_field": None,          # category field (defaults to first list field with vocabulary)
    "status_field": None,            # status field (auto-detected from status / legacy alias)
    "confidence_field": None,        # confidence field (auto-detected from confidence / legacy alias)
    "group_title": "Vault Update Graphs",
    "category_graphs": True,
    "category_min_nodes": 2,
    "write_bookmarks": True,         # when False, only print filter queries and manual steps
    "require_obsidian_closed": True, # when True, never write config while Obsidian runs or is unknown
    "titles": {
        "strong": "Knowledge Graph - Strong",
        "weak": "Knowledge Graph - Weak",
        "category_prefix": "Category Graph - ",
    },
    "weak": {
        "exclude_status": ["archived"],
        "exclude_confidence": ["low"],
        "min_degree": 1,
        "max_nodes": 200,
    },
}

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 2,
    "nodes_subdir": "nodes",
    "index_file": "_index.md",
    "inbox_dir": "vault-update-inbox",
    "processed_subdir": "processed",
    "conflicts_subdir": "conflicts",
    "index_links": [],
    "frozen_paths": [],
    # The two non-ASCII entries are legacy default markers, kept as Unicode escapes so
    # old Chinese generated zones are still detected as frozen.
    "frozen_markers": ["auto-generated", "\u6539\u5185\u5bb9\u8bf7\u6539\u751f\u6210\u811a\u672c", "\u8bf7\u52ff\u624b\u6539"],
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
            f"Config file does not exist: {cfg_path}. Copy config/config.example.json to {cfg_path} first and fill in your local paths."
        )
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"Config file is not valid JSON: {cfg_path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise ConfigError("The config file root must be a JSON object")
    cfg: dict[str, Any] = dict(DEFAULT_CONFIG)
    cfg.update(raw)
    lp = dict(DEFAULT_CONFIG["link_policy"])
    if isinstance(raw.get("link_policy"), dict):
        lp.update(raw["link_policy"])
    cfg["link_policy"] = lp
    graph = copy.deepcopy(DEFAULT_GRAPH_CONFIG)
    if isinstance(raw.get("graph"), dict):
        for k, v in raw["graph"].items():
            if k == "weak" and isinstance(v, dict):
                graph["weak"].update(v)
            elif k == "titles" and isinstance(v, dict):
                graph["titles"].update(v)
            else:
                graph[k] = v
    cfg["graph"] = graph
    errors = validate_config(cfg)
    if errors:
        raise ConfigError("Config validation failed:\n- " + "\n- ".join(errors))
    cfg["_config_path"] = str(cfg_path.resolve())
    return cfg


def validate_config(cfg: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    for key in ("vault_path", "knowledge_dir", "id_field", "title_field"):
        if not cfg.get(key) or not str(cfg.get(key)).strip():
            errs.append(f"Missing required config key: {key}")
    if cfg.get("knowledge_dir") and not _is_safe_rel(cfg["knowledge_dir"]):
        errs.append("knowledge_dir must be a safe relative path inside the vault (no absolute path, no ..)")
    for key in ("nodes_subdir", "processed_subdir", "conflicts_subdir"):
        if not _is_safe_rel(cfg.get(key)):
            errs.append(f"{key} must be a safe relative path: {cfg.get(key)!r}")
    index_file = cfg.get("index_file")
    if not isinstance(index_file, str) or not index_file.strip() or "/" in index_file or "\\" in index_file:
        errs.append("index_file must be a file name without directory separators")
    try:
        ratio = float(cfg.get("frozen_ratio"))
        if not 0.0 <= ratio <= 1.0:
            errs.append("frozen_ratio must be between 0 and 1")
    except (TypeError, ValueError):
        errs.append("frozen_ratio must be a number")
    try:
        limit = int(cfg.get("max_source_bytes"))
        if limit <= 0:
            errs.append("max_source_bytes must be greater than 0")
    except (TypeError, ValueError):
        errs.append("max_source_bytes must be an integer")
    lp = cfg.get("link_policy") or {}
    if not isinstance(lp, dict) or lp.get("dangling", "conflict") not in ("conflict", "drop", "allow"):
        errs.append("link_policy.dangling must be conflict / drop / allow")
    for key in ("frozen_paths", "frozen_markers", "ignore_dirs", "index_links", "index_columns"):
        if not isinstance(cfg.get(key), list):
            errs.append(f"{key} must be an array")
    fields = cfg.get("managed_fields")
    names: list[str] = []
    if not isinstance(fields, list) or not fields:
        errs.append("managed_fields must be a non-empty array")
    else:
        for i, f in enumerate(fields):
            if not isinstance(f, dict):
                errs.append(f"managed_fields[{i}] must be an object")
                continue
            nm = f.get("name")
            if not isinstance(nm, str) or not nm.strip():
                errs.append(f"managed_fields[{i}] is missing name")
                continue
            if nm in names:
                errs.append(f"Duplicate managed_fields name: {nm}")
            names.append(nm)
            t = f.get("type")
            if t not in FIELD_TYPES:
                errs.append(f"Field {nm} has an invalid type: {t!r}")
            if t == "enum":
                vals = f.get("values")
                if not isinstance(vals, list) or not vals or not all(isinstance(v, str) and v.strip() for v in vals):
                    errs.append(f"enum field {nm} needs a non-empty string array values")
            if t == "list" and "vocabulary" in f and not isinstance(f.get("vocabulary"), list):
                errs.append(f"list field {nm} vocabulary must be an array")
            auto = f.get("auto")
            if auto is not None and auto != "id" and not (isinstance(auto, str) and _AUTO_DATE_RE.match(auto)):
                errs.append(f"Field {nm} has an invalid auto value: {auto!r} (only id / today / today+N)")
            if "required" in f and not isinstance(f["required"], bool):
                errs.append(f"Field {nm} required must be a boolean")
    if names:
        if cfg.get("id_field") not in names:
            errs.append("id_field must appear in managed_fields")
        if cfg.get("title_field") not in names:
            errs.append("title_field must appear in managed_fields")
        for col in cfg.get("index_columns") or []:
            if col not in names:
                errs.append(f"index_columns references an unknown field: {col}")
    # ---- v2: graph config (optional; validated when present) ----
    g = cfg.get("graph")
    if g is not None:
        if not isinstance(g, dict):
            errs.append("graph must be an object")
        else:
            if g.get("mode") not in ("strong", "weak"):
                errs.append("graph.mode must be strong or weak")
            for key in ("category_field", "status_field", "confidence_field"):
                v = g.get(key)
                if v is not None and (not isinstance(v, str) or not v.strip()):
                    errs.append(f"graph.{key} must be a field name string or null")
                elif isinstance(v, str) and v not in names:
                    errs.append(f"graph.{key} references an unknown field: {v}")
            gt = g.get("group_title")
            if not isinstance(gt, str) or not gt.strip():
                errs.append("graph.group_title must be a non-empty string")
            for key in ("category_graphs", "write_bookmarks", "require_obsidian_closed"):
                if not isinstance(g.get(key), bool):
                    errs.append(f"graph.{key} must be a boolean")
            cm = g.get("category_min_nodes")
            if isinstance(cm, bool) or not isinstance(cm, int) or cm < 1:
                errs.append("graph.category_min_nodes must be an integer >= 1")
            titles = g.get("titles")
            if not isinstance(titles, dict):
                errs.append("graph.titles must be an object")
            else:
                for key in ("strong", "weak", "category_prefix"):
                    if not isinstance(titles.get(key), str) or not titles[key].strip():
                        errs.append(f"graph.titles.{key} must be a non-empty string")
                if isinstance(titles.get("strong"), str) and titles.get("strong") == titles.get("weak"):
                    errs.append("graph.titles.strong and graph.titles.weak must differ")
            weak = g.get("weak")
            if not isinstance(weak, dict):
                errs.append("graph.weak must be an object")
            else:
                for key in ("exclude_status", "exclude_confidence"):
                    vals = weak.get(key)
                    if not isinstance(vals, list) or not all(isinstance(x, str) for x in vals):
                        errs.append(f"graph.weak.{key} must be an array of strings")
                for key, lo in (("min_degree", 0), ("max_nodes", 1)):
                    val = weak.get(key)
                    if isinstance(val, bool) or not isinstance(val, int) or val < lo:
                        errs.append(f"graph.weak.{key} must be an integer >= {lo}")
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
        raise ConfigError(f"vault_path does not exist or is not a directory: {vault}")
    know_rel = _norm_rel(str(cfg["knowledge_dir"]))
    if know_rel in ("", "."):
        raise ConfigError("knowledge_dir cannot be the vault root")
    know_dir = vault / know_rel
    if not _is_within(know_dir, vault) or know_dir.resolve() == vault:
        raise ConfigError("knowledge_dir must resolve inside the vault and must not equal the vault root")
    for fr in cfg.get("frozen_paths") or []:
        frp = _norm_rel(str(fr)).strip("/")
        if not frp:
            continue
        if know_rel == frp or know_rel.startswith(frp + "/") or frp.startswith(know_rel + "/"):
            raise ConfigError(f"knowledge_dir overlaps frozen_paths: {know_rel} vs {frp}")

    inbox_raw = Path(os.path.expandvars(os.path.expanduser(str(cfg["inbox_dir"]))))
    inbox = inbox_raw if inbox_raw.is_absolute() else (vault / inbox_raw)
    inbox = inbox.resolve() if inbox.exists() else Path(os.path.abspath(str(inbox)))
    inbox_rel: str | None = None
    if _is_within(inbox, vault):
        inbox_rel = inbox.resolve().relative_to(vault).as_posix()
        if inbox_rel in ("", "."):
            raise ConfigError("inbox_dir cannot be the vault root")
    state_dir = Path(os.path.expandvars(os.path.expanduser(str(cfg.get("state_dir") or "~/.vault-update/state")))).resolve()
    if _is_within(state_dir, vault):
        raise ConfigError("state_dir must live outside the vault so it never pollutes the knowledge graph")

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
