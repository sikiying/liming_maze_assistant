import copy
import gc
from concurrent.futures import ThreadPoolExecutor
import json
import os
import queue
from pathlib import Path
import tempfile
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import liming_maze_assistant as app_module
from liming_maze_assistant import App, ConfigManager
from multi_instance import ProfileStore, MultiInstanceManager, atomic_json, launch_profile, managed_launch
from native_game_session import NativeGameSession, NativeGameError
from account_tickets import AccountTicketStore
from runtime_support import AccountSessionBusy, AccountSessionLease, RecentLogBuffer


class ProfilePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = ProfileStore(self.root)

    def test_two_devices_keep_accounts_routes_scores_and_consent_after_restart(self):
        first = ConfigManager(self.root / "config.json")
        second = ConfigManager(self.root / "config.json")
        first.bind_device("emulator-5554")
        second.bind_device("emulator-5556")
        for model, alias, route, score in ((first, "first-account", "first-route", 40000),
                                            (second, "second-account", "second-route", 50000)):
            model.data["autopcr"].update(account_alias=alias, native_account_alias=alias)
            model.data["route_plan"]["text"] = route
            model.data["monitor"].update(target_score=score, auto_login_enabled=True)
            model.save()
        for serial, alias, route, score in (("emulator-5554", "first-account", "first-route", 40000),
                                            ("emulator-5556", "second-account", "second-route", 50000)):
            restored = ConfigManager(self.root / "config.json")
            restored.bind_device(serial)
            self.assertEqual(restored.data["autopcr"]["account_alias"], alias)
            self.assertEqual(restored.data["route_plan"]["text"], route)
            self.assertEqual(restored.data["monitor"]["target_score"], score)
            self.assertTrue(restored.data["monitor"]["auto_login_enabled"])
        shared = ConfigManager(self.root / "config.json")
        self.assertNotIn(shared.data["autopcr"]["account_alias"], ("first-account", "second-account"))
        self.assertNotIn(shared.data["route_plan"]["text"], ("first-route", "second-route"))

    def test_switch_to_new_device_does_not_inherit_previous_account_or_owned_roles(self):
        model = ConfigManager(self.root / "config.json")
        model.bind_device("device-a")
        model.data["autopcr"].update(account_alias="a", native_account_alias="a")
        model.data["owned_role_keys"] = ["owned-a"]
        model.bind_device("device-b")
        self.assertEqual(model.data["autopcr"]["account_alias"], "")
        self.assertEqual(model.data["owned_role_keys"], [])
        model.bind_device("device-a")
        self.assertEqual(model.data["autopcr"]["account_alias"], "a")
        self.assertEqual(model.data["owned_role_keys"], ["owned-a"])

    def test_first_start_retries_a_briefly_locked_shared_config_file(self):
        import runtime_support
        actual = runtime_support.os.replace
        attempts = []
        def replace(source, target):
            if Path(target).name == "guild_initial_roles.json":
                attempts.append(str(source))
                if len(attempts) == 1:
                    raise PermissionError("temporary Windows sharing conflict")
            return actual(source, target)
        with patch("runtime_support.os.replace", side_effect=replace):
            ConfigManager(self.root / "config.json")
        self.assertEqual(len(attempts), 2)
        self.assertTrue((self.root / "config/guild_initial_roles.json").is_file())

    def test_parallel_profile_saves_merge_instead_of_losing_other_windows(self):
        # Destroyed Tk objects from earlier UI tests must be collected on the
        # main thread before a file-writing worker can trigger cyclic GC.
        gc.collect()
        def save(index):
            return ProfileStore(self.root).save(name=f"account-{index}", serial=f"emulator-{5554 + index * 2}",
                                                 account_alias=f"alias-{index}", auto_login=index % 2 == 0)
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(save, range(8)))
        self.assertEqual({row["id"] for row in self.store.load()}, {row["id"] for row in rows})
        self.assertEqual(len(ProfileStore(self.root).load()), 8)
        self.assertNotIn("password", self.store.path.read_text(encoding="utf-8"))

    def test_invalid_profile_file_is_not_overwritten_and_paths_cannot_escape(self):
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.save(name="account", serial="emulator-5554")
        self.assertEqual(self.store.path.read_text(encoding="utf-8"), "broken")
        with self.assertRaises(ValueError):
            self.store.directory("../escape")

    def test_stale_manager_cannot_reenable_auto_login_after_user_turns_it_off(self):
        original = self.store.save(name="account", serial="device-a", auto_login=True)
        self.store.save(identity=original["id"], name="account", serial="device-a", auto_login=False)
        merged = self.store.save(identity=original["id"], name="account", serial="device-a", auto_login=True,
                                 baseline=original)
        self.assertFalse(merged["auto_login"])

    def test_conflicting_edits_do_not_overwrite_other_managers_configuration(self):
        original = self.store.save(name="original", serial="device-a")
        self.store.save(identity=original["id"], name="other window", serial="device-a")
        with self.assertRaisesRegex(ValueError, "另一个窗口已修改"):
            self.store.save(identity=original["id"], name="stale window", serial="device-a", baseline=original)
        self.assertEqual(self.store.get(original["id"])["name"], "other window")

    def test_legacy_profiles_keep_device_target_then_save_and_merge_by_account(self):
        config = ConfigManager(self.root / 'config.json')
        config.bind_device('device-a')
        config.data['monitor'].update(target_score_enabled=True, target_score=42300)
        config.save()
        first = dict(id=uuid4().hex, name='a', account_alias='a', serial='device-a', auto_login=True)
        second = dict(first, id=uuid4().hex, name='b', account_alias='b')
        atomic_json(self.store.path, dict(schemaVersion=1, profiles=[first, second]))
        rows = self.store.load()
        self.assertEqual([(row['target_score'], row['target_score_enabled'], row['reserved_tickets']) for row in rows],
                         [(42300, True, 0), (42300, True, 0)])
        self.store.set_run_settings(second['id'], dict(reserved_tickets=7), serial='device-a', account_alias='b')
        merged = self.store.save(identity=second['id'], name='b', account_alias='b', serial='device-a', auto_login=True,
                                 target_score=51200, reserved_tickets=0, baseline=rows[1])
        self.assertEqual((merged['target_score'], merged['reserved_tickets']), (51200, 7))
        self.assertEqual(self.store.get(first['id'])['target_score'], 42300)
        with self.assertRaises(ValueError):
            self.store.set_run_settings(second['id'], dict(reserved_tickets=1), serial='device-a', account_alias='a')
        self.assertEqual(self.store.get(second['id'])['reserved_tickets'], 7)

    def test_top_checkbox_persists_opt_out_to_managed_profile(self):
        row = self.store.save(name="account", serial="device-a", auto_login=True)
        model = SimpleNamespace(cfg=SimpleNamespace(data={"monitor": {}}, save=Mock()),
                                auto_login_var=SimpleNamespace(get=lambda: False), _managed_profile=dict(row),
                                _cancel_automatic_login=Mock())
        with patch.object(app_module, "USER_DIR", self.root):
            App._save_auto_login_consent(model)
        self.assertFalse(self.store.get(row["id"])["auto_login"])
        self.assertFalse(model.cfg.data["monitor"]["auto_login_enabled"])

    def test_commands_target_only_current_process_generation(self):
        row = self.store.save(name="account", serial="emulator-5554")
        directory = self.store.directory(row["id"])
        self.assertFalse(self.store.command(row["id"], "start"))
        atomic_json(directory / "status.json", dict(profileId=row["id"], runToken="current-generation",
                    heartbeat=time.time(), state="running", label="运行中"))
        self.assertTrue(self.store.command(row["id"], "stop"))
        command = json.loads(next(directory.glob("command.*.json")).read_text(encoding="utf-8"))
        self.assertEqual(command, {"runToken": "current-generation", "operation": "stop"})
        atomic_json(directory / "status.json", dict(profileId=row["id"], runToken="stale", heartbeat=time.time()-20))
        self.assertIsNone(self.store.status(row["id"]))

    def test_child_launch_uses_argument_list_and_saved_profile_without_password(self):
        row = self.store.save(name="account", serial="127.0.0.1:16384", account_alias="alias", auto_login=True)
        with patch("multi_instance.subprocess.Popen") as process, patch.object(sys_module(), "frozen", False, create=True):
            launch_profile(self.root, row, start=True)
        args = process.call_args.args[0]
        self.assertIn("--managed-start", args)
        self.assertIn('--managed-hidden', args)
        self.assertEqual(args[args.index('--serial') + 1], '127.0.0.1:16384')
        self.assertNotIn("shell", process.call_args.kwargs)
        loaded = managed_launch(self.root, ["--managed-profile", row["id"], "--managed-start", '--managed-hidden'])
        self.assertEqual(loaded["account_alias"], "alias")
        self.assertTrue(loaded["start_requested"])
        self.assertTrue(loaded['hidden_requested'])
        with patch('multi_instance.subprocess.Popen') as process:
            launch_profile(self.root, row, start=False)
        self.assertNotIn('--managed-hidden', process.call_args.args[0])

    def test_custom_progress_locations_are_also_isolated(self):
        cfg = SimpleNamespace(data={"route_plan": {"progress_source": {"file": str(self.root/"custom/progress.json")}}})
        model = SimpleNamespace(cfg=cfg, _route_progress_provider=None, _route_progress_provider_signature=None)
        first = App._get_route_progress_provider(model, "device-a")
        second = App._get_route_progress_provider(model, "device-b")
        self.assertNotEqual(first.file_path.parent, second.file_path.parent)
        self.assertNotEqual(first.raw_capture_path, second.raw_capture_path)

    def test_switching_accounts_on_same_device_cannot_reuse_progress_or_sidecars(self):
        cfg = SimpleNamespace(data={"route_plan": {"progress_source": {"file": str(self.root/"custom/progress.json")}},
                                    "autopcr": {"account_alias": "account-a"}})
        model = SimpleNamespace(cfg=cfg, _route_progress_provider=None, _route_progress_provider_signature=None)
        first = App._get_route_progress_provider(model, "device-a")
        cfg.data["autopcr"]["account_alias"] = "account-b"
        second = App._get_route_progress_provider(model, "device-a")
        self.assertNotEqual(first.file_path, second.file_path)
        self.assertNotEqual(first.file_path.with_name("labyrinth_role_selection.json"),
                            second.file_path.with_name("labyrinth_role_selection.json"))


