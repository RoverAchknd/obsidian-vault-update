---
name: obsidian-vault-update
description: Use when the user provides, uploads or drops Markdown files and asks for an incremental Obsidian Vault knowledge-graph update, or asks to switch/generate native graph-view presets (v2). It reads source files, creates or updates nodes, properties, links and the index under the vault's existing constraints (idempotent, frozen zones read-only, conflicts never overwrite), and can generate native bookmark graph presets: per-category graphs and strong/weak link modes. Compatible with Windows/macOS/Linux and mainstream Obsidian versions; when incompatible it degrades to manual steps automatically. Triggers: update vault, update knowledge graph, file this markdown, process the inbox, switch strong/weak mode, generate a graph per category, check Obsidian compatibility, /obsidian-vault-update.
agent_created: true
---

# Obsidian Vault Incremental Graph Update (v2)

Write Markdown source files incrementally into an Obsidian vault's managed knowledge area (default `knowledge/nodes/`), maintaining node properties, links and the index, and on demand generating **Obsidian native graph-view presets** (per-category graphs, strong/weak link modes), plus an auditable change report.

Core rules (unchanged since v1): **frozen zones are read-only, nothing outside managed blocks is overwritten, repeated runs are idempotent, constraint conflicts never overwrite silently.**
v2 is backward compatible by default: without the `graph` subcommand and without graph options, `bootstrap` / `update` / `rollback` produce the same output and writes as v1; old configs (no `graph` key) work directly.

## When to use

- The user gives a `.md` path or attachment and asks to "update the vault / file this in / update the knowledge graph / link it up".
- The user drops `.md` files into the configured `inbox` directory and asks to "process the inbox".
- The user asks to reprocess the same batch to sync its latest content, or to view a report or roll back an earlier update.
- **v2 graph presets**: the user asks to "switch to weak mode / back to strong mode", "generate a graph per category", "refresh the graph bookmark presets", or "check Obsidian compatibility".
- The user asks for `doctor` to self-check the current platform, Obsidian version and bookmark config compatibility.

**Not applicable** (use another mechanism instead of forcing this skill):

| Request | Use instead |
|---|---|
| Generate a whole index repository from scratch in bulk | `obsidian-vault-index` |
| Slip one note into an existing handwritten area without touching the index | `obsidian-note-integrate` |
| Change content inside the auto-generated area (frozen directories such as `tools/`) | Edit the generator config and rerun that generator |
| Only polish or rewrite one note, no graph involved | Edit the file directly |
| Independent multi-pane graph views from third-party plugins (Juggl / Graphs Plus / Extended Graph) | Not included here; this skill uses only the core native graph view and core Bookmarks |

## How it is triggered

1. **File given explicitly**: the user gives a path, attaches a file, or pastes content saved to a file and says "update the vault / file it in".
2. **Drop folder**: the user puts `.md` files into the configured `inbox_dir` and says "process the inbox".
3. **Explicit call**: the user types `/obsidian-vault-update` or mentions "vault-update".
4. **Graph mode conversation (v2)**: when the user says "use weak mode / weak mode saves resources / switch back to strong / generate category graphs", call the `graph` subcommand (see "v2 graph presets").

Most agent runtimes expose **no system-level file-watch hook**, so "run automatically after a drop" must be triggered inside a session (the user speaks) or wired to a separate scheduled automation on the machine. Do not claim the skill watches folders in the background.

## Input requirements

- **Format**: `.md` in UTF-8 (BOM allowed); other encodings (GBK and so on) fail with `SOURCE_ENCODING`.
- **Size**: one file up to `max_source_bytes` (default 1,048,576 bytes).
- **Required fields** (names come from the configured `managed_fields`; the default example uses `id` / `title` / `type` / `domains` / `status`):
  - `id` may be omitted: it is derived from the file name as an ASCII kebab-case slug; if supplied, it must match `^[a-z0-9]+(-[a-z0-9]+)*$` and be at most 80 characters.
  - `title` may come from the frontmatter or the first body H1; if neither exists, the source fails.
  - Enum fields must be inside the configured `values`; every list item must be inside the configured `vocabulary`.
