# Constraints and layout (constraints)

This document explains which constraints `obsidian-vault-update` reads, which areas it writes, and how idempotence and safety are decided.

## 1. Config and path safety

- Default config path: `~/.vault-update/config.json` (override with `--config` or `VAULT_UPDATE_CONFIG`).
- `vault_path` must be an **existing absolute directory** (`~` and `$VAR` expansion supported).
- `knowledge_dir`, `nodes_subdir`, `index_file`, `processed_subdir`, `conflicts_subdir` must be **safe relative paths**: no absolute paths, no `..`, no drive letters.
- `knowledge_dir` must not equal the vault root and must not overlap `frozen_paths` by prefix (otherwise config validation fails with exit code 1).
- `state_dir` must be **outside** the vault (inside the vault it would be indexed by Obsidian and break the "actual changes are a subset of planned changes" check); otherwise config validation fails.
- `index_file` must be a plain file name without directory separators.
- `id_field` and `title_field` must appear in `managed_fields`; `index_columns` may only reference fields in `managed_fields`.

## 2. Frozen-zone (read-only) detection

A `.md` file is treated as frozen (never written, modified or moved) when any of these holds:

| Rule | Notes |
|---|---|
| Path matches `frozen_paths` | Exact match or `<path>/` prefix (POSIX path relative to the vault) |
| `maintenance` field contains one of `frozen_markers` | Case-insensitive substring match; the field name is set by `maintenance_field` |
| Share of directly frozen files in its directory >= `frozen_ratio` | Computed per directory (default >= 0.5) |
| Target path lies inside a frozen zone | If a node target is judged frozen, report `FROZEN_TARGET` |

**Exclusion rules**:

- The whole `knowledge_dir` subtree never takes part in frozen detection - it is this tool's own write area (its own index carries the `auto-generated` maintenance marker and must not be misjudged).
- `inbox_dir` (when inside the vault) never takes part in sampling, the stem index, frozen detection or whole-vault snapshots.
- Directories in `ignore_dirs` and all dot-directories (except `.obsidian`, which is proven unchanged by the snapshot check) never take part in sampling.

## 3. Managed area (the only part allowed to change)

For any node file this tool **only** maintains:

1. Managed frontmatter fields (keys listed in `managed_fields`).
2. The managed body block:

   ```markdown
   <!-- vault-update:content:begin source-sha256=<64 hex chars> -->
   (source body)
   <!-- vault-update:content:end -->
   ```

3. The managed links block:

   ```markdown
   <!-- vault-update:links:begin -->
   ## Links

   - [[target|Label]]
   <!-- vault-update:links:end -->
   ```

4. The index file `<knowledge_dir>/<index_file>`, generated entirely by this tool.

**Outside the blocks**: handwritten body text, unmanaged frontmatter fields, comments and other notes are neither parsed nor rewritten. New blocks are appended at the end of the file; existing blocks are replaced only between their boundary lines.

## 4. Node layout (first creation)

```markdown
---
id: demo-node
title: Demo node
type: note
domains:
  - area-a
status: draft
confidence: medium
updated: 2026-01-01
review_after: 2026-04-01
---

# Demo node

<!-- vault-update:content:begin source-sha256=... -->
(source body)
<!-- vault-update:content:end -->

<!-- vault-update:links:begin -->
## Links

- [[existing-note|Existing note]]
<!-- vault-update:links:end -->

<!-- handwritten area: content below this line is never modified by vault-update -->
```

- Frontmatter field order = `managed_fields` order; lists are written as block items (`- item`); strings are quoted only when necessary.
- On update, if `title` changes and the first body `# ` heading equals the old title, that H1 is replaced too; otherwise the H1 is treated as handwritten and left alone.
- Link deduplication: dedupe by `target`, keeping the label of the first occurrence; order follows the source file. The links block is rendered from the normalized result each time; if the value is identical, **nothing is written**.
- An empty links block renders as `## Links` plus a blank line (updated to a list once the first link appears). If a source has no `links` field, the node's existing links block is left untouched.

## 5. Field merge semantics

- Managed fields take the **source** as authoritative: a non-empty source value is written; without one the node's existing value is kept; when neither has a value the configured `default` is used.
- Auto fields (`auto`):
  - `id` - always the node id;
  - `today` / `today+N` - written on creation; existing nodes refresh them only when this run really has changes (field/body/links), otherwise the old value is kept (idempotence).
