# obsidian-vault-update

An **incremental knowledge-graph update skill for Obsidian vaults**: it reads Markdown files the user provides or drops into the inbox, creates or updates nodes under the vault's existing constraints and structure, merges managed properties, deduplicates and maintains links, and writes an auditable change report. Repeat runs are idempotent; on constraint conflicts it stops writing and tells the user.

**New in v2** (all v1 core features and default behavior are preserved):

- **Multi-platform / multi-version adaptation**: Windows, macOS and Linux; detects the Obsidian version and running state; on incompatible or unknown environments it conservatively degrades to manual steps and never writes `.obsidian`.
- **Per-category independent graphs**: uses Obsidian native bookmarks (graph bookmarks of the core Bookmarks plugin, `options.search`) to generate one graph preset per category; no third-party plugins.
- **Strong / weak link modes**: strong = native full graph; weak = only the highly connected managed node subset (status/confidence filters + degree selection + node cap). The mode is selected in conversation.
- **Rollback**: graph preset writes also produce a manifest, backups and a report; `rollback --run-id` rolls them back.

- **Standard library only**: Python 3.9+, zero third-party dependencies.
- **Frozen zones are read-only**: auto-detects generated areas (maintenance-field markers, configured paths, directory ratio) and never writes there.
- **Never overwrites unrelated content**: only managed frontmatter fields, managed body/link blocks and the dedicated index are maintained; whole-vault hash diffs before and after writing prove that actual changes are a subset of planned changes.
- **No sensitive data**: the repository contains only placeholder examples; real vault paths, inbox and state directories live only in the local config (already in `.gitignore`).

Full usage is in [SKILL.md](SKILL.md); constraints, conflict codes, config fields, the compatibility matrix and graph mechanics are in `references/`.

## Repository layout

```
.
|-- SKILL.md                     Skill entry (trigger, input, workflow, output, reporting)
|-- README.md
|-- LICENSE                      MIT
|-- .gitignore
|-- config/
|   `-- config.example.json      schema_version:2 placeholder config template (with graph section; copy locally and edit)
|-- scripts/
|   |-- vault_update.py          CLI: bootstrap / update / rollback / graph / doctor
|   `-- vlib/
|       |-- compat.py            platform, Obsidian version and running-state probes, bookmark support check
|       |-- config.py            config loading and validation (including graph section)
|       |-- graph_sync.py        graph presets: weak-mode selection, category groups, bookmark merge, report
|       |-- frontmatter.py       dependency-free YAML-subset frontmatter parser/patcher
|       |-- nodefile.py          managed body/link block location and replacement
|       |-- planner.py           source parsing, constraint validation, merge and plan building
|       |-- vault.py             vault profile sampling, frozen-zone detection, hash snapshots
|       `-- writer.py            apply, backups, state, manifest, report, rollback
|-- references/
|   |-- constraints.md           constraints, frozen zones, node/index layout, state/manifest
|   |-- conflicts.md             conflict codes and remedies (plus why graph fallback is not a conflict)
|   |-- config.md                field-by-field config notes (including the graph section)
|   |-- compatibility.md         support matrix, write gates, fallback reason codes, upgrade/rollback
|   |-- graph-v2.md              native capability evidence, bookmark structure, strong/weak algorithms, interaction
|   `-- integration.md           boundaries with other tools, sync and bookmark ownership
|-- examples/                    placeholder examples (demo-source, demo-vault)
|   `-- demo-vault/...
`-- tests/
    |-- test_vault_update.py     v1 core cases (15 tests)
    `-- test_graph_v2.py         v2 graph and compatibility cases (13 tests)
