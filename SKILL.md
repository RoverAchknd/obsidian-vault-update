---
name: obsidian-vault-update
description: 当用户提供、上传或投放 Markdown 文件，并要求增量更新 Obsidian Vault 的知识图谱时使用：读取源文件，依据 Vault 既有约束与结构创建或更新节点、合并受管属性、去重维护关联链接，保护冻结区（自动生成区）与手写区，输出变更报告；重复执行幂等，约束冲突时停止写入并提示用户。触发场景：更新 vault、更新知识图谱、把这篇 md 入库、处理投放区、/obsidian-vault-update。
agent_created: true
---

# Obsidian Vault 增量图谱更新

把一份或多份 Markdown 源文件增量写入 Obsidian Vault 的受管知识区（默认 `knowledge/nodes/`），同时维护节点属性、关联链接与索引，并产出可审计的变更报告。核心约束：**冻结区只读、受管区块之外不覆盖、重复执行幂等、约束冲突不静默覆盖**。

## 何时使用

- 用户给出一个或多个 `.md` 文件路径/附件，要求「更新进 Vault / 入库 / 更新知识图谱 / 建立关联」。
- 用户把 `.md` 投放到配置的 `inbox` 目录，要求「处理投放区」。
- 用户要求重新处理同一批文件以同步其最新内容。
- 用户要求查看某次更新的变更报告或回滚某次更新。

**不适用**（改用其他机制，不要硬套本 Skill）：

| 诉求 | 应使用 |
|---|---|
| 从零批量生成整套索引仓库 | `obsidian-vault-index` |
| 单篇笔记零侵入融入既有手写区、不维护索引 | `obsidian-note-integrate` |
| 修改自动生成区（`工具/` 等冻结目录）的内容 | 改生成器配置后重跑对应生成器 |
| 只想润色/改写一篇笔记，不涉及图谱 | 直接编辑该文件 |

## 触发方式

1. **显式提供文件**：用户给出路径、引用附件或直接粘贴保存成文件后说「更新 vault / 入库」。
2. **投放目录**：用户把 `.md` 放进配置的 `inbox_dir`（例如 `<vault>/vault-update-inbox/`），再说「处理投放区 / 处理 inbox」。
3. **显式调用**：用户输入 `/obsidian-vault-update` 或提到「vault-update」。

WorkBuddy 当前**没有系统级文件监听钩子**，所以「投放到目录后自动执行」必须由会话内触发（用户发话）或本机另行配置 automation 定时调用；不要向用户声称会自动后台监听。

## 输入要求

- **格式**：UTF-8（允许 BOM）的 `.md`；其余编码（GBK 等）会报 `SOURCE_ENCODING`。
- **大小**：单文件 ≤ `max_source_bytes`（默认 1,048,576 字节）。
- **必填字段**（名称由配置的 `managed_fields` 决定，默认示例为 `id` / `title` / `type` / `domains` / `status`）：
  - `id` 可省略，由文件名规范化为 ASCII kebab-case slug；若显式提供则必须满足 `^[a-z0-9]+(-[a-z0-9]+)*$` 且 ≤80 字符。
  - `title` 可来自 frontmatter 或正文第一个 H1；都没有则不通过。
  - 枚举字段必须在配置的 `values` 内；列表字段每一项必须在 `vocabulary` 内。
- **关联**：frontmatter `links`（可配置 `link_field`）为列表，每项可写 `"[[target]]"`、`"[[target|label]]"` 或 `"target"`；`target` 必须是 Vault 内已存在的笔记 stem，或同一批要创建的节点 id，否则默认报 `DANGLING_LINK`。
- **正文**：不得包含 `<!-- vault-update:` 受管标记（报 `MANAGED_MARKER_IN_SOURCE`）。
- **不可作为源**：非 `.md`、符号链接指向 Vault 外、超过大小上限、空文件。

## 前置：配置

跨平台默认配置路径：`~/.vault-update/config.json`（可用 `--config <path>` 或环境变量 `VAULT_UPDATE_CONFIG` 覆盖）。仓库的 `config/config.example.json` 是占位模板；配置包含真实路径，**不随仓库分发**。

首次使用且没有配置时：

1. 复制 `config/config.example.json` 到 `~/.vault-update/config.json`；
2. 把 `vault_path` 改为目标 Vault 的绝对路径；按 Vault 实际结构设置 `knowledge_dir`、`frozen_paths`、`frozen_markers`、`id_field`、`title_field`、`managed_fields`、`link_field`、`inbox_dir`；
3. 先跑 `python scripts/vault_update.py bootstrap --config <path>` 只读采样，核对 `frozen_dirs` / `frozen_files` / `frontmatter_keys` 是否符合预期。

配置字段语义、校验规则、冻结区识别与冲突代码见 `references/constraints.md`。

## 处理流程

在 Skill 目录下执行（`scripts/` 与 `SKILL.md` 同级）：

```bash
# 0）只读采样（首次或 Vault 结构变化后）
python scripts/vault_update.py bootstrap --config <CONFIG>

# 1）预演：不写 Vault，只看将发生什么
python scripts/vault_update.py update --config <CONFIG> --files <a.md> <b.md> --dry-run

# 2）正式更新（源文件在 inbox 时用 --inbox）
python scripts/vault_update.py update --config <CONFIG> --files <a.md>
python scripts/vault_update.py update --config <CONFIG> --inbox

# 3）回滚某次 apply
python scripts/vault_update.py rollback --config <CONFIG> --run-id <RUN_ID>
```

脚本内部顺序（不要绕过脚本手工改受管文件）：

