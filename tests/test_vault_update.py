"""test_vault_update.py —— 在系统临时目录构造迷你 Vault 的黑盒 / 单元测试（零第三方依赖）。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vault_update.py"
TODAY = "2026-06-01"
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")


def base_config(vault: Path, state_dir: Path) -> dict:
    return {
        "schema_version": 1,
        "vault_path": str(vault),
        "knowledge_dir": "knowledge",
        "nodes_subdir": "nodes",
        "index_file": "_index.md",
        "inbox_dir": "vault-update-inbox",
        "processed_subdir": "processed",
        "conflicts_subdir": "conflicts",
        "index_links": [],
        "frozen_paths": ["generated"],
        "frozen_markers": ["auto-generated", "do not edit"],
        "frozen_ratio": 0.5,
        "ignore_dirs": [".obsidian", ".git", ".trash", "node_modules"],
        "maintenance_field": "maintenance",
        "id_field": "id",
        "title_field": "title",
        "link_field": "links",
        "link_policy": {"dangling": "conflict"},
        "managed_fields": [
            {"name": "id", "type": "string", "required": True, "auto": "id"},
            {"name": "title", "type": "string", "required": True},
            {"name": "type", "type": "enum", "required": True,
             "values": ["note", "pitfall", "principle", "idea"]},
            {"name": "domains", "type": "list", "required": True, "vocabulary": ["area-a", "area-b"]},
            {"name": "status", "type": "enum", "required": True,
             "values": ["draft", "verified", "needs-review", "archived"], "default": "draft"},
            {"name": "confidence", "type": "enum", "required": False,
             "values": ["high", "medium", "low"], "default": "medium"},
            {"name": "source", "type": "string", "required": False},
            {"name": "updated", "type": "date", "required": False, "auto": "today"},
            {"name": "review_after", "type": "date", "required": False, "auto": "today+90"},
        ],
        "index_columns": ["type", "status", "domains"],
        "links_heading": "Links",
        "entry_points_heading": "Entry points",
        "index_title": "Knowledge Index",
        "max_source_bytes": 1048576,
        "state_dir": str(state_dir),
    }


def source_text(id="demo-node", title="Demo node", type_="note", domains="[area-a]", status="draft",
                links=None, body="Body paragraph.", extra_fm="", h1=True) -> str:
    fm = f"---\nid: {id}\ntitle: {title}\ntype: {type_}\ndomains: {domains}\nstatus: {status}\n"
    if links is not None:
        fm += "links:\n" + "".join(f"  - {json.dumps(x, ensure_ascii=False)}\n" for x in links)
    fm += extra_fm + "---\n\n"
    return fm + (f"# {title}\n\n" if h1 else "") + body + "\n"


class VaultUpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault-update-test-")
        self.tmp = Path(self._tmp.name)
        self.vault = self.tmp / "vault"
        self.state_dir = self.tmp / "state"
        self.sources = self.tmp / "sources"
        (self.vault / "handwritten").mkdir(parents=True)
        (self.vault / "generated").mkdir(parents=True)
        (self.vault / ".obsidian").mkdir(parents=True)
        self.sources.mkdir(parents=True)
        # 手写区笔记（不被本工具修改）
        (self.vault / "handwritten" / "existing-note.md").write_text(
            "---\ntitle: Existing note\n---\n\n# Existing note\n\n手写内容保持原样。\n", encoding="utf-8")
        # 生成区笔记（自动识别为冻结区）
        (self.vault / "generated" / "gen-note.md").write_text(
            "---\ntitle: Gen note\nmaintenance: demo-generator (auto-generated)\n---\n\n# Gen note\n", encoding="utf-8")
        (self.vault / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8")
        self.cfg_path = self.tmp / "config.json"
        self.write_config(base_config(self.vault, self.state_dir))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def write_config(self, cfg: dict) -> None:
        self.cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_cfg(self) -> dict:
        return json.loads(self.cfg_path.read_text(encoding="utf-8"))

    def cli(self, *args: str, expect: int | None = None) -> tuple[int, str, str]:
        cp = subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--config", str(self.cfg_path), "--json"],
            capture_output=True, text=True, encoding="utf-8", env=ENV,
        )
        if expect is not None:
            self.assertEqual(cp.returncode, expect, f"exit={cp.returncode}\nstdout={cp.stdout}\nstderr={cp.stderr}")
        return cp.returncode, cp.stdout, cp.stderr

    def run_json(self, *args: str, expect: int | None = None) -> dict:
        code, out, err = self.cli(*args, expect=expect)
        try:
            return json.loads(out)
        except json.JSONDecodeError as exc:  # pragma: no cover
            self.fail(f"stdout 不是 JSON（exit={code}）: {out!r} stderr={err!r} ({exc})")

    def make_source(self, name: str, text: str) -> Path:
        p = self.sources / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def node(self, node_id: str) -> Path:
        return self.vault / "knowledge" / "nodes" / f"{node_id}.md"

    def index_file(self) -> Path:
        return self.vault / "knowledge" / "_index.md"

    def codes(self, res: dict) -> list[str]:
        return [c["code"] for c in res.get("conflicts") or []]

    def update(self, *src_paths: Path, extra: tuple[str, ...] = (), expect: int | None = None) -> dict:
        args = ["update", "--files", *[str(p) for p in src_paths], "--today", TODAY, *extra]
        return self.run_json(*args, expect=expect)

    # ------------------------------------------------------------ 用例

    def test_create_then_idempotent(self):
        src = self.make_source("demo.md", source_text(
            links=['[[existing-note|Existing note]]', 'existing-note']))
        res = self.update(src, expect=0)
        self.assertEqual(res["counts"]["create"], 1)
        node = self.node("demo-node")
        self.assertTrue(node.is_file())
        text = node.read_text(encoding="utf-8")
        # 受管标记与前置字段
        self.assertIn("<!-- vault-update:content:begin source-sha256=", text)
        self.assertIn("<!-- vault-update:links:begin -->", text)
        self.assertIn("updated: 2026-06-01", text)
        self.assertIn("review_after: 2026-08-30", text)
        self.assertIn("# Demo node", text)
        # 链接按 target 去重：两处 existing-note 只保留首个别名
        self.assertEqual(text.count("[[existing-note"), 1)
        self.assertIn("[[existing-note|Existing note]]", text)
        self.assertIn("<!-- handwritten area:", text)
        self.assertTrue(self.index_file().is_file())
        idx = self.index_file().read_text(encoding="utf-8")
        self.assertIn("| [[demo-node]] | Demo node | note | draft | area-a |", idx)
        # 报告 / manifest / state / 备份位置
        self.assertTrue(Path(res["report_path"]).is_file())
        self.assertTrue(Path(res["manifest_path"]).is_file())
        self.assertTrue((self.state_dir / "state.json").is_file())
        self.assertEqual(res["unexpected_changes"], [])
        # 源文件不在 inbox：不应被移动
        self.assertTrue(src.is_file())
        # 冻结区未被触碰
        self.assertIn("auto-generated", (self.vault / "generated" / "gen-note.md").read_text(encoding="utf-8"))

        before_node = node.read_bytes()
        before_idx = self.index_file().read_bytes()
        res2 = self.update(src, expect=0)
        self.assertEqual(res2["counts"], {"create": 0, "update": 0, "noop": 1, "blocked": 0})
        self.assertEqual(res2["changed_files"], [])
        self.assertEqual(node.read_bytes(), before_node)
        self.assertEqual(self.index_file().read_bytes(), before_idx)
        # 报告明确标记未变
        report = Path(res2["report_path"]).read_text(encoding="utf-8")
        self.assertIn("noop", report)

    def test_update_source_preserves_handwritten_area(self):
        src = self.make_source("demo.md", source_text(links=["existing-note"]))
        self.update(src, expect=0)
        node = self.node("demo-node")
        # 用户在受管区块外追加手写内容
        with node.open("a", encoding="utf-8") as fh:
            fh.write("\n## 我的手写笔记\n\n这段内容不应被覆盖。\n")
        node.write_text(node.read_text(encoding="utf-8"), encoding="utf-8")  # 规范换行
        res1 = self.update(src, expect=0)
        self.assertEqual(res1["counts"]["noop"], 1, "仅追加手写区不应触发更新")
        self.assertIn("这段内容不应被覆盖", node.read_text(encoding="utf-8"))

        # 修改源：标题、状态、正文；链接保持
        src.write_text(source_text(title="Demo node v2", status="verified", body="New body."), encoding="utf-8")
        res2 = self.update(src, expect=0)
        self.assertEqual(res2["counts"]["update"], 1)
        text = node.read_text(encoding="utf-8")
        self.assertIn("title: Demo node v2", text)
        self.assertIn("status: verified", text)
        self.assertIn("# Demo node v2", text)
        self.assertIn("New body.", text)
        self.assertNotIn("Body paragraph.", text)
        self.assertIn("这段内容不应被覆盖", text)
        # 源未提供 links → 保留既有链接块
        self.assertIn("[[existing-note]]", text)
        # 索引随标题更新
        self.assertIn("Demo node v2", self.index_file().read_text(encoding="utf-8"))
        # 变更明细
        changes = res2["actions"][0]["changes"]
        self.assertIn("title", changes["fields"])
        self.assertIn("body", changes)
        self.assertEqual(changes["fields"]["status"], {"from": "draft", "to": "verified"})

    def test_manual_edit_conflict_and_accept(self):
        src = self.make_source("demo.md", source_text())
        self.update(src, expect=0)
        node = self.node("demo-node")
        # 手工改受管字段
        text = node.read_text(encoding="utf-8").replace("status: draft", "status: needs-review")
        node.write_text(text, encoding="utf-8")
        res = self.update(src, expect=3)
        self.assertIn("MANUAL_EDIT", self.codes(res))
        self.assertEqual(res["counts"]["blocked"], 1)
        self.assertIn("status: needs-review", node.read_text(encoding="utf-8"), "冲突时不得覆盖手改")

        # 用户确认后以源为准
        res2 = self.update(src, extra=("--accept-manual-edits",), expect=0)
        self.assertEqual(res2["counts"]["update"], 1)
        self.assertTrue(res2["accept_manual_edits"])
        self.assertIn("status: draft", node.read_text(encoding="utf-8"))
        self.assertIn("accept-manual-edits", Path(res2["report_path"]).read_text(encoding="utf-8"))

    def test_manual_edit_inside_managed_content_block(self):
        src = self.make_source("demo.md", source_text())
        self.update(src, expect=0)
        node = self.node("demo-node")
        node.write_text(node.read_text(encoding="utf-8").replace("Body paragraph.", "手改正文"), encoding="utf-8")
        res = self.update(src, expect=3)
        self.assertIn("MANUAL_EDIT", self.codes(res))
        # 未改动受管区时，修改源正文可正常更新
        src.write_text(source_text(body="Body v2."), encoding="utf-8")
        res2 = self.update(src, extra=("--accept-manual-edits",), expect=0)
        self.assertIn("Body v2.", node.read_text(encoding="utf-8"))

    def test_schema_and_link_conflicts(self):
        # 枚举值非法
        p1 = self.make_source("bad-enum.md", source_text(id="bad-enum", status="bogus"))
        res = self.update(p1, expect=3)
        self.assertIn("SCHEMA_INVALID_VALUE", self.codes(res))
        self.assertFalse(self.node("bad-enum").exists())

        # 列表词表非法
        p2 = self.make_source("bad-domain.md", source_text(id="bad-domain", domains="[area-z]"))
        res = self.update(p2, expect=3)
        self.assertIn("SCHEMA_INVALID_VALUE", self.codes(res))

        # 必填缺失（无 default 的 type）
        p3 = self.make_source("missing.md",
                              "---\nid: missing-req\ntitle: Missing\ndomains: [area-a]\nstatus: draft\n---\n\n正文\n")
        res = self.update(p3, expect=3)
        self.assertIn("SCHEMA_MISSING_REQUIRED", self.codes(res))

        # 悬空链接
        p4 = self.make_source("dangling.md", source_text(id="dangling-node", links=["no-such-note"]))
        res = self.update(p4, expect=3)
        self.assertIn("DANGLING_LINK", self.codes(res))

        # 非法链接字符
        p5 = self.make_source("bad-link.md", source_text(id="bad-link", links=["existing-note#anchor"]))
        res = self.update(p5, expect=3)
        self.assertIn("INVALID_LINK", self.codes(res))

        # 非法 id
        p6 = self.make_source("bad-id.md", source_text(id="Bad ID!"))
        res = self.update(p6, expect=3)
        self.assertIn("INVALID_ID", self.codes(res))

        # 空文件
        p7 = self.make_source("empty.md", "   \n")
        res = self.update(p7, expect=3)
        self.assertIn("SOURCE_EMPTY", self.codes(res))

        # 非 md 与不存在
        tx = self.make_source("note.txt", "hello")
        res = self.update(tx, expect=3)
        self.assertIn("SOURCE_UNREADABLE", self.codes(res))
        res = self.update(self.sources / "ghost.md", expect=3)
        self.assertIn("SOURCE_UNREADABLE", self.codes(res))

        # 源正文含受管标记
        p8 = self.make_source("marker.md", source_text(id="marker-node", body="x\n<!-- vault-update:content:begin -->\n"))
        res = self.update(p8, expect=3)
        self.assertIn("MANAGED_MARKER_IN_SOURCE", self.codes(res))

        # 无冲突源在批量中仍可写入（默认逐源隔离）
        good = self.make_source("good.md", source_text(id="good-node"))
        res = self.update(p1, good, expect=3)
        self.assertEqual(res["counts"]["blocked"], 1)
        self.assertEqual(res["counts"]["create"], 1)
        self.assertTrue(self.node("good-node").is_file())

    def test_duplicate_id_and_stem_collision(self):
        a = self.make_source("dup-a.md", source_text(id="dup-node", title="Dup A"))
        b = self.make_source("dup-b.md", source_text(id="dup-node", title="Dup B"))
        res = self.update(a, b, expect=3)
        self.assertIn("DUPLICATE_SOURCE_ID", self.codes(res))
        self.assertEqual(res["counts"]["create"], 1)

        # 与手写区既有笔记同名（Obsidian 全库 stem 唯一）
        taken = self.vault / "handwritten" / "taken.md"
        taken.write_text("---\ntitle: Taken\n---\n\n手写原稿\n", encoding="utf-8")
        c = self.make_source("taken.md", source_text(id="taken"))
        res = self.update(c, expect=3)
        self.assertIn("STEM_COLLISION", self.codes(res))
        self.assertIn("手写原稿", taken.read_text(encoding="utf-8"))

    def test_batch_sibling_link_and_self_link(self):
        b = self.make_source("b.md", source_text(id="b-node", title="B node", links=["b-node"]))
        a = self.make_source("a.md", source_text(id="a-node", title="A node", links=["b-node"]))
        res = self.update(a, b, expect=0)
        self.assertEqual(res["counts"]["create"], 2)
        self.assertIn("[[b-node]]", self.node("a-node").read_text(encoding="utf-8"))
        # 自链被忽略并记录警告
        b_text = self.node("b-node").read_text(encoding="utf-8")
        self.assertNotIn("[[b-node]]", b_text)
        warns = [w for act in res["actions"] for w in (act.get("warnings") or [])]
        self.assertTrue(any("自身" in w for w in warns))

    def test_first_time_adoption_conflicts(self):
        node = self.node("adopted")
        node.parent.mkdir(parents=True, exist_ok=True)
        node.write_text(
            "---\nid: adopted\ntitle: Old title\ntype: note\ndomains:\n  - area-a\nstatus: draft\n---\n\n"
            "# Old title\n\n<!-- vault-update:content:begin -->\nold body\n<!-- vault-update:content:end -->\n",
            encoding="utf-8")
        src = self.make_source("adopted.md", source_text(id="adopted", title="New title", body="new body"))
        res = self.update(src, expect=3)
        self.assertIn("FIELD_VALUE_CONFLICT", self.codes(res))
        self.assertIn("CONTENT_CONFLICT", self.codes(res))
        self.assertIn("old body", node.read_text(encoding="utf-8"), "首次纳管冲突不得覆盖")

        # 内容一致时（无 state）可通过并补记基线
        same = self.make_source("adopted-same.md", source_text(id="adopted-same", title="Same"))
        self.update(same, expect=0)
        res2 = self.update(same, expect=0)
        self.assertEqual(res2["counts"]["noop"], 1)
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertIn("knowledge/nodes/adopted-same.md", state["nodes"])

    def test_rollback_restores_and_refuses_modified(self):
        src = self.make_source("demo.md", source_text())
        r1 = self.update(src, expect=0)
        node = self.node("demo-node")
        v1 = node.read_bytes()
        idx1 = self.index_file().read_bytes()

        src.write_text(source_text(title="Demo node v2", body="v2 body"), encoding="utf-8")
        r2 = self.update(src, expect=0)
        self.assertEqual(r2["counts"]["update"], 1)
        v2 = node.read_bytes()
        self.assertNotEqual(v1, v2)

        # 回滚 r2 → 回到 v1
        rb = self.run_json("rollback", "--run-id", r2["run_id"], expect=0)
        self.assertTrue(rb["ok"])
        self.assertEqual(node.read_bytes(), v1)
        self.assertEqual(self.index_file().read_bytes(), idx1)
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["nodes"]["knowledge/nodes/demo-node.md"]["run_id"], r1["run_id"])
        # 再次回滚同一 run 被拒绝（已回滚）
        code, _, _ = self.cli("rollback", "--run-id", r2["run_id"], expect=1)
        self.assertEqual(code, 1)

        # r1 新建文件：回滚 = 删除节点与索引，并清理 state
        rb1 = self.run_json("rollback", "--run-id", r1["run_id"], expect=0)
        self.assertTrue(rb1["ok"])
        self.assertFalse(node.exists())
        self.assertFalse(self.index_file().exists())
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("knowledge/nodes/demo-node.md", state["nodes"])
        self.assertNotIn("index", state)

        # 回滚被人工修改阻断：写入后被改 → 拒绝且不恢复任何文件
        src.write_text(source_text(title="Demo node v3", body="v3"), encoding="utf-8")
        r3 = self.update(src, expect=0)
        with node.open("a", encoding="utf-8") as fh:
            fh.write("\n手工追加\n")
        modified = node.read_bytes()
        rb3 = self.run_json("rollback", "--run-id", r3["run_id"], expect=3)
        self.assertFalse(rb3["ok"])
        self.assertEqual(rb3["blocked"][0]["code"], "ROLLBACK_BLOCKED")
        self.assertEqual(node.read_bytes(), modified)

    def test_inbox_processing_archive_and_conflict(self):
        inbox = self.vault / "vault-update-inbox"
        inbox.mkdir()
        (inbox / "inbox-good.md").write_text(source_text(id="inbox-good", title="Inbox good"), encoding="utf-8")
        (inbox / "inbox-bad.md").write_text(source_text(id="inbox-bad", status="bogus"), encoding="utf-8")
        (inbox / "ignore.txt").write_text("not markdown", encoding="utf-8")

        res = self.run_json("update", "--inbox", "--today", TODAY, expect=3)
        self.assertEqual(res["counts"]["create"], 1)
        self.assertEqual(res["counts"]["blocked"], 1)
        self.assertTrue(self.node("inbox-good").is_file())
        self.assertTrue((inbox / "processed" / TODAY / "inbox-good.md").is_file())
        self.assertTrue((inbox / "conflicts" / TODAY / "inbox-bad.md").is_file())
        self.assertFalse((inbox / "inbox-good.md").exists())
        self.assertFalse((inbox / "inbox-bad.md").exists())
        self.assertEqual(res["unexpected_changes"], [], "inbox 归档不应计入计划外变化")
        outcomes = {m["name"]: m["outcome"] for m in res["inbox"]}
        self.assertEqual(outcomes, {"inbox-good.md": "processed", "inbox-bad.md": "conflicts"})
        # ignore.txt 未被动过
        self.assertTrue((inbox / "ignore.txt").is_file())
        # 清空后再跑：没有待处理文件
        code, out, _ = self.cli("update", "--inbox", "--today", TODAY, expect=0)
        data = json.loads(out)
        self.assertEqual(data.get("status"), "empty")

    def test_inbox_abort_on_conflict_leaves_everything(self):
        inbox = self.vault / "vault-update-inbox"
        inbox.mkdir()
        (inbox / "good.md").write_text(source_text(id="abort-good", title="Abort good"), encoding="utf-8")
        (inbox / "bad.md").write_text(source_text(id="abort-bad", status="bogus"), encoding="utf-8")
        res = self.run_json("update", "--inbox", "--today", TODAY, "--abort-on-conflict", expect=3)
        self.assertTrue(res["aborted"])
        self.assertEqual(res["counts"]["create"], 0)
        self.assertFalse(self.node("abort-good").exists())
        self.assertTrue((inbox / "good.md").is_file())
        self.assertTrue((inbox / "bad.md").is_file())
        self.assertFalse((inbox / "processed").exists())

    def test_dry_run_writes_nothing(self):
        src = self.make_source("demo.md", source_text(links=["existing-note"]))
        res = self.update(src, extra=("--dry-run",), expect=0)
        self.assertEqual(res["mode"], "dry-run")
        self.assertFalse(self.node("demo-node").exists())
        self.assertFalse(self.index_file().exists())
        self.assertFalse((self.state_dir / "state.json").exists())
        self.assertFalse((self.state_dir / "manifests").exists())
        self.assertTrue(Path(res["report_path"]).is_file())
        self.assertIn("knowledge/nodes/demo-node.md", res["planned_files"])
        self.assertIsNone(res["manifest_path"])

        # 正式写入后再预演：幂等，计划写入为空
        self.update(src, expect=0)
        res2 = self.update(src, extra=("--dry-run",), expect=0)
        self.assertEqual(res2["counts"]["noop"], 1)
        self.assertEqual(res2["planned_files"], [])

    def test_bootstrap_readonly_profile(self):
        before = {p.relative_to(self.vault).as_posix(): p.read_bytes()
                  for p in self.vault.rglob("*") if p.is_file()}
        res = self.run_json("bootstrap", expect=0)
        self.assertTrue(Path(res["profile_path"]).is_file())
        self.assertTrue(Path(res["suggested_path"]).is_file())
        self.assertIn("generated", res["frozen_dirs"])
        # 采样不含 .obsidian，含手写区与生成区 2 篇 md
        self.assertEqual(res["md_count"], 2)
        self.assertIn("maintenance", res["frontmatter_keys"])
        suggested = json.loads(Path(res["suggested_path"]).read_text(encoding="utf-8"))
        self.assertIn("generated", suggested["frozen_paths"])
        after = {p.relative_to(self.vault).as_posix(): p.read_bytes()
                 for p in self.vault.rglob("*") if p.is_file()}
        self.assertEqual(before, after, "bootstrap 不得修改 Vault")

    def test_config_validation_errors(self):
        # state_dir 位于 Vault 内
        cfg = self.load_cfg()
        cfg["state_dir"] = str(self.vault / "state-inside")
        self.write_config(cfg)
        self.cli("bootstrap", expect=1)

        # knowledge_dir 落在冻结区
        cfg = base_config(self.vault, self.state_dir)
        cfg["knowledge_dir"] = "generated"
        self.write_config(cfg)
        self.cli("bootstrap", expect=1)

        # knowledge_dir 含 ..
        cfg = base_config(self.vault, self.state_dir)
        cfg["knowledge_dir"] = "../escape"
        self.write_config(cfg)
        self.cli("bootstrap", expect=1)

        # index_links 指向不存在的笔记
        cfg = base_config(self.vault, self.state_dir)
        cfg["index_links"] = ["ghost-note"]
        self.write_config(cfg)
        src = self.make_source("demo.md", source_text())
        self.update(src, expect=1)

    def test_index_links_entry_points(self):
        cfg = base_config(self.vault, self.state_dir)
        cfg["index_links"] = ["existing-note"]
        self.write_config(cfg)
        src = self.make_source("demo.md", source_text())
        self.update(src, expect=0)
        idx = self.index_file().read_text(encoding="utf-8")
        self.assertIn("## Entry points", idx)
        self.assertIn("- [[existing-note]]", idx)


if __name__ == "__main__":
    unittest.main()