- **Links**: the frontmatter `links` list (key configurable via `link_field`) may write each entry as `"[[target]]"`, `"[[target|label]]"` or `"target"`; `target` must be an existing note stem in the vault or a node id created in the same batch, otherwise the default is `DANGLING_LINK`.
- **Body**: must not contain a `<!-- vault-update:` managed marker (`MANAGED_MARKER_IN_SOURCE`).
- **Cannot be a source**: anything that is not `.md`, a symlink pointing outside the vault, a file over the size limit, or an empty file.

## Prerequisite: configuration

Cross-platform default config path: `~/.vault-update/config.json` (override with `--config <path>` or the `VAULT_UPDATE_CONFIG` environment variable). The repository's `config/config.example.json` is a placeholder template; real paths must never be committed or shipped.

First-time setup without a config:

1. Copy `config/config.example.json` to `~/.vault-update/config.json`.
2. Set `vault_path` to the absolute path of the target vault; match your vault's actual structure in `knowledge_dir`, `frozen_paths`, `frozen_markers`, `id_field`, `title_field`, `managed_fields`, `link_field`, `inbox_dir`.
3. **v2 graph presets (optional but recommended)**: confirm the roles in the `graph` section (`category_field`, `status_field`, `confidence_field`) and make sure `graph.weak.exclude_status` / `exclude_confidence` match the values used in your vocabulary. If your vault uses non-English field names, write those exact names in the config; the auto-detection already recognizes legacy non-ASCII aliases for status and confidence (escaped as `\uXXXX` literals in the code).
4. Run `python scripts/vault_update.py bootstrap --config <path>` for a read-only sample, then `doctor` and `graph --dry-run` to verify.

Config field semantics, validation rules, frozen-zone detection and conflict codes live in `references/constraints.md`; the `graph` section is documented field by field in `references/config.md` and `references/graph-v2.md`.

## Workflow (v1 incremental update, default behavior unchanged)

Run from the skill directory (`scripts/` sits next to `SKILL.md`):

```bash
# 0) read-only sampling (first run, or after the vault structure changed)
python scripts/vault_update.py bootstrap --config <CONFIG>

# 1) dry run: see what would happen without touching the vault
python scripts/vault_update.py update --config <CONFIG> --files <a.md> <b.md> --dry-run

# 2) real update (use --inbox when sources sit in the inbox)
python scripts/vault_update.py update --config <CONFIG> --files <a.md>
python scripts/vault_update.py update --config <CONFIG> --inbox

# 3) roll back an apply run (graph preset runs included)
python scripts/vault_update.py rollback --config <CONFIG> --run-id <RUN_ID>
```

Internal order inside the script (do not bypass the script to hand-edit managed files):

1. Load the config and validate path safety (`knowledge_dir` must not fall inside a frozen zone; `state_dir` must not sit inside the vault).
2. Sample the vault: Markdown inventory, stem index, frontmatter keys, frozen zones (`frozen_paths` + maintenance-field markers + directory ratio).
3. Load and normalize sources: BOM and line endings, split frontmatter and body, derive `id` / `title`, extract `links`.
4. Validate constraints (field types, enums, vocabulary, required fields, slug validity, stem collision, frozen target, dangling links, duplicate ids in the batch). Any hard conflict -> that source is **not written at all**.
5. Merge with an existing node: managed properties come from the source; detect whether the managed area was edited by hand (hash); when updating the body and links, replace only the managed blocks.
6. Build the plan (nodes: create / update / noop; index: rebuild or skip).
7. Snapshot whole-vault hashes before writing -> write (UTF-8 without BOM, LF, atomic replace) -> snapshot again and verify "actual changes are a subset of planned changes".
8. Write the manifest and state (outside the vault in `state_dir`) and a Markdown report at `<state_dir>/reports/<run_id>.md`; move inbox sources into `processed/` (success) or `conflicts/` (failure).
9. Report to the user (see below).

## v2 enhancement 1: cross-platform / multi-version adaptation

