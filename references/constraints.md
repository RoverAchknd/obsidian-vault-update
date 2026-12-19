# 约束与版式（constraints）

本文件说明 `obsidian-vault-update` 读取哪些约束、写入哪些区域、如何判定幂等与安全。

## 1. 配置与路径安全

- 配置默认路径：`~/.vault-update/config.json`（`--config` 或 `VAULT_UPDATE_CONFIG` 可覆盖）。
- `vault_path` 必须是**已存在的绝对目录**（支持 `~` 与 `$VAR` 展开）。
- `knowledge_dir`、`nodes_subdir`、`index_file`、`processed_subdir`、`conflicts_subdir` 必须是**安全的相对路径**：不得为绝对路径、不得含 `..`、不得含盘符。
- `knowledge_dir` 不得等于 Vault 根，且不得与 `frozen_paths` 有前缀重叠（否则配置校验失败，退出码 1）。
- `state_dir` 必须在 Vault **之外**（位于 Vault 内会导致状态文件被 Obsidian 索引、并破坏「实际变化 ⊆ 计划变化」校验），否则配置校验失败。
- `index_file` 只能是文件名，不含目录分隔符。
- `id_field`、`title_field` 必须出现在 `managed_fields` 中；`index_columns` 只能引用 `managed_fields` 中的字段。

## 2. 冻结区（只读）识别

一个 `.md` 文件被判为冻结（不写入、不修改、不移动），当满足任一条件：

| 规则 | 说明 |
|---|---|
| 路径命中 `frozen_paths` | 精确匹配或以 `<path>/` 为前缀（相对 Vault 的 POSIX 路径） |
| `维护/maintenance` 字段含 `frozen_markers` 之一 | 大小写不敏感的包含匹配；字段名由 `maintenance_field` 指定 |
| 所在目录的「直接冻结文件占比」≥ `frozen_ratio` | 对每个目录单独统计（默认 ≥ 0.5） |
| 目标位于冻结路径内 | 节点目标路径若被判为冻结，报 `FROZEN_TARGET` 冲突 |

**排除规则**：

- `knowledge_dir` 整个子树不参与冻结判定——这是本工具自己的写入区（它自己的索引带 `auto-generated` 维护标记，不应被误判）。
- `inbox_dir`（若位于 Vault 内）不参与采样、stem 索引、冻结判定与全库快照。
- `ignore_dirs` 中的目录与所有以 `.` 开头的目录（`.obsidian` 除外，它会在快照校验中被单独证明未变）不参与采样。

## 3. 受管区域（唯一允许被改写的部分）

对任意节点文件，本工具**只**维护：

1. 受管 frontmatter 字段（`managed_fields` 列出的键）。
2. 受管正文区块：

   ```markdown
   <!-- vault-update:content:begin source-sha256=<64位十六进制> -->
   （源文件正文）
   <!-- vault-update:content:end -->
   ```

3. 受管链接区块：

   ```markdown
   <!-- vault-update:links:begin -->
   ## Links

   - [[target|Label]]
   <!-- vault-update:links:end -->
   ```

4. 索引文件 `<knowledge_dir>/<index_file>` 整文件由本工具生成。

**区块之外**：手写正文、未受管 frontmatter 字段、注释、其他笔记——不解析、不改写。新增区块时追加在文件末尾；已有区块只替换边界内的行。

## 4. 节点版式（首次创建）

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

<!-- vault-update:content:begin source-sha256=… -->
（源正文）
<!-- vault-update:content:end -->

<!-- vault-update:links:begin -->
## Links

- [[existing-note|Existing note]]
<!-- vault-update:links:end -->

<!-- handwritten area: content below this line is never modified by vault-update -->
```

- frontmatter 字段顺序 = `managed_fields` 顺序；列表写成块状 `- item`；字符串仅在必要时加引号。
- 更新时若 `title` 变化且正文首个 `# ` 等于旧标题，会同步替换该 H1；否则 H1 视为手写、保持不动。
- 链接去重规则：按 `target` 去重，保留首次出现的 label；顺序按源文件给出顺序。链接块每次从规范化结果渲染，值相同则**不写盘**。
- 空链接块渲染为 `## Links` + 空行（若第一条链接出现后即更新为列表）。更新时若源未提供 `links` 字段，则保留节点既有链接块不动。

## 5. 字段合并语义

- 受管字段以**源文件**为准：源提供非空值时写入；源未提供时保留节点既有值；节点与源都没有时用配置 `default`。
- 自动字段（`auto`）：
  - `id` —— 恒等于节点 id；
  - `today` / `today+N` —— 新建时写入；已有节点仅在本次确有变化（字段/正文/链接）时刷新为 `today` / `today+N`，无变化则保持原值（保证幂等）。
- 必填字段在合并后仍为空 → 冲突 `SCHEMA_MISSING_REQUIRED`。
- 枚举字段值不在 `values` → `SCHEMA_INVALID_VALUE`；列表字段任一项不在 `vocabulary` → `SCHEMA_INVALID_VALUE`；日期字段不是 `YYYY-MM-DD` → `SCHEMA_INVALID_VALUE`。

## 6. 幂等判定

- 节点「未变」= 合并后全部受管字段与既有相同，正文区块 inner 与源正文相同（或源未变），链接规范化结果与既有相同。
- 未变 → 不写文件、不改 mtime、不刷新日期，报告记 `noop`。
- 索引「未变」= 生成文本与既有索引字节相同 → 不写。
- 重复运行时不会新增第二个节点或重复链接；同一批重复 `id` 的第二个源直接报 `DUPLICATE_SOURCE_ID`。

## 7. 手工修改检测与回滚

- 每次 apply 在 `state.json` 记录：节点 `managed_sha256`（受管字段值 + 受管正文 + 受管链接的规范化哈希）、`after_sha256`（整文件哈希）、`source_sha256`。
- 下次更新前重算 `managed_sha256`：若与记录不一致，说明受管区或受管字段被手工改过 → `MANUAL_EDIT`，拒绝覆盖（用户确认后可加 `--accept-manual-edits`）。
- 仅修改区块外手写内容不会改变 `managed_sha256`，更新照常进行且手写内容保留。
- `rollback --run-id`：逐条校验当前文件哈希仍等于 manifest 的 `after_sha256`；通过则删除新建文件或从备份还原旧文件并恢复状态；不通过则拒绝该条并在输出中列出。

## 8. 快照校验

- apply 前后各对 Vault 做一次文件哈希快照（排除 `.git` 与 `ignore_dirs`，但保留 `.obsidian`）。
- `实际变化集合 - 计划写入集合` 必须为空（`unexpected_changes`）。
- `.obsidian/workspace.json` 与 `.obsidian/workspace-mobile.json` 的任何变化记为 `workspace_noise`（编辑器自身写入，不计违规）。
- `changed_files`、`unexpected_changes`、`workspace_noise` 写入 manifest，便于审计。

## 9. 文本与编码

- 读取：UTF-8（容忍 BOM）；换行统一为 LF 后再计算哈希与解析。
- 写入：UTF-8 无 BOM、行尾 LF、同目录临时文件 + `os.replace` 原子替换。
- 单文件读取上限 `max_source_bytes`（默认 1,048,576 字节）。

## 10. 状态目录布局

```
<state_dir>/
├── state.json            幂等与手改检测基线（nodes / index）
├── profile.json          最近一次 bootstrap 采样
├── config.suggested.json bootstrap 建议配置（占位）
├── manifests/<run_id>.json
├── reports/<run_id>.md
└── backups/<run_id>/<相对 Vault 路径>…
```
