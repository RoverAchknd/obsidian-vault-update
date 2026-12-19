# obsidian-vault-update

一个面向 Obsidian Vault 的**增量知识图谱更新 Skill**：读取用户提供或投放到 inbox 的 Markdown 文件，按 Vault 既有约束与结构创建/更新节点、合并受管属性、去重维护关联链接，并输出可审计的变更报告。重复执行幂等；约束冲突时停止写入并提示用户。

- **纯标准库**：Python 3.9+，零第三方依赖。
- **冻结区只读**：自动识别生成区（`维护: …自动生成` 标记 / 配置路径 / 目录占比），绝不写入。
- **不覆盖无关内容**：只维护受管 frontmatter 字段、受管正文/链接区块与独立索引；落盘前后全库哈希差分证明。
- **可回滚**：每次 apply 生成 manifest 与备份，`rollback` 校验哈希后恢复。
- **零敏感信息**：仓库只含占位示例；真实 Vault 路径、inbox、状态目录只存在于本机配置（已 `.gitignore`）。

完整使用说明见 [SKILL.md](SKILL.md)；约束、冲突代码、配置字段见 `references/`。

## 仓库结构

```
.
├── SKILL.md                     Skill 入口（触发、输入、流程、输出、汇报）
├── README.md
├── LICENSE                      MIT
├── .gitignore
├── config/
│   └── config.example.json      占位配置模板（复制到本机后修改）
├── scripts/
│   ├── vault_update.py          CLI：bootstrap / update / rollback
│   └── vlib/                    解析、采样、计划、落地、报告模块
├── references/
│   ├── constraints.md           约束、冻结区、节点/索引版式
│   ├── conflicts.md             冲突代码与处置
│   ├── config.md                配置逐字段说明
│   └── integration.md           与其他 Vault 工具的边界
├── examples/                    占位示例（demo-vault / demo-source）
│   └── demo-vault/…
└── tests/
    └── test_vault_update.py     unittest 用例（临时目录中运行）
```

## 安装

把本目录复制到你的 Agent 的 skills 目录（例如 `~/.workbuddy/skills/obsidian-vault-update/`），或直接在本目录下运行脚本。

```bash
# 在仓库根目录验证（零额外依赖）
python -m unittest discover -s tests -v
```

## 快速开始

1. 准备配置（**不入库**）：

   ```bash
   mkdir -p ~/.vault-update
   cp config/config.example.json ~/.vault-update/config.json
   # 编辑 ~/.vault-update/config.json：填 vault_path、knowledge_dir、冻结区、字段映射、inbox_dir
   ```

2. 只读采样，确认冻结区与字段被正确识别：

   ```bash
   python scripts/vault_update.py bootstrap --config ~/.vault-update/config.json
   ```

3. 预演一份源文件（不写 Vault）：

   ```bash
   python scripts/vault_update.py update --config ~/.vault-update/config.json \
       --files examples/demo-source.md --dry-run
   ```

4. 正式更新；或处理投放目录：

   ```bash
   python scripts/vault_update.py update --config ~/.vault-update/config.json --files examples/demo-source.md
   python scripts/vault_update.py update --config ~/.vault-update/config.json --inbox
   ```

5. 必要时回滚：

   ```bash
   python scripts/vault_update.py rollback --config ~/.vault-update/config.json --run-id <RUN_ID>
   ```

## CLI 摘要

| 命令 | 作用 |
|---|---|
| `bootstrap` | 只读采样 Vault，写 `profile.json` 与 `config.suggested.json` 到 state 目录 |
| `update --files <md>...` | 处理显式提供的源文件 |
| `update --inbox` | 处理配置的 inbox 目录下 `*.md` |
| `update ... --dry-run` | 只生成计划与报告，不写入、不移动文件 |
| `update ... --today YYYY-MM-DD` | 固定运行日期（复现/测试） |
| `update ... --accept-manual-edits` | 用户确认后，允许覆盖被手改过的受管区（以源为准） |
| `update ... --abort-on-conflict` | 任一冲突时整批不写入 |
| `rollback --run-id <id>` | 按 manifest 恢复/删除本次改动 |
| 通用 | `--config <path>`、`--json` |

**退出码**：`0` 成功（含幂等 noop）；`1` 配置/运行错误；`2` 参数用法错误；`3` 存在约束冲突（有冲突的源未写入）。

**输出位置**：节点 `<vault>/<knowledge_dir>/<nodes_subdir>/<id>.md`；索引 `<vault>/<knowledge_dir>/<index_file>`；报告/清单/备份/状态均在 `<state_dir>`（默认 `~/.vault-update/state`，必须在 Vault 外）；inbox 源处理后移入 `processed/<日期>/` 或 `conflicts/<日期>/`。

## 幂等与安全保证

- 同一源重复运行：节点与索引字节不变，报告显示「未变」；链接按 target 去重。
- 受管 frontmatter 字段、受管正文区块、受管链接区块之外的内容与未受管字段保持原样；手写区不会被重写。
- 冻结区（如自动生成的索引/使用记录目录）默认拒写；`knowledge_dir` 落在冻结区会在配置校验阶段直接失败。
- 受管区被手工改过 → `MANUAL_EDIT` 冲突并拒绝覆盖；回滚时若文件已被再次修改也拒绝回滚。
- 每次 apply 前后对 Vault 做全文件哈希快照，验证「实际变化 ⊆ 计划变化」，计划外变化会写入 manifest 的 `unexpected_changes`（`.obsidian/workspace*.json` 被视为编辑器噪音，不计违规）。

## 隐私与发布注意

- 仓库内**不含**真实 Vault 路径、用户名、个人数据、令牌、内部链接；示例全部使用 `/path/to/your/vault`、`demo-*`、`area-a/area-b` 等占位值。
- 本机配置（`~/.vault-update/config.json`）与状态目录（`~/.vault-update/state/`）位于仓库之外，`.gitignore` 已忽略可能被误放进仓库的 `config/config.json`、`.vault-update/`、`state/`。
- 上传 GitHub 前可跑一次自查（在仓库根目录）：

  ```bash
  grep -rnE "Users[\\/]|/home/|token|secret|password|@[A-Za-z0-9.-]+\.[A-Za-z]{2,}" \
       --exclude-dir=.git --exclude=LICENSE . || true
  ```

  （在 PowerShell 可用 `Select-String -Path (Get-ChildItem -Recurse -File).FullName -Pattern 'Users[\\/]|/home/|token|secret'`。）
- 报告与 manifest 是运行时产物，可能含本机路径（manifest）与 Vault 相对路径（报告），**不要**提交到公开仓库。

## 测试

```bash
python -m unittest discover -s tests -v
```

测试在系统临时目录构造迷你 Vault（含冻结区、既有笔记、inbox），覆盖：首次创建、重复运行幂等、源变更更新且保留手写区、受管区手改冲突、枚举/悬空链接/stem 冲突、回滚、inbox 归档与冲突归档。

## 许可证

MIT，见 [LICENSE](LICENSE)。可自行更改许可证与作者信息；仓库内不预设作者个人身份。