def sys_module():
    import sys
    return sys


class AutomaticLoginTests(unittest.TestCase):
    def app(self, *, consent=True):
        self.serial = "device-a"
        page = SimpleNamespace(_busy=False, client=None, _login_cancel=threading.Event(),
                               alias_var=SimpleNamespace(get=lambda: "account-a"),
                               status_var=SimpleNamespace(get=lambda: "login failed"),
                               apply_device_settings=Mock(), login=Mock())
        model = SimpleNamespace(cfg=SimpleNamespace(data={"monitor": {"auto_login_enabled": consent, "serial": self.serial},
                                    "autopcr": {"account_alias": "account-a"}}),
                                autopcr_page=page, _auto_input_lock=threading.RLock(),
                                serial_var=SimpleNamespace(get=lambda: self.serial),
                                _auto_login_pending=None, _auto_login_generation=0,
                                _auto_login_failed_key=None, _auto_login_last_error="", log=Mock(),
                                _queue_operation_status=Mock(), start_monitor=Mock(), _start_autopcr_reroll=Mock())
        for name in ("_request_automatic_login", "_poll_automatic_login", "_cancel_automatic_login", "_native_login_ready"):
            setattr(model, name, MethodType(getattr(App, name), model))
        return model

    def complete(self, model):
        model.autopcr_page._busy = False
        model.autopcr_page.client = SimpleNamespace(logged_in=True, alias="account-a",
            session=SimpleNamespace(profile={"device_serial": "device-a"}))

    def test_no_login_without_explicit_saved_consent(self):
        model = self.app(consent=False)
        self.assertFalse(model._request_automatic_login("start", action="start"))
        model._poll_automatic_login()
        model.autopcr_page.login.assert_not_called()

    def test_start_waits_for_login_then_starts_once(self):
        model = self.app()
        self.assertTrue(model._request_automatic_login("start", action="start"))
        model._poll_automatic_login()
        model.autopcr_page.login.assert_called_once()
        model.start_monitor.assert_not_called()
        self.complete(model)
        model._poll_automatic_login()
        model._poll_automatic_login()
        model.start_monitor.assert_called_once()

    def test_managed_start_refreshes_even_when_the_existing_login_is_ready(self):
        model = self.app()
        self.complete(model)
        self.assertFalse(model._request_automatic_login('cached session', action='start'))
        self.assertTrue(model._request_automatic_login('启动账号并更新当前票数', action='start', refresh=True))
        model._poll_automatic_login()
        model.autopcr_page.login.assert_called_once()
        model.start_monitor.assert_not_called()
        model.autopcr_page._busy = True
        model._poll_automatic_login()
        model.start_monitor.assert_not_called()
        self.complete(model)
        model._poll_automatic_login()
        model.start_monitor.assert_called_once()

    def test_fresh_login_stops_at_reserve_before_start_except_for_a_paid_challenge(self):
        for enter_id, tickets, starts in ((0, 3, False), (0, 4, True), (7, 3, True), (0, None, False)):
            with self.subTest(enter_id=enter_id, tickets=tickets):
                model = self.app()
                model.cfg.data['monitor']['reserved_tickets'] = 3
                model._queue_log_line = Mock()
                model._request_automatic_login('启动', action='start', refresh=True)
                model._poll_automatic_login()
                self.complete(model)
                model.autopcr_page.client.last_current_opening = {'top': {'enter_id': enter_id}}
                model.autopcr_page.client.session.labyrinth_ticket_count = tickets
                model._poll_automatic_login()
                self.assertEqual(model.start_monitor.called, starts)
                if not starts:
                    self.assertEqual(model._ticket_stop_notice[0], '票数待确认' if tickets is None else '已保留票数')

    def test_failed_start_refresh_does_not_accept_the_previous_ready_client(self):
        model = self.app()
        self.complete(model)
        old_client = model.autopcr_page.client
        self.assertTrue(model._request_automatic_login('刷新当前票数', action='start', refresh=True))
        model._poll_automatic_login()
        model.autopcr_page._last_login_error = '当前账号登录验证失败'
        model._poll_automatic_login()
        self.assertIs(model.autopcr_page.client, old_client)
        model.start_monitor.assert_not_called()
        self.assertIn('登录验证失败', model._auto_login_last_error)

    def test_reroll_login_does_not_restart_existing_monitor(self):
        model = self.app()
        self.assertTrue(model._request_automatic_login("unstarted"))
        model._poll_automatic_login()
        self.complete(model)
        model._poll_automatic_login()
        model._start_autopcr_reroll.assert_called_once_with("unstarted")
        model.start_monitor.assert_not_called()

    def test_stop_or_device_change_discards_pending_login_continuation(self):
        for cancel in ("stop", "switch"):
            with self.subTest(cancel=cancel):
                model = self.app()
                model._request_automatic_login("start", action="start")
                model._poll_automatic_login()
                if cancel == "stop":
                    model._cancel_automatic_login()
                else:
                    self.serial = "device-b"
                self.complete(model)
                model._poll_automatic_login()
                model.start_monitor.assert_not_called()
                self.assertTrue(model.autopcr_page._login_cancel.is_set())

    def test_failed_login_does_not_retry_every_monitor_frame(self):
        model = self.app()
        model._request_automatic_login("unstarted")
        model._poll_automatic_login()
        model.autopcr_page._last_login_error = "invalid credentials"
        model._poll_automatic_login()
        for _ in range(5):
            self.assertFalse(model._request_automatic_login("unstarted"))
        model.autopcr_page.login.assert_called_once()
        self.assertIn("invalid credentials", model._auto_login_last_error)
        self.assertTrue(model._request_automatic_login("manual start", action="start"))

    def test_duplicate_requests_cannot_start_parallel_logins(self):
        model = self.app()
        for _ in range(4):
            self.assertTrue(model._request_automatic_login("start", action="start"))
        model._poll_automatic_login()
        model.autopcr_page._busy = True
        model._poll_automatic_login()
        model.autopcr_page.login.assert_called_once()

    def test_pause_during_login_does_not_automatically_resume_monitor(self):
        model = self.app()
        model._request_automatic_login("start", action="start")
        model._poll_automatic_login()
        model._recognition_paused = True
        self.complete(model)
        model._poll_automatic_login()
        model.start_monitor.assert_not_called()
        model._recognition_paused = False
        model._poll_automatic_login()
        model.start_monitor.assert_called_once()


