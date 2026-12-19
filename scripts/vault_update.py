#!/usr/bin/env python3
"""vault_update.py —— obsidian-vault-update 命令行入口（纯标准库）。

用法：
  python scripts/vault_update.py bootstrap [--config PATH] [--json]
  python scripts/vault_update.py update (--files A.md [B.md ...] | --inbox) [选项]
  python scripts/vault_update.py rollback --run-id <RUN_ID> [--config PATH] [--json]

退出码：0 成功（含幂等 noop）；1 配置/运行错误；2 用法错误；3 存在约束冲突。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path
from typing import Any

# 允许 `python scripts/vault_update.py` 直接运行且不依赖工作目录
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vlib import config as cfgmod  # noqa: E402
from vlib import planner, vault, writer  # noqa: E402

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso_date(s: str) -> str:
    if not _DATE_RE.match(s):
        raise argparse.ArgumentTypeError(f"日期格式必须为 YYYY-MM-DD: {s!r}")
    try:
        _dt.date.fromisoformat(s)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"非法日期: {s!r}") from exc
    return s


def _add_common(p: argparse.ArgumentParser, suppress: bool = False) -> None:
    kw: dict[str, Any] = {"default": argparse.SUPPRESS} if suppress else {}
    p.add_argument("--config", metavar="PATH",
                   help="配置文件路径（默认 ~/.vault-update/config.json，或环境变量 VAULT_UPDATE_CONFIG）", **kw)
    p.add_argument("--json", action="store_true", help="以 JSON 输出结果摘要", **kw)


def make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vault_update.py",
        description="Obsidian Vault 增量图谱更新：按源 Markdown 创建/更新节点、链接与索引（幂等、冻结区只读、冲突不覆盖）",
    )
    _add_common(p)
    sub = p.add_subparsers(dest="command", required=True)

    bs = sub.add_parser("bootstrap", help="只读采样 Vault，写出 profile.json 与 config.suggested.json")
    _add_common(bs, suppress=True)

    up = sub.add_parser("update", help="按源文件增量更新节点、链接与索引")
    _add_common(up, suppress=True)
    g = up.add_mutually_exclusive_group(required=True)
    g.add_argument("--files", nargs="+", metavar="MD", help="源 Markdown 文件路径（可多个）")
    g.add_argument("--inbox", action="store_true", help="处理配置的 inbox 目录下全部 .md")
    up.add_argument("--dry-run", action="store_true", help="预演：只生成计划与报告，不写入、不移动源文件")
    up.add_argument("--today", metavar="YYYY-MM-DD", type=_iso_date, help="固定运行日期（复现/测试）")
    up.add_argument("--accept-manual-edits", action="store_true",
                    help="经用户确认后，允许以源为准覆盖被手工修改的受管区")
    up.add_argument("--abort-on-conflict", action="store_true", help="任一冲突即整批不写入、不移动源文件")

    rb = sub.add_parser("rollback", help="按 manifest 回滚某次正式写入")
    _add_common(rb, suppress=True)
    rb.add_argument("--run-id", required=True, help="要回滚的运行 ID")
    return p


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _fail(message: str, as_json: bool, code: int) -> int:
    if as_json:
        _print_json({"ok": False, "exit_code": code, "error": message})
    else:
        print(f"错误（退出码 {code}）：{message}", file=sys.stderr)
    return code


def _cmd_bootstrap(cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    res = writer.bootstrap(cfg, paths)
    if as_json:
        out = dict(res)
        out["ok"] = True
        _print_json(out)
    else:
        print("bootstrap 完成（只读采样，未修改 Vault）")
        print(f"- 采样 md 文件数：{res['md_count']}")
        print(f"- 冻结目录：{', '.join(res['frozen_dirs']) if res['frozen_dirs'] else '无'}")
        print(f"- 冻结文件数：{len(res['frozen_files'])}")
        top = list((res.get("frontmatter_keys") or {}).items())[:10]
        print("- frontmatter 字段（出现次数）：" + ("、".join(f"{k}×{n}" for k, n in top) if top else "无"))
        print(f"- 画像：{res['profile_path']}")
        print(f"- 建议配置：{res['suggested_path']}")
    return 0


def _summary_lines(result: dict[str, Any]) -> list[str]:
    dry = result["mode"] == "dry-run"
    c = result["counts"]
    lines: list[str] = []
    head = "预演（--dry-run，未写入）" if dry else "正式写入"
    code = result.get("exit_code", 0)
    lines.append(f"[{head}] run_id={result['run_id']} 退出码={code}")
    if result.get("aborted"):
        lines.append("整批已中止（--abort-on-conflict）：未写入、未移动任何源文件。")
    lines.append(
        f"新建 {c['create']} / 更新 {c['update']} / 未变 {c['noop']} / 冲突 {c['blocked']}；"
        + ("索引：将写入" if dry and result["index"]["write"] else
           "索引：未变" if not result["index"]["write"] else
           "索引：未写入（中止）" if result.get("aborted") else "索引：已写入")
    )
    if not dry:
        lines.append(f"实际改动文件 {len(result.get('changed_files') or [])}；"
                     f"计划外变化 {len(result.get('unexpected_changes') or [])}；"
                     f"编辑器噪音 {len(result.get('workspace_noise') or [])}")
    if result.get("accept_manual_edits"):
        lines.append("已使用 --accept-manual-edits：被手改的受管区以源为准覆盖（请核对下方更新项）。")

    conflicts = result.get("conflicts") or []
    if conflicts:
        lines.append("约束冲突：")
        for item in conflicts:
            hint = f"（建议：{item['hint']}）" if item.get("hint") else ""
            lines.append(f"  - {item.get('code')} · 源 {item.get('source')}：{item.get('message')}{hint}")
    else:
        lines.append("约束冲突：无")

    changed_actions = [] if result.get("aborted") else [
        a for a in result.get("actions") or [] if a.get("kind") in ("create", "update")]
    if changed_actions:
        lines.append("新建/更新：")
        for act in changed_actions:
            tag = "新建" if act["kind"] == "create" else "更新"
            lines.append(f"  - {tag} {act.get('id')} → {act.get('path')}")
            ch = act.get("changes") or {}
            if act["kind"] == "update":
                for name, d in (ch.get("fields") or {}).items():
                    lines.append(f"      字段 {name}: {d.get('from')} → {d.get('to')}")
                if ch.get("body"):
                    lines.append("      正文区块已更新")
                if ch.get("links"):
                    lk = ch["links"]
                    lines.append(f"      链接 +{lk.get('added') or []} -{lk.get('removed') or []}")
    noop_actions = [] if result.get("aborted") else [
        a for a in result.get("actions") or [] if a.get("kind") == "noop"]
    if noop_actions:
        lines.append("未变（幂等跳过）：" + "、".join(str(a.get("id")) for a in noop_actions))

    if result.get("unexpected_changes"):
        lines.append("⚠ 计划外变化（可能有其他程序同时改了 Vault）：")
        for rel in result["unexpected_changes"]:
            lines.append(f"  - {rel}")

    inbox = result.get("inbox") or []
    if inbox:
        lines.append("投放区归档：")
        for m in inbox:
            lines.append(f"  - {m.get('name')} → {m.get('outcome')}：{m.get('dest')}")

    lines.append(f"报告：{result.get('report_path')}")
    if not dry:
        lines.append(f"manifest：{result.get('manifest_path')}")
        if result.get("backups_dir"):
            lines.append(f"备份目录：{result['backups_dir']}")
    return lines


def _cmd_update(args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    today = args.today or _dt.date.today().isoformat()
    entries: list[tuple[Path, bool]] = []

    if args.inbox:
        inbox: Path = paths["inbox"]
        if not inbox.is_dir():
            raise writer.RunError(f"inbox 目录不存在：{inbox}（请先创建并投放 .md 文件）")
        inbox_files = sorted(p for p in inbox.glob("*.md") if p.is_file())
        if not inbox_files:
            msg = f"inbox 中没有待处理的 .md 文件：{inbox}"
            if as_json:
                _print_json({"ok": True, "status": "empty", "message": msg, "exit_code": 0})
            else:
                print(msg)
            return 0
        entries = [(p.resolve(), True) for p in inbox_files]
    else:
        seen: set[str] = set()
        for raw in args.files:
            p = Path(raw).expanduser()
            try:
                rp = p.resolve()
            except OSError:
                rp = Path(str(p.absolute()))
            if str(rp) in seen:
                continue
            seen.add(str(rp))
            entries.append((rp, False))

    early_conflicts: list[dict[str, Any]] = []
    docs: list[planner.SourceDoc] = []
    for spath, from_inbox in entries:
        sp = str(spath)
        if spath.suffix.lower() != ".md":
            early_conflicts.append(planner.conflict(
                spath.name, "SOURCE_UNREADABLE", "仅支持 .md 源文件",
                planner.HINTS["SOURCE_UNREADABLE"], sp))
            continue
        if not spath.is_file():
            early_conflicts.append(planner.conflict(
                spath.name, "SOURCE_UNREADABLE", "源文件不存在或不是普通文件",
                planner.HINTS["SOURCE_UNREADABLE"], sp))
            continue
        try:
            docs.append(planner.load_source(spath, cfg, from_inbox=from_inbox))
        except planner.SourceError as exc:
            early_conflicts.append(planner.conflict(
                spath.name, exc.code, str(exc), planner.HINTS.get(exc.code), sp))

    profile = vault.build_profile(paths["vault"], cfg, paths)
    state = writer.load_state(paths)

    known_stems = set(profile["stems"].keys()) | {d.id for d in docs}
    unknown_links = [str(t) for t in (cfg.get("index_links") or []) if str(t) not in known_stems]
    if unknown_links:
        raise cfgmod.ConfigError("index_links 指向不存在的笔记: " + ", ".join(unknown_links))

    plan = planner.build_plan(docs, early_conflicts, profile, cfg, paths, state, today,
                              accept_manual_edits=bool(args.accept_manual_edits))
    run_id = writer.new_run_id()
    result = writer.apply_update(
        plan, cfg, paths, docs, state, today=today, run_id=run_id,
        dry_run=bool(args.dry_run),
        accept_manual_edits=bool(args.accept_manual_edits),
        abort_on_conflict=bool(args.abort_on_conflict),
        extra_inbox_paths=[p for p, is_inbox in entries if is_inbox],
    )
    if as_json:
        _print_json(result)
    else:
        for line in _summary_lines(result):
            print(line)
    return int(result.get("exit_code", 0))


def _cmd_rollback(args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    res = writer.rollback(args.run_id, cfg, paths)
    if as_json:
        _print_json(res)
    else:
        if res.get("ok"):
            print(f"回滚完成：run_id={res['run_id']} 退出码=0")
            for item in res.get("restored") or []:
                print(f"  - {item['path']}（{item['action']}）")
            print(f"状态已恢复：{'是' if res.get('state_restored') else '否'}")
        else:
            print(f"回滚被拒绝：run_id={res['run_id']} 退出码=3（未恢复任何文件）")
            for item in res.get("blocked") or []:
                print(f"  - {item.get('code')} {item.get('path')}：{item.get('message')}")
                if item.get("hint"):
                    print(f"    建议：{item['hint']}")
        print(f"报告：{res.get('report_path')}")
    return int(res.get("exit_code", 0))


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    try:
        cfg = cfgmod.load_config(getattr(args, "config", None))
        paths = cfgmod.resolve_paths(cfg)
        if args.command == "bootstrap":
            return _cmd_bootstrap(cfg, paths, as_json)
        if args.command == "update":
            return _cmd_update(args, cfg, paths, as_json)
        if args.command == "rollback":
            return _cmd_rollback(args, cfg, paths, as_json)
    except (cfgmod.ConfigError, writer.RunError) as exc:
        return _fail(str(exc), as_json, 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