- **Platforms**: Windows / macOS / Linux use only the Python standard library (`pathlib`, atomic `os.replace`, `~` expansion for the home path); no PowerShell or shell-specific syntax. On any other platform, `graph` degrades to manual steps automatically.
- **Obsidian versions**: graph bookmarks rely on core **Bookmarks** (available since 1.2). Auto-write gates: Obsidian >= 1.2 and < 2, core plugin `bookmarks` enabled, `.obsidian/graph.json` parses, and `.obsidian/bookmarks.json` is either absent (can be created) or has a recognized structure. Verified on **1.13.7 (Windows desktop)**; the old array format of `core-plugins.json` in 1.2-1.4 is parsed too; newer 1.x versions continue after config structure validation with a note; >= 2.0 or unrecognized abnormal structures are never auto-written.
- **Protection while running**: Obsidian overwrites `.obsidian/bookmarks.json` with its in-memory state. So with `graph.require_obsidian_closed=true` (default), when Obsidian is detected or cannot be confirmed closed, **nothing is written**: only filter queries and manual steps are printed. Close Obsidian and rerun to auto-write.
- **Incompatible fallback**: any unmet condition does not raise an error; it returns `status=fallback` (exit code 0) plus a reason code, pasteable native filter queries and 4 manual save steps; details and the reason code table are in `references/compatibility.md`.
- **Read-only self check**: `python scripts/vault_update.py doctor --config <CONFIG>` prints platform, Python version, Obsidian version (when detectable), bookmark config compatibility, Obsidian process state, field roles and managed node count.

## v2 enhancement 2: per-category independent graphs (native bookmarks)

The Obsidian core graph is a single graph engine, but core **Bookmarks** can store "graph bookmarks" (`{type:"graph", title, options}`, where `options.search` is a native search filter). This skill therefore implements:

