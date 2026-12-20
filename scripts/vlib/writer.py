"""writer.py - plan application, backups, state, manifests, reports and rollback."""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import planner
from . import vault as vaultmod


class RunError(Exception):
    """Runtime error (CLI exit code 1)."""


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def new_run_id() -> str:
    """Time-sortable, filesystem-safe run id."""
    return _dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + os.urandom(3).hex()


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n").encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    """Atomic replace via a same-directory temp file and os.replace; keeps permission bits when replacing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode: int | None = None
    if path.exists():
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            mode = None
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None and os.name != "nt":
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _target_path(vault_root: Path, rel: str) -> Path:
    return vault_root.joinpath(*rel.split("/"))


def _read_text(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _is_workspace_noise(rel: str) -> bool:
    """workspace*.json files written by the editor itself count as noise, not as unexpected changes."""
    return rel.startswith(".obsidian/workspace") and rel.endswith(".json") and "/" not in rel[len(".obsidian/"):]


def load_state(paths: dict[str, Any]) -> dict[str, Any]:
    p: Path = paths["state_dir"] / "state.json"
    if not p.is_file():
        return {"schema_version": 1, "nodes": {}}
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise RunError(f"state.json cannot be parsed: {p} ({exc})") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("nodes", {}), dict):
        raise RunError(f"state.json has an invalid structure (nodes must be an object): {p}")
    obj.setdefault("schema_version", 1)
    obj.setdefault("nodes", {})
    return obj


def save_state(paths: dict[str, Any], state: dict[str, Any]) -> None:
    state["nodes"] = dict(sorted((state.get("nodes") or {}).items()))
    atomic_write(paths["state_dir"] / "state.json", _json_bytes(state))