```

## Install

Copy this directory into your agent's skills directory (for example `~/.agent/skills/obsidian-vault-update/`), or run the scripts directly from this directory.

```bash
# Verify from the repository root (no extra dependencies)
python -m unittest discover -s tests -v
```

> **Upgrade note**: before upgrading from v1, back up the old directory and your local config (for example a zip named `obsidian-vault-update-backup-<date>.zip`). Old configs (`schema_version: 1`, no `graph` key) are directly usable: the default `graph` section is filled in on load, and `update` / `bootstrap` / `rollback` behave as before. To go back, unzip the backup over the directory; graph bookmarks already written can be reverted with `rollback --run-id <id>` or adjusted manually after `graph --force-manual`.

## Quick start

1. Prepare the config (**never commit it**):

   ```bash
   mkdir -p ~/.vault-update
   cp config/config.example.json ~/.vault-update/config.json
   # Edit ~/.vault-update/config.json: vault_path, knowledge_dir, frozen paths, field mapping, inbox_dir
   # Optional: adjust the graph section (category_field / status_field / confidence_field / group_title / weak ...)
   ```

2. Read-only sampling and compatibility check (neither writes the vault):

   ```bash
   python scripts/vault_update.py bootstrap --config ~/.vault-update/config.json
   python scripts/vault_update.py doctor --config ~/.vault-update/config.json
   ```

3. Dry-run one source file (writes nothing to the vault):

   ```bash
   python scripts/vault_update.py update --config ~/.vault-update/config.json \
       --files examples/demo-source.md --dry-run
   ```

4. Apply the update, or process the inbox:

   ```bash
   python scripts/vault_update.py update --config ~/.vault-update/config.json --files examples/demo-source.md
   python scripts/vault_update.py update --config ~/.vault-update/config.json --inbox
   ```

5. Generate / switch graph presets (dry-run first and check `status` and filter queries):

   ```bash
   python scripts/vault_update.py graph --config ~/.vault-update/config.json --mode weak --dry-run
   python scripts/vault_update.py graph --config ~/.vault-update/config.json --mode weak
   ```

   - When a write gate is not met, nothing is written and the result is `status: "fallback"` with manual steps (exit code 0).
   - Weak mode expects nodes generated by `update` under `knowledge/<nodes_subdir>`; when no node qualifies, it falls back with `weak_empty`.

6. Roll back when needed (both `update` and `graph` run ids work):

   ```bash
   python scripts/vault_update.py rollback --config ~/.vault-update/config.json --run-id <RUN_ID>
   ```

## CLI summary

| Command | Purpose |
|---|---|
| `bootstrap` | Sample the vault read-only and write `profile.json` and `config.suggested.json` into the state dir |
| `update --files <md>...` | Process explicitly given source files |
| `update --inbox` | Process every `*.md` in the configured inbox directory |
| `update ... --dry-run` | Produce only the plan and report; no writes, no file moves |
| `update ... --today YYYY-MM-DD` | Fixed run date (reproduction / testing) |
| `update ... --accept-manual-edits` | After user confirmation, allow overwriting hand-edited managed areas from the source |
| `update ... --abort-on-conflict` | Write nothing for the whole batch when any conflict exists |
| `graph [--mode strong\|weak]` | Generate/update graph bookmark presets (strong/weak + per-category graphs) |
| `graph --dry-run` | Print presets, filter queries and compatibility result without writing `.obsidian` |
| `graph --force-manual` | Write nothing; print the manual steps and filter queries for saving bookmarks |
| `doctor` | Read-only check of platform, Obsidian version and running state, Bookmarks enabled, config structure, managed node count, current mode |
| `rollback --run-id <id>` | Restore/delete a run's changes from its manifest (`update` and `graph`) |
| Common | `--config <path>`, `--json` |

**`graph` mode priority**: `--mode` > `graph.mode` in `state.json` > config `graph.mode` > `strong`. In conversation, the user only needs to say "switch to weak graph / graphs per category / strong link mode"; when unspecified, the last mode is reused.

**`graph` statuses** (`status` field): `applied` (written), `unchanged` (matches existing bookmarks, nothing written), `dry-run`, `fallback` (write gate not met, with `reason` and manual steps).

**Exit codes**: `0` success (including idempotent noop and `graph` fallback); `1` config/runtime error (including unexpected changes found by the snapshot check); `2` argument usage error; `3` constraint conflicts exist (conflicting sources not written) or rollback refused (`ROLLBACK_BLOCKED`).

**Output locations**: nodes `<vault>/<knowledge_dir>/<nodes_subdir>/<id>.md`; index `<vault>/<knowledge_dir>/<index_file>`; graph bookmarks `<vault>/.obsidian/bookmarks.json` (only when the `graph` gates pass); reports/manifests/backups/state all under `<state_dir>` (default `~/.vault-update/state`, must be outside the vault); inbox sources move to `processed/<date>/` or `conflicts/<date>/`.

## v2 graph capabilities and boundaries

| Capability | How it is implemented | Evidence |
|---|---|---|
| Per-category independent graphs | One `type: "graph"` bookmark per category; `options` inherit `.obsidian/graph.json` with `search` set to `path:"..." OR ...` (only that category's managed nodes) | Opening a graph bookmark runs `setOptions(options)`; the core graph engine filters by `path:` in `search` |
| Strong mode | `search: ""`, reusing the Obsidian native full graph | Same as above; a bookmark is a graph preset, clicking it switches the current graph |
| Weak mode | Keep only managed nodes that are not archived, not low confidence, and linked to at least one other managed node; sort by degree descending and keep the top `weak.max_nodes` (default 200); `search` is the OR list of those node paths | Node data and graph physics are untouched; only the graph input set is narrowed |

**Explicit limitations (no unstable substitutes)**:

- Obsidian core has only **one graph engine view**; "opening one independent graph per category side by side in multiple panes" requires a third-party multi-graph plugin (such as Graphs Plus), which this skill **does not depend on or introduce**. This implementation is "preset switching": clicking different bookmarks switches the current graph options; it cannot show several graphs on screen at once.
- Writing `bookmarks.json` writes a core config file: it happens only when every write gate passes and Obsidian is not running; otherwise it degrades to manual steps. Writes while Obsidian runs may be overwritten by its in-memory state, so that is not the default.
- Category graphs use the managed nodes' grouping rule (`category_field`, multi-value allowed) and include archived/low-confidence nodes (weak/strong only affect the main graph); categories below `category_min_nodes` (default 2) are skipped and listed.
- Only `path:` filter syntax is used (supported since early versions); newer syntax such as `[property:value]` is avoided to reduce version risk.
- Clicking a bookmark **replaces** the current graph options (core behavior); it does not open a new pane.

For detailed evidence and algorithms see [references/graph-v2.md](references/graph-v2.md); for the support matrix and fallback codes see [references/compatibility.md](references/compatibility.md).

## Idempotence and safety guarantees

- Running the same source again leaves nodes and the index byte-identical and marks the report as unchanged; links are deduplicated by target.
- Content outside managed frontmatter fields, the managed body block and the managed links block, plus unmanaged fields, stays as is; handwritten areas are never rewritten.
- Frozen zones (such as auto-generated index/usage directories) are refused by default; if `knowledge_dir` falls inside a frozen zone, config validation fails immediately.
- If a managed area was edited by hand -> `MANUAL_EDIT` conflict, overwrite refused; rollback also refuses when files were modified again.
- Every apply snapshots whole-vault file hashes before and after writing and verifies "actual changes are a subset of planned changes"; unexpected changes go into the manifest's `unexpected_changes` (`.obsidian/workspace*.json` counts as editor noise, not a violation).
- `graph` idempotence: when the merged bookmark object equals the existing one, nothing is written and no manifest is produced; other bookmarks and unmanaged group entries are never touched.

## Privacy and publication notes

- The repository contains **no** real vault paths, user names, personal data, credentials or internal links; every example uses placeholders such as `/path/to/your/vault`, `demo-*`, `area-a/area-b`.
- The local config (`~/.vault-update/config.json`) and state directory (`~/.vault-update/state/`) live outside the repository; `.gitignore` excludes `config/config.json`, `.vault-update/` and `state/` in case they ever end up next to the sources.
- Before publishing, run a self-check from the repository root:

  ```bash
  grep -rnE "Users[\\/]|/home/|api[_-]?key|credential|PRIVATE KEY" \
       --exclude-dir=.git --exclude=LICENSE . || true
  ```

  (On PowerShell: `Select-String -Path (Get-ChildItem -Recurse -File).FullName -Pattern 'Users[\\/]|/home/|credential'`.)
- Reports and manifests are runtime artifacts and may contain local paths (manifest) or vault-relative paths (report); **do not** commit them to a public repository.

## Tests

```bash
python -m unittest discover -s tests -v
```

The tests build mini vaults in the system temp directory (with frozen zones, existing notes, an inbox and `.obsidian` config), 28 tests in total:

- `test_vault_update.py` (15): v1 core - first creation, idempotence, source changes preserving handwritten areas, manual-edit conflicts, enum/dangling-link/stem conflicts, rollback, inbox archiving and more.
- `test_graph_v2.py` (13): weak/strong mode switching and filter stats, category graphs and skipped categories, bookmark merging that preserves foreign bookmarks, idempotent no-write, fallback when Obsidian runs or config/version is incompatible, `--dry-run`/`--force-manual`/`write_disabled`, `weak_empty`, graph rollback and `ROLLBACK_BLOCKED`, mode priority, legacy config compatibility, CLI JSON, platform probe helpers.

## License

MIT, see [LICENSE](LICENSE). You may change the license and author information; the repository presets no personal author identity.
