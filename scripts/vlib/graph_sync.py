"""graph_sync.py - v2 native graph presets (graph bookmarks of the Obsidian core Bookmarks plugin).

Core facts (verified against the Obsidian 1.13.7 desktop app code):
- The core Bookmarks plugin stores `.obsidian/bookmarks.json` with a top-level `{"items": [...]}`.
- A graph bookmark entry is `{"type": "graph", "ctime": <ms>, "title": "...", "options": <graph options>}`;
  clicking the bookmark opens the native graph view with the saved `options` (where `options.search`
  is the native filter query).
- So both "per-category graphs" and "strong/weak modes" are implemented with native bookmarks plus
  native search filters; no third-party plugin is required.

Write policy: `.obsidian/bookmarks.json` is modified only when the platform is supported, the config
structure is recognized, Bookmarks is enabled, Obsidian is not running, and the user has not disabled
writes. If any condition fails, the result degrades to printing filter queries plus manual steps and
never touches the vault config.
"""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any, Callable

from . import compat, config as cfgmod, frontmatter as fmmod, nodefile, planner, vault as vaultmod, writer

BOOKMARKS_REL = ".obsidian/bookmarks.json"
GRAPH_JSON_REL = ".obsidian/graph.json"
CORE_PLUGINS_REL = ".obsidian/core-plugins.json"


class GraphError(Exception):
    """Graph sync argument or runtime error (CLI exit code 1)."""


