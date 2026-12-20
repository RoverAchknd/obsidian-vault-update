# Conflict codes and remedies (conflicts)

## Exit codes

| Exit code | Meaning |
|---|---|
| 0 | Success: every source processed or skipped idempotently (`noop`) |
| 1 | Config or runtime error (missing/invalid config file, `knowledge_dir` inside a frozen zone, `state_dir` inside the vault, `index_links` pointing to a non-existent note, etc.) |
| 2 | Command line usage error (argparse) |
| 3 | Constraint conflicts exist: conflicting sources are **not written at all**; non-conflicting sources are still processed by default (with `--abort-on-conflict` the whole batch is not written) |

## Conflict codes

| Code | Trigger | Default policy | Remedy |
|---|---|---|---|
| `SOURCE_UNREADABLE` | File cannot be read | Block that source | Check path permissions / whether it is locked |
| `SOURCE_TOO_LARGE` | Exceeds `max_source_bytes` | Block that source | Split the file or raise the configured limit |
| `SOURCE_ENCODING` | Not valid UTF-8 | Block that source | Re-save as UTF-8 and retry |
| `SOURCE_EMPTY` | Empty after stripping whitespace | Block that source | Add content and retry |
| `MANAGED_MARKER_IN_SOURCE` | Body contains `<!-- vault-update:` markers | Block that source | A source should be plain content; remove managed markers copied from a node |
| `INVALID_ID` | Explicit `id` does not match `^[a-z0-9]+(-[a-z0-9]+)*$` or is > 80 chars; no `id` and the file name cannot be normalized to an ASCII slug | Block that source | Write a valid `id` in frontmatter, or rename the file to an ASCII name |
| `SCHEMA_MISSING_REQUIRED` | Required field (after merge) is empty | Block that source | Add the field to the source frontmatter or set a `default` in the config |
| `SCHEMA_INVALID_VALUE` | Enum value outside `values`; list item outside `vocabulary`; date not `YYYY-MM-DD`; wrong value shape | Block that source | Use an allowed value; widening the vocabulary needs user confirmation and a config edit, never silently loosen |
| `STEM_COLLISION` | Target `id` equals the stem of another note in the vault (Obsidian short links need vault-wide unique stems) | Block that source | Pick another `id`; do not rename existing notes |
| `DUPLICATE_SOURCE_ID` | Two sources in the same batch declare the same `id` | Block the later source | Give one of them a different `id` |
| `FROZEN_TARGET` | Target path lies in a frozen zone | Block that source | Check `knowledge_dir` / `frozen_paths`; never write into a generated zone |
| `MANUAL_EDIT` | A managed block or managed field of an existing node was edited by hand in the vault (differs from `managed_sha256` in state) | Block that source, do not overwrite | Merge by hand and rerun; or, after explicit user consent, use `--accept-manual-edits` (source wins over the managed area) |
| `FIELD_VALUE_CONFLICT` | **First-time adoption** (no state record) of an existing node whose field value differs from the source value | Block that source, do not overwrite | Confirm by hand which side wins; delete the old node or align the field values, then rerun |
| `CONTENT_CONFLICT` | **First-time adoption** of an existing node that already has a managed body block whose content differs from the source body | Block that source, do not overwrite | Merge by hand; after confirmation use `--accept-manual-edits` |
| `DANGLING_LINK` | Link `target` is neither an existing vault stem nor a node id created in this batch | Block that source (`link_policy.dangling = "conflict"`) | Fix the target name; optionally change to `"drop"` to discard or `"allow"` to let it through (with user confirmation) |
| `INVALID_LINK` | Link target contains `[ ] \| #` or newlines, etc. | Block that source | Write only the target name/alias, without heading anchors or table escapes |
| `INVALID_LINK_SELF` | Link points to the node's own id (not a conflict; dropped with a warning) | Ignore and warn | No action needed |
| `ROLLBACK_BLOCKED` | On `rollback --run-id`, a file's current hash differs from the manifest's `after_sha256`, or the backup is missing/corrupt (rollback only) | The whole rollback is not executed; no file restored | Inspect the file and decide whether to restore by hand |

## Link policy (`link_policy.dangling`)

| Value | Behavior |
|---|---|
| `"conflict"` (default) | Unknown target -> conflict, that source is not written |
| `"drop"` | Unknown target -> link dropped and recorded as a warning in the report |
| `"allow"` | Unknown target -> kept (becomes a dangling link / ghost node in Obsidian) |

## Switches that need explicit human confirmation

- `--accept-manual-edits`: only affects `MANUAL_EDIT` / `CONTENT_CONFLICT` / `FIELD_VALUE_CONFLICT`; rewrites managed areas from the source, while handwritten text outside the blocks is still preserved. **Requires explicit user consent**, and the report must state which hand edits were overwritten.
- `--abort-on-conflict`: any conflict means the whole batch is not written (by default sources are isolated and the rest are processed).
- Editing config vocabulary/enums: a user decision; the assistant must not widen it on its own.

## Conflict output format

In reports and `--json` output each conflict is an object:

```json
{
  "source": "demo-source.md",
  "source_path": "/path/to/demo-source.md",
  "code": "SCHEMA_INVALID_VALUE",
  "message": "Field status value 'bogus' is not in the allowed values: draft, verified",
  "hint": "Use an allowed value, or widen the config vocabulary after user confirmation"
}
```

`source_path` appears only in the local report / JSON and is never shipped with the repository.

## v2: graph preset degradation is not a conflict

The `graph` subcommand manages graph bookmarks in `.obsidian/bookmarks.json`, which is a different path from the "source content constraints" of `update`:

- **Fallback (`status: "fallback"`)**: when a write gate is not met (platform, Obsidian version, Bookmarks not enabled, Obsidian running, etc.) nothing is written to the vault; the result has `applied: false`, `reason`, `message`, executable `manual.steps` / filter queries, and the **exit code stays 0**. This is intentional conservative behavior: do not treat it as a conflict, and do not try to bypass the gates with another script.
- **Fallback reason codes** (`platform_unsupported`, `force_manual`, `write_disabled`, `no_obsidian_config`, `core_plugins_missing`, `core_plugins_invalid`, `bookmarks_disabled`, `graph_config_missing`, `bookmarks_schema_unsupported`, `obsidian_version_unsupported`, `obsidian_version_untested`, `obsidian_running_or_unknown`, `weak_empty`, `config_write_failed`): see the "Fallback reason codes" table in [compatibility.md](compatibility.md) for meaning and user action.
- **Runtime errors (exit code 1)**: missing/invalid config file, `knowledge_dir` missing, failure reading nodes, etc.; report as ordinary errors.
- **Blocked rollback (exit code 3)**: `rollback --run-id` verifies `after_sha256` per file for `kind: "graph"` manifests too; if `bookmarks.json` was changed after writing (for example Obsidian saved bookmarks again), it reports `ROLLBACK_BLOCKED`: the whole rollback is skipped, with no deletion or restore, until the bookmarks are inspected by hand.
- The `source` / `source_path` fields described in "Conflict output format" apply only to `update` conflicts; for `graph` results see the output structure in [graph-v2.md](graph-v2.md).
