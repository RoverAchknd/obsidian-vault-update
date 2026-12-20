# Compatibility and fallback (v2)

The incremental update core (`update` / `rollback` / `bootstrap`) is plain text plus the standard library and is independent of the Obsidian version; the v2 graph presets need to read and write Obsidian config, so they have their own compatibility gates.

## 1. Support matrix

| Dimension | Supported / verified | Handling |
|---|---|---|
| Operating systems | Windows (10/11, tested with Python 3.13+), macOS, Linux | `compat.py` uses only `pathlib`, `os.replace`, `tempfile`, `platform` and similar standard-library modules; path separators are normalized to POSIX relative paths in filter queries; `~` expands via `Path.home()` |
| Other operating systems | No auto-write of config | `status=fallback`, `reason=platform_unsupported`, manual steps printed |
| Python | 3.9+ (standard library only) | No third-party packages; no platform-specific shell syntax |
| Obsidian | Core Bookmarks graph bookmarks: **1.2.0 <= version < 2.0**; verified on **1.13.7 (Windows)** | `<1.2` reports `obsidian_version_unsupported`; `>=2.0` reports `obsidian_version_untested`; newer 1.x versions continue after config structure validation with a note |
| Legacy core-plugins format | Both the pre-1.4 array format `["graph","bookmarks"]` and the newer object format `{"bookmarks": true}` are supported | Parse failure / missing key -> fallback |
| Obsidian mobile | Does not run this script | `bookmarks.json` written on desktop syncs through iCloud / Obsidian Sync and can be tapped on phones; avoid editing config on several devices at once |

> Version detection is only a secondary gate; **the final decision is the `.obsidian` config structure inside the vault** (see section 3), so "new version installed but config broken" and "install location unknown but config readable" are not misjudged.

## 2. Runtime probes (read-only)

Probes provided by `compat.py`:

| Function | Behavior | Failure return |
|---|---|---|
| `platform_info()` | `sys.platform` -> `windows/macos/linux/other`, plus Python version | Never raises |
| `obsidian_version_info()` | Windows: read `DisplayVersion` of the uninstall registry entry whose `DisplayName` contains Obsidian (HKCU/HKLM, 64/32-bit views); macOS: `CFBundleShortVersionString` from `/Applications/Obsidian.app/Contents/Info.plist` or `~/Applications/...`; Linux: only the `OBSIDIAN_VERSION` environment variable (no GUI launch, no `--version` call) | `version=None, source=...`, never guesses a version |
| `is_obsidian_running()` | Windows: `tasklist /FI "IMAGENAME eq Obsidian.exe" /NH`; macOS: `pgrep -x Obsidian`; Linux: `pgrep -x obsidian` (then `Obsidian`) | `None` (cannot tell) |
| `check_bookmarks_support(vault)` | Checks the `.obsidian` directory, bookmarks enabled in `core-plugins.json`, parsable `graph.json`, recognized `bookmarks.json` structure (or absent so it can be created), version gate | Returns `ok=False` with `reason/message` |

**Conservative rule**: `is_obsidian_running()` returning `None` is treated the same as `True` (both mean: do not write config).

## 3. Config structure gates (all must pass before writing `.obsidian/bookmarks.json`)

1. Platform is Windows / macOS / Linux;
2. `graph.write_bookmarks = true` and `--force-manual` was not passed;
3. `.obsidian/core-plugins.json` is readable and bookmarks enablement can be decided (object form `"bookmarks": true` or array form containing `"bookmarks"`);
4. `.obsidian/graph.json` parses as a JSON object (used as the base for bookmark `options`); missing or corrupt -> fallback;
5. `.obsidian/bookmarks.json` either does not exist (can be created) or is `{"items":[...]}` with arrays at top level and in groups and object entries; otherwise it is an unknown structure and overwriting is refused;
6. When the Obsidian version is detectable: `>=1.2.0` and major `<2`; when not detectable, decide from the structures in items 3-5;
7. When `graph.require_obsidian_closed = true`, `is_obsidian_running()` must return exactly `False`;
8. Weak mode (`--mode weak`) needs at least one qualifying candidate node, otherwise fallback with `weak_empty`.

## 4. Fallback reason codes (all yield `status=fallback`, exit code 0, no file written, no state change)