def get_graph_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return the graph config merged over defaults (the original cfg is not modified)."""
    g = copy.deepcopy(cfgmod.DEFAULT_GRAPH_CONFIG)
    raw = cfg.get("graph")
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k == "weak" and isinstance(v, dict):
                g["weak"].update(v)
            elif k == "titles" and isinstance(v, dict):
                g["titles"].update(v)
            else:
                g[k] = v
    # Covers old configs whose graph key was not injected by load_config
    t = g.get("titles")
    if not isinstance(t, dict):
        g["titles"] = copy.deepcopy(cfgmod.DEFAULT_GRAPH_CONFIG["titles"])
    w = g.get("weak")
    if not isinstance(w, dict):
        g["weak"] = copy.deepcopy(cfgmod.DEFAULT_GRAPH_CONFIG["weak"])
    return g


def resolve_roles(cfg: dict[str, Any], g: dict[str, Any]) -> dict[str, str | None]:
    """Resolve the managed field names used as category / status / confidence."""
    names = [d["name"] for d in cfg.get("managed_fields") or [] if isinstance(d, dict) and d.get("name")]
    cat = g.get("category_field")
    if not cat:
        for d in cfg.get("managed_fields") or []:
            if isinstance(d, dict) and d.get("type") == "list" and d.get("vocabulary"):
                cat = d["name"]
                break
    if not cat:
        for d in cfg.get("managed_fields") or []:
            if isinstance(d, dict) and d.get("type") == "list":
                cat = d["name"]
                break
    status = g.get("status_field")
    if not status:
        for cand in ("status", "\u72b6\u6001"):
            if cand in names:
                status = cand
                break
    confidence = g.get("confidence_field")
    if not confidence:
        for cand in ("confidence", "\u7f6e\u4fe1\u5ea6"):
            if cand in names:
                confidence = cand
                break
    return {"category": cat if cat in names else None,
            "status": status if status in names else None,
            "confidence": confidence if confidence in names else None}


# ---------------------------------------------------------------- node reading


def _norm_fields(fm_map: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for defn in cfg.get("managed_fields") or []:
        name = defn["name"]
        if name not in fm_map:
            continue
        try:
            fields[name] = planner._normalize_value(defn, fm_map[name])
        except ValueError:
            fields[name] = fm_map[name]
    return fields


def load_nodes(cfg: dict[str, Any], paths: dict[str, Any]) -> list[dict[str, Any]]:
    """Read managed nodes, their managed fields and managed link blocks (read-only)."""
    nodes: list[dict[str, Any]] = []
    nodes_dir: Path = paths["nodes_dir"]
    if not nodes_dir.is_dir():
        return nodes
    title_field = cfg.get("title_field", "title")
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
        fields = _norm_fields(fm_map, cfg)
        lk = nodefile.find_block(text, nodefile.LINKS)
        links = [t for t, _label in planner._parse_links_from_block(lk["inner"])] if lk else []
        nodes.append({
            "id": p.stem,
            "filename": p.name,
            "path": f"{paths['nodes_rel']}/{p.name}",
            "title": planner._fmt(fields.get(title_field)) or p.stem,
            "fields": fields,
            "links": links,
        })
    return nodes


def _categories_of(node: dict[str, Any], roles: dict[str, str | None]) -> list[str]:
    cat_field = roles.get("category")
    if not cat_field:
        return []
    raw = node["fields"].get(cat_field)
    vals = raw if isinstance(raw, (list, tuple)) else ([raw] if raw not in (None, "") else [])
    out: list[str] = []
    for v in vals:
        s = str(v).strip()
        if s and s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------- weak-mode selection


def select_weak(nodes: list[dict[str, Any]], g: dict[str, Any],
                roles: dict[str, str | None]) -> dict[str, Any]:
    """Weak-mode candidates: drop status/confidence blocklists -> undirected degree among managed nodes >= min_degree -> top max_nodes by degree."""
    weak = g["weak"]
    excl_s = set(str(x) for x in (weak.get("exclude_status") or []))
    excl_c = set(str(x) for x in (weak.get("exclude_confidence") or []))
    status_field, conf_field = roles.get("status"), roles.get("confidence")
    min_degree = int(weak.get("min_degree", 1))
    max_nodes = int(weak.get("max_nodes", 200))

    candidates: list[dict[str, Any]] = []
    ex_status = ex_conf = 0
    for n in nodes:
        if status_field and str(n["fields"].get(status_field) or "") in excl_s:
            ex_status += 1
            continue
        if conf_field and str(n["fields"].get(conf_field) or "") in excl_c:
            ex_conf += 1
            continue
        candidates.append(n)

    ids = {n["id"] for n in candidates}
    adj: dict[str, set[str]] = {n["id"]: set() for n in candidates}
    for n in candidates:
        for t in n["links"]:
            if t in ids and t != n["id"]:
                adj[n["id"]].add(t)
                adj[t].add(n["id"])

    qualified = [n for n in candidates if len(adj[n["id"]]) >= min_degree]
    dropped_degree = len(candidates) - len(qualified)
    qualified.sort(key=lambda n: (-len(adj[n["id"]]), n["id"]))
    selected = qualified[:max_nodes]
    dropped_cap = len(qualified) - len(selected)
    degree = {n["id"]: len(adj[n["id"]]) for n in selected}
    edges = []
    sel_ids = {n["id"] for n in selected}
    for nid in sorted(sel_ids):
        for t in sorted(adj[nid]):
            if t in sel_ids and nid < t:
                edges.append([nid, t])
    return {
        "nodes": selected,
        "degree": degree,
        "edges": edges,
        "stats": {
            "total_nodes": len(nodes),
            "candidates": len(candidates),
            "selected": len(selected),
            "excluded_by_status": ex_status,
            "excluded_by_confidence": ex_conf,
            "dropped_by_degree": dropped_degree,
            "dropped_by_cap": dropped_cap,
            "min_degree": min_degree,
            "max_nodes": max_nodes,
        },
    }


def category_groups(nodes: list[dict[str, Any]], roles: dict[str, str | None],
                    min_nodes: int) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    unassigned = 0
    for n in nodes:
        cats = _categories_of(n, roles)
        if not cats:
            unassigned += 1
            continue
        for c in cats:
            groups.setdefault(c, []).append(n)
    included: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for c in sorted(groups):
        ns = sorted(groups[c], key=lambda x: x["id"])
        if len(ns) >= min_nodes:
            included.append({"category": c, "nodes": ns})
        else:
            skipped.append({"category": c, "count": len(ns)})
    return {"included": included, "skipped": skipped, "unassigned": unassigned}


# ---------------------------------------------------------------- filter query and presets


def _quote_search(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_search_query(rel_paths: list[str]) -> str:
    """Build an Obsidian native search filter: path:"a.md" OR path:"b.md" (OR must be uppercase)."""
    return " OR ".join(f"path:{_quote_search(p)}" for p in sorted(rel_paths))


def build_presets(nodes: list[dict[str, Any]], g: dict[str, Any], roles: dict[str, str | None],
                  mode: str) -> dict[str, Any]:
    titles = g["titles"]
    weak = select_weak(nodes, g, roles)
    cats = category_groups(nodes, roles, int(g.get("category_min_nodes", 2)))
    presets: list[dict[str, Any]] = []
    if mode == "strong":
        presets.append({
            "key": "main", "title": titles["strong"], "kind": "strong",
            "search": "", "nodes": [], "node_count": None,
            "note": "native full graph: empty filter query, shows every native node and edge in the vault",
        })
    elif weak["nodes"]:
        presets.append({
            "key": "main", "title": titles["weak"], "kind": "weak",
            "search": build_search_query([n["path"] for n in weak["nodes"]]),
            "nodes": [n["id"] for n in weak["nodes"]],
            "node_count": len(weak["nodes"]),
            "note": "weak-link graph: only the highly connected managed nodes and the edges between them",
        })
    if g.get("category_graphs", True):
        for grp in cats["included"]:
            cat = grp["category"]
            presets.append({
                "key": f"category:{cat}",
                "title": f"{titles['category_prefix']}{cat}",
                "kind": "category",
                "category": cat,
                "search": build_search_query([n["path"] for n in grp["nodes"]]),
                "nodes": [n["id"] for n in grp["nodes"]],
                "node_count": len(grp["nodes"]),
                "note": f"category graph: shows only managed nodes in category '{cat}' and the edges between them",
            })
    return {"presets": presets, "weak": weak, "categories": cats}


def _presets_slim(presets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for p in presets:
        item = {k: p[k] for k in ("key", "title", "kind", "search", "nodes", "node_count", "note") if k in p}
        if "category" in p:
            item["category"] = p["category"]
        out.append(item)
    return out


# ---------------------------------------------------------------- bookmark read/write


def _load_graph_base_options(vault: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads((vault / GRAPH_JSON_REL).read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return None
    return obj if isinstance(obj, dict) else None


def _load_bookmarks_obj(vault: Path) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Return (object or None, whether the file exists, error reason)."""
    p = vault / BOOKMARKS_REL
    if not p.exists():
        return None, False, None
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        return None, True, f"bookmarks.json cannot be parsed: {exc}"
    if not isinstance(obj, dict) or not isinstance(obj.get("items"), list):
        return None, True, "bookmarks.json is missing the items array"
    for it in obj["items"]:
        if not isinstance(it, dict):
            return None, True, "bookmarks.json items contains a non-object entry"
    return obj, True, None