- Read the category field (`graph.category_field`, default: first `list` field with a `vocabulary`) of every node under the managed nodes directory.
- Create one **independent graph bookmark** per category: `title = <category_prefix><category name>`, `options.search = path:"<node relative path>" OR ...` (only that category's managed nodes).
- Clicking the bookmark opens the native graph view showing only those category nodes, with edges drawn only between visible nodes; no third-party plugin involved.
- Categories with fewer nodes than `graph.category_min_nodes` (default 2) are skipped and listed in the report; unassigned nodes are counted in the report. Category graphs include archived nodes (category views are complete; weak mode handles performance).
- **Native capability boundary** (tell the user honestly): core Obsidian does not provide multiple simultaneously independent graph engines or separate physics panels; a graph bookmark switches filters and display options on the same native graph view (clicking a bookmark replaces the current graph options; that is core `openBookmarkInLeaf` behavior). If the user asks for true multi-pane/plugin capability, decline to add unstable third-party plugins and explain this limitation.

## v2 enhancement 3: strong / weak link modes (chosen in conversation)

- **Strong link `strong`** (default): main bookmark `titles.strong`, `options.search=""`, i.e. the Obsidian native full graph (all nodes and edges, native rendering); modifies no node or link data.
- **Weak link `weak`**: main bookmark `titles.weak`, keeping only "highly connected" managed nodes; the filter query is the OR list of those node paths; the native graph then automatically draws edges only between the kept nodes. Selection rules (all configurable in `graph.weak`):
  1. Candidates = managed nodes under `<knowledge_dir>/<nodes_subdir>/`;
  2. Exclude status field values in `graph.weak.exclude_status` (default `archived`);
  3. Exclude confidence field values in `graph.weak.exclude_confidence` (default `low`);
  4. Among candidate nodes, compute undirected degree over managed links (only `[[target]]` inside the managed links block, counting only links between candidates); keep degree >= `graph.weak.min_degree` (default 1);
  5. Sort by `(-degree, id)` and keep at most `graph.weak.max_nodes` (default 200).
- Weak mode does not modify nodes or links in the vault (no managed block changes, no wikilink deletion); it only changes the main bookmark's filter query, so switching back to strong is always possible, is rollback-able, and never produces duplicate nodes or edges.
- If the weak candidate set is empty (for example no links or all excluded), nothing is written; the result is `status=fallback`, `reason=weak_empty` with advice to add node links or adjust `graph.weak` thresholds.
- Mode priority: explicit `--mode` > `state.graph.mode` (last mode chosen in conversation) > `config.graph.mode` > `strong`.

**Conversation -> action mapping** (when the user says these):

| User says | Run |
|---|---|
| "use weak mode / weak mode / save some resources" | `python scripts/vault_update.py graph --config <CONFIG> --mode weak` |
| "switch back to strong / native full graph / full mode" | `python scripts/vault_update.py graph --config <CONFIG> --mode strong` |
| "generate/refresh graphs per category" | `python scripts/vault_update.py graph --config <CONFIG>` (reuses last mode, rebuilds category bookmarks) |
| "show me what would change first" | `graph ... --dry-run` (writes no bookmarks/state; returns `would_write` and preset filter queries) |
| "do not touch my Obsidian config, just give me steps" | `graph ... --force-manual` (or config `graph.write_bookmarks=false`) |
| "check whether my Obsidian is compatible" | `doctor --config <CONFIG>` |

```bash
# v2 graph preset commands
python scripts/vault_update.py doctor --config <CONFIG>
python scripts/vault_update.py graph  --config <CONFIG> --dry-run
python scripts/vault_update.py graph  --config <CONFIG> --mode weak
python scripts/vault_update.py graph  --config <CONFIG> --mode strong
python scripts/vault_update.py graph  --config <CONFIG> --force-manual
```

Constraints and rollback for graph writes:

- Only the bookmark group titled `graph.group_title` in `.obsidian/bookmarks.json` is written; only entries recorded in `state.graph.managed_titles` are added, updated or removed; **other bookmarks, other groups and other entries in the group are preserved as is**. `.obsidian/graph.json` and node notes are never modified.
- Before writing, the original `bookmarks.json` is backed up to `<state_dir>/backups/<run_id>/.obsidian/bookmarks.json`, and a manifest (`kind:"graph"`) plus a report `<state_dir>/reports/<run_id>.md` are written; whole-vault snapshots before and after verify the write (`.obsidian/workspace*.json` counts as editor noise).
- `rollback --run-id` works for graph runs too: it restores the original file and `state.graph` only if the current bookmarks hash still equals `after_sha256`; otherwise `ROLLBACK_BLOCKED` (exit code 3) and nothing is restored.
- Repeating `graph` with the same input leaves bookmarks and state byte-identical (`status=unchanged`, no new manifest); switching modes removes the old mode's main bookmark while keeping category bookmarks, with no duplicates left behind.

## Idempotence and "never overwrite unrelated content"

- **Idempotent**: running the same unchanged source again leaves the node and index byte-identical (`noop`), and the report marks it as unchanged; no duplicate nodes, links or blocks are appended. Links are deduplicated by `target`, keeping only the first alias for a target.
- **Managed boundary**: inside a node file only these areas belong to the script: managed frontmatter fields, the `<!-- vault-update:content:begin ... -->...<!-- vault-update:content:end -->` block, the `<!-- vault-update:links:begin -->...<!-- vault-update:links:end -->` block, and the whole `_index.md`. **Body text outside the blocks, unmanaged fields and every other note are left byte-for-byte untouched.**
- **Frozen zones**: generated areas (`tools/`, usage logs and similar) are read-only; the script never writes, moves or deletes them.
- **Manual-edit detection**: if a managed block or managed property inside the vault was edited by hand, the next update reports `MANUAL_EDIT` and **refuses to overwrite**; the user must merge and rerun, or explicitly approve `--accept-manual-edits`.
- **Rollback**: every apply produces a manifest and backups; `rollback --run-id` checks that each current file still equals the version written last time, then restores it; files modified again refuse rollback.

## How to report constraint conflicts to the user

When the script hits a conflict, it does not write the conflicting source (non-conflicting sources in the same run still proceed unless `--abort-on-conflict` is given), **exits with code 3**, and lists `code / source / message / hint` in the report. In that case:

1. List each conflict's `source`, `code` and `message` verbatim (do not rewrite or hide them).
2. Give the matching remedy (from the code table in `references/conflicts.md`): usually "fix the source field/enum/link", "change the id to avoid a stem collision", "merge the hand-edited managed area and rerun", or "confirm and extend the configured vocabulary".
3. **Never** run `--accept-manual-edits` automatically, never widen the configured vocabulary on your own, never edit frozen zones by hand, never edit the script to bypass validation. `--accept-manual-edits` requires explicit user consent.
4. If the user drops the same conflicting source again: remind them to pick it up from `conflicts/`, fix it and drop it again.

Graph preset degradation (`status=fallback`, exit code 0) is not a constraint conflict: report `reason` and `message` verbatim per `references/compatibility.md`, and give the user `manual.presets[].search` filter queries and `manual.steps`; **never** hand-edit `.obsidian/bookmarks.json` or `.obsidian/graph.json` after a fallback.

## Output locations

| Artifact | Location (relative to config) |
|---|---|
| Node note | `<vault>/<knowledge_dir>/<nodes_subdir>/<id>.md` |
| Index | `<vault>/<knowledge_dir>/<index_file>` |
| Change report | `<state_dir>/reports/<run_id>.md` (same name for graph runs) |
| Run manifest | `<state_dir>/manifests/<run_id>.json` (`kind:"graph"` for graph presets) |
| State (idempotence baseline / graph mode) | `<state_dir>/state.json` (`nodes` / `index` / `graph`) |
| Backups | `<state_dir>/backups/<run_id>/...` (graph runs back up `.obsidian/bookmarks.json`) |
| Sampling profile | `<state_dir>/profile.json` |
| Processed sources | `<inbox>/<processed_subdir>/<YYYY-MM-DD>/` |
| Conflicting sources | `<inbox>/<conflicts_subdir>/<YYYY-MM-DD>/` |
| Graph bookmarks (v2, only after a successful auto-write) | group `graph.group_title` inside `<vault>/.obsidian/bookmarks.json` |

`state_dir` defaults to `~/.vault-update/state` and must stay outside the vault (otherwise validation fails), so it never pollutes the graph. Report paths are shown relative to the vault.

## Reporting to the user

After the run (or a `--dry-run`), reply in the user's language with a short summary and the key items:

**update**:

- run ID, mode (apply / dry run), exit code;
- counts of created / updated / unchanged / conflicting, with every conflict listed first;
- for each created or updated item, its `id`, path and a summary of field / body / link changes (taken from the report);
- the report file path; whether each inbox source moved to `processed/` or `conflicts/`; when `--accept-manual-edits` was used, state exactly which hand edits were overwritten.

**graph (v2)**:

- requested mode (strong/weak), `status` (applied / unchanged / dry-run / fallback), exit code;
- when written: bookmark file, group, bookmark titles (mode main graph + category graphs) and node counts, run_id, report/manifest paths;
- on fallback: reason code and message; give `manual.presets[].search` filter queries and the 4 manual steps verbatim; remind that rerunning after closing Obsidian enables auto-write;
- weak mode: report filter stats (total -> candidates -> selected, excluded by status/confidence, dropped by degree/cap); for `weak_empty`, suggest adjusting thresholds.

**doctor**: report platform, Obsidian version (or not detected), bookmark config compatibility, whether Obsidian is running, managed node count and whether auto-write is possible.

Do not repeat the whole report; unless asked, do not paste full source files or whole nodes. When a filter query is long, a truncated preview is fine as long as you say the full query is in `--json` or the report.

## v2 limitations and non-goals

- No third-party Obsidian plugins; `.obsidian/plugins` is never modified; `.obsidian/graph.json` is never modified; Obsidian themes, hotkeys and other settings are never modified.
- Never claim to create "multiple independent graph windows" that Obsidian does not support natively; only core Bookmarks graph bookmarks are provided.
- Mobile (iOS/Android) does not run this script; bookmark config can sync to phones through iCloud/Obsidian Sync, but avoid editing `.obsidian` from multiple devices at once (see `references/compatibility.md`).

## Reference documents

- `references/constraints.md` - config fields, managed field types, frozen-zone rules, path safety, node/index layout.
- `references/conflicts.md` - every conflict code, meaning, default policy and remedy (including graph fallback reasons).
- `references/compatibility.md` - v2 platform/version support matrix, detection methods, fallback reasons and rollback strategy.
- `references/graph-v2.md` - v2 native graph bookmarks, category graphs, strong/weak modes, conversation interaction and boundaries.
- `references/integration.md` - boundaries with `obsidian-note-integrate` / `obsidian-vault-index` / usage logging; why generated areas are read-only.
- `references/config.md` - a complete config example (including the `graph` section) with field-by-field notes (placeholder values).
- `README.md` - repository layout, install, tests, GitHub publication notes.
