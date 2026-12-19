# 冲突代码与处置（conflicts）

## 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 成功：全部源处理成功或幂等跳过（`noop`） |
| 1 | 配置错误或运行错误（配置文件缺失/非法、`knowledge_dir` 落在冻结区、`state_dir` 在 Vault 内、`index_links` 指向不存在的笔记等） |
| 2 | 命令行用法错误（argparse） |
| 3 | 存在约束冲突：有冲突的源**整体未写入**；无冲突源默认仍会处理（`--abort-on-conflict` 时整批不写） |

## 冲突代码

| 代码 | 触发条件 | 默认策略 | 处置建议 |
|---|---|---|---|
| `SOURCE_UNREADABLE` | 文件无法读取 | 阻止该源 | 检查路径权限 / 是否被占用 |
| `SOURCE_TOO_LARGE` | 超过 `max_source_bytes` | 阻止该源 | 拆分文件或调高配置上限 |
| `SOURCE_ENCODING` | 非合法 UTF-8 | 阻止该源 | 转存为 UTF-8 后重试 |
| `SOURCE_EMPTY` | 去除空白后为空 | 阻止该源 | 补内容后重试 |
| `MANAGED_MARKER_IN_SOURCE` | 正文含 `<!-- vault-update:` 标记 | 阻止该源 | 源应是纯内容，删除从节点复制来的受管标记 |
| `INVALID_ID` | 显式 `id` 不匹配 `^[a-z0-9]+(-[a-z0-9]+)*$` 或 >80 字符；未提供 `id` 且文件名无法规范化为 ASCII slug | 阻止该源 | 在 frontmatter 写合法 `id`，或改 ASCII 文件名 |
| `SCHEMA_MISSING_REQUIRED` | 必填字段（合并后）为空 | 阻止该源 | 在源 frontmatter 补齐字段或在配置里给 `default` |
| `SCHEMA_INVALID_VALUE` | 枚举值不在 `values`；列表项不在 `vocabulary`；日期非 `YYYY-MM-DD`；类型形状不符 | 阻止该源 | 改为受控值；确需扩展词表须用户确认后改配置，不要静默放宽 |
| `STEM_COLLISION` | 目标 `id` 与 Vault 内其他笔记的 stem 同名（Obsidian 短链要求全库 stem 唯一） | 阻止该源 | 换一个 `id`；不要改既有笔记文件名 |
| `DUPLICATE_SOURCE_ID` | 同一批中两个源声明了同一个 `id` | 阻止后出现的源 | 为其中一个改 `id` |
| `FROZEN_TARGET` | 目标路径落在冻结区 | 阻止该源 | 检查 `knowledge_dir` / `frozen_paths` 配置；不要写生成区 |
| `MANUAL_EDIT` | 已有节点的受管区块或受管字段在 Vault 内被手工修改（与 state 记录的 `managed_sha256` 不符） | 阻止该源，不覆盖 | 人工合并后再重跑；或在用户明确同意后使用 `--accept-manual-edits`（以源为准覆盖受管区） |
| `FIELD_VALUE_CONFLICT` | **首次纳管**（无 state 记录）的既有节点，源字段值与节点现有值不一致 | 阻止该源，不覆盖 | 人工确认以哪边为准；删除旧节点或统一字段值后重跑 |
| `CONTENT_CONFLICT` | **首次纳管**的既有节点已有受管正文区块，且内容与源正文不同 | 阻止该源，不覆盖 | 人工合并；确认后 `--accept-manual-edits` |
| `DANGLING_LINK` | 链接 `target` 既不是 Vault 现有 stem，也不是本批将创建的节点 id | 阻止该源（`link_policy.dangling = "conflict"`） | 修正目标名；可改为 `"drop"` 丢弃或 `"allow"` 放行（需用户确认） |
| `INVALID_LINK` | 链接 target 含 `[ ] \| #` 或换行等非法字符 | 阻止该源 | 只写目标名/别名，不要带标题锚点或表格转义 |
| `INVALID_LINK_SELF` | 链接指向自身 id（非冲突，作为 warning 丢弃） | 忽略并提示 | 无需处理 |
| `ROLLBACK_BLOCKED` | `rollback --run-id` 时某文件当前哈希不等于 manifest 的 `after_sha256`，或备份缺失/损坏（仅回滚场景） | 整次回滚不执行，不恢复任何文件 | 人工核对该文件后再决定是否手工恢复 |

## 链接策略（`link_policy.dangling`）

| 值 | 行为 |
|---|---|
| `"conflict"`（默认） | 未知目标 → 冲突，该源不写 |
| `"drop"` | 未知目标 → 丢弃该条链接并在报告 warning 中记录 |
| `"allow"` | 未知目标 → 保留（会在 Obsidian 中成为悬空链接/幽灵节点） |

## 人工确认后可用的开关

- `--accept-manual-edits`：仅针对 `MANUAL_EDIT` / `CONTENT_CONFLICT` / `FIELD_VALUE_CONFLICT`，以源为准重写受管区；区块外手写内容仍然保留。**必须经用户明确同意**，并在汇报中说明覆盖了哪些内容。
- `--abort-on-conflict`：任一冲突即整批不写入（默认是逐源隔离、其余源照常处理）。
- 修改配置词表/枚举：属于用户决策，不要由助手擅自扩大。

## 冲突输出格式

报告与 `--json` 输出中每个冲突为对象：

```json
{
  "source": "demo-source.md",
  "source_path": "/path/to/demo-source.md",
  "code": "SCHEMA_INVALID_VALUE",
  "message": "字段 status 的值 'bogus' 不在受控值内: draft, verified",
  "hint": "把该字段改为受控值，或经用户确认后扩展配置"
}
```

`source_path` 仅出现在本机报告 / JSON 中，不随仓库分发。