def merge_bookmarks(existing: dict[str, Any] | None, presets: list[dict[str, Any]],
                    graph_options: dict[str, Any], group_title: str,
                    prev_managed_titles: list[str], now_ms: int) -> tuple[dict[str, Any], list[str]]:
    """Merge presets into the bookmarks object: only create/update titles managed by this skill, keep other bookmarks and group order."""
    base = copy.deepcopy(existing) if existing is not None else {"items": []}
    items = base.setdefault("items", [])
    if not isinstance(items, list):
        raise GraphError("bookmarks.json items is not an array")
    group = None
    for it in items:
        if isinstance(it, dict) and it.get("type") == "group" and it.get("title") == group_title:
            group = it
            break
    if group is None:
        group = {"type": "group", "ctime": now_ms, "title": group_title, "items": []}
        items.append(group)
    if not isinstance(group.get("items"), list):
        raise GraphError(f"Bookmark group {group_title!r} items is not an array")

    desired = {p["title"]: p for p in presets}
    prev = set(prev_managed_titles)
    new_group_items: list[Any] = []
    used: set[str] = set()
    for it in group["items"]:
        if not isinstance(it, dict):
            new_group_items.append(it)
            continue
        title = it.get("title")
        if it.get("type") == "graph" and title in desired and title not in used:
            upd = copy.deepcopy(it)
            opts = copy.deepcopy(graph_options)
            opts["search"] = desired[title]["search"]
            upd["options"] = opts
            upd.setdefault("ctime", now_ms)
            new_group_items.append(upd)
            used.add(title)
        elif it.get("type") == "graph" and title in prev:
            # Managed by this skill last time but not generated this time (old mode main graph or vanished category)
            continue
        else:
            new_group_items.append(it)
    for title, p in desired.items():
        if title in used:
            continue
        opts = copy.deepcopy(graph_options)
        opts["search"] = p["search"]
        new_group_items.append({"type": "graph", "ctime": now_ms, "title": title, "options": opts})
    group["items"] = new_group_items
    managed_titles = [p["title"] for p in presets]
    return base, managed_titles


