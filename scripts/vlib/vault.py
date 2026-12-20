"""vault.py - vault sampling profile, frozen-zone detection and whole-vault hash snapshot."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Any

from . import frontmatter as fmmod


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def to_rel_posix(path: Path, root: Path) -> str:
    return PurePosixPath(*path.relative_to(root).parts).as_posix()


def _norm_prefix(raw: Any) -> str:
    s = str(raw).replace("\\", "/").strip()
    return s.strip("/")


def _match_prefix(rel: str, prefixes: list[str]) -> bool:
    for p in prefixes:
        if p and (rel == p or rel.startswith(p + "/")):
            return True
    return False


def _has_frozen_marker(value: Any, markers: list[str]) -> bool:
    if value is None or not markers:
        return False
    if isinstance(value, (list, tuple)):
        text = " ".join(str(v) for v in value)
    else:
        text = str(value)
    low = text.lower()
    return any(m in low for m in markers)


def _is_dot(name: str) -> bool:
    return name.startswith(".")


def build_profile(vault: Path, cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    """Scan the vault (read-only) and build a profile: file inventory, stem index, frontmatter keys, frozen zones."""
    ignore = set(cfg.get("ignore_dirs") or [])
    inbox_rel = paths.get("inbox_rel")
    frozen_paths = [p for p in (_norm_prefix(x) for x in (cfg.get("frozen_paths") or [])) if p]
    markers = [str(m).lower() for m in (cfg.get("frozen_markers") or []) if str(m).strip()]
    ratio = float(cfg.get("frozen_ratio", 0.5))
    maint_field = cfg.get("maintenance_field", "maintenance")
    know_rel = paths["knowledge_rel"]

    files: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(vault):
        rel_dir = to_rel_posix(Path(dirpath), vault)
        if rel_dir == ".":
            rel_dir = ""
        keep: list[str] = []
        for d in sorted(dirnames):
            if _is_dot(d) or d in ignore:
                continue
            rel_d = f"{rel_dir}/{d}" if rel_dir else d
            if inbox_rel and (rel_d == inbox_rel or rel_d.startswith(inbox_rel + "/")):
                continue
            keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            if _is_dot(fn) or not fn.lower().endswith(".md"):
                continue
            p = Path(dirpath) / fn
            rel = f"{rel_dir}/{fn}" if rel_dir else fn
            try:
                raw = p.read_bytes()
                text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            except OSError:
                continue
            fm_text, _ = fmmod.split_document(text)
            fm_map = fmmod.to_map(fm_text) if fm_text is not None else {}
            direct = _match_prefix(rel, frozen_paths) or _has_frozen_marker(fm_map.get(maint_field), markers)
            files.append({
                "rel": rel,
                "stem": p.stem,
                "sha256": sha256_bytes(raw),
                "fm_map": fm_map,
                "direct_frozen": direct,
                "dir": rel_dir,
            })

    dir_stats: dict[str, list[int]] = {}
    for f in files:
        st = dir_stats.setdefault(f["dir"], [0, 0])
        st[1] += 1
        if f["direct_frozen"]:
            st[0] += 1
    frozen_dirs = sorted(
        d for d, (frozen_n, total) in dir_stats.items()
        if d != "" and total > 0 and frozen_n / total >= ratio
    )

    frozen_files: list[str] = []
    stems: dict[str, list[str]] = {}
    fm_keys: dict[str, int] = {}
    for f in files:
        rel = f["rel"]
        in_knowledge = rel == know_rel or rel.startswith(know_rel + "/")
        is_frozen = (not in_knowledge) and (f["direct_frozen"] or f["dir"] in frozen_dirs)
        if is_frozen:
            frozen_files.append(rel)
        stems.setdefault(f["stem"], []).append(rel)
        for k in f["fm_map"]:
            fm_keys[k] = fm_keys.get(k, 0) + 1

    return {
        "schema_version": 1,
        "vault": str(vault),
        "md_count": len(files),
        "files": files,
        "stems": stems,
        "frozen_files": sorted(frozen_files),
        "frozen_dirs": frozen_dirs,
        "frontmatter_keys": dict(sorted(fm_keys.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def snapshot(vault: Path, cfg: dict[str, Any], exclude_prefixes: list[str] | None = None) -> dict[str, str]:
    """Whole-vault file hash snapshot (includes .obsidian; excludes .git, ignore_dirs and exclude_prefixes)."""
    ignore = set(cfg.get("ignore_dirs") or [])
    keep_dot = {".obsidian"}
    skip = {".git"}
    excludes = [p for p in (_norm_prefix(x) for x in (exclude_prefixes or [])) if p]
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(vault):
        rel_dir = to_rel_posix(Path(dirpath), vault)
        if rel_dir == ".":
            rel_dir = ""
        allowed: list[str] = []
        for d in sorted(dirnames):
            if d in skip:
                continue
            if _is_dot(d) and d not in keep_dot:
                continue
            if d in ignore and d not in keep_dot:
                continue
            rel_d = f"{rel_dir}/{d}" if rel_dir else d
            if _match_prefix(rel_d, excludes):
                continue
            allowed.append(d)
        dirnames[:] = allowed
        for fn in sorted(filenames):
            rel = f"{rel_dir}/{fn}" if rel_dir else fn
            if _match_prefix(rel, excludes):
                continue
            try:
                out[rel] = sha256_bytes((Path(dirpath) / fn).read_bytes())
            except OSError:
                continue
    return out