- A required field still empty after merge -> `SCHEMA_MISSING_REQUIRED`.
- Enum value outside `values` -> `SCHEMA_INVALID_VALUE`; list item outside `vocabulary` -> `SCHEMA_INVALID_VALUE`; date not `YYYY-MM-DD` -> `SCHEMA_INVALID_VALUE`.

## 6. Idempotence rules

- A node is "unchanged" when all merged managed fields equal the existing ones, the body block inner equals the source body (or the source is unchanged), and the normalized links equal the existing ones.
- Unchanged -> no file write, mtime untouched, dates not refreshed, report shows `noop`.
- The index is "unchanged" when the generated text equals the existing index bytes -> no write.
- Repeated runs never add a second node or duplicate links; a second source in the same batch with the same `id` reports `DUPLICATE_SOURCE_ID`.

## 7. Manual-edit detection and rollback

- Each apply records in `state.json`: `managed_sha256` (normalized hash of managed field values + managed body + managed links), `after_sha256` (whole-file hash) and `source_sha256` for each node.
- Before the next update `managed_sha256` is recomputed: if it differs from the record, the managed area or a managed field was edited by hand -> `MANUAL_EDIT`, overwrite refused (add `--accept-manual-edits` after user confirmation).
- Editing only handwritten content outside the blocks does not change `managed_sha256`; updates proceed and handwritten content is preserved.
- `rollback --run-id`: verifies for each file that the current hash still equals the manifest's `after_sha256`; if so, deletes new files or restores old ones from backups and restores state; otherwise the entry is refused and listed in the output.

## 8. Snapshot verification

- Before and after an apply, the vault gets a file hash snapshot (excluding `.git` and `ignore_dirs`, keeping `.obsidian`).
- `actual changes - planned writes` must be empty (`unexpected_changes`).
- Any change to `.obsidian/workspace.json` or `.obsidian/workspace-mobile.json` counts as `workspace_noise` (written by the editor itself, not a violation).
- `changed_files`, `unexpected_changes` and `workspace_noise` are written to the manifest for auditing.

## 9. Text and encoding

- Reading: UTF-8 (BOM tolerated); line endings normalized to LF before hashing and parsing.
- Writing: UTF-8 without BOM, LF line endings, same-directory temp file + `os.replace` atomic replace.
- Single-file read limit: `max_source_bytes` (default 1,048,576 bytes).

## 10. State directory layout

```
<state_dir>/
|-- state.json            idempotence and manual-edit baseline (nodes / index; since v2 also graph bookmark baseline)
|-- profile.json          most recent bootstrap sample
|-- config.suggested.json suggested config from bootstrap (placeholders)
|-- manifests/<run_id>.json   v1: kind:"update" (updates/rollbacks); v2: kind:"graph" (graph presets, schema_version:2)
|-- reports/<run_id>.md
`-- backups/<run_id>/<vault-relative path>...   (graph runs back up .obsidian/bookmarks.json when it existed)
```

### v2: `state.json` and `kind: "graph"` manifests

- The `graph` field of `state.json` (appears after the first successful `graph` write; `bootstrap`/`update` never create it):

  ```json
  {
    "mode": "strong",
    "group_title": "Vault Update Graphs",
    "managed_titles": ["Knowledge Graph - Strong", "Category Graph - area-a"],
    "bookmarks_path": ".obsidian/bookmarks.json",
    "after_sha256": "<whole-file hash after writing>",
    "run_id": "<graph run_id>",
    "updated_at": "2026-12-03T12:00:00+08:00"
  }
  ```

  - `managed_titles` is the full set of preset titles written this time; on the next write, graph bookmarks in the group that are in the old `managed_titles` but not in the new presets are removed, while all other bookmarks stay as is.
  - `mode` records the last chosen mode; it has lower priority than `--mode` of the current run and higher priority than config `graph.mode`.
  - When rolling back a graph run whose `state_prev.graph` is `null`, `rollback` deletes the key, restoring the state of "no graph preset ever written".
- A `manifests/<run_id>.json` with `kind == "graph"` contains: `schema_version: 2`, `kind: "graph"`, `mode`, `presets`, `weak_stats`, `files[]` (`path`, `before_sha256`, `after_sha256`, `existed`), `state_prev.graph`.
- Whole-vault snapshot diffs before and after writing graph presets work like `update`: any change other than `.obsidian/bookmarks.json` (except `.obsidian/workspace*.json`) is recorded in `unexpected` and yields exit code 1.