| reason | Trigger | User action |
|---|---|---|
| `platform_unsupported` | System outside Windows/macOS/Linux | Save the bookmarks manually in the Obsidian UI following `manual.steps` |
| `force_manual` | `--force-manual` passed | Same as above; filter queries are provided |
| `write_disabled` | Config `graph.write_bookmarks=false` | Same as above |
| `no_obsidian_config` | No `.obsidian` directory under the vault | Check `vault_path`, or open the vault in Obsidian first |
| `core_plugins_missing` | `.obsidian/core-plugins.json` missing | Open the vault in Obsidian to generate config, or save bookmarks manually |
| `core_plugins_invalid` | `core-plugins.json` corrupt / unrecognized structure | No auto-write until the config is repaired; manual steps |
| `bookmarks_disabled` | Core plugin Bookmarks not enabled | Settings -> Core plugins -> enable Bookmarks and rerun, or use manual steps |
| `graph_config_missing` | `.obsidian/graph.json` missing or unparsable | Open the graph view once to let Obsidian generate it, then rerun, or use manual steps |
| `bookmarks_schema_unsupported` | `bookmarks.json` has an unrecognized structure | Do not overwrite; back up and inspect the bookmarks file, or save manually |
| `obsidian_version_unsupported` | Detected version `<1.2.0` | Upgrade Obsidian or filter manually with the query (old versions may lack Bookmarks) |
| `obsidian_version_untested` | Detected major `>=2` | No auto-write; wait for verification of the new structure or use manual steps |
| `obsidian_running_or_unknown` | Obsidian is running or its process state cannot be confirmed | Close Obsidian (including tray/background processes) and rerun `graph`, or save bookmarks via the manual steps |
| `weak_empty` | No weak-mode candidate nodes | Add managed links / adjust `graph.weak` thresholds, or switch to `--mode strong` |
| `config_write_failed` | `OSError` while writing `bookmarks.json` (permissions/read-only/locked); previous state was restored | Check file permissions/locks and rerun, or use manual steps |

A fallback result contains: `reason`, `message`, weak `stats`, `categories`, `presets` (each preset's `title/kind/search/params`), `manual` (`group_title`, 4 `steps`, `presets` with full filter queries) and `compat` (structure gate details). `graph --json` provides the full filter queries.

## 5. Cross-platform files and sync notes

- **Text conventions**: input may carry a UTF-8 BOM; output is UTF-8 without BOM, LF line endings, 2-space indentation; `.obsidian/bookmarks.json` is replaced atomically with a same-directory temp file + `os.replace`; on Windows a locked file raises `PermissionError` and falls back as `config_write_failed`.
- **Paths with spaces or non-ASCII characters**: filter queries wrap `path:"..."` in double quotes with backslashes and double quotes escaped; comparisons and sorting use POSIX relative paths.
- **iCloud / Obsidian Sync**:
  - `.obsidian/bookmarks.json` is synced config; close local Obsidian before writing and make sure no other device or sync client is writing the file; wait for iCloud sync to finish before testing on a phone.
  - If a sync overwrite changes the hash, `rollback --run-id` reports `ROLLBACK_BLOCKED` and refuses to restore (protecting the new state); inspect and restore by hand.
  - An auto-write failure never blocks the `update` core; a vault whose iCloud sync is incomplete may sample incompletely, just retry.
- **Windows path length**: state/backup paths can get long; keep `state_dir` (default `%USERPROFILE%\.vault-update\state`) and the vault path shorter than 240 characters.

## 6. Upgrade and rollback strategy

- **Rolling back the skill itself**: before upgrading, archive the installed skill directory (for example `~/.agent/skills/obsidian-vault-update/`) and `~/.vault-update/config.json` into a backup zip. To return to v1: close Obsidian, unzip the backup over those two paths and rerun the v1 tests; the extra `state.graph` field written by v2 is ignored by v1, so no cleanup is needed.
- **Rolling back a single run**:
  - `update` runs: use `rollback --run-id` with their manifest, same rules as v1 (hash mismatch refuses restore).
  - `graph` runs: manifest `kind:"graph"`; after verifying that the current `.obsidian/bookmarks.json` hash equals `after_sha256`, the old bookmarks file and old `state.graph` are restored; if the bookmarks file did not exist, the newly created file is deleted. If it was changed again, the whole rollback is refused (exit code 3).
- **Safe degradation**: any unmet compatibility condition only prints manual steps and modifies neither `.obsidian/*`, `state.json` nor manifests, so no half-applied state is left behind.
