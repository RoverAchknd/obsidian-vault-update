"""test_graph_v2.py - v2 native graph presets, compatibility gates and rollback tests (no third-party deps)."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from vlib import compat, config as cfgmod, graph_sync, planner, writer  # noqa: E402

SCRIPT = SCRIPTS / "vault_update.py"
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
FAKE_PLAT = {"system": "Windows", "family": "windows", "python": "3.14.0", "supported": True}


def base_config(vault: Path, state_dir: Path) -> dict:
    return {
        "schema_version": 2,
        "vault_path": str(vault),
        "knowledge_dir": "knowledge base \u77e5\u8bc6",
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
            {"name": "type", "type": "enum", "required": True, "values": ["note", "pitfall", "principle", "idea"]},
            {"name": "domains", "type": "list", "required": True, "vocabulary": ["area-a", "area-b", "area-c", "area-d"]},
            {"name": "status", "type": "enum", "required": True,
             "values": ["draft", "verified", "needs-review", "archived"], "default": "draft"},
            {"name": "confidence", "type": "enum", "required": False,
             "values": ["high", "medium", "low"], "default": "medium"},
            {"name": "updated", "type": "date", "required": False, "auto": "today"},
        ],
        "index_columns": ["type", "status", "domains"],
        "links_heading": "Links",
        "entry_points_heading": "Entry points",
        "index_title": "Knowledge Index",
        "max_source_bytes": 1048576,
        "state_dir": str(state_dir),
        "graph": {
            "mode": "strong",
            "group_title": "Test Graphs",
            "titles": {"strong": "KG Strong", "weak": "KG Weak", "category_prefix": "Cat: "},
            "category_min_nodes": 2,
            "weak": {"exclude_status": ["archived"], "exclude_confidence": ["low"],
                     "min_degree": 1, "max_nodes": 2},
        },
    }


class GraphV2Test(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault-update-v2-")
        self.tmp = Path(self._tmp.name)
        self.vault = self.tmp / "vault with space \u4e2d\u6587"
        self.state_dir = self.tmp / "state"
        (self.vault / ".obsidian").mkdir(parents=True)
        (self.vault / "generated").mkdir(parents=True)
        (self.vault / "generated" / "gen.md").write_text(
            "---\ntitle: Gen\nmaintenance: demo (auto-generated)\n---\n\n# Gen\n", encoding="utf-8")
        (self.vault / ".obsidian" / "core-plugins.json").write_text(
            json.dumps({"graph": True, "bookmarks": True}, indent=2), encoding="utf-8")
        self.graph_json = self.vault / ".obsidian" / "graph.json"
        self.graph_json.write_text(json.dumps({
            "collapse-filter": True, "search": "", "showTags": True, "showAttachments": False,
            "hideUnresolved": False, "showOrphans": True, "colorGroups": [], "close": True,
        }, indent=2), encoding="utf-8")
        self.bookmarks = self.vault / ".obsidian" / "bookmarks.json"
        self.original_bookmarks = {
            "items": [
                {"type": "file", "ctime": 1, "path": "generated/gen.md", "title": "Gen"},
                {"type": "group", "ctime": 2, "title": "Other Group", "items": [
                    {"type": "graph", "ctime": 3, "title": "My other graph", "options": {"search": "tag:#x"}}
                ]},
            ]
        }
        self.bookmarks.write_text(json.dumps(self.original_bookmarks, ensure_ascii=False, indent=2), encoding="utf-8")
        self.cfg_path = self.tmp / "config.json"
        self.cfg_path.write_text(json.dumps(base_config(self.vault, self.state_dir), ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        self.cfg = cfgmod.load_config(str(self.cfg_path))
        self.paths = cfgmod.resolve_paths(self.cfg)
        self.nodes_dir = self.paths["nodes_dir"]
        self.nodes_dir.mkdir(parents=True)
        nodes = [
            ("n1", ["area-a"], "verified", "high", ["n2", "n3", "n4", "n5", "n7", "n8"]),
            ("n2", ["area-a", "area-b"], "draft", "medium", ["n1", "n3"]),
            ("n3", ["area-b"], "verified", "medium", ["n2"]),
            ("n4", ["area-b"], "archived", "high", ["n1"]),
            ("n5", ["area-a"], "verified", "low", ["n1"]),
            ("n6", ["area-a"], "verified", "high", []),
            ("n7", ["area-c"], "verified", "medium", ["n1"]),
            ("n8", ["area-c"], "verified", "medium", ["n1"]),
            ("n9", ["area-d"], "verified", "medium", []),
        ]
        for nid, domains, status, conf, links in nodes:
            fields = {"id": nid, "title": f"Node {nid}", "type": "note", "domains": domains,
                      "status": status, "confidence": conf, "updated": "2026-06-01"}
            text = planner._render_node(fields, f"Node {nid}", "Body.", [(t, "") for t in links], "0" * 64, self.cfg)
            (self.nodes_dir / f"{nid}.md").write_text(text, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def sync(self, mode: str | None = "weak", **kw):
        kw.setdefault("running_probe", lambda: False)
        kw.setdefault("platform_probe", lambda: FAKE_PLAT)
        kw.setdefault("now_ms", 1700000000000)
        return graph_sync.sync_graph(self.cfg, self.paths, mode=mode, **kw)

    def load_bookmarks(self) -> dict:
        return json.loads(self.bookmarks.read_text(encoding="utf-8-sig"))

    def managed_group(self, res: dict | None = None) -> dict:
        obj = self.load_bookmarks()
        group = next(it for it in obj["items"] if it.get("type") == "group" and it.get("title") == "Test Graphs")
        return group

    def q(self, *ids: str) -> str:
        base = self.paths["nodes_rel"]
        return " OR ".join(f'path:"{base}/{i}.md"' for i in sorted(ids))

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        cp = subprocess.run([sys.executable, str(SCRIPT), *args, "--config", str(self.cfg_path), "--json"],
                            capture_output=True, text=True, encoding="utf-8", env=ENV)
        return cp.returncode, cp.stdout, cp.stderr

    # ------------------------------------------------------------ cases

    def test_01_weak_apply_structure_and_foreign_preserved(self):
        res = self.sync("weak")
        self.assertEqual(res["status"], "applied", res.get("message"))
        self.assertEqual(res["exit_code"], 0)
        st = res["weak"]["stats"]
        self.assertEqual((st["total_nodes"], st["candidates"], st["selected"]), (9, 7, 2))
        self.assertEqual((st["excluded_by_status"], st["excluded_by_confidence"]), (1, 1))
        self.assertEqual((st["dropped_by_degree"], st["dropped_by_cap"]), (2, 3))

        obj = self.load_bookmarks()
        # Existing file bookmarks, other groups and graph bookmarks inside other groups are preserved byte for byte
        self.assertEqual(obj["items"][:2], self.original_bookmarks["items"])
        group = self.managed_group()
        titles = [it["title"] for it in group["items"]]
        self.assertEqual(titles, ["KG Weak", "Cat: area-a", "Cat: area-b", "Cat: area-c"])
        main = group["items"][0]
        self.assertEqual(main["type"], "graph")
        self.assertEqual(main["options"]["search"], self.q("n1", "n2"))
        self.assertTrue(main["options"]["showTags"])  # inherits the other display options from graph.json
        cats = {it["title"]: it["options"]["search"] for it in group["items"][1:]}
        self.assertEqual(cats["Cat: area-a"], self.q("n1", "n2", "n5", "n6"))
        self.assertEqual(cats["Cat: area-b"], self.q("n2", "n3", "n4"))
        self.assertEqual(cats["Cat: area-c"], self.q("n7", "n8"))
        self.assertEqual(res["categories"]["skipped"], [{"category": "area-d", "count": 1}])
        # Mode and path parameters recorded
        self.assertTrue(Path(res["manifest_path"]).is_file())
        self.assertTrue(Path(res["report_path"]).is_file())
        self.assertTrue((Path(res["backups_dir"]) / ".obsidian" / "bookmarks.json").is_file())
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["graph"]["mode"], "weak")
        self.assertEqual(state["graph"]["managed_titles"], titles)

    def test_02_idempotent_rerun_bytes_unchanged(self):
        r1 = self.sync("weak")
        before = self.bookmarks.read_bytes()
        manifests_before = sorted((self.state_dir / "manifests").glob("*.json"))
        r2 = self.sync("weak", now_ms=1700000009999)
        self.assertEqual(r2["status"], "unchanged")
        self.assertFalse(r2["changed"])
        self.assertEqual(self.bookmarks.read_bytes(), before)
        self.assertEqual(sorted((self.state_dir / "manifests").glob("*.json")), manifests_before)
        self.assertIsNone(r2.get("run_id"))
        self.assertEqual(r1["managed_titles"], r2["managed_titles"])

    def test_03_switch_strong_and_back(self):
        self.sync("weak")
        r = self.sync("strong")
        self.assertEqual(r["status"], "applied")
        group = self.managed_group()
        titles = [it["title"] for it in group["items"]]
        self.assertIn("KG Strong", titles)
        self.assertNotIn("KG Weak", titles)
        self.assertEqual(len(titles), 4)  # main graph + 3 categories, no leftover weak bookmark
        strong = next(it for it in group["items"] if it["title"] == "KG Strong")
        self.assertEqual(strong["options"]["search"], "")
        self.assertEqual(sum(1 for it in group["items"] if it["title"] == "KG Strong"), 1)
        r2 = self.sync("weak")
        self.assertEqual(r2["status"], "applied")
        group = self.managed_group()
        titles2 = [it["title"] for it in group["items"]]
        self.assertEqual(titles2.count("KG Weak"), 1)
        self.assertNotIn("KG Strong", titles2)
        weak = next(it for it in group["items"] if it["title"] == "KG Weak")
        self.assertEqual(weak["options"]["search"], self.q("n1", "n2"))
        # Idempotence
        before = self.bookmarks.read_bytes()
        r3 = self.sync("weak")
        self.assertEqual(r3["status"], "unchanged")
        self.assertEqual(self.bookmarks.read_bytes(), before)

    def test_04_fallback_when_obsidian_running_or_unknown(self):
        before = self.bookmarks.read_bytes()
        for probe_val in (True, None):
            res = graph_sync.sync_graph(self.cfg, self.paths, mode="weak",
                                        running_probe=lambda v=probe_val: v,
                                        platform_probe=lambda: FAKE_PLAT, now_ms=1700000000000)
            self.assertEqual(res["status"], "fallback")
            self.assertEqual(res["reason"], "obsidian_running_or_unknown")
            self.assertFalse(res["applied"])
            self.assertEqual(self.bookmarks.read_bytes(), before)
            self.assertFalse((self.state_dir / "state.json").exists())
            manual = res["manual"]
            self.assertEqual(manual["group_title"], "Test Graphs")
            self.assertEqual(len(manual["steps"]), 4)
            main = next(p for p in manual["presets"] if p["key"] == "main")
            self.assertEqual(main["search"], self.q("n1", "n2"))

    def test_05_incompatible_configs_fall_back_without_overwrite(self):
        # Bookmarks core plugin disabled
        cp = self.vault / ".obsidian" / "core-plugins.json"
        cp.write_text(json.dumps({"graph": True, "bookmarks": False}), encoding="utf-8")
        res = self.sync("weak")
        self.assertEqual((res["status"], res["reason"]), ("fallback", "bookmarks_disabled"))
        # bookmarks.json corrupted: refuse to overwrite
        cp.write_text(json.dumps({"graph": True, "bookmarks": True}), encoding="utf-8")
        self.bookmarks.write_text("{not-json", encoding="utf-8")
        res2 = self.sync("weak")
        self.assertEqual((res2["status"], res2["reason"]), ("fallback", "bookmarks_schema_unsupported"))
        self.assertEqual(self.bookmarks.read_text(encoding="utf-8"), "{not-json")
        # graph.json missing
        self.bookmarks.write_text(json.dumps(self.original_bookmarks), encoding="utf-8")
        self.graph_json.unlink()
        res3 = self.sync("weak")
        self.assertEqual((res3["status"], res3["reason"]), ("fallback", "graph_config_missing"))
        # Platform unsupported
        res4 = graph_sync.sync_graph(self.cfg, self.paths, mode="weak", running_probe=lambda: False,
                                     platform_probe=lambda: {"system": "Plan9", "family": "other", "supported": False})
        self.assertEqual((res4["status"], res4["reason"]), ("fallback", "platform_unsupported"))

    def test_06_dry_run_and_force_manual_and_write_disabled(self):
        before = self.bookmarks.read_bytes()
        d = self.sync("weak", dry_run=True)
        self.assertEqual(d["status"], "dry-run")
        self.assertTrue(d["would_write"])
        self.assertEqual(self.bookmarks.read_bytes(), before)
        self.assertFalse((self.state_dir / "state.json").exists())
        f = self.sync("weak", force_manual=True)
        self.assertEqual((f["status"], f["reason"]), ("fallback", "force_manual"))
        self.assertEqual(self.bookmarks.read_bytes(), before)
        cfg_off = copy.deepcopy(self.cfg)
        cfg_off["graph"]["write_bookmarks"] = False
        res = graph_sync.sync_graph(cfg_off, self.paths, mode="weak", running_probe=lambda: False,
                                    platform_probe=lambda: FAKE_PLAT)
        self.assertEqual((res["status"], res["reason"]), ("fallback", "write_disabled"))
        self.assertEqual(self.bookmarks.read_bytes(), before)

    def test_07_weak_empty_falls_back(self):
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["graph"]["weak"]["min_degree"] = 99
        before = self.bookmarks.read_bytes()
        res = graph_sync.sync_graph(cfg2, self.paths, mode="weak", running_probe=lambda: False,
                                    platform_probe=lambda: FAKE_PLAT)
        self.assertEqual((res["status"], res["reason"]), ("fallback", "weak_empty"))
        self.assertEqual(self.bookmarks.read_bytes(), before)

    def test_08_rollback_restores_bookmarks_and_state(self):
        # Case: bookmarks.json did not exist and was created
        self.bookmarks.unlink()
        r0 = self.sync("strong")
        self.assertEqual(r0["status"], "applied")
        self.assertTrue(self.bookmarks.is_file())
        rb0 = writer.rollback(r0["run_id"], self.cfg, self.paths)
        self.assertTrue(rb0["ok"], rb0.get("blocked"))
        self.assertFalse(self.bookmarks.exists())
        self.assertNotIn("graph", json.loads((self.state_dir / "state.json").read_text(encoding="utf-8")))

        # Existing bookmarks.json: weak -> strong -> roll back strong to weak -> roll back weak to the original file
        self.bookmarks.write_text(json.dumps(self.original_bookmarks, ensure_ascii=False, indent=2), encoding="utf-8")
        orig_bytes = self.bookmarks.read_bytes()
        r1 = self.sync("weak")
        weak_bytes = self.bookmarks.read_bytes()
        r2 = self.sync("strong")
        rb2 = writer.rollback(r2["run_id"], self.cfg, self.paths)
        self.assertTrue(rb2["ok"], rb2.get("blocked"))
        self.assertEqual(self.bookmarks.read_bytes(), weak_bytes)
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["graph"]["mode"], "weak")
        self.assertEqual(state["graph"]["managed_titles"], r1["managed_titles"])
        rb1 = writer.rollback(r1["run_id"], self.cfg, self.paths)
        self.assertTrue(rb1["ok"], rb1.get("blocked"))
        self.assertEqual(self.bookmarks.read_bytes(), orig_bytes)
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("graph", state)

    def test_09_rollback_blocked_when_bookmarks_changed(self):
        r = self.sync("weak")
        self.bookmarks.write_text(self.bookmarks.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        changed = self.bookmarks.read_bytes()
        rb = writer.rollback(r["run_id"], self.cfg, self.paths)
        self.assertFalse(rb["ok"])
        self.assertEqual(rb["exit_code"], 3)
        self.assertEqual(rb["blocked"][0]["code"], "ROLLBACK_BLOCKED")
        self.assertEqual(self.bookmarks.read_bytes(), changed)

    def test_10_mode_defaults_state_overrides_config(self):
        # First run without an explicit mode: config default strong
        res = self.sync(None)
        self.assertEqual(res["mode"], "strong")
        # After choosing weak, it is stored in state; omitting mode reuses weak from state
        r2 = self.sync("weak")
        self.assertEqual(r2["mode"], "weak")
        state = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["graph"]["mode"], "weak")
        res3 = self.sync(None)
        self.assertEqual(res3["mode"], "weak")
        self.assertEqual(res3["status"], "unchanged")

    def test_11_config_validation_and_legacy_compat(self):
        ok_legacy = base_config(self.vault, self.state_dir)
        ok_legacy.pop("graph")
        ok_legacy["schema_version"] = 1
        self.assertEqual(cfgmod.validate_config(ok_legacy), [])
        bad = base_config(self.vault, self.state_dir)
        bad["graph"]["mode"] = "turbo"
        bad["graph"]["category_field"] = "no_such_field"
        bad["graph"]["weak"]["max_nodes"] = 0
        bad["graph"]["category_min_nodes"] = 0
        bad["graph"]["titles"]["weak"] = bad["graph"]["titles"]["strong"]
        errs = cfgmod.validate_config(bad)
        for needle in ("graph.mode", "graph.category_field", "graph.weak.max_nodes",
                       "graph.category_min_nodes", "graph.titles.strong"):
            self.assertTrue(any(needle in e for e in errs), f"missing validation error {needle}: {errs}")
        # Old configs get the default graph block injected on load; v1 update path is unaffected
        raw = base_config(self.vault, self.state_dir)
        raw.pop("graph")
        p = self.tmp / "legacy.json"
        p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        cfg = cfgmod.load_config(str(p))
        self.assertEqual(cfg["graph"]["mode"], "strong")
        self.assertEqual(cfg["graph"]["group_title"], "Vault Update Graphs")

    def test_12_cli_graph_force_manual_and_doctor(self):
        before = self.bookmarks.read_bytes()
        code, out, err = self.run_cli("graph", "--mode", "weak", "--force-manual")
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual((res["status"], res["reason"]), ("fallback", "force_manual"))
        self.assertEqual(res["presets"][0]["search"], self.q("n1", "n2"))
        self.assertEqual(self.bookmarks.read_bytes(), before)
        code, out, err = self.run_cli("doctor")
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertTrue(doc["platform"]["family"] in ("windows", "macos", "linux", "other"))
        self.assertTrue(doc["bookmarks"]["ok"], doc["bookmarks"])
        self.assertEqual(doc["graph"]["roles"]["category"], "domains")
        self.assertEqual(doc["graph"]["roles"]["status"], "status")
        self.assertEqual(doc["graph"]["roles"]["confidence"], "confidence")

    def test_13_compat_helpers(self):
        self.assertEqual(compat.parse_version("v1.13.7"), (1, 13, 7))
        self.assertEqual(compat.parse_version("1.4"), (1, 4, 0))
        self.assertIsNone(compat.parse_version("not-a-version"))
        # Legacy core-plugins array format
        cp = self.vault / ".obsidian" / "core-plugins.json"
        cp.write_text(json.dumps(["graph", "bookmarks"]), encoding="utf-8")
        self.assertTrue(compat.check_bookmarks_support(self.vault)["ok"])
        cp.write_text(json.dumps(["graph"]), encoding="utf-8")
        self.assertEqual(compat.check_bookmarks_support(self.vault)["reason"], "bookmarks_disabled")
        # No .obsidian directory
        empty = self.tmp / "no-config-vault"
        empty.mkdir()
        self.assertEqual(compat.check_bookmarks_support(empty)["reason"], "no_obsidian_config")


if __name__ == "__main__":
    unittest.main(verbosity=2)
