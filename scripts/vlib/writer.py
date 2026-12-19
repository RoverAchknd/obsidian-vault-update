"""writer.py —— 计划落盘、备份、状态、manifest、报告与回滚。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import planner
from . import vault as vaultmod


class RunError(Exception):
    """运行期错误（CLI 退出码 1）。"""


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def new_run_id() -> str:
    """按时间可排序、文件系统安全的运行 ID。"""
    return _dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n").encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    """同目录临时文件 + os.replace 原子替换；替换已有文件时尽量保留其权限位。"""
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
    """编辑器自身写入的 workspace*.json 视为噪音，不计入计划外变化。"""
    return rel.startswith(".obsidian/workspace") and rel.endswith(".json") and "/" not in rel[len(".obsidian/"):]


def load_state(paths: dict[str, Any]) -> dict[str, Any]:
    p: Path = paths["state_dir"] / "state.json"
    if not p.is_file():
        return {"schema_version": 1, "nodes": {}}
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise RunError(f"state.json 无法解析: {p} ({exc})") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("nodes", {}), dict):
        raise RunError(f"state.json 结构非法（nodes 应为对象）: {p}")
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
    """只读采样 Vault，把 profile.json 与 config.suggested.json 写入 state 目录。"""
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


# ---------------------------------------------------------------- 计划落地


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

        # 1) 先备份到 state 目录（Vault 外），备份失败则一个文件都不写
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

        # 2) 写入（失败时紧急回退已写文件）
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
            raise RunError(f"写入 Vault 失败，已尝试回退本次已写文件: {exc}") from exc

        # 3) 落盘后快照差分（移动 inbox 之前，inbox 本身也排除在快照外）
        after = vaultmod.snapshot(vault_root, cfg, exclude)
        actual = sorted(r for r in (set(before) | set(after)) if before.get(r) != after.get(r))
        noise = [r for r in actual if _is_workspace_noise(r)]
        non_noise = [r for r in actual if r not in noise]
        planned_set = set(planned_sorted)
        changed_files = [r for r in non_noise if r in planned_set]
        unexpected = [r for r in non_noise if r not in planned_set]

        # 4) 更新 state（记录回滚前的旧条目）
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
                # 首次纳管但内容一致：补记基线，便于之后检测手改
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

        # 5) inbox 源归档：成功 → processed/<today>/，冲突 → conflicts/<today>/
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
        # 整批中止：没有任何源被写入，计划中的动作一律记为 blocked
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


# ---------------------------------------------------------------- 报告渲染


def _fmt_val(v: Any) -> str:
    if v is None:
        return "∅"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def _short_sha(s: Any) -> str:
    return str(s)[:12] if s else "∅"


def _action_lines(act: dict[str, Any], dry: bool, aborted: bool = False) -> list[str]:
    kind = act.get("kind")
    aid = act.get("id") or "?"
    path = act.get("path") or "—"
    src = act.get("source") or "—"
    out: list[str] = []
    prefix = "将" if dry else ""
    if aborted and kind in ("create", "update", "noop"):
        out.append(f"- **未写入（整批中止）** `{aid}` → `{path}`（源：`{src}`，原计划：{kind}）")
        for w in act.get("warnings") or []:
            out.append(f"  - 提示：{w}")
        return out
    if kind == "create":
        out.append(f"- **{prefix}新建** `{aid}` → `{path}`（源：`{src}`）")
        ch = act.get("changes") or {}
        nf = ch.get("new_fields") or {}
        if nf:
            out.append("  - 字段：" + "、".join(f"`{k}={_fmt_val(v)}`" for k, v in nf.items()))
        lk = ch.get("links") or []
        out.append("  - 链接：" + ("、".join(f"`[[{t}]]`" for t in lk) if lk else "无"))
    elif kind == "update":
        out.append(f"- **{prefix}更新** `{aid}` → `{path}`（源：`{src}`）")
        ch = act.get("changes") or {}
        for name, d in (ch.get("fields") or {}).items():
            out.append(f"  - 字段 `{name}`：`{_fmt_val(d.get('from'))}` → `{_fmt_val(d.get('to'))}`")
        if ch.get("body"):
            b = ch["body"]
            out.append(f"  - 正文区块：source-sha256 `{_short_sha(b.get('from_source_sha'))}` → `{_short_sha(b.get('to_source_sha'))}`")
        if ch.get("links"):
            lk = ch["links"]
            added = "、".join(f"`{t}`" for t in lk.get("added") or []) or "无"
            removed = "、".join(f"`{t}`" for t in lk.get("removed") or []) or "无"
            out.append(f"  - 链接：新增 {added}；移除 {removed}")
    elif kind == "noop":
        out.append(f"- **未变（noop）** `{aid}` → `{path}`（源：`{src}`）")
    else:
        out.append(f"- **未写入（blocked）** `{aid}`（源：`{src}`）")
    for w in act.get("warnings") or []:
        out.append(f"  - 提示：{w}")
    return out


def render_report(result: dict[str, Any], cfg: dict[str, Any], paths: dict[str, Any]) -> str:
    dry = result["mode"] == "dry-run"
    lines: list[str] = [f"# Vault 更新报告 `{result['run_id']}`", ""]
    lines.append(f"- 模式：{'预演（--dry-run，未写入 Vault、未移动源文件）' if dry else '正式写入'}")
    lines.append(f"- 运行时间：{result['created_at']}")
    lines.append(f"- 运行日期（today）：{result['today']}")
    lines.append(f"- 写入区：`{result['knowledge_dir']}`（相对 Vault）")
    lines.append(f"- 整体中止（--abort-on-conflict）：{'是' if result['aborted'] else '否'}")
    if result.get("accept_manual_edits"):
        lines.append("- 已使用 `--accept-manual-edits`（用户确认）：被手改的受管区以源为准覆盖")
    lines.append("")
    c = result["counts"]
    lines += ["## 结果总览", "", "| 项 | 数量 |", "|---|---|"]
    lines.append(f"| 新建 | {c.get('create', 0)} |")
    lines.append(f"| 更新 | {c.get('update', 0)} |")
    lines.append(f"| 未变（noop） | {c.get('noop', 0)} |")
    lines.append(f"| 冲突（blocked） | {c.get('blocked', 0)} |")
    idx = result["index"]
    if dry:
        idx_text = "将写入" if idx.get("write") else "未变"
    elif result["aborted"]:
        idx_text = "未写入（整批中止）"
    else:
        idx_text = "已写入" if idx.get("written") else "未变"
    lines.append(f"| 索引 `{idx.get('path')}` | {idx_text} |")
    if not dry:
        lines.append(f"| 实际改动文件 | {len(result.get('changed_files') or [])} |")
        lines.append(f"| 计划外变化 | {len(result.get('unexpected_changes') or [])} |")
        lines.append(f"| 编辑器噪音（workspace*.json） | {len(result.get('workspace_noise') or [])} |")
    else:
        lines.append(f"| 计划写入文件 | {len(result.get('planned_files') or [])} |")
    lines.append("")

    conflicts = result.get("conflicts") or []
    lines += ["## 约束冲突", ""]
    if conflicts:
        for item in conflicts:
            lines.append(f"- **{item.get('code')}** · 源 `{item.get('source')}`")
            lines.append(f"  - 说明：{item.get('message')}")
            if item.get("hint"):
                lines.append(f"  - 建议：{item['hint']}")
        if result["aborted"]:
            lines.append("")
            lines.append("> 本次使用 `--abort-on-conflict`：存在冲突，整批未写入、源文件未移动。")
    else:
        lines.append("无")
    lines.append("")

    lines += ["## 变更明细", ""]
    actions = result.get("actions") or []
    if actions:
        for act in actions:
            lines.extend(_action_lines(act, dry, bool(result.get("aborted"))))
    else:
        lines.append("本次没有源文件。")
    lines.append("")

    if dry and result.get("planned_files"):
        lines += ["## 计划写入文件", ""]
        for rel in result["planned_files"]:
            lines.append(f"- `{rel}`")
        lines.append("")

    if not dry:
        lines += ["## 快照校验", ""]
        lines.append(f"- 计划写入文件：{len(result.get('planned_files') or [])}")
        lines.append(f"- 实际改动文件：{len(result.get('changed_files') or [])}")
        if result.get("changed_files"):
            for rel in result["changed_files"]:
                lines.append(f"  - `{rel}`")
        if result.get("unexpected_changes"):
            lines.append("- **计划外变化（需排查：可能有其他程序同时改了 Vault）**：")
            for rel in result["unexpected_changes"]:
                lines.append(f"  - `{rel}`")
        else:
            lines.append("- 计划外变化：无")
        if result.get("workspace_noise"):
            lines.append("- 编辑器噪音（不计违规）：" + "、".join(f"`{r}`" for r in result["workspace_noise"]))
        lines.append("")

        inbox = result.get("inbox") or []
        lines += ["## 投放区归档", ""]
        if inbox:
            for m in inbox:
                label = "成功（processed）" if m.get("outcome") == "processed" else "冲突（conflicts）"
                lines.append(f"- `{m.get('name')}` → {label}：`{m.get('dest')}`")
        else:
            lines.append("本次没有移动投放区文件。")
        lines.append("")

    lines += ["## 产物位置", ""]
    lines.append(f"- 报告：`{result.get('report_path')}`")
    lines.append(f"- manifest：`{result.get('manifest_path') or '（预演不生成）'}`")
    if result.get("backups_dir"):
        lines.append(f"- 备份目录：`{result['backups_dir']}`")
    lines.append(f"- 退出码：{result.get('exit_code', 0)}")
    lines.append("")
    return "\n".join(lines)


def render_rollback_report(res: dict[str, Any], paths: dict[str, Any]) -> str:
    ok = bool(res.get("ok"))
    lines = [f"# 回滚报告 `{res['run_id']}`", ""]
    lines.append(f"- 时间：{res['created_at']}")
    lines.append(f"- 结果：{'回滚完成' if ok else '被拒绝（存在不安全条件，未恢复任何文件）'}")
    lines.append(f"- 状态文件已恢复：{'是' if res.get('state_restored') else '否'}")
    lines.append("")
    if res.get("restored"):
        lines += ["## 已恢复文件", ""]
        label = {"restore": "从备份还原", "delete": "删除新建文件", "absent": "新建文件已不存在"}
        for item in res["restored"]:
            lines.append(f"- `{item['path']}` —— {label.get(item['action'], item['action'])}")
        lines.append("")
    if res.get("blocked"):
        lines += ["## 被拒绝的文件", ""]
        for item in res["blocked"]:
            lines.append(f"- **{item.get('code')}** `{item.get('path')}`：{item.get('message')}")
            if item.get("hint"):
                lines.append(f"  - 建议：{item['hint']}")
        lines.append("")
    lines.append(f"- 报告：`{res.get('report_path')}`")
    lines.append(f"- 退出码：{res.get('exit_code', 0)}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 回滚


def rollback(run_id: str, cfg: dict[str, Any], paths: dict[str, Any]) -> dict[str, Any]:
    state_dir: Path = paths["state_dir"]
    vault_root: Path = paths["vault"]
    mp = state_dir / "manifests" / f"{run_id}.json"
    if not mp.is_file():
        raise RunError(f"找不到 manifest：{mp}")
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise RunError(f"manifest 无法解析：{mp} ({exc})") from exc
    if manifest.get("mode") != "apply":
        raise RunError("只有正式写入（apply）的运行可以回滚")
    if manifest.get("rolled_back"):
        raise RunError(f"运行 {run_id} 已经回滚过（{manifest['rolled_back'].get('at')}）")
    if manifest.get("aborted"):
        raise RunError(f"运行 {run_id} 当时已整体中止，没有可回滚的写入")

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
                            "message": f"无法读取当前文件: {exc}", "hint": hint})
            continue
        if f.get("existed"):
            if not exists or cur_sha != f.get("after_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "当前文件与上次写入版本不一致或已不存在，拒绝还原", "hint": hint})
                continue
            backup_rel = f.get("backup")
            bp = state_dir.joinpath(*backup_rel.split("/")) if backup_rel else None
            if bp is None or not bp.is_file():
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "备份文件缺失，拒绝还原", "hint": hint})
                continue
            try:
                backup_data = bp.read_bytes()
            except OSError as exc:
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": f"备份无法读取: {exc}", "hint": hint})
                continue
            if vaultmod.sha256_bytes(backup_data) != f.get("before_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "备份内容与记录哈希不符，拒绝还原", "hint": hint})
        else:
            if exists and cur_sha != f.get("after_sha256"):
                blocked.append({"path": rel, "code": "ROLLBACK_BLOCKED",
                                "message": "新建文件已被修改，拒绝删除", "hint": hint})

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
        state["updated_at"] = now_iso()
        save_state(paths, state)
        res["state_restored"] = True
        manifest["rolled_back"] = {"at": now_iso(), "restored_count": len(res["restored"])}
        atomic_write(mp, _json_bytes(manifest))

    rp = state_dir / "reports" / f"{run_id}-rollback.md"
    res["report_path"] = str(rp)
    atomic_write(rp, render_rollback_report(res, paths).encode("utf-8"))
    return res