def _manual_block(g: dict[str, Any], presets_slim: list[dict[str, Any]]) -> dict[str, Any]:
    group_title = g["group_title"]
    steps = [
        "In Obsidian open Settings -> Core plugins and make sure Bookmarks and Graph view are enabled.",
        "For each preset below: open the graph view, use its top-right settings -> Filters -> Search, and paste the search filter (for strong mode, clear the search box).",
        f"Open the graph tab menu (or run the command 'Bookmarks: Bookmark current tab...'), name the bookmark as the preset title and put it in the group '{group_title}'.",
        "Once saved, clicking a bookmark opens the native graph view in that filter state; weak and category filters rely only on the path: search syntax.",
    ]
    return {"group_title": group_title, "steps": steps, "presets": presets_slim}


def _fallback(mode: str, reason: str, message: str, *, presets_slim: list[dict[str, Any]],
              weak_info: dict[str, Any], cats: dict[str, Any], g: dict[str, Any],
              compat_info: dict[str, Any] | None = None, warnings: list[str] | None = None,
              extra: dict[str, Any] | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {
        "ok": True,
        "status": "fallback",
        "applied": False,
        "changed": False,
        "mode": mode,
        "reason": reason,
        "message": message,
        "weak": weak_info,
        "categories": {"included": [{"category": x["category"], "count": len(x["nodes"])} for x in cats.get("included", [])],
                       "skipped": cats.get("skipped", []), "unassigned": cats.get("unassigned", 0)},
        "presets": presets_slim,
        "manual": _manual_block(g, presets_slim),
        "compat": compat_info,
        "warnings": warnings or [],
        "run_id": None,
        "report_path": None,
        "exit_code": 0,
    }
    if extra:
        res.update(extra)
    return res


# ---------------------------------------------------------------- main flow


def sync_graph(cfg: dict[str, Any], paths: dict[str, Any], *, mode: str | None = None,
               dry_run: bool = False, force_manual: bool = False,
               running_probe: Callable[[], bool | None] | None = None,
               platform_probe: Callable[[], dict[str, Any]] | None = None,
               now_ms: int | None = None) -> dict[str, Any]:
    g = get_graph_cfg(cfg)
    if mode is not None and mode not in ("strong", "weak"):
        raise GraphError("mode must be strong or weak")
    state = writer.load_state(paths)
    state_graph = state.get("graph") if isinstance(state.get("graph"), dict) else {}
    if mode is None:
        mode = state_graph.get("mode") or g.get("mode") or "strong"
    roles = resolve_roles(cfg, g)
    vault_root: Path = paths["vault"]

    nodes = load_nodes(cfg, paths)
    built = build_presets(nodes, g, roles, mode)
    presets: list[dict[str, Any]] = built["presets"]
    weak = built["weak"]
    cats = built["categories"]
    slim = _presets_slim(presets)
    warnings: list[str] = []
    plat = (platform_probe or compat.platform_info)()
    compat_info = compat.check_bookmarks_support(vault_root)

    if not plat.get("supported"):
        return _fallback(mode, "platform_unsupported",
                         f"Current platform {plat.get('system')} is outside the verified Windows / macOS / Linux set; refusing to auto-write config",
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    if mode == "weak" and not weak["nodes"]:
        msg = ("Weak-mode candidate set is empty (no qualifying highly connected node): add links between managed nodes, "
               "adjust graph.weak.min_degree / exclude_status / exclude_confidence, or switch to strong mode")
        return _fallback(mode, "weak_empty", msg, presets_slim=slim, weak_info=weak, cats=cats,
                         g=g, compat_info=compat_info, warnings=warnings)
    if force_manual:
        return _fallback(mode, "force_manual", "Requested filter queries and manual steps only; .obsidian config not written",
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    if not g.get("write_bookmarks", True):
        return _fallback(mode, "write_disabled", "graph.write_bookmarks=false: printing filter queries and manual steps only",
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    if not compat_info.get("ok"):
        return _fallback(mode, str(compat_info.get("reason") or "incompatible"),
                         str(compat_info.get("message") or "Obsidian config structure is incompatible"),
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    graph_options = _load_graph_base_options(vault_root)
    if graph_options is None:
        return _fallback(mode, "graph_config_missing",
                         "Missing or unparsable .obsidian/graph.json; cannot build graph bookmark options",
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    probe = running_probe or compat.is_obsidian_running
    running = probe()
    if g.get("require_obsidian_closed", True) and running is not False:
        state_text = "is running" if running else "running state cannot be confirmed"
        msg = (f"Obsidian {state_text}: writing .obsidian/bookmarks.json while it runs may be overwritten by its in-memory state. "
               "Close Obsidian and rerun the graph command, or save the bookmarks through the manual steps")
        return _fallback(mode, "obsidian_running_or_unknown", msg,
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings, extra={"obsidian_running": running})

    existing, existed, err = _load_bookmarks_obj(vault_root)
    if err:
        return _fallback(mode, "bookmarks_schema_unsupported", err,
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    prev_titles = [str(x) for x in (state_graph.get("managed_titles") or [])]
    stamp = int(now_ms if now_ms is not None else time.time() * 1000)
    try:
        new_obj, managed_titles = merge_bookmarks(existing, presets, graph_options,
                                                  g["group_title"], prev_titles, stamp)
    except GraphError as exc:
        return _fallback(mode, "bookmarks_schema_unsupported", str(exc),
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    changed = (existing is None) or (new_obj != existing)

    base_result: dict[str, Any] = {
        "ok": True,
        "mode": mode,
        "platform": plat,
        "obsidian_version": compat_info.get("obsidian_version"),
        "bookmarks_path": BOOKMARKS_REL,
        "group_title": g["group_title"],
        "managed_titles": managed_titles,
        "weak": weak,
        "categories": {"included": [{"category": x["category"], "count": len(x["nodes"])} for x in cats.get("included", [])],
                       "skipped": cats.get("skipped", []), "unassigned": cats.get("unassigned", 0)},
        "presets": slim,
        "warnings": warnings,
        "changed": changed,
    }
    if dry_run:
        base_result.update({
            "status": "dry-run", "applied": False, "would_write": changed,
            "run_id": None, "report_path": None, "manifest_path": None, "backups_dir": None,
            "exit_code": 0,
        })
        return base_result

    if not changed:
        # Bookmarks unchanged: only record the mode/managed titles baseline; no vault write, no manifest
        prev_graph = state.get("graph")
        desired_state = {
            "mode": mode, "group_title": g["group_title"], "managed_titles": managed_titles,
            "bookmarks_path": BOOKMARKS_REL,
            "after_sha256": (existing is not None and
                             vaultmod.sha256_bytes((vault_root / BOOKMARKS_REL).read_bytes()) or None),
            "run_id": state_graph.get("run_id"),
            "updated_at": state_graph.get("updated_at") or writer.now_iso(),
        }
        if prev_graph != desired_state:
            state["graph"] = desired_state
            writer.save_state(paths, state)
        base_result.update({
            "status": "unchanged", "applied": True, "changed": False,
            "run_id": None, "report_path": None, "manifest_path": None, "backups_dir": None,
            "exit_code": 0,
        })
        return base_result

    run_id = writer.new_run_id()
    state_dir: Path = paths["state_dir"]
    target = vault_root / BOOKMARKS_REL
    data = (json.dumps(new_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    old_bytes = target.read_bytes() if existed else None
    before_sha = vaultmod.sha256_bytes(old_bytes) if old_bytes is not None else None
    after_sha = vaultmod.sha256_bytes(data)
    backup_root = state_dir / "backups" / run_id
    backup_rel: str | None = None
    if existed and old_bytes is not None:
        bp = backup_root.joinpath(*BOOKMARKS_REL.split("/"))
        bp.parent.mkdir(parents=True, exist_ok=True)
        writer.atomic_write(bp, old_bytes)
        backup_rel = bp.relative_to(state_dir).as_posix()

    before = vaultmod.snapshot(vault_root, cfg)
    try:
        writer.atomic_write(target, data)
    except OSError as exc:
        try:
            if existed and old_bytes is not None:
                writer.atomic_write(target, old_bytes)
            elif target.exists():
                target.unlink()
        except OSError:
            pass
        return _fallback(mode, "config_write_failed", f"Writing the bookmarks config failed; attempted to keep the previous state: {exc}",
                         presets_slim=slim, weak_info=weak, cats=cats, g=g, compat_info=compat_info,
                         warnings=warnings)
    after = vaultmod.snapshot(vault_root, cfg)
    actual = sorted(r for r in (set(before) | set(after)) if before.get(r) != after.get(r))
    noise = [r for r in actual if writer._is_workspace_noise(r)]
    non_noise = [r for r in actual if r not in noise]
    planned_set = {BOOKMARKS_REL}
    changed_files = [r for r in non_noise if r in planned_set]
    unexpected = [r for r in non_noise if r not in planned_set]

    prev_graph = copy.deepcopy(state.get("graph")) if "graph" in state else None
    state["graph"] = {
        "mode": mode,
        "group_title": g["group_title"],
        "managed_titles": managed_titles,
        "bookmarks_path": BOOKMARKS_REL,
        "after_sha256": after_sha,
        "run_id": run_id,
        "updated_at": writer.now_iso(),
    }
    state["updated_at"] = writer.now_iso()
    state["last_run_id"] = run_id
    writer.save_state(paths, state)

    files_meta = [{
        "path": BOOKMARKS_REL, "existed": bool(existed),
        "before_sha256": before_sha, "after_sha256": after_sha, "backup": backup_rel,
    }]
    result: dict[str, Any] = dict(base_result)
    result.update({
        "status": "applied", "applied": True, "changed": True,
        "run_id": run_id, "created_at": writer.now_iso(),
        "files": files_meta,
        "planned_files": [BOOKMARKS_REL],
        "changed_files": changed_files,
        "unexpected_changes": unexpected,
        "workspace_noise": noise,
        "backups_dir": str(backup_root) if backup_rel else None,
        "manifest_path": str(state_dir / "manifests" / f"{run_id}.json"),
        "report_path": str(state_dir / "reports" / f"{run_id}.md"),
    })
    result["exit_code"] = 1 if unexpected else 0
    manifest = {
        "schema_version": 2,
        "kind": "graph",
        "run_id": run_id,
        "mode": "apply",
        "created_at": result["created_at"],
        "vault": str(vault_root),
        "config_path": cfg.get("_config_path"),
        "graph_mode": mode,
        "group_title": g["group_title"],
        "bookmarks_path": BOOKMARKS_REL,
        "managed_titles": managed_titles,
        "presets": slim,
        "weak_stats": weak["stats"],
        "files": files_meta,
        "planned_files": [BOOKMARKS_REL],
        "changed_files": changed_files,
        "unexpected_changes": unexpected,
        "workspace_noise": noise,
        "state_prev": {"nodes": {}, "graph": prev_graph},
    }
    writer.atomic_write(Path(result["manifest_path"]), writer._json_bytes(manifest))
    writer.atomic_write(Path(result["report_path"]), render_graph_report(result, cfg).encode("utf-8"))
    return result


# ---------------------------------------------------------------- report and doctor


def _esc_cell(s: Any) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def render_graph_report(result: dict[str, Any], cfg: dict[str, Any]) -> str:
    g = get_graph_cfg(cfg)
    lines: list[str] = [f"# Native Graph Preset Report `{result.get('run_id')}`", ""]
    lines.append(f"- Mode: {'strong (native full graph)' if result.get('mode') == 'strong' else 'weak (highly connected subset)'}")
    lines.append(f"- Bookmark target: `{result.get('bookmarks_path')}` (group: `{result.get('group_title')}`)")
    lines.append(f"- Platform: {result.get('platform', {}).get('system')} / Python {result.get('platform', {}).get('python')}")
    lines.append(f"- Obsidian version: {result.get('obsidian_version') or 'not detected (decided from config structure)'}")
    lines.append(f"- Exit code: {result.get('exit_code', 0)}")
    lines.append("")
    lines += ["## Bookmark presets", "", "| Title | Kind | Nodes | Filter query |", "|---|---|---|---|"]
    for p in result.get("presets") or []:
        q = p.get("search") or "(empty: native full graph)"
        lines.append(f"| {_esc_cell(p.get('title'))} | {p.get('kind')} | {_esc_cell(p.get('node_count') if p.get('node_count') is not None else 'all')} | `{_esc_cell(q)}` |")
    lines.append("")
    st = (result.get("weak") or {}).get("stats") or {}
    if st:
        lines += ["## Weak-mode filter stats", "", "| Item | Value |", "|---|---|"]
        for k in ("total_nodes", "candidates", "selected", "excluded_by_status", "excluded_by_confidence",
                  "dropped_by_degree", "dropped_by_cap", "min_degree", "max_nodes"):
            if k in st:
                lines.append(f"| {k} | {st[k]} |")
        lines.append("")
    cats = result.get("categories") or {}
    lines += ["## Category graphs", ""]
    inc = cats.get("included") or []
    lines.append("- Generated: " + (", ".join(f"`{x['category']}` ({x['count']})" for x in inc) if inc else "none"))
    sk = cats.get("skipped") or []
    if sk:
        lines.append("- Skipped (fewer nodes than category_min_nodes): " +
                     ", ".join(f"`{x['category']}` ({x['count']})" for x in sk))
    if cats.get("unassigned"):
        lines.append(f"- Unassigned nodes: {cats['unassigned']}")
    lines.append("")
    if result.get("unexpected_changes"):
        lines += ["## Unexpected changes", ""]
        for rel in result["unexpected_changes"]:
            lines.append(f"- `{rel}`")
        lines.append("")
    lines += ["## Artifacts and rollback", ""]
    lines.append(f"- Report: `{result.get('report_path')}`")
    lines.append(f"- Manifest: `{result.get('manifest_path')}`")
    if result.get("backups_dir"):
        lines.append(f"- Backup directory: `{result['backups_dir']}`")
    lines.append(f"- Rollback command: `python scripts/vault_update.py rollback --run-id {result.get('run_id')}` (verifies the bookmark file is untouched before restoring)")
    lines.append("")
    return "\n".join(lines)


def doctor(cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    """Read-only self check: platform, Obsidian version, bookmark config compatibility, process state and graph config summary."""
    g = get_graph_cfg(cfg)
    roles = resolve_roles(cfg, g)
    state = writer.load_state(paths)
    sg = state.get("graph") if isinstance(state.get("graph"), dict) else {}
    plat = compat.platform_info()
    bm = compat.check_bookmarks_support(paths["vault"])
    running = compat.is_obsidian_running()
    nodes = load_nodes(cfg, paths)
    return {
        "ok": True,
        "platform": plat,
        "obsidian": compat.obsidian_version_info(),
        "bookmarks": bm,
        "obsidian_running": running,
        "graph": {
            "mode_config": g.get("mode"),
            "mode_state": sg.get("mode"),
            "roles": roles,
            "group_title": g.get("group_title"),
            "write_bookmarks": g.get("write_bookmarks"),
            "require_obsidian_closed": g.get("require_obsidian_closed"),
            "managed_nodes": len(nodes),
            "weak": g.get("weak"),
        },
        "ready_for_auto_write": bool(plat.get("supported") and bm.get("ok") and running is False),
    }
