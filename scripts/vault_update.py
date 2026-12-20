#!/usr/bin/env python3
"""vault_update.py - command line entry for obsidian-vault-update (standard library only).

Usage:
  python scripts/vault_update.py bootstrap [--config PATH] [--json]
  python scripts/vault_update.py update (--files A.md [B.md ...] | --inbox) [options]
  python scripts/vault_update.py rollback --run-id <RUN_ID> [--config PATH] [--json]
  python scripts/vault_update.py graph [--mode strong|weak] [--dry-run] [--force-manual] [--config PATH] [--json]
  python scripts/vault_update.py doctor [--config PATH] [--json]

Exit codes: 0 success (including an idempotent noop / graph fallback to manual steps); 1 config or runtime error; 2 usage error; 3 constraint conflicts exist.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path
from typing import Any

# Allow `python scripts/vault_update.py` to run directly from any working directory
sys.path.insert(0, str(Path(__file__).resolve().parent))

from vlib import config as cfgmod  # noqa: E402
from vlib import graph_sync, planner, vault, writer  # noqa: E402

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso_date(s: str) -> str:
    if not _DATE_RE.match(s):
        raise argparse.ArgumentTypeError(f"Date must use YYYY-MM-DD format: {s!r}")
    try:
        _dt.date.fromisoformat(s)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid date: {s!r}") from exc
    return s


def _add_common(p: argparse.ArgumentParser, suppress: bool = False) -> None:
    kw: dict[str, Any] = {"default": argparse.SUPPRESS} if suppress else {}
    p.add_argument("--config", metavar="PATH",
                   help="config file path (default ~/.vault-update/config.json, or the VAULT_UPDATE_CONFIG environment variable)", **kw)
    p.add_argument("--json", action="store_true", help="print the result summary as JSON", **kw)


def make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vault_update.py",
        description="Obsidian vault incremental graph update: create/update nodes, links and the index from source Markdown (idempotent, frozen zones read-only, conflicts never overwrite)",
    )
    _add_common(p)
    sub = p.add_subparsers(dest="command", required=True)

    bs = sub.add_parser("bootstrap", help="sample the vault read-only and write profile.json and config.suggested.json")
    _add_common(bs, suppress=True)

    up = sub.add_parser("update", help="incrementally update nodes, links and the index from source files")
    _add_common(up, suppress=True)
    g = up.add_mutually_exclusive_group(required=True)
    g.add_argument("--files", nargs="+", metavar="MD", help="source Markdown file paths (one or more)")
    g.add_argument("--inbox", action="store_true", help="process every .md in the configured inbox directory")
    up.add_argument("--dry-run", action="store_true", help="plan only: produce the plan and report without writing or moving sources")
    up.add_argument("--today", metavar="YYYY-MM-DD", type=_iso_date, help="fixed run date (reproduction / testing)")
    up.add_argument("--accept-manual-edits", action="store_true",
                    help="after explicit user confirmation, allow overwriting hand-edited managed areas from the source")
    up.add_argument("--abort-on-conflict", action="store_true", help="on any conflict, write nothing and move no source for the whole batch")

    rb = sub.add_parser("rollback", help="roll back an apply run (including graph preset runs) using its manifest")
    _add_common(rb, suppress=True)
    rb.add_argument("--run-id", required=True, help="run id to roll back")

    gr = sub.add_parser("graph", help="v2: generate/switch native graph bookmark presets (strong/weak modes, per-category graphs)")
    _add_common(gr, suppress=True)
    gr.add_argument("--mode", choices=["strong", "weak"],
                    help="strong = native full graph; weak = highly connected subset; omitted = reuse last mode or config default")
    gr.add_argument("--dry-run", action="store_true", help="plan only: do not write bookmarks.json, state or reports")
    gr.add_argument("--force-manual", action="store_true", help="print filter queries and manual steps even when writing is allowed")

    doc = sub.add_parser("doctor", help="v2: read-only self check of platform, Obsidian version and bookmark config compatibility")
    _add_common(doc, suppress=True)
    return p


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _fail(message: str, as_json: bool, code: int) -> int:
    if as_json:
        _print_json({"ok": False, "exit_code": code, "error": message})
    else:
        print(f"Error (exit code {code}): {message}", file=sys.stderr)
    return code


def _cmd_bootstrap(cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    res = writer.bootstrap(cfg, paths)
    if as_json:
        out = dict(res)
        out["ok"] = True
        _print_json(out)
    else:
        print("bootstrap finished (read-only sampling, vault not modified)")
        print(f"- Markdown files sampled: {res['md_count']}")
        print(f"- Frozen directories: {', '.join(res['frozen_dirs']) if res['frozen_dirs'] else 'none'}")
        print(f"- Frozen files: {len(res['frozen_files'])}")
        top = list((res.get("frontmatter_keys") or {}).items())[:10]
        print("- frontmatter keys (occurrences): " + (", ".join(f"{k} x{n}" for k, n in top) if top else "none"))
        print(f"- Profile: {res['profile_path']}")
        print(f"- Suggested config: {res['suggested_path']}")
    return 0


def _summary_lines(result: dict[str, Any]) -> list[str]:
    dry = result["mode"] == "dry-run"
    c = result["counts"]
    lines: list[str] = []
    head = "dry run (--dry-run, nothing written)" if dry else "apply"
    code = result.get("exit_code", 0)
    lines.append(f"[{head}] run_id={result['run_id']} exit_code={code}")
    if result.get("aborted"):
        lines.append("Whole batch aborted (--abort-on-conflict): nothing written, no source moved.")
    lines.append(
        f"created {c['create']} / updated {c['update']} / unchanged {c['noop']} / blocked {c['blocked']}; "
        + ("index: would write" if dry and result["index"]["write"] else
           "index: unchanged" if not result["index"]["write"] else
           "index: not written (aborted)" if result.get("aborted") else "index: written")
    )
    if not dry:
        lines.append(f"actual changed files {len(result.get('changed_files') or [])}; "
                     f"unexpected changes {len(result.get('unexpected_changes') or [])}; "
                     f"editor noise {len(result.get('workspace_noise') or [])}")
    if result.get("accept_manual_edits"):
        lines.append("--accept-manual-edits was used: hand-edited managed areas were overwritten from the source (check the updated items below).")

    conflicts = result.get("conflicts") or []
    if conflicts:
        lines.append("Constraint conflicts:")
        for item in conflicts:
            hint = f" (hint: {item['hint']})" if item.get("hint") else ""
            lines.append(f"  - {item.get('code')} - source {item.get('source')}: {item.get('message')}{hint}")
    else:
        lines.append("Constraint conflicts: none")

    changed_actions = [] if result.get("aborted") else [
        a for a in result.get("actions") or [] if a.get("kind") in ("create", "update")]
    if changed_actions:
        lines.append("Created/updated:")
        for act in changed_actions:
            tag = "create" if act["kind"] == "create" else "update"
            lines.append(f"  - {tag} {act.get('id')} -> {act.get('path')}")
            ch = act.get("changes") or {}
            if act["kind"] == "update":
                for name, d in (ch.get("fields") or {}).items():
                    lines.append(f"      field {name}: {d.get('from')} -> {d.get('to')}")
                if ch.get("body"):
                    lines.append("      body block updated")
                if ch.get("links"):
                    lk = ch["links"]
                    lines.append(f"      links +{lk.get('added') or []} -{lk.get('removed') or []}")
    noop_actions = [] if result.get("aborted") else [
        a for a in result.get("actions") or [] if a.get("kind") == "noop"]
    if noop_actions:
        lines.append("Unchanged (idempotent skip): " + ", ".join(str(a.get("id")) for a in noop_actions))

    if result.get("unexpected_changes"):
        lines.append("(!) Unexpected changes (another program may have touched the vault at the same time):")
        for rel in result["unexpected_changes"]:
            lines.append(f"  - {rel}")

    inbox = result.get("inbox") or []
    if inbox:
        lines.append("Inbox archive:")
        for m in inbox:
            lines.append(f"  - {m.get('name')} -> {m.get('outcome')}: {m.get('dest')}")

    lines.append(f"report: {result.get('report_path')}")
    if not dry:
        lines.append(f"manifest: {result.get('manifest_path')}")
        if result.get("backups_dir"):
            lines.append(f"backup directory: {result['backups_dir']}")
    return lines


def _cmd_update(args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    today = args.today or _dt.date.today().isoformat()
    entries: list[tuple[Path, bool]] = []

    if args.inbox:
        inbox: Path = paths["inbox"]
        if not inbox.is_dir():
            raise writer.RunError(f"inbox directory does not exist: {inbox} (create it and drop .md files first)")
        inbox_files = sorted(p for p in inbox.glob("*.md") if p.is_file())
        if not inbox_files:
            msg = f"No .md files waiting in the inbox: {inbox}"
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
                spath.name, "SOURCE_UNREADABLE", "Only .md source files are supported",
                planner.HINTS["SOURCE_UNREADABLE"], sp))
            continue
        if not spath.is_file():
            early_conflicts.append(planner.conflict(
                spath.name, "SOURCE_UNREADABLE", "Source file does not exist or is not a regular file",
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
        raise cfgmod.ConfigError("index_links points to non-existent notes: " + ", ".join(unknown_links))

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
            print(f"Rollback complete: run_id={res['run_id']} exit_code=0")
            for item in res.get("restored") or []:
                print(f"  - {item['path']} ({item['action']})")
            print(f"State restored: {'yes' if res.get('state_restored') else 'no'}")
        else:
            print(f"Rollback refused: run_id={res['run_id']} exit_code=3 (no file restored)")
            for item in res.get("blocked") or []:
                print(f"  - {item.get('code')} {item.get('path')}: {item.get('message')}")
                if item.get("hint"):
                    print(f"    hint: {item['hint']}")
        print(f"report: {res.get('report_path')}")
    return int(res.get("exit_code", 0))


def _short_query(q: str, limit: int = 240) -> str:
    return q if len(q) <= limit else q[:limit] + f"... (total {len(q)} chars; full filter query in --json or the report)"


def _cmd_graph(args: argparse.Namespace, cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    res = graph_sync.sync_graph(
        cfg, paths, mode=args.mode, dry_run=bool(args.dry_run), force_manual=bool(args.force_manual),
    )
    if as_json:
        _print_json(res)
        return int(res.get("exit_code", 0))
    status = res.get("status")
    label = {"applied": "written", "unchanged": "unchanged (idempotent)", "dry-run": "dry run (nothing written)",
             "fallback": "degraded to manual steps"}.get(status, str(status))
    mode_txt = "strong (native full graph)" if res.get("mode") == "strong" else "weak (highly connected subset)"
    print(f"[graph preset - {label}] mode={mode_txt} exit_code={res.get('exit_code', 0)}")
    if status == "fallback":
        print(f"Config not written automatically: {res.get('message')} (reason code: {res.get('reason')})")
    if status in ("applied", "unchanged"):
        print(f"bookmarks file: {res.get('bookmarks_path')}; group: {res.get('group_title')}")
        if res.get("run_id"):
            print(f"run_id={res['run_id']}; backup: {res.get('backups_dir') or '(original file did not exist, no backup)'}")
        print(f"report: {res.get('report_path')}")
        print(f"manifest: {res.get('manifest_path')}")
    if status == "dry-run":
        print(f"Would bookmarks change: {'yes' if res.get('would_write') else 'no (already matches current state)'}; bookmarks.json / state not written")
    st = (res.get("weak") or {}).get("stats") or {}
    if st:
        print(f"Weak-mode filter: total nodes {st.get('total_nodes')} -> candidates {st.get('candidates')} -> selected {st.get('selected')} "
              f"(excluded by status {st.get('excluded_by_status')}, by confidence {st.get('excluded_by_confidence')}, "
              f"degree too low {st.get('dropped_by_degree')}, over cap {st.get('dropped_by_cap')}; "
              f"min_degree={st.get('min_degree')}, max_nodes={st.get('max_nodes')})")
    presets = res.get("presets") or []
    if presets:
        print("Presets:")
        for p in presets:
            cnt = "native full graph" if p.get("node_count") is None else f"{p.get('node_count')} nodes"
            print(f"  - {p.get('title')} ({p.get('kind')}, {cnt})")
            q = p.get("search") or ""
            if status in ("fallback", "dry-run"):
                print(f"      filter query: {q if q else '(empty: native full graph)'}")
            elif q:
                print(f"      filter query: {_short_query(q)}")
            else:
                print("      filter query: (empty: native full graph)")
    cats = res.get("categories") or {}
    if cats.get("skipped"):
        print("Skipped categories (too few nodes): " + ", ".join(
            f"{x.get('category')} ({x.get('count')})" for x in cats["skipped"]))
    if status == "fallback":
        print("Manual steps:")
        for i, step in enumerate((res.get("manual") or {}).get("steps") or [], 1):
            print(f"  {i}. {step}")
    for w in res.get("warnings") or []:
        print(f"note: {w}")
    for rel in res.get("unexpected_changes") or []:
        print(f"(!) unexpected change: {rel}")
    return int(res.get("exit_code", 0))


def _cmd_doctor(cfg: dict[str, Any], paths: dict[str, Any], as_json: bool) -> int:
    res = graph_sync.doctor(cfg, paths)
    if as_json:
        _print_json(res)
        return 0
    plat = res["platform"]
    print("Environment self check (read-only):")
    print(f"- Platform: {plat.get('system')} (family={plat.get('family')}, supported={plat.get('supported')}); "
          f"Python {plat.get('python')}")
    obs = res.get("obsidian") or {}
    print(f"- Obsidian version: {obs.get('version') or 'not detected'} (source: {obs.get('source')})")
    bm = res.get("bookmarks") or {}
    print(f"- Bookmarks config: {'compatible' if bm.get('ok') else 'cannot auto-write'} (reason: {bm.get('reason') or 'none'}); "
          f"bookmarks enabled={bm.get('bookmarks_enabled')}; bookmarks.json exists={bm.get('bookmarks_file_exists')}")
    if bm.get("message"):
        print(f"  message: {bm.get('message')}")
    for note in bm.get("notes") or []:
        print(f"  note: {note}")
    running = res.get("obsidian_running")
    running_txt = "not running" if running is False else ("running" if running else "cannot confirm")
    print(f"- Obsidian process: {running_txt}")
    gr = res.get("graph") or {}
    print(f"- Graph config: field roles={gr.get('roles')}; default mode={gr.get('mode_config')}; "
          f"last mode={gr.get('mode_state') or '(not chosen)'}; managed nodes {gr.get('managed_nodes')}")
    print(f"- Can auto-write bookmarks: {'yes' if res.get('ready_for_auto_write') else 'no (graph command will degrade to manual steps)'}")
    return 0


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
        if args.command == "graph":
            return _cmd_graph(args, cfg, paths, as_json)
        if args.command == "doctor":
            return _cmd_doctor(cfg, paths, as_json)
    except (cfgmod.ConfigError, writer.RunError, graph_sync.GraphError) as exc:
        return _fail(str(exc), as_json, 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