1. 读配置并校验路径安全（`knowledge_dir` 不得落在冻结区；`state_dir` 不得位于 Vault 内）。
2. 采样 Vault：md 清单、stem 索引、frontmatter 字段、冻结区（`frozen_paths` + `维护` 字段标记 + 目录级占比）。
3. 加载源文件并规范化：BOM/行尾、拆 frontmatter 与正文、推导 `id`/`title`、提取 `links`。
4. 校验约束（字段类型、枚举、词表、必填、slug 合法性、stem 冲突、冻结目标、悬空链接、同批重复 id）。任何硬冲突 → 该源**整体不写**。
5. 与既有节点合并：受管属性以源为准；检测受管区是否被手工改过（哈希）；更新正文与链接时只替换受管区块。
6. 生成计划（节点：create / update / noop；索引：重建或跳过）。
7. 落盘前快照全库哈希 → 写入（UTF-8 无 BOM、LF、原子替换）→ 落盘后再快照，验证「实际变化 ⊆ 计划变化」。
8. 写 manifest 与状态（库外 `state_dir`），写 Markdown 报告到 `<state_dir>/reports/<run_id>.md`；inbox 源文件移入 `processed/`（成功）或 `conflicts/`（失败）。
9. 向用户汇报（见下）。

## 幂等与「不覆盖无关内容」

- **幂等**：同一源重复运行且未变化 → 节点与索引字节不变（`noop`），报告标为「未变」，不会追加重复节点/链接/区块。链接按 `target` 去重，同一目标的多个别名只保留首个。
- **受管边界**：节点文件里只有这些区域归脚本维护——受管 frontmatter 字段、`<!-- vault-update:content:begin … -->…<!-- vault-update:content:end -->`、`<!-- vault-update:links:begin -->…<!-- vault-update:links:end -->`、以及 `_index.md` 整文件。**区块外正文、未受管字段、其他笔记一个字节都不改**。
- **冻结区**：`工具/`、`技能使用/` 等生成区只读；脚本不会写入、不会移动、不会删除它们。
- **手工修改检测**：若受管区块或受管属性在 Vault 内被手动改过，下次更新会报 `MANUAL_EDIT` 并**拒绝覆盖**；需用户合并后重跑，或用户明确同意后用 `--accept-manual-edits`。
- **回滚**：每次 apply 生成 manifest 与备份；`rollback --run-id` 校验「当前文件仍等于上次写入版本」后恢复，已被再次修改的文件拒绝回滚。

## 约束冲突时怎么提示用户

脚本遇到冲突时：不写入有冲突的源（其余无冲突源仍可处理，除非传 `--abort-on-conflict`），**退出码 3**，并在报告中列出 `code / source / message / hint`。此时：

1. 原样列出每个冲突的 `source`、`code`、`message`（不要自行改写或隐瞒）。
2. 给出对应处置建议（按 `references/conflicts.md` 的代码表）：通常是「修改源文件字段/枚举/链接」「改标识避免 stem 冲突」「人工合并受管区手改后重跑」「确认后扩展配置词表」。
3. **不得**自动 `--accept-manual-edits`、不得自动修改配置词表、不得手工改冻结区、不得改脚本绕过校验。需用户明确同意后才能使用 `--accept-manual-edits`。
4. 若用户多次投放同一份仍冲突的源：提醒其从 `conflicts/` 取回修改后重新投放。

## 输出位置

| 产物 | 位置（相对配置） |
|---|---|
| 节点笔记 | `<vault>/<knowledge_dir>/<nodes_subdir>/<id>.md` |
| 索引 | `<vault>/<knowledge_dir>/<index_file>` |
| 变更报告 | `<state_dir>/reports/<run_id>.md` |
| 运行 manifest | `<state_dir>/manifests/<run_id>.json` |
| 状态（幂等基线） | `<state_dir>/state.json` |
| 备份 | `<state_dir>/backups/<run_id>/…` |
| 采样画像 | `<state_dir>/profile.json` |
| 已处理源 | `<inbox>/<processed_subdir>/<YYYY-MM-DD>/` |
| 冲突源 | `<inbox>/<conflicts_subdir>/<YYYY-MM-DD>/` |

`state_dir` 默认 `~/.vault-update/state`，必须在 Vault 之外（否则校验失败），避免污染图谱。报告路径以相对 Vault 的路径呈现。

## 向用户汇报

执行完毕（或 `--dry-run`）后，用中文给用户一个简短摘要 + 关键项：

- 运行 ID、模式（正式/预演）、退出码；
- 新建 / 更新 / 未变 / 冲突 的数量；冲突先逐条列出；
- 每个新建/更新条目的 `id`、路径与字段/正文/链接变化摘要（取自报告）；
- 报告文件路径；
- 若有 inbox 源，说明其被移到 `processed/` 还是 `conflicts/`；
- 若 `--accept-manual-edits` 被使用，明确说明覆盖了哪处手工修改。

不要复述整份报告；除非用户要求，不要粘贴完整源文件或整篇节点。

## 参考文档

- `references/constraints.md` —— 配置字段、受管字段类型、冻结区规则、路径安全、节点/索引版式。
- `references/conflicts.md` —— 全部冲突代码、含义、默认策略与处置建议。
- `references/integration.md` —— 与 `obsidian-note-integrate` / `obsidian-vault-index` / `skill-usage-vault` 的边界；为什么生成区只读。
- `references/config.md` —— 一份完整配置示例与逐字段说明（占位值）。
- `README.md` —— 仓库说明、安装、测试、GitHub 发布注意。