def _move_file(src: Path, dest_dir: Path, run_id: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():
        dest = dest_dir / f"{src.stem}__{run_id}{src.suffix}"
        n = 2
        while dest.exists():
            dest = dest_dir / f"{src.stem}__{run_id}-{n}{src.suffix}"
            n += 1
    shutil.move(str(src), str(dest))
    return dest


# ---------------------------------------------------------------- bootstrap


def bootstrap(cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    """Sample the vault read-only and write profile.json and config.suggested.json into the state dir."""
    profile = vaultmod.build_profile(paths["vault"], cfg, paths)
    state_dir: Path = paths["state_dir"]
    state_dir.mkdir(parents=True, exist_ok=True)
    profile_path = state_dir / "profile.json"
    atomic_write(profile_path, _json_bytes(profile))

    suggested = {k: v for k, v in cfg.items() if not k.startswith("_")}
    frozen = list(cfg.get("frozen_paths") or [])
    know_rel = paths["knowledge_rel"]
    for d in profile.get("frozen_dirs") or []:
        if d == know_rel or d.startswith(know_rel + "/"):
            continue
        if d not in frozen:
            frozen.append(d)
    suggested["frozen_paths"] = frozen
    suggested_path = state_dir / "config.suggested.json"
    atomic_write(suggested_path, _json_bytes(suggested))
    return {
        "md_count": profile["md_count"],
        "frozen_dirs": profile["frozen_dirs"],
        "frozen_files": profile["frozen_files"],
        "frontmatter_keys": profile["frontmatter_keys"],
        "profile_path": str(profile_path),
        "suggested_path": str(suggested_path),
    }


# ---------------------------------------------------------------- plan application


def apply_update(plan: dict[str, Any], cfg: dict[str, Any], paths: dict[str, Any], docs: list[Any],
                 state: dict[str, Any], *, today: str, run_id: str, dry_run: bool = False,
                 accept_manual_edits: bool = False, abort_on_conflict: bool = False,
                 extra_inbox_paths: list[Path] | None = None) -> dict[str, Any]:
    vault_root: Path = paths["vault"]
    state_dir: Path = paths["state_dir"]
    abort = bool(abort_on_conflict and plan.get("conflicts"))

    planned: dict[str, str] = {}
    if not abort:
        for act in plan["actions"]:
            if act.get("kind") in ("create", "update") and act.get("write") and act.get("text") is not None:
                planned[act["path"]] = act["text"]
    idx = planner.build_index(plan, cfg, paths)
    index_write_planned = bool(idx["write"] and not abort)
    if index_write_planned:
        planned[idx["path"]] = idx["text"]
    planned_sorted = sorted(planned)

    files_meta: list[dict[str, Any]] = []
    changed_files: list[str] = []
    unexpected: list[str] = []
    noise: list[str] = []
    state_prev: dict[str, Any] = {"nodes": {}}
    inbox_results: list[dict[str, Any]] = []
    manifest_path: str | None = None
    backup_root = state_dir / "backups" / run_id
    exclude = [paths["inbox_rel"]] if paths.get("inbox_rel") else None

    if not dry_run and not abort:
        before = vaultmod.snapshot(vault_root, cfg, exclude)

        # 1) Back up to the state dir (outside the vault) first; if a backup fails, nothing is written
        for rel in planned_sorted:
            target = _target_path(vault_root, rel)
            data = planned[rel].encode("utf-8")
            existed = target.is_file()
            before_sha: str | None = None
            backup_rel: str | None = None
            if existed:
                old = target.read_bytes()
                before_sha = vaultmod.sha256_bytes(old)
                bp = backup_root.joinpath(*rel.split("/"))
                bp.parent.mkdir(parents=True, exist_ok=True)
                bp.write_bytes(old)
                backup_rel = bp.relative_to(state_dir).as_posix()
            files_meta.append({
                "path": rel, "existed": existed, "before_sha256": before_sha,
                "after_sha256": vaultmod.sha256_bytes(data), "backup": backup_rel,
            })

        # 2) Write (roll back already written files on failure)
        done: list[dict[str, Any]] = []
        try:
            for meta in files_meta:
                rel = meta["path"]
                tried = _target_path(vault_root, rel)
                atomic_write(tried, planned[rel].encode("utf-8"))
                done.append(meta)
        except OSError as exc:
            for meta in reversed(done):
                rel = meta["path"]
                tried = _target_path(vault_root, rel)
                try:
                    if meta["existed"] and meta.get("backup"):
                        bp = state_dir.joinpath(*meta["backup"].split("/"))
                        atomic_write(tried, bp.read_bytes())
                    elif not meta["existed"] and tried.exists():
                        tried.unlink()
                except OSError:
                    pass
            raise RunError(f"Writing to the vault failed; already written files were rolled back: {exc}") from exc

        # 3) Post-write snapshot diff (before moving inbox files; the inbox itself is excluded from snapshots)
        after = vaultmod.snapshot(vault_root, cfg, exclude)
        actual = sorted(r for r in (set(before) | set(after)) if before.get(r) != after.get(r))
        noise = [r for r in actual if _is_workspace_noise(r)]
        non_noise = [r for r in actual if r not in noise]
        planned_set = set(planned_sorted)
        changed_files = [r for r in non_noise if r in planned_set]
        unexpected = [r for r in non_noise if r not in planned_set]

        # 4) Update state (recording the previous entries for rollback)
        nodes_state = state.setdefault("nodes", {})
        act_by_rel: dict[str, dict[str, Any]] = {}
        for act in plan["actions"]:
            if act.get("path"):
                act_by_rel[act["path"]] = act
        to_record: dict[str, tuple[str, str]] = {}
        for act in plan["actions"]:
            rel = act.get("path")
            kind = act.get("kind")
            if not rel:
                continue
            if kind in ("create", "update") and rel in planned:
                to_record[rel] = (planned[rel], str(act.get("source_sha256") or ""))
            elif kind == "noop" and rel not in nodes_state:
                # First-time adoption with identical content: record the baseline so later hand edits are detected
                existing_text = _read_text(_target_path(vault_root, rel))
                if existing_text is not None:
                    to_record[rel] = (existing_text, str(act.get("source_sha256") or ""))
        for rel, (text_value, src_sha) in to_record.items():
            state_prev["nodes"][rel] = nodes_state.get(rel)
            nodes_state[rel] = {
                "id": (act_by_rel.get(rel) or {}).get("id") or Path(rel).stem,
                "managed_sha256": planner._managed_digest(text_value, cfg),
                "after_sha256": vaultmod.sha256_text(text_value),
                "source_sha256": src_sha,
                "run_id": run_id,
            }
        if idx["write"]:
            state_prev["index"] = state.get("index")
            state["index"] = {
                "path": idx["path"],
                "after_sha256": vaultmod.sha256_text(idx["text"]),
                "run_id": run_id,
            }
        state["updated_at"] = now_iso()
        state["last_run_id"] = run_id
        save_state(paths, state)

        # 5) Archive inbox sources: success -> processed/<today>/, conflict -> conflicts/<today>/
        conflict_paths: set[str] = {str(c.get("source_path")) for c in plan.get("conflicts", []) if c.get("source_path")}
        inbox_paths: list[Path] = [d.path for d in docs if getattr(d, "from_inbox", False)]
        for p in extra_inbox_paths or []:
            pp = Path(p)
            if all(str(pp) != str(x) for x in inbox_paths):
                inbox_paths.append(pp)
        for src in inbox_paths:
            if not src.is_file():
                continue
            failed = str(src) in conflict_paths
            if not failed:
                try:
                    failed = str(src.resolve()) in conflict_paths
                except OSError:
                    pass
            outcome = "conflicts" if failed else "processed"
            base = paths["conflicts"] if failed else paths["processed"]
            dest = _move_file(src, base / today, run_id)
            inbox_results.append({"source": str(src), "name": src.name, "outcome": outcome, "dest": str(dest)})

    actions_ser = [{k: v for k, v in act.items() if k != "text"} for act in plan["actions"]]
    counts = {k: int(plan["counts"].get(k, 0)) for k in ("create", "update", "noop", "blocked")}
    if abort:
        # Whole batch aborted: no source was written, every planned action counts as blocked
        counts = {"create": 0, "update": 0, "noop": 0, "blocked": len(plan["actions"])}
    result: dict[str, Any] = {
        "run_id": run_id,
        "mode": "dry-run" if dry_run else "apply",
        "created_at": now_iso(),
        "today": today,
        "vault": str(vault_root),
        "knowledge_dir": paths["knowledge_rel"],
        "accept_manual_edits": bool(accept_manual_edits),
        "aborted": abort,
        "counts": counts,
        "conflicts": plan.get("conflicts", []),
        "planned_files": planned_sorted,
        "changed_files": changed_files,
        "unexpected_changes": unexpected,
        "workspace_noise": noise,
        "index": {"path": idx["path"], "write": bool(idx["write"]), "written": index_write_planned},
        "files": files_meta,
        "inbox": inbox_results,
        "actions": actions_ser,
        "backups_dir": str(backup_root) if (not dry_run and files_meta) else None,
        "manifest_path": None,
        "report_path": None,
    }

    if not dry_run:
        manifest = {
            "schema_version": 1,
            "run_id": run_id,
            "mode": "apply",
            "created_at": result["created_at"],
            "today": today,
            "vault": str(vault_root),
            "knowledge_dir": paths["knowledge_rel"],
            "config_path": cfg.get("_config_path"),
            "accept_manual_edits": bool(accept_manual_edits),
            "aborted": abort,
            "counts": counts,
            "actions": actions_ser,
            "conflicts": plan.get("conflicts", []),
            "index": result["index"],
            "planned_files": planned_sorted,
            "changed_files": changed_files,
            "unexpected_changes": unexpected,
            "workspace_noise": noise,
            "files": files_meta,
            "state_prev": state_prev,
            "inbox": inbox_results,
        }
        mp = state_dir / "manifests" / f"{run_id}.json"
        atomic_write(mp, _json_bytes(manifest))
        manifest_path = str(mp)
        result["manifest_path"] = manifest_path

    rp = state_dir / "reports" / f"{run_id}.md"
    atomic_write(rp, render_report(result, cfg, paths).encode("utf-8"))
    result["report_path"] = str(rp)
    result["exit_code"] = exit_code_for(result)
    return result


def exit_code_for(result: dict[str, Any]) -> int:
    if result.get("conflicts"):
        return 3
    if result.get("unexpected_changes"):
        return 1
    return 0


# ---------------------------------------------------------------- report rendering


def _fmt_val(v: Any) -> str:
    if v is None:
        return "(none)"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def _short_sha(s: Any) -> str:
    return str(s)[:12] if s else "(none)"


def _action_lines(act: dict[str, Any], dry: bool, aborted: bool = False) -> list[str]:
    kind = act.get("kind")
    aid = act.get("id") or "?"
    path = act.get("path") or "-"
    src = act.get("source") or "-"
    out: list[str] = []
    prefix = "would " if dry else ""
    if aborted and kind in ("create", "update", "noop"):
        out.append(f"- **not written (batch aborted)** `{aid}` -> `{path}` (source: `{src}`, planned: {kind})")
        for w in act.get("warnings") or []:
            out.append(f"  - note: {w}")
        return out
    if kind == "create":
        out.append(f"- **{prefix}create** `{aid}` -> `{path}` (source: `{src}`)")
        ch = act.get("changes") or {}
        nf = ch.get("new_fields") or {}
        if nf:
            out.append("  - fields: " + ", ".join(f"`{k}={_fmt_val(v)}`" for k, v in nf.items()))
        lk = ch.get("links") or []
        out.append("  - links: " + (", ".join(f"`[[{t}]]`" for t in lk) if lk else "none"))
    elif kind == "update":
        out.append(f"- **{prefix}update** `{aid}` -> `{path}` (source: `{src}`)")
        ch = act.get("changes") or {}
        for name, d in (ch.get("fields") or {}).items():
            out.append(f"  - field `{name}`: `{_fmt_val(d.get('from'))}` -> `{_fmt_val(d.get('to'))}`")
        if ch.get("body"):
            b = ch["body"]
            out.append(f"  - body block: source-sha256 `{_short_sha(b.get('from_source_sha'))}` -> `{_short_sha(b.get('to_source_sha'))}`")
        if ch.get("links"):
            lk = ch["links"]
            added = ", ".join(f"`{t}`" for t in lk.get("added") or []) or "none"
            removed = ", ".join(f"`{t}`" for t in lk.get("removed") or []) or "none"
            out.append(f"  - links: added {added}; removed {removed}")
    elif kind == "noop":
        out.append(f"- **unchanged (noop)** `{aid}` -> `{path}` (source: `{src}`)")
    else:
        out.append(f"- **not written (blocked)** `{aid}` (source: `{src}`)")
    for w in act.get("warnings") or []:
        out.append(f"  - note: {w}")
    return out


def render_report(result: dict[str, Any], cfg: dict[str, Any], paths: dict[str, Any]) -> str:
    dry = result["mode"] == "dry-run"
    lines: list[str] = [f"# Vault Update Report `{result['run_id']}`", ""]
    lines.append(f"- Mode: {'dry run (--dry-run, nothing written, sources not moved)' if dry else 'apply'}")
    lines.append(f"- Started at: {result['created_at']}")
    lines.append(f"- Run date (today): {result['today']}")
    lines.append(f"- Write area: `{result['knowledge_dir']}` (relative to the vault)")
    lines.append(f"- Whole batch aborted (--abort-on-conflict): {'yes' if result['aborted'] else 'no'}")
    if result.get("accept_manual_edits"):
        lines.append("- `--accept-manual-edits` was used (user confirmed): hand-edited managed areas were overwritten from the source")
    lines.append("")
    c = result["counts"]
    lines += ["## Summary", "", "| Item | Count |", "|---|---|"]
    lines.append(f"| Created | {c.get('create', 0)} |")
    lines.append(f"| Updated | {c.get('update', 0)} |")
    lines.append(f"| Unchanged (noop) | {c.get('noop', 0)} |")
    lines.append(f"| Blocked (conflicts) | {c.get('blocked', 0)} |")
    idx = result["index"]
    if dry:
        idx_text = "would write" if idx.get("write") else "unchanged"
    elif result["aborted"]:
        idx_text = "not written (batch aborted)"
    else:
        idx_text = "written" if idx.get("written") else "unchanged"
    lines.append(f"| Index `{idx.get('path')}` | {idx_text} |")
    if not dry:
        lines.append(f"| Actual changed files | {len(result.get('changed_files') or [])} |")
        lines.append(f"| Unexpected changes | {len(result.get('unexpected_changes') or [])} |")
        lines.append(f"| Editor noise (workspace*.json) | {len(result.get('workspace_noise') or [])} |")
    else:
        lines.append(f"| Planned writes | {len(result.get('planned_files') or [])} |")
    lines.append("")

    conflicts = result.get("conflicts") or []
    lines += ["## Constraint conflicts", ""]
    if conflicts:
        for item in conflicts:
            lines.append(f"- **{item.get('code')}** - source `{item.get('source')}`")
            lines.append(f"  - message: {item.get('message')}")
            if item.get("hint"):
                lines.append(f"  - hint: {item['hint']}")
        if result["aborted"]:
            lines.append("")
            lines.append("> `--abort-on-conflict` was used: because conflicts exist, nothing was written and no source was moved.")
    else:
        lines.append("None")
    lines.append("")

    lines += ["## Change details", ""]
    actions = result.get("actions") or []
    if actions:
        for act in actions:
            lines.extend(_action_lines(act, dry, bool(result.get("aborted"))))
    else:
        lines.append("No source files in this run.")
    lines.append("")

    if dry and result.get("planned_files"):
        lines += ["## Planned writes", ""]
        for rel in result["planned_files"]:
            lines.append(f"- `{rel}`")
        lines.append("")

    if not dry:
        lines += ["## Snapshot verification", ""]
        lines.append(f"- Planned writes: {len(result.get('planned_files') or [])}")
        lines.append(f"- Actual changed files: {len(result.get('changed_files') or [])}")
        if result.get("changed_files"):
            for rel in result["changed_files"]:
                lines.append(f"  - `{rel}`")
        if result.get("unexpected_changes"):
            lines.append("- **Unexpected changes (investigate: another program may have touched the vault at the same time)**:")
            for rel in result["unexpected_changes"]:
                lines.append(f"  - `{rel}`")
        else:
            lines.append("- Unexpected changes: none")
        if result.get("workspace_noise"):
            lines.append("- Editor noise (not a violation): " + ", ".join(f"`{r}`" for r in result["workspace_noise"]))
        lines.append("")

        inbox = result.get("inbox") or []
        lines += ["## Inbox archive", ""]
        if inbox:
            for m in inbox:
                label = "success (processed)" if m.get("outcome") == "processed" else "conflict (conflicts)"
                lines.append(f"- `{m.get('name')}` -> {label}: `{m.get('dest')}`")
        else:
            lines.append("No inbox files were moved in this run.")
        lines.append("")

    lines += ["## Artifacts", ""]
    lines.append(f"- Report: `{result.get('report_path')}`")
    lines.append(f"- Manifest: `{result.get('manifest_path') or '(not produced for a dry run)'}`")
    if result.get("backups_dir"):
        lines.append(f"- Backup directory: `{result['backups_dir']}`")
    lines.append(f"- Exit code: {result.get('exit_code', 0)}")
    lines.append("")
    return "\n".join(lines)


def render_rollback_report(res: dict[str, Any], paths: dict[str, Any]) -> str:
    ok = bool(res.get("ok"))
    lines = [f"# Rollback Report `{res['run_id']}`", ""]
    lines.append(f"- Time: {res['created_at']}")
    lines.append(f"- Result: {'rollback complete' if ok else 'refused (unsafe condition; no file restored)'}")
    lines.append(f"- State restored: {'yes' if res.get('state_restored') else 'no'}")
    lines.append("")
    if res.get("restored"):
        lines += ["## Restored files", ""]
        label = {"restore": "restored from backup", "delete": "new file deleted", "absent": "new file already absent"}
        for item in res["restored"]:
            lines.append(f"- `{item['path']}` - {label.get(item['action'], item['action'])}")
        lines.append("")
    if res.get("blocked"):
        lines += ["## Refused files", ""]
        for item in res["blocked"]:
            lines.append(f"- **{item.get('code')}** `{item.get('path')}`: {item.get('message')}")
            if item.get("hint"):
                lines.append(f"  - hint: {item['hint']}")
        lines.append("")
    lines.append(f"- Report: `{res.get('report_path')}`")
    lines.append(f"- Exit code: {res.get('exit_code', 0)}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- rollback


def rollback(run_id: str, cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    state_dir: Path = paths["state_dir"]
    vault_root: Path = paths["vault"]
    mp = state_dir / "manifests" / f"{run_id}.json"
    if not mp.is_file():
        raise RunError(f"Manifest not found: {mp}")
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise RunError(f"Manifest cannot be parsed: {mp} ({exc})") from exc
    if manifest.get("mode") != "apply":
        raise RunError("Only apply runs can be rolled back")
    if manifest.get("rolled_back"):
        raise RunError(f"Run {run_id} was already rolled back ({manifest['rolled_back'].get('at')})")
    if manifest.get("aborted"):
        raise RunError(f"Run {run_id} was aborted as a whole; there is nothing to roll back")

    files = manifest.get("files") or []
    blocked: list[dict[str, Any]] = []
    hint = planner.HINTS.get("ROLLBACK_BLOCKED", "")
    for f in files:
        rel = f.get("path")
        if not rel:
            continue
        target = _target_path(vault_root, rel)
        exists = target.is_file()
        try:
            cur_sha = vaultmod.sha256_bytes(target.read_bytes()) if exists else None
        except OSError as exc:
            blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                            "message": f"Cannot read the current file: {exc}", "hint": hint})
            continue
        if f.get("existed"):
            if not exists or cur_sha != f.get("after_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "The current file no longer matches the version written last time, or is missing; refusing to restore", "hint": hint})
                continue
            backup_rel = f.get("backup")
            bp = state_dir.joinpath(*backup_rel.split("/")) if backup_rel else None
            if bp is None or not bp.is_file():
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "Backup file is missing; refusing to restore", "hint": hint})
                continue
            try:
                backup_data = bp.read_bytes()
            except OSError as exc:
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": f"Backup cannot be read: {exc}", "hint": hint})
                continue
            if vaultmod.sha256_bytes(backup_data) != f.get("before_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "Backup content does not match the recorded hash; refusing to restore", "hint": hint})
        else:
            if exists and cur_sha != f.get("after_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "The new file was modified after the run; refusing to delete it", "hint": hint})

    res: dict[str, Any] = {
        "run_id": run_id, "created_at": now_iso(), "ok": not blocked,
        "blocked": blocked, "restored": [], "state_restored": False,
        "report_path": None, "exit_code": 3 if blocked else 0,
    }
    if not blocked:
        for f in files:
            rel = f["path"]
            target = _target_path(vault_root, rel)
            if f.get("existed"):
                bp = state_dir.joinpath(*f["backup"].split("/"))
                data = bp.read_bytes()
                atomic_write(target, data)
                res["restored"].append({"path": rel, "action": "restore", "sha256": vaultmod.sha256_bytes(data)})
            else:
                if target.exists():
                    target.unlink()
                    res["restored"].append({"path": rel, "action": "delete"})
                else:
                    res["restored"].append({"path": rel, "action": "absent"})
        state = load_state(paths)
        prev = manifest.get("state_prev") or {}
        nodes = state.setdefault("nodes", {})
        for rel, entry in (prev.get("nodes") or {}).items():
            if entry is None:
                nodes.pop(rel, None)
            else:
                nodes[rel] = entry
        if "index" in prev:
            if prev["index"] is None:
                state.pop("index", None)
            else:
                state["index"] = prev["index"]
        # v2: a graph preset run also restores state.graph (bookmark mode and managed titles baseline)
        if "graph" in prev:
            if prev["graph"] is None:
                state.pop("graph", None)
            else:
                state["graph"] = prev["graph"]
        state["updated_at"] = now_iso()
        save_state(paths, state)
        res["state_restored"] = True
        manifest["rolled_back"] = {"at": now_iso(), "restored_count": len(res["restored"])}
        atomic_write(mp, _json_bytes(manifest))

    rp = state_dir / "reports" / f"{run_id}-rollback.md"
    res["report_path"] = str(rp)
    atomic_write(rp, render_rollback_report(res, paths).encode("utf-8"))
    return res
