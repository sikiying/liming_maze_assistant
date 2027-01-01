"""Lanly settings remain validated, device-scoped and independent of game work."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as app_module
from liming_maze_assistant import App, ConfigManager
from lanly_settings import DEFAULT_SETTINGS
from lanly_settings_page import LanlySettingsPage


class LanlySettingsPageTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.cfg = SimpleNamespace(data={'monitor': dict(DEFAULT_SETTINGS, native_option='keep'),
                                        'autopcr': {'account_alias': 'account-a'}},
                                   device_serial='device-a', _save_lock=threading.RLock(), save=Mock())
        self.changed = Mock()
        self.open_timing = Mock()
        self.checker = Mock(return_value={'ready': True, 'message': '模型检查通过'})
        self.page = LanlySettingsPage(self.root, config=self.cfg, on_change=self.changed,
                                      service_check=self.checker, on_open_timing=self.open_timing)
        self.page.pack(fill='both', expand=True)
        self.root.update_idletasks()
        self.addCleanup(self.page.destroy)

    def finish_check(self):
        deadline = time.monotonic() + 3
        while self.page._check_running and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(self.page._check_running)

    def test_invalid_draft_never_mutates_or_saves_configuration(self):
        original = deepcopy(self.cfg.data)
        self.page.fields['lanly_candidates'].set('0')
        self.assertFalse(self.page.save_settings())
        self.assertEqual(self.cfg.data, original)
        self.cfg.save.assert_not_called()
        self.changed.assert_not_called()
        self.page.fields['lanly_candidates'].set('64')
        self.page.endpoint_mode_var.set('custom')
        self.page.fields['lanly_endpoint'].set('')
        self.assertFalse(self.page.save_settings())
        self.assertFalse(self.page.check_service())
        self.checker.assert_not_called()

    def test_candidates_widget_uses_native_limit_but_real_boss_two_party_option_remains(self):
        pending, widgets = [self.page], []
        while pending:
            widget = pending.pop()
            widgets.append(widget)
            pending.extend(widget.winfo_children())
        candidates = next(widget for widget in widgets if widget.winfo_class() == 'TSpinbox'
            and str(widget.cget('textvariable')) == str(self.page.fields['lanly_candidates']))
        self.assertEqual(int(float(candidates.cget('to'))), 128)
        parties = next(widget for widget in widgets if widget.winfo_class() == 'TCombobox'
            and str(widget.cget('textvariable')) == str(self.page.fields['lanly_third_boss_party_count']))
        self.assertEqual(tuple(parties.cget('values')), ('1', '2', '3'))
        self.page.fields['lanly_candidates'].set('129')
        self.assertFalse(self.page.save_settings())
        self.assertIn('128', self.page.status_var.get())
        self.cfg.save.assert_not_called()

    def test_disk_save_failure_rolls_back_all_settings_without_losing_draft(self):
        original = deepcopy(self.cfg.data)
        self.cfg.save.side_effect = OSError('disk unavailable')
        self.page.fields['lanly_candidates'].set('128')
        self.page.fields['lanly_use_gpu'].set(True)
        self.assertFalse(self.page.save_settings())
        self.assertEqual(self.cfg.data, original)
        self.assertEqual(self.page.fields['lanly_candidates'].get(), '128')
        self.assertTrue(self.page.is_dirty())
        self.changed.assert_not_called()

    def test_valid_save_normalizes_values_preserves_other_settings_and_notifies_once(self):
        changes = dict(lanly_candidates='128', lanly_threads='4', lanly_use_gpu=True,
                       lanly_third_boss_party_count='2', lanly_on_limit='manual',
                       lanly_endpoint='http://localhost:8081/')
        self.page.endpoint_mode_var.set('custom')
        for key, value in changes.items():
            self.page.fields[key].set(value)
        self.cfg.data['monitor']['battle_failure_retry_limit'] = 7
        self.assertTrue(self.page.save_settings())
        self.assertEqual(self.cfg.data['monitor']['lanly_candidates'], 128)
        self.assertEqual(self.cfg.data['monitor']['lanly_endpoint'], 'http://localhost:8081')
        self.assertEqual(self.cfg.data['monitor']['battle_failure_retry_limit'], 7)
        self.assertEqual(self.cfg.data['monitor']['native_option'], 'keep')
        self.cfg.save.assert_called_once()
        self.changed.assert_called_once_with()
        self.assertFalse(self.page.is_dirty())

    def test_retry_limit_belongs_to_timing_page_and_never_enters_the_lanly_draft(self):
        self.assertNotIn('battle_failure_retry_limit', self.page.fields)
        button = next(child for frame in self.page.winfo_children()
                      for child in frame.winfo_children() if isinstance(child, ttk.Button)
                      and child.cget('text') == '28. 等待时间与校验次数')
        button.invoke()
        self.open_timing.assert_called_once_with()
        self.cfg.data['monitor']['battle_failure_retry_limit'] = 0
        self.assertFalse(self.page.is_dirty())
        self.page.restore_defaults()
        self.assertNotIn('battle_failure_retry_limit', self.page.draft_settings())
        self.assertTrue(self.page.save_settings())
        self.assertEqual(self.cfg.data['monitor']['battle_failure_retry_limit'], 0)
        self.assertFalse(self.page.is_dirty())

    def test_shared_gpu_callback_only_runs_for_changed_gpu_and_notifies_once_per_save(self):
        shared = Mock()
        self.page.on_gpu_save = shared
        self.page.fields['lanly_candidates'].set('128')
        self.assertTrue(self.page.save_settings())
        shared.assert_not_called()
        self.assertEqual(self.changed.call_count, 1)
        self.page.fields['lanly_use_gpu'].set(True)
        self.assertTrue(self.page.save_settings())
        shared.assert_called_once_with(True)
        self.assertEqual(self.changed.call_count, 2)
        self.page.fields['lanly_candidates'].set('96')
        self.assertTrue(self.page.save_settings())
        shared.assert_called_once_with(True)
        self.assertEqual(self.changed.call_count, 3)
        self.assertEqual(self.cfg.save.call_count, 3)

    def test_shared_gpu_failure_rolls_back_disk_and_monitor_keeps_drafts_and_does_not_notify(self):
        original = deepcopy(self.cfg.data['monitor'])
        saved = []
        self.cfg.save.side_effect = lambda: saved.append(deepcopy(self.cfg.data['monitor']))
        self.page.on_gpu_save = Mock(side_effect=OSError('shared unavailable'))
        self.page.fields['lanly_candidates'].set('128')
        self.page.fields['lanly_use_gpu'].set(True)
        self.assertFalse(self.page.save_settings())
        self.page.on_gpu_save.assert_called_once_with(True)
        self.assertEqual(len(saved), 2)
        self.assertTrue(saved[0]['lanly_use_gpu'])
        self.assertEqual(saved[1], original)
        self.assertEqual(self.cfg.data['monitor'], original)
        self.assertEqual(self.page.fields['lanly_candidates'].get(), '128')
        self.assertTrue(self.page.fields['lanly_use_gpu'].get())
        self.assertTrue(self.page.is_dirty())
        self.changed.assert_not_called()
        self.assertIn('恢复原设置', self.page.status_var.get())

    def test_local_rollback_failure_is_explicit_and_never_notifies_task(self):
        original = deepcopy(self.cfg.data['monitor'])
        self.cfg.save.side_effect = [None, OSError('rollback disk error')]
        self.page.on_gpu_save = Mock(side_effect=OSError('shared unavailable'))
        self.page.fields['lanly_use_gpu'].set(True)
        self.assertFalse(self.page.save_settings())
        self.assertEqual(self.cfg.data['monitor'], original)
        self.assertIn('恢复本地已保存设置也失败', self.page.status_var.get())
        self.changed.assert_not_called()

    def test_unedited_gpu_draft_preserves_new_shared_gpu_while_saving_other_parameters(self):
        self.page.on_gpu_save = Mock()
        self.page.fields['lanly_candidates'].set('128')
        # The management window changed the shared value after this page was
        # loaded. Its stale GPU field was not explicitly edited by the user.
        self.cfg.data['monitor']['lanly_use_gpu'] = True
        self.assertFalse(self.page.fields['lanly_use_gpu'].get())
        self.assertTrue(self.page.save_settings())
        self.page.on_gpu_save.assert_not_called()
        self.assertTrue(self.cfg.data['monitor']['lanly_use_gpu'])
        self.assertTrue(self.page.fields['lanly_use_gpu'].get())
        self.assertTrue(self.page._loaded['lanly_use_gpu'])
        self.assertEqual(self.cfg.data['monitor']['lanly_candidates'], 128)
        self.assertFalse(self.page.is_dirty())
        self.changed.assert_called_once()

    def test_default_button_only_changes_draft_until_saved(self):
        self.page.fields['lanly_candidates'].set('128')
        self.assertTrue(self.page.save_settings())
        self.cfg.save.reset_mock()
        self.changed.reset_mock()
        self.page.restore_defaults()
        self.assertEqual(self.cfg.data['monitor']['lanly_candidates'], 128)
        defaults = dict(DEFAULT_SETTINGS, lanly_auto_third_boss=True)
        self.assertEqual(self.page.draft_settings(), {key: defaults[key] for key in self.page.fields})
        self.cfg.save.assert_not_called()
        self.changed.assert_not_called()

    def test_dirty_device_a_draft_cannot_be_saved_into_device_b(self):
        self.page.fields['lanly_candidates'].set('999')
        self.cfg.device_serial = 'device-b'
        self.cfg.data['autopcr']['account_alias'] = 'account-b'
        self.cfg.data['monitor'].update(DEFAULT_SETTINGS, lanly_candidates=32)
        self.assertFalse(self.page.save_settings())
        self.assertEqual(self.cfg.data['monitor']['lanly_candidates'], 32)
        self.assertEqual(self.page.fields['lanly_candidates'].get(), '32')
        self.cfg.save.assert_not_called()
        self.assertIn('变化', self.page.status_var.get())

    def test_toolbar_gpu_save_preserves_other_drafts_and_only_updates_gpu_baseline(self):
        self.page.fields['lanly_candidates'].set('128')
        self.page.fields['lanly_threads'].set('4')
        self.page.endpoint_mode_var.set('custom')
        self.page.fields['lanly_endpoint'].set('http://localhost:18081')
        baseline = deepcopy(self.page._loaded)
        revision = self.page._revision
        self.cfg.data['monitor']['lanly_use_gpu'] = True
        self.assertTrue(self.page.sync_saved_gpu(True))
        self.assertTrue(self.page.fields['lanly_use_gpu'].get())
        self.assertEqual(self.page.fields['lanly_candidates'].get(), '128')
        self.assertEqual(self.page.fields['lanly_threads'].get(), '4')
        self.assertEqual(self.page.fields['lanly_endpoint'].get(), 'http://localhost:18081')
        self.assertEqual(self.page.endpoint_mode_var.get(), 'custom')
        self.assertEqual(self.page._loaded, dict(baseline, lanly_use_gpu=True))
        self.assertEqual(self.page._revision, revision+1)
        self.assertTrue(self.page.is_dirty())
        self.cfg.save.assert_not_called()
        self.changed.assert_not_called()

    def test_toolbar_gpu_sync_reloads_new_device_before_updating_its_gpu_field(self):
        self.page.fields['lanly_candidates'].set('999')
        self.cfg.device_serial = 'device-b'
        self.cfg.data['autopcr']['account_alias'] = 'account-b'
        self.cfg.data['monitor'].update(DEFAULT_SETTINGS, lanly_candidates=32, lanly_use_gpu=True)
        self.assertTrue(self.page.sync_saved_gpu(True))
        self.assertEqual(self.page.fields['lanly_candidates'].get(), '32')
        self.assertTrue(self.page.fields['lanly_use_gpu'].get())
        self.assertEqual(self.page._loaded_context, ('device-b','account-b'))
        self.assertFalse(self.page.is_dirty())
        self.cfg.save.assert_not_called()
        self.changed.assert_not_called()

    def test_toolbar_gpu_change_invalidates_running_service_check_without_saving_drafts(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def check(_settings):
            entered.set()
            release.wait(2)
            return {'ready': True, 'message': 'OLD GPU RESULT'}
        self.page.service_check = check
        self.assertTrue(self.page.check_service())
        self.assertTrue(entered.wait(1))
        self.cfg.data['monitor']['lanly_use_gpu'] = True
        self.page.sync_saved_gpu(True)
        self.assertIn('忽略', self.page.status_var.get())
        release.set()
        self.finish_check()
        self.assertNotIn('OLD GPU RESULT', self.page.status_var.get())
        self.assertIn('忽略', self.page.status_var.get())
        self.cfg.save.assert_not_called()

    def test_toolbar_gpu_sync_rejects_non_boolean_values_without_changing_page(self):
        revision, baseline = self.page._revision, deepcopy(self.page._loaded)
        for value in (1,0,'true','false',None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.page.sync_saved_gpu(value)
        self.assertEqual(self.page._revision, revision)
        self.assertEqual(self.page._loaded, baseline)
        self.assertFalse(self.page.fields['lanly_use_gpu'].get())

    def test_service_check_uses_unsaved_snapshot_on_worker_without_configuration_mutation(self):
        main_thread = threading.get_ident()
        calls = []
        def check(settings):
            calls.append((threading.get_ident(), settings))
            return {'ready': True, 'message': '独立模型检查通过'}
        self.page.service_check = check
        self.page.fields['lanly_candidates'].set('128')
        self.cfg.data['monitor']['battle_failure_retry_limit'] = 3
        original = deepcopy(self.cfg.data)
        self.assertTrue(self.page.check_service())
        self.finish_check()
        self.assertNotEqual(calls[0][0], main_thread)
        self.assertEqual(calls[0][1]['lanly_candidates'], 128)
        self.assertEqual(calls[0][1]['battle_failure_retry_limit'], 3)
        self.assertEqual(self.cfg.data, original)
        self.cfg.save.assert_not_called()
        self.changed.assert_not_called()
        self.assertIn('检查通过', self.page.status_var.get())

    def test_draft_or_device_change_discards_old_service_check_result(self):
        for change in ('draft', 'device', 'retry_limit'):
            with self.subTest(change=change):
                self.page.reload_settings()
                entered, release = threading.Event(), threading.Event()
                def check(_settings):
                    entered.set()
                    release.wait(2)
                    return {'ready': True, 'message': 'OLD DEVICE RESULT'}
                self.page.service_check = check
                self.assertTrue(self.page.check_service())
                self.assertTrue(entered.wait(1))
                self.assertFalse(self.page.check_service())
                if change == 'draft':
                    self.page.fields['lanly_threads'].set('8')
                elif change == 'retry_limit':
                    self.cfg.data['monitor']['battle_failure_retry_limit'] = 4
                else:
                    self.cfg.device_serial = 'new-device'
                release.set()
                self.finish_check()
                self.assertNotIn('OLD DEVICE RESULT', self.page.status_var.get())
                self.assertIn('忽略', self.page.status_var.get())

    def test_service_error_is_reported_and_destroyed_page_never_receives_tk_worker_calls(self):
        self.page.service_check = Mock(side_effect=RuntimeError('service unavailable'))
        self.assertTrue(self.page.check_service())
        self.finish_check()
        self.assertIn('service unavailable', self.page.status_var.get())
        release = threading.Event()
        def held_check(_settings):
            release.wait(2)
            return {'ready': True}
        self.page.service_check = held_check
        self.assertTrue(self.page.check_service())
        worker = self.page._check_worker
        self.page.close()
        release.set()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(self.page._check_timer)


class LanlySettingsDevicePersistenceTests(unittest.TestCase):
    def test_all_settings_restore_independently_for_two_devices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = ConfigManager(root / 'config.json')
            first.bind_device('device-a')
            values = dict(lanly_candidates=128, lanly_threads=4, lanly_use_gpu=True,
                          lanly_third_boss_party_count=2, lanly_on_limit='manual',
                          battle_failure_retry_limit=7, lanly_endpoint='http://localhost:8081')
            first.data['monitor'].update(values)
            first.save()
            second = ConfigManager(root / 'config.json')
            second.bind_device('device-b')
            self.assertEqual({key: second.data['monitor'][key] for key in DEFAULT_SETTINGS}, DEFAULT_SETTINGS)
            second.save()
            restored = ConfigManager(root / 'config.json')
            restored.bind_device('device-a')
            self.assertEqual({key: restored.data['monitor'][key] for key in values}, values)


class LanlySettingsMenuTests(unittest.TestCase):
    def test_actual_app_menu_builds_visible_lanly_settings_tab_without_loading_accounts(self):
        root = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root / '.build_tcl/tk8.6')
        app = App.__new__(App)
        tk.Tk.__init__(app)
        app.withdraw()
        self.addCleanup(app.destroy)
        app.cfg = SimpleNamespace(data={'monitor': dict(DEFAULT_SETTINGS), 'menu_visibility': {}, 'autopcr': {}},
                                  path=Path('fixture-settings/config.json'), save=Mock())
        app._managed_profile, app._screen_w = None, 1280
        app.serial_var = tk.StringVar(master=app, value='fixture-device')
        app.log, app.open_multi_instance_manager = Mock(), Mock()
        app._on_notebook_tab_changed = Mock()
        for name in dir(App):
            if name.startswith('_build_'):
                setattr(app, name, Mock())
        app._build_lanly_settings_tab = MethodType(App._build_lanly_settings_tab, app)
        with patch.object(app_module, 'UpdateStatusBar', side_effect=lambda parent, **_kwargs: ttk.Frame(parent)):
            App._build_ui(app)
        self.assertIn('lanly_settings', app._tab_keys)
        self.assertEqual(app._tab_labels['lanly_settings'], '27. Lanly109 决策设置')
        self.assertIn(str(app._tab_pages['lanly_settings']), app.notebook.tabs())
        self.assertIsInstance(app.lanly_settings_page, LanlySettingsPage)
        App._select_tab(app, 'lanly_settings')
        self.assertEqual(app.notebook.select(), str(app._tab_pages['lanly_settings']))
        app.notebook.forget(app._tab_pages['lanly_settings'])
        App._show_lanly_settings(app)
        self.assertEqual(app.notebook.select(), str(app._tab_pages['lanly_settings']))
        app.update_idletasks()


if __name__ == '__main__':
    unittest.main()
