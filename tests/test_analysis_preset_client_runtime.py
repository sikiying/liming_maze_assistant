"""Client selection and reviewed local-file import for analysis presets."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App, DecisionEngine, RoleMatch
from preset_sync import MAX_BYTES, build_sync_plan, fingerprint
from preset_sync_ui import PresetSyncBar


def team(tid="analysis_fast", *, required=("角色A",), roles=("角色B", "角色C", "角色D", "角色X"),
         kind="EX对策", stage="测试关卡"):
    return dict(id=tid, name=tid, enabled=True, kind=kind, ex_stage=stage,
                required_roles=list(required), min_required_role_count=len(required), profession_minimums={},
                selection_groups=[{"roles": list(roles), "take_count": 5 - len(required)}] if roles else [])


class AnalysisPresetRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.fast = team()
        self.slow = team("analysis_slow", roles=("角色B", "角色C", "角色D", "角色E", "角色F"))
        self.roles = [dict(name="角色" + letter, attr="火", profession="输出", weight=index)
                      for index, letter in enumerate("ABCDEF", 1)]
        self.available = [RoleMatch(role["name"], "火", "输出", role["weight"], role["weight"], .99, (0, 0))
                          for role in self.roles]
        self.engine = object.__new__(DecisionEngine)
        self.engine.cfg = SimpleNamespace(data={"roles": self.roles, "preset_teams": [self.fast, self.slow],
            "preset_team_runtime": {"current_ex_stage": "测试关卡", "manual_team_id": ""}})
        self.engine.role_total_score = lambda role: role["weight"]

    def test_skips_fastest_if_its_candidate_groups_cannot_fill_five(self):
        self.assertEqual(len(self.engine.select_preset_lineup(self.available, self.fast)), 4)
        self.assertIs(self.engine.get_matching_ex_counter_team("测试关卡", self.available), self.slow)
        self.assertIs(self.engine.get_active_preset_team(self.available), self.slow)
        self.assertEqual(len(self.engine.select_preset_lineup(self.available, self.slow)), 5)

    def test_manual_analysis_team_with_insufficient_candidates_returns_none(self):
        self.engine.cfg.data["preset_team_runtime"]["manual_team_id"] = self.fast["id"]
        self.assertIsNone(self.engine.get_active_preset_team(self.available))

    def test_prescan_without_available_pool_keeps_existing_match_behavior(self):
        self.assertIs(self.engine.get_matching_ex_counter_team("测试关卡", None), self.fast)
        self.assertIs(self.engine.get_active_preset_team(None), self.fast)
        self.engine.cfg.data["preset_team_runtime"]["manual_team_id"] = self.fast["id"]
        self.assertIs(self.engine.get_active_preset_team(None), self.fast)

    def test_missing_required_core_rejects_even_if_candidate_pool_is_large(self):
        self.slow["required_roles"] = ["角色B"]
        self.slow["selection_groups"][0]["roles"] = ["角色A", "角色C", "角色D", "角色E", "角色F"]
        available = [role for role in self.available if role.name != "角色A"]
        self.assertIs(self.engine.get_matching_ex_counter_team("测试关卡", available), self.slow)
        self.engine.cfg.data["preset_team_runtime"]["manual_team_id"] = self.fast["id"]
        self.assertIsNone(self.engine.get_active_preset_team(available))

    def test_required_roles_filling_all_five_are_eligible(self):
        full = team("analysis_all_required", required=tuple(role.name for role in self.available[:5]), roles=())
        self.engine.cfg.data["preset_teams"] = [full]
        self.assertIs(self.engine.get_matching_ex_counter_team("测试关卡", self.available), full)
        self.assertIs(self.engine.get_active_preset_team(self.available), full)

    def test_general_analysis_team_also_requires_a_complete_lineup(self):
        self.fast["kind"] = self.slow["kind"] = "通用"
        self.assertIs(self.engine.get_active_preset_team(self.available), self.slow)
        self.assertIsNone(self.engine.get_active_preset_team([]))

    def test_existing_manual_presets_keep_partial_candidate_behavior(self):
        self.fast["id"] = "handwritten_fast"
        self.assertIs(self.engine.get_matching_ex_counter_team("测试关卡", self.available), self.fast)
        self.assertIs(self.engine.get_active_preset_team(self.available), self.fast)
        self.engine.cfg.data["preset_team_runtime"]["manual_team_id"] = self.fast["id"]
        self.assertIs(self.engine.get_active_preset_team(self.available), self.fast)


class AnalysisPresetFileImportTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        root_path = Path(__file__).resolve().parents[1]
        os.environ["TCL_LIBRARY"] = str(root_path / ".build_tcl/tcl8.6")
        os.environ["TK_LIBRARY"] = str(root_path / ".build_tcl/tk8.6")
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.temp = tempfile.TemporaryDirectory(dir=root_path / ".tmp")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "team_presets.json"
        self.path.write_text(json.dumps({"schemaVersion": 1, "preset_teams": [team()]}), encoding="utf-8")
        self.local = []
        self.settings = {"url": "http://existing.example/api/presets", "sources": {}}
        self.save_settings = Mock()
        self.apply_result = Mock()
        self.before_check = Mock(return_value=True)
        self.can_apply = Mock(return_value=True)
        self.bar = PresetSyncBar(self.root, get_local=lambda: self.local,
            get_settings=lambda: self.settings, save_settings=self.save_settings,
            apply_result=self.apply_result, before_check=self.before_check, can_apply=self.can_apply,
            default_url="http://default.example/api/presets")

    def widgets(self, parent):
        for child in parent.winfo_children():
            yield child
            yield from self.widgets(child)

    def click(self, dialog, title):
        from tkinter import ttk
        next(widget for widget in self.widgets(dialog)
             if isinstance(widget, ttk.Button) and widget.cget("text") == title).invoke()

    def import_file(self):
        with patch("preset_sync_ui.filedialog.askopenfilename", return_value=str(self.path)):
            self.bar.import_file()

    def test_import_opens_comparison_without_applying_and_keeps_server_url(self):
        import tkinter as tk
        self.import_file()
        self.apply_result.assert_not_called()
        self.save_settings.assert_not_called()
        self.assertEqual(self.bar.url_var.get(), self.settings["url"])
        self.assertIn("本地编队文件", self.bar.status_var.get())
        dialog = next(widget for widget in self.widgets(self.bar) if isinstance(widget, tk.Toplevel))
        self.assertIn("导入编队文件", dialog.title())
        self.click(dialog, "应用本次选择")
        source, teams, metadata, revision, expected_local = self.apply_result.call_args.args
        expected_source = "local-file:" + hashlib.sha256(os.path.normcase(str(self.path.resolve())).encode("utf-8")).hexdigest()
        self.assertEqual(source, expected_source)
        self.assertEqual(teams[0]["id"], "analysis_fast")
        self.assertEqual(revision, fingerprint(teams))
        self.assertEqual(expected_local, [])
        self.assertIn("本地编队文件导入完成", self.bar.status_var.get())
        self.assertEqual(self.bar.url_var.get(), self.settings["url"])

    def test_same_file_path_reuses_prior_source_state(self):
        source = "local-file:" + hashlib.sha256(os.path.normcase(str(self.path.resolve())).encode("utf-8")).hexdigest()
        self.settings["sources"][source] = {"teams": {"existing": {"local_id": "analysis_fast"}}}
        with patch.object(self.bar, "_preview") as preview:
            self.import_file()
            self.assertEqual(preview.call_args.args[0], source)
            self.assertEqual(preview.call_args.args[2], self.settings["sources"][source]["teams"])
            self.path.write_text(json.dumps({"preset_teams": [team("analysis_other")]}), encoding="utf-8")
            self.import_file()
            self.assertEqual(preview.call_args.args[0], source)

    def test_cancel_keeps_existing_presets(self):
        import tkinter as tk
        self.import_file()
        dialog = next(widget for widget in self.widgets(self.bar) if isinstance(widget, tk.Toplevel))
        self.click(dialog, "取消")
        self.apply_result.assert_not_called()
        self.save_settings.assert_not_called()

    def test_accepted_analysis_rows_follow_file_speed_order_before_existing_manual_teams(self):
        import tkinter as tk
        from tkinter import ttk
        manual = team("manual_original")
        mapped = team("manual_mapped")
        kept = team("analysis_keep")
        self.local[:] = [manual, mapped, kept]
        incoming = [team("analysis_fast"), team("analysis_mapped", required=("角色B",)),
                    team("analysis_keep", required=("角色C",)), team("analysis_slow")]
        # Name matching preserves the existing local ID after applying this row.
        incoming[1]["name"] = mapped["name"]
        self.path.write_text(json.dumps({"preset_teams": incoming}), encoding="utf-8")
        self.import_file()
        dialog = next(widget for widget in self.widgets(self.bar) if isinstance(widget, tk.Toplevel))
        tree = next(widget for widget in self.widgets(dialog) if isinstance(widget, ttk.Treeview))
        tree.selection_set("1")
        self.click(dialog, "选中项使用文件")
        # The analysis_keep conflict remains at its default "keep" choice.
        self.click(dialog, "应用本次选择")
        teams = self.apply_result.call_args.args[1]
        self.assertEqual([item["id"] for item in teams],
                         ["analysis_fast", "manual_mapped", "analysis_slow", "manual_original", "analysis_keep"])
        self.assertEqual(teams[1]["required_roles"], ["角色B"])
        self.assertEqual(teams[-1], kept)
        self.assertEqual(teams[-2], manual)

    def test_server_sync_preserves_existing_team_order(self):
        import tkinter as tk
        self.local[:] = [team("manual_original")]
        remote = {"preset_teams": [team("analysis_fast"), team("analysis_slow")], "revision": "server-test"}
        plan = build_sync_plan(self.local, remote["preset_teams"])
        self.bar._preview("http://existing.example/api/presets", copy.deepcopy(self.local), {}, remote, plan)
        dialog = next(widget for widget in self.widgets(self.bar) if isinstance(widget, tk.Toplevel))
        self.click(dialog, "应用本次选择")
        self.assertEqual([item["id"] for item in self.apply_result.call_args.args[1]],
                         ["manual_original", "analysis_fast", "analysis_slow"])

    def test_malformed_oversize_empty_and_missing_files_do_not_apply(self):
        cases = [(b"not-json", "有效JSON"), (b"X" * (MAX_BYTES + 1), "超过2 MiB"),
                 (b'{"preset_teams":[]}', "没有可导入"), (b'{"preset_teams":[{}]}', "稳定ID")]
        with patch.object(self.bar, "_preview") as preview:
            for content, message in cases:
                with self.subTest(message=message):
                    self.path.write_bytes(content)
                    self.import_file()
                    self.assertIn(message, self.bar.status_var.get())
                    self.assertIn("现有阵容未替换", self.bar.status_var.get())
            self.path.unlink()
            self.import_file()
            self.assertIn("导入失败", self.bar.status_var.get())
            preview.assert_not_called()
        self.apply_result.assert_not_called()
        self.save_settings.assert_not_called()

    def test_running_or_invalid_editor_blocks_file_read(self):
        with patch("preset_sync_ui.filedialog.askopenfilename") as pick:
            self.can_apply.return_value = False
            self.bar.import_file()
            pick.assert_not_called()
            self.assertIn("停止", self.bar.status_var.get())
            self.can_apply.return_value = True
            self.before_check.return_value = False
            self.bar.import_file()
            pick.assert_not_called()
            self.assertIn("配置无效", self.bar.status_var.get())

    def test_apply_detects_local_change_during_file_preview(self):
        import tkinter as tk
        self.import_file()
        dialog = next(widget for widget in self.widgets(self.bar) if isinstance(widget, tk.Toplevel))
        self.local.append(team("changed_while_reviewing"))
        self.click(dialog, "应用本次选择")
        self.apply_result.assert_not_called()
        self.assertTrue(dialog.winfo_exists())


class LocalFileApplyPersistenceTests(unittest.TestCase):
    def test_local_source_preserves_server_url_other_pages_and_backup(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / ".tmp") as directory:
            path = Path(directory) / "team_presets.json"
            old_teams = [team("manual_old")]
            payload = {"preset_teams": old_teams,
                "preset_sync": {"url": "http://existing.example/api/presets", "sources": {}},
                "preset_team_runtime": {"manual_team_id": "manual_old"},
                "guild_initial_profiles": [{"id": "keep-this"}]}
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            original = path.read_bytes()
            app = SimpleNamespace(
                cfg=SimpleNamespace(section_paths={"team_presets": path}, data=copy.deepcopy(payload)),
                preset_tree=SimpleNamespace(selection=lambda: []), refresh_preset_tree=Mock(),
                refresh_runtime_preset_choices=Mock(), engine=SimpleNamespace(reset_team_role_scan=Mock()), log=Mock())
            source = "local-file:" + "a" * 64
            incoming = [team("analysis_new")]
            App._apply_server_presets(app, source, incoming, {"new": {}}, fingerprint(incoming), old_teams)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["preset_sync"]["url"], payload["preset_sync"]["url"])
            self.assertIn(source, saved["preset_sync"]["sources"])
            self.assertEqual(saved["preset_teams"], incoming)
            self.assertEqual(saved["preset_team_runtime"], payload["preset_team_runtime"])
            self.assertEqual(saved["guild_initial_profiles"], payload["guild_initial_profiles"])
            backups = list((path.parent / "backups").glob("*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)
            self.assertEqual(app.cfg.data["preset_sync"]["url"], payload["preset_sync"]["url"])


if __name__ == "__main__":
    unittest.main()