class AccountIsolationTests(unittest.TestCase):
    def test_same_account_cannot_login_from_two_process_sessions(self):
        identity = uuid4().hex
        first = AccountSessionLease("test-server", identity)
        self.addCleanup(first.close)
        with self.assertRaises(AccountSessionBusy):
            AccountSessionLease("test-server", identity.upper())
        other = AccountSessionLease("other-server", identity)
        other.close()
        first.close()
        replacement = AccountSessionLease("test-server", identity)
        replacement.close()

    def test_unexpected_response_identity_does_not_replace_sid_or_account(self):
        payload = dict(data={}, data_headers=dict(result_code=1, viewer_id=222, sid="untrusted-sid"))
        model = NativeGameSession({}, transport=lambda *args: json.dumps(payload).encode())
        self.addCleanup(model.close)
        model.viewer_id = 111
        model.headers["SID"] = "old-sid"
        with self.assertRaisesRegex(NativeGameError, "账号与当前登录会话不一致"):
            model._request("labyrinth/top", {})
        self.assertEqual(model.viewer_id, 111)
        self.assertEqual(model.headers, {})


class ManagerUiTests(unittest.TestCase):
    def finish_refresh(self, window):
        deadline = time.monotonic() + 3
        while window._poll_pending and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.005)
        self.assertFalse(window._poll_pending)

    def setUp(self):
        self.enterContext(patch('update_page.latest_release_version', return_value='4.46.4'))
        import tkinter as tk
        root = Path(__file__).resolve().parents[1]
        os.environ["TCL_LIBRARY"] = str(root / ".build_tcl/tcl8.6")
        os.environ["TK_LIBRARY"] = str(root / ".build_tcl/tk8.6")
        self.root = tk.Tk()
        self.root.withdraw()
        def destroy_root():
            self.root.update_idletasks()
            self.root.destroy()
        self.addCleanup(destroy_root)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(patch("multi_instance.load_credentials", return_value={"account-a": {}, "account-b": {}}))

    def test_ticket_column_restores_and_updates_each_account_between_name_and_status(self):
        accounts = {'account-a': dict(username='user-a'), 'account-b': dict(username='user-b')}
        with patch('multi_instance.load_credentials', return_value=accounts):
            store = ProfileStore(self.directory.name)
            first = store.save(name='account-a', serial='device-a', account_alias='account-a')
            second = store.save(name='account-b', serial='device-b', account_alias='account-b')
            tickets = AccountTicketStore(self.directory.name)
            tickets.save(accounts['account-a'], 90)
            window = MultiInstanceManager(self.root, self.directory.name)
            window.withdraw()
            self.addCleanup(window._dispose)
            self.assertEqual(tuple(window.tabs['columns']), ('tickets', 'reserved_tickets', 'status'))
            self.assertEqual(window.tabs.heading('tickets', 'text'), '当前票数')
            self.assertEqual(window.tabs.heading('reserved_tickets', 'text'), '保留票数')
            self.assertEqual(window.tabs.set(first['id'], 'reserved_tickets'), '0')
            self.assertEqual(window.tabs.set(first['id'], 'tickets'), '90')
            self.assertEqual(window.tabs.set(second['id'], 'tickets'), '--')
            self.assertEqual(window.tabs.set(first['id'], 'status'), '未运行')
            # Another assistant publishes counts without changing the manager's
            # selection, profile configuration, or process heartbeat.
            tickets.save(accounts['account-a'], 84)
            tickets.save(accounts['account-b'], 0)
            window.after_cancel(window._timer)
            window._poll()
            self.finish_refresh(window)
            self.assertEqual(window.tabs.set(first['id'], 'tickets'), '84')
            self.assertEqual(window.tabs.set(second['id'], 'tickets'), '0')
            window.tabs.selection_set(first['id'])
            window._selected()
            window.alias_var.set('account-b')
            self.assertEqual(window.tabs.set(first['id'], 'tickets'), '0')
            window.alias_var.set('new-account')
            self.assertEqual(window.tabs.set(first['id'], 'tickets'), '--')
            accounts['account-b'] = dict(username='changed-user')
            window._refresh_ticket_counts()
            self.assertEqual(window.tabs.set(second['id'], 'tickets'), '--')

    def test_save_run_settings_and_copy_to_new_account_without_rebinding(self):
        store = ProfileStore(self.directory.name)
        source = store.save(name='a', serial='device-a', account_alias='account-a', auto_login=False)
        store.set_decision_source(source['id'], 'native')
        window = MultiInstanceManager(self.root, self.directory.name, check_updates=False)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.tabs.selection_set(source['id'])
        window._selected()
        atomic_json(store.directory(source['id']) / 'status.json', dict(profileId=source['id'], runToken='active',
                                                                        heartbeat=time.time(), state='running'))
        window.target_score_enabled_var.set(True)
        window.reserved_tickets_var.set('invalid')
        self.assertIsNone(window.save_profile())
        window.target_score_var.set('44000')
        self.assertIsNone(window.save_profile())
        window.reserved_tickets_var.set('8')
        saved = window.save_profile()
        self.assertEqual(window.tabs.set(source['id'], 'reserved_tickets'), '8')
        self.assertEqual(saved['target_score'], 44000)
        commands = list(store.directory(source['id']).glob('command.*.json'))
        self.assertEqual([json.loads(path.read_text()) for path in commands], [dict(operation='run_settings', runToken='active')])
        window.new_profile()
        self.assertEqual(window.reserved_tickets_var.get(), '0')
        self.assertFalse(window.target_score_enabled_var.get())
        window.serial_var.set('device-b')
        window.alias_var.set('account-b')
        window.copy_button.invoke()
        target = store.get(window.current_id)
        self.assertNotEqual(target['id'], source['id'])
        self.assertEqual((target['serial'], target['account_alias'], target['name']), ('device-b', 'account-b', 'account-b'))
        self.assertEqual((target['reserved_tickets'], target['target_score'], target['target_score_enabled'],
                          target['team_decision_source'], target['auto_login']), (8, 44000, True, 'native', False))
        self.assertFalse(store.finish_settings_copy(target['id'], 'old-token'))
        self.assertTrue(store.finish_settings_copy(target['id'], target['copied_settings']['token']))
        self.assertNotIn('copied_settings', store.get(target['id']))

    def test_left_tabs_restore_accounts_and_start_each_profile_independently(self):
        store = ProfileStore(self.directory.name)
        first = store.save(name="first", serial="emulator-5554", account_alias="account-a", auto_login=True)
        second = store.save(name="second", serial="emulator-5556", account_alias="account-b", auto_login=False)
        launcher = Mock(return_value=SimpleNamespace(poll=lambda: None))
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher,
                                      initial={key: value for key, value in first.items() if key != "id"})
        window.withdraw()
        self.addCleanup(window._dispose)
        self.assertEqual(window.tabs.selection(), ())
        self.assertEqual(window.editor.winfo_manager(), "")
        window.new_profile()
        self.assertEqual(window.editor.winfo_manager(), "pack")
        self.assertTrue(window.auto_login_var.get())
        for row in (first, second):
            window.tabs.selection_set(row["id"])
            window._selected()
            self.assertEqual(window.editor.winfo_manager(), "pack")
            self.assertEqual(window.serial_var.get(), row["serial"])
            self.assertEqual(window.alias_var.get(), row["account_alias"])
            self.assertEqual(window.auto_login_var.get(), row["auto_login"])
            window.operate("start")
        self.assertEqual(launcher.call_count, 2)
        self.assertEqual({call.args[0]["serial"] for call in launcher.call_args_list}, {"emulator-5554", "emulator-5556"})
        self.assertTrue(all(call.args[1] for call in launcher.call_args_list))

    def test_adb_choices_include_detected_and_saved_devices_and_preserve_typed_address(self):
        import adb_discovery
        self.enterContext(patch('adb_discovery.mumu_roots', return_value=[]))
        self.enterContext(patch('adb_discovery.mumu_endpoints', return_value=[]))
        self.enterContext(patch('adb_discovery._port_open', return_value=False))
        self.enterContext(patch('multi_instance.scan_adb_devices',
            side_effect=lambda adb, **kwargs: adb_discovery.scan_devices(adb, retry_delay=0, **kwargs)))
        store = ProfileStore(self.directory.name)
        store.save(name='saved', serial='127.0.0.1:16384')
        adb = Mock(devices=Mock(return_value=[('emulator-5554', 'device'), ('offline-device', 'offline')]))
        window = MultiInstanceManager(self.root, self.directory.name, adb=adb)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.new_profile()
        window.serial_var.set('192.0.2.55:5555')
        deadline = time.monotonic() + 2
        while window._device_refresh_busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertEqual(window.serial_var.get(), '192.0.2.55:5555')
        self.assertEqual(str(window.serial_combo['state']), 'normal')
        self.assertEqual(set(window.serial_combo['values']), {'emulator-5554', '127.0.0.1:16384'})
        window.name_var.set('typed')
        saved = window.save_profile()
        self.assertEqual(ProfileStore(self.directory.name).get(saved['id'])['serial'], '192.0.2.55:5555')

    def test_device_refresh_requested_while_busy_scans_the_latest_typed_address(self):
        entered, release = threading.Event(), threading.Event()
        snapshots = []
        def scan(_adb, **kwargs):
            snapshots.append(list(kwargs['addresses']))
            if len(snapshots) == 1:
                entered.set()
                release.wait(3)
                return [('old', 'device')]
            return [('new', 'device')]
        self.enterContext(patch('multi_instance.scan_adb_devices', side_effect=scan))
        window = MultiInstanceManager(self.root, self.directory.name, adb=Mock())
        window.withdraw()
        self.addCleanup(window._dispose)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(1))
        window.new_profile()
        window.serial_var.set('127.0.0.1:20921')
        window.refresh_devices()
        release.set()
        deadline = time.monotonic() + 4
        while window._device_refresh_busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertEqual(len(snapshots), 2)
        self.assertIn('127.0.0.1:20921', snapshots[1])
        self.assertEqual(window.serial_var.get(), '127.0.0.1:20921')
        self.assertEqual(tuple(window.serial_combo['values']), ('new',))

    def test_controls_follow_selected_worker_and_command_its_actual_state(self):
        store = ProfileStore(self.directory.name)
        first = store.save(name='account-a', serial='device-a', account_alias='account-a')
        second = store.save(name='account-b', serial='device-b', account_alias='account-b')
        def heartbeat(row, *, paused=False, hidden=False, state='running'):
            atomic_json(store.directory(row['id']) / 'status.json', dict(profileId=row['id'], runToken=row['id'],
                heartbeat=time.time(), state=state, label='运行中', recognitionPaused=paused, windowHidden=hidden))
        heartbeat(first, hidden=True)
        heartbeat(second)
        launcher = Mock()
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.tabs.selection_set(first['id']); window._selected()
        def labels():
            return [[str(button.cget('text')) for button in group.values()] for group in window._account_controls]
        self.assertEqual(labels(), [['启动当前', '停止', '暂停', '清除所有代理', '打开助手', '决策：Lanly109']] * 2)
        for operation in ('toggle_pause', 'toggle_window'):
            window._account_controls[0][operation].invoke()
        commands = list(store.directory(first['id']).glob('command.*.json'))
        self.assertEqual({json.loads(path.read_text(encoding='utf-8'))['operation'] for path in commands}, {'pause', 'show'})
        self.assertEqual(list(store.directory(second['id']).glob('command.*.json')), [])
        for path in commands:
            path.unlink()
        # Pausing login is independent of the task-state label, and no log change is required.
        heartbeat(first, paused=True, state='login')
        window._render_activity(store.status(first['id']))
        self.assertEqual(labels(), [['启动当前', '停止', '继续', '清除所有代理', '隐藏助手', '决策：Lanly109']] * 2)
        for operation in ('toggle_pause', 'toggle_window'):
            window._account_controls[1][operation].invoke()
        commands = list(store.directory(first['id']).glob('command.*.json'))
        self.assertEqual({json.loads(path.read_text(encoding='utf-8'))['operation'] for path in commands}, {'resume', 'hide'})
        window.tabs.selection_set(second['id']); window._selected()
        self.assertEqual(labels(), [['启动当前', '停止', '暂停', '清除所有代理', '隐藏助手', '决策：Lanly109']] * 2)
        before = store.path.read_bytes()
        window.alias_var.set('edited-account')
        self.assertTrue(window._account_controls[0]['start'].instate(['disabled']))
        self.assertTrue(window._account_controls[0]['clear_proxy'].instate(['disabled']))
        self.assertTrue(window._account_controls[0]['toggle_window'].instate(['!disabled']))
        window._account_controls[0]['toggle_window'].invoke()
        window._account_controls[0]['stop'].invoke()
        self.assertEqual({json.loads(path.read_text(encoding='utf-8'))['operation']
                          for path in store.directory(second['id']).glob('command.*.json')}, {'hide', 'stop'})
        self.assertEqual(store.path.read_bytes(), before)
        launcher.assert_not_called()
        window.new_profile()
        self.assertTrue(all(button.instate(['disabled']) for group in window._account_controls for button in group.values()))

    def test_sidebar_uses_local_account_name_and_no_custom_label_is_required(self):
        import tkinter as tk
        from tkinter import ttk
        store = ProfileStore(self.directory.name)
        old = store.save(name='old custom label', serial='emulator-5554', account_alias='account-a')
        window = MultiInstanceManager(self.root, self.directory.name)
        window.withdraw()
        self.addCleanup(window._dispose)
        self.assertEqual(window.tabs.item(old['id'], 'text'), 'account-a')
        def widgets(parent):
            for item in parent.winfo_children():
                yield item
                yield from widgets(item)
        self.assertFalse(any(isinstance(item, ttk.Label) and item.cget('text') == '标签名称' for item in widgets(window)))
        window.tabs.selection_set(old['id']); window._selected()
        window.alias_var.set('account-b')
        self.assertEqual(window.tabs.item(old['id'], 'text'), 'account-b')
        saved = window.save_profile()
        self.assertEqual(saved['name'], 'account-b')
        self.assertEqual(store.get(old['id'])['account_alias'], 'account-b')
        window.new_profile()
        window.alias_var.set('account-a')
        window.serial_var.set('emulator-5556')
        saved = window.save_profile()
        self.assertEqual(saved['name'], 'account-a')

    def test_selection_shows_each_accounts_own_operation_and_logs(self):
        store = ProfileStore(self.directory.name)
        first = store.save(name='ignored label', serial='emulator-5554', account_alias='account-a')
        second = store.save(name='another label', serial='emulator-5556', account_alias='account-b')
        for row, message in ((first, 'only account A log'), (second, 'only account B log')):
            atomic_json(store.directory(row['id']) / 'status.json', dict(profileId=row['id'], runToken=row['id'],
                heartbeat=time.time(), state='running', label='运行中', currentOperation='正在选择角色',
                accountAlias=row['account_alias'], deviceSerial=row['serial'], logRevision=1, logTail=[message]))
        window = MultiInstanceManager(self.root, self.directory.name)
        window.withdraw()
        self.addCleanup(window._dispose)
        for row, own, other in ((first, 'only account A log', 'only account B log'),
                                (second, 'only account B log', 'only account A log')):
            window.tabs.selection_set(row['id']); window._selected()
            self.assertEqual(window.editor.select(), str(window.activity_page))
            self.assertIn('正在选择角色', window.current_operation_var.get())
            text = window.activity_log.get('1.0', 'end')
            self.assertIn(own, text)
            self.assertNotIn(other, text)
            self.assertEqual(str(window.activity_log['state']), 'disabled')
        atomic_json(store.directory(second['id']) / 'status.json', dict(profileId=second['id'], runToken='new session',
            heartbeat=time.time(), state='running', label='运行中', currentOperation='进入商店',
            logRevision=2, logTail=['new session only']))
        window.after_cancel(window._timer); window._timer = None
        window._poll()
        self.finish_refresh(window)
        self.assertIn('进入商店', window.current_operation_var.get())
        self.assertIn('new session only', window.activity_log.get('1.0', 'end'))
        self.assertNotIn('only account B log', window.activity_log.get('1.0', 'end'))
        window.new_profile()
        self.assertEqual(window.editor.select(), str(window.config_page))
        self.assertNotIn('new session only', window.activity_log.get('1.0', 'end'))

    def test_slow_score_read_never_blocks_typing_or_displays_the_previous_account(self):
        store = ProfileStore(self.directory.name)
        first, second = [store.save(name=a, serial=a, account_alias=a) for a in ('account-a', 'account-b')]
        window = MultiInstanceManager(self.root, self.directory.name, check_updates=False)
        self.addCleanup(window._dispose)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def read(_path):
            score = 200
            if not started.is_set():
                started.set()
                release.wait(4)
                score = 100
            return [dict(id='fake', time=time.time(), score=score)]
        def shown():
            return [window.score_table.set(i, 'score') for i in window.score_table.get_children()]
        with patch('multi_instance.read_settlements', side_effect=read):
            window.tabs.selection_set(first['id'])
            window._selected()
            window.editor.select(window.scores_page)
            self.root.update()
            self.assertTrue(started.wait(2))
            window.tabs.selection_set(second['id'])
            window._selected()
            window.target_score_var.set('333')
            self.assertIn('配置未保存', window.save_state_var.get())
            self.assertEqual(shown(), [])
            release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and shown() != ['200']:
                self.root.update()
                self.assertNotIn('100', shown())
                time.sleep(.005)
            self.assertEqual(shown(), ['200'])
            self.assertEqual(window.target_score_var.get(), '333')

    def test_overlapping_log_tail_keeps_exact_text_including_multiline_entries(self):
        row = ProfileStore(self.directory.name).save(name='a', serial='a')
        window = MultiInstanceManager(self.root, self.directory.name, check_updates=False)
        self.addCleanup(window._dispose)
        window.tabs.selection_set(row['id'])
        window._selected()
        status = {'runToken': 'test', 'logTail': ['first\nextra', 'second', 'third']}
        window._render_activity(status)
        status['logTail'] = ['second', 'third', 'fourth\nmore']
        with patch.object(window.activity_log, 'delete', wraps=window.activity_log.delete) as deleted:
            window._render_activity(status)
        deleted.assert_called_once_with('1.0', '3.0')
        self.assertEqual(window.activity_log.get('1.0', 'end-1c'), '\n'.join(status['logTail']))

    def test_new_account_cannot_launch_until_explicitly_saved(self):
        launcher = Mock(return_value=SimpleNamespace(poll=lambda: 0))
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.new_profile()
        window.serial_var.set('emulator-5554')
        window.alias_var.set('account-a')
        self.assertTrue(all(button.instate(['disabled']) for button in window._launch_buttons))
        self.assertTrue(window.start_all_button.instate(['disabled']))
        self.assertIn('未保存', window.save_state_var.get())
        self.assertEqual(window.tabs.bind('<Double-1>'), '')
        for operation in ('start', 'show'):
            window.operate(operation)
        window.operate_all('start')
        launcher.assert_not_called()
        self.assertFalse(window.store.path.exists())
        saved = window.save_profile()
        self.assertIsNotNone(saved)
        self.assertTrue(all(button.instate(['!disabled']) for button in window._launch_buttons))
        self.assertTrue(window.start_all_button.instate(['!disabled']))
        with patch.object(window.store, 'save', side_effect=AssertionError('launch must not save')):
            window.operate('start')
        launcher.assert_called_once_with(saved, True)

    def test_each_configuration_change_requires_save_but_stop_does_not_save(self):
        store = ProfileStore(self.directory.name)
        saved = store.save(name='account-a', serial='emulator-5554', account_alias='account-a', auto_login=True)
        launcher = Mock(return_value=SimpleNamespace(poll=lambda: 0))
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        for field, value in (('serial', 'emulator-5556'), ('account_alias', 'account-b'), ('auto_login', False)):
            with self.subTest(field=field):
                window.tabs.selection_set(saved['id']); window._selected()
                before = store.path.read_bytes()
                variable = {'serial': window.serial_var, 'account_alias': window.alias_var,
                            'auto_login': window.auto_login_var}[field]
                variable.set(value)
                self.root.update()
                self.assertEqual(variable.get(), value)
                self.assertTrue(all(button.instate(['disabled']) for button in window._launch_buttons))
                self.assertTrue(window.start_all_button.instate(['disabled']))
                calls = launcher.call_count
                for operation in ('start', 'show'):
                    window.operate(operation)
                    window.operate(operation, saved)
                window.operate_all('start')
                self.assertEqual(launcher.call_count, calls)
                self.assertEqual(window._batch_timers, [])
                with patch.object(window.store, 'command', return_value=True) as command:
                    for operation in ('pause', 'resume', 'stop'):
                        window.operate(operation)
                        command.assert_called_with(saved['id'], operation)
                self.assertEqual(store.path.read_bytes(), before)
                saved = window.save_profile()
                self.assertEqual(saved[field], value)
                self.assertTrue(all(button.instate(['!disabled']) for button in window._launch_buttons))
                with patch.object(window.store, 'save', side_effect=AssertionError('launch must not save')):
                    window.operate('start')
                self.assertEqual(launcher.call_count, calls + 1)
                self.assertEqual(launcher.call_args.args[0][field], value)

    def test_batch_start_uses_saved_profiles_and_reloads_changes_before_launch(self):
        store = ProfileStore(self.directory.name)
        first = store.save(name='account-a', serial='emulator-5554', account_alias='account-a')
        second = store.save(name='account-b', serial='emulator-5556', account_alias='account-b')
        launcher = Mock(return_value=SimpleNamespace(poll=lambda: 0))
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        callbacks = []
        def schedule(delay, callback):
            callbacks.append(callback)
            return 'pending-test-launch'
        with patch.object(window, 'after', side_effect=schedule):
            window.operate_all('start')
        self.assertEqual(len(callbacks), 2)
        updated = store.save(identity=second['id'], name='account-b', serial='emulator-5558', account_alias='account-b')
        before = store.path.read_bytes()
        with patch.object(window.store, 'save', side_effect=AssertionError('batch launch must not save')):
            for callback in callbacks:
                callback()
        window._batch_timers.clear()
        self.assertEqual([call.args[0] for call in launcher.call_args_list], [first, updated])
        self.assertEqual(store.path.read_bytes(), before)

    def test_deleted_configuration_cannot_be_recreated_by_starting(self):
        store = ProfileStore(self.directory.name)
        saved = store.save(name='account-a', serial='emulator-5554', account_alias='account-a')
        launcher = Mock()
        window = MultiInstanceManager(self.root, self.directory.name, launcher=launcher)
        window.withdraw()
        self.addCleanup(window._dispose)
        window.tabs.selection_set(saved['id']); window._selected()
        store.delete(saved['id'])
        window.operate('start')
        window.operate('start', saved)
        launcher.assert_not_called()
        self.assertEqual(store.load(), [])
        self.assertIn('删除', window.detail_var.get())


class ManagedActivityTests(unittest.TestCase):
    def test_hide_and_show_target_one_worker_without_stopping_its_monitor(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(directory)
            row = store.save(name='account-a', serial='device-a', account_alias='account-a')
            other = store.save(name='account-b', serial='device-b', account_alias='account-b')
            app = SimpleNamespace(_managed_profile=row, _managed_run_token='generation-A',
                _managed_connection_queue=queue.Queue(), _managed_start_generation=0,
                _auto_login_pending=None, _auto_login_last_error='', _recognition_paused=False,
                monitor_thread=Mock(is_alive=lambda: True), latest_analysis={},
                operation_label=Mock(cget=lambda key: '正在刷取'), _managed_log_buffer=RecentLogBuffer(),
                cfg=SimpleNamespace(data={'autopcr': {'account_alias': 'account-a'}}),
                serial_var=SimpleNamespace(get=lambda: 'device-a'), withdraw=Mock(), deiconify=Mock(),
                lift=Mock(), focus_force=Mock(), stop_monitor=Mock(), _managed_start=Mock(), on_close=Mock())
            with patch.object(app_module, 'USER_DIR', Path(directory)):
                App._poll_managed_instance_once(app)
                self.assertTrue(store.command(row['id'], 'hide'))
                self.assertEqual(list(store.directory(other['id']).glob('command.*.json')), [])
                App._poll_managed_instance_once(app)
                app.withdraw.assert_called_once()
                app.stop_monitor.assert_not_called()
                self.assertTrue(store.status(row['id'])['windowHidden'])
                self.assertEqual(store.status(row['id'])['state'], 'running')
                self.assertTrue(store.command(row['id'], 'show'))
                App._poll_managed_instance_once(app)
                app.deiconify.assert_called_once()
                app.stop_monitor.assert_not_called()
                self.assertFalse(store.status(row['id'])['windowHidden'])
                self.assertTrue(store.command(row['id'], 'start'))
                App._poll_managed_instance_once(app)
                app._managed_start.assert_called_once()
                self.assertEqual(app.withdraw.call_count, 2)
                self.assertTrue(store.status(row['id'])['windowHidden'])
                app.stop_monitor.assert_not_called()
                App.on_window_close(app)
                App._poll_managed_instance_once(app)
                self.assertEqual(app.withdraw.call_count, 3)
                self.assertTrue(store.status(row['id'])['windowHidden'])
                self.assertEqual(store.status(row['id'])['state'], 'running')
                app.stop_monitor.assert_not_called()
                app.on_close.assert_not_called()
                self.assertTrue(store.command(row['id'], 'show'))
                App._poll_managed_instance_once(app)
                self.assertFalse(store.status(row['id'])['windowHidden'])
                self.assertTrue(store.command(row['id'], 'close'))
                App._poll_managed_instance_once(app)
                app.on_close.assert_called_once()

    def test_window_close_exits_a_directly_started_assistant(self):
        app = SimpleNamespace(_managed_profile=None, withdraw=Mock(), on_close=Mock())
        App.on_window_close(app)
        app.on_close.assert_called_once()
        app.withdraw.assert_not_called()

    def test_worker_log_buffer_is_thread_safe_bounded_and_clears_on_context_change(self):
        gc.collect()
        buffer = RecentLogBuffer(limit=20, line_limit=100)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda index: buffer.append(str(index) + 'x' * 200), range(80)))
        revision, lines = buffer.snapshot()
        self.assertEqual(revision, 80)
        self.assertEqual(len(lines), 20)
        self.assertTrue(all(len(line) == 100 for line in lines))
        buffer.clear()
        self.assertEqual(buffer.snapshot(), (81, []))

    def test_heartbeat_publishes_current_ui_operation_and_only_its_own_log_buffer(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(directory)
            row = store.save(name='account', serial='device-a', account_alias='account-a')
            buffer = RecentLogBuffer()
            buffer.append('[12:00:00] account A operation')
            app = SimpleNamespace(_managed_profile=row, _managed_run_token='generation-A',
                _managed_connection_queue=queue.Queue(), _managed_start_generation=0,
                _auto_login_pending=None, _auto_login_last_error='', _recognition_paused=False,
                monitor_thread=Mock(is_alive=lambda: True), latest_analysis={'operation': 'older operation'},
                operation_label=Mock(cget=lambda key: '当前正在选择角色'), _managed_log_buffer=buffer,
                cfg=SimpleNamespace(data={'autopcr': {'account_alias': 'account-a'}}),
                serial_var=SimpleNamespace(get=lambda: 'device-a'))
            with patch.object(app_module, 'USER_DIR', Path(directory)):
                App._poll_managed_instance_once(app)
            status = store.status(row['id'])
            self.assertEqual(status['currentOperation'], '当前正在选择角色')
            self.assertEqual(status['logTail'], ['[12:00:00] account A operation'])
            self.assertEqual(status['accountAlias'], 'account-a')
            # A manual opening operation is live even before the recognition loop starts.
            app.monitor_thread = None
            app.autopcr_page = SimpleNamespace(_busy=True, status_var=SimpleNamespace(get=lambda: '正在读取开局地图'))
            with patch.object(app_module, 'USER_DIR', Path(directory)):
                App._poll_managed_instance_once(app)
            status = store.status(row['id'])
            self.assertEqual(status['state'], 'opening')
            self.assertEqual(status['currentOperation'], '正在读取开局地图')


if __name__ == "__main__":
    unittest.main()
