"""A single atomic preference governs new battles without sharing game state."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lanly_gpu_settings import SharedLanlyGpuSettings
from lanly_integration import planner_for
from lanly_settings import DEFAULT_SETTINGS
from liming_maze_assistant import App


class SharedGpuStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = SharedLanlyGpuSettings(self.root)

    def test_migration_uses_common_saved_value_once_then_device_caches_cannot_override(self):
        legacy = self.root / 'config/system.json'
        legacy.parent.mkdir()
        legacy.write_text(json.dumps({'monitor': {'lanly_use_gpu': True}}))
        original = legacy.read_bytes()
        self.assertTrue(self.store.ensure())
        self.assertEqual(legacy.read_bytes(), original)
        legacy.write_text(json.dumps({'monitor': {'lanly_use_gpu': False}}))
        self.assertTrue(SharedLanlyGpuSettings(self.root).ensure())
        self.store.set(False)
        self.assertFalse(SharedLanlyGpuSettings(self.root).read())

    def test_invalid_values_or_damaged_files_never_replace_last_saved_bytes(self):
        self.store.set(True)
        original = self.store.path.read_bytes()
        for value in (0, 1, 'false', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.set(value)
            self.assertEqual(self.store.path.read_bytes(), original)
        self.store.path.write_text('{"schemaVersion":1,"useGpu":"false"}')
        damaged = self.store.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.ensure()
        with self.assertRaises(ValueError):
            self.store.set(False)
        self.assertEqual(self.store.path.read_bytes(), damaged)

    def test_write_failure_preserves_shared_setting_for_every_reader(self):
        self.store.set(True)
        with patch('lanly_gpu_settings.atomic_json', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.store.set(False)
        self.assertTrue(SharedLanlyGpuSettings(self.root).read())

    def test_transient_windows_read_conflict_is_retried_but_permanent_denial_is_bounded(self):
        self.store.set(True)
        stream = self.store.path.open('rb')
        original_open = Path.open
        gpu_open = Mock(side_effect=[PermissionError('sharing'), stream])
        def open_selected(path,*args,**kwargs):
            return gpu_open(*args,**kwargs) if path == self.store.path else original_open(path,*args,**kwargs)
        with patch('pathlib.Path.open', autospec=True, side_effect=open_selected):
            with patch('lanly_gpu_settings.time.sleep') as delay:
                self.assertTrue(self.store.read())
                delay.assert_called_once()
        gpu_open = Mock(side_effect=PermissionError('denied'))
        with patch('pathlib.Path.open', autospec=True, side_effect=open_selected):
            with patch('lanly_gpu_settings.time.sleep'):
                with self.assertRaises(PermissionError):
                    self.store.read()
        self.assertEqual(gpu_open.call_count, 6)

    def test_writer_waits_for_another_stores_open_reader_then_saves_without_sharing_denial(self):
        self.store.set(False)
        entered,release,written = threading.Event(),threading.Event(),threading.Event()
        errors,observed = [],[]
        class PausedReader(SharedLanlyGpuSettings):
            def _read_file(self):
                with self.path.open('rb') as stream:
                    entered.set()
                    release.wait(3)
                    return json.loads(stream.read())['useGpu']
        other = PausedReader(self.root)
        def reader():
            try:
                observed.append(other.read())
            except Exception as exc:
                errors.append(exc)
        def writer():
            try:
                SharedLanlyGpuSettings(self.root).set(True)
            except Exception as exc:
                errors.append(exc)
            finally:
                written.set()
        readers = threading.Thread(target=reader)
        writers = threading.Thread(target=writer)
        readers.start()
        try:
            self.assertTrue(entered.wait(1))
            writers.start()
            # Longer than atomic_replace's complete six-attempt retry budget.
            self.assertFalse(written.wait(.5),'writer escaped the shared read lock')
        finally:
            release.set()
            readers.join(2)
            if writers.ident is not None:
                writers.join(2)
        self.assertFalse(errors, errors)
        self.assertEqual(observed,[False])
        self.assertTrue(written.is_set())
        self.assertFalse(readers.is_alive())
        self.assertFalse(writers.is_alive())
        self.assertTrue(self.store.read())

    def test_independent_readers_only_observe_complete_boolean_preferences_during_writes(self):
        self.store.ensure()
        errors, values = [], []
        release = threading.Event()
        def reader():
            other = SharedLanlyGpuSettings(self.root)
            while not release.is_set():
                try:
                    values.append(other.read())
                except Exception as exc:
                    errors.append(exc)
        workers = [threading.Thread(target=reader) for _ in range(2)]
        for worker in workers:
            worker.start()
        try:
            for index in range(24):
                self.store.set(index % 2 == 0)
        finally:
            release.set()
            for worker in workers:
                worker.join(3)
        self.assertFalse(errors, errors)
        self.assertTrue(values)
        self.assertTrue(all(type(value) is bool for value in values))
        self.assertFalse(any(worker.is_alive() for worker in workers))


class SharedGpuApplicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.settings = SharedLanlyGpuSettings(self.root)
        self.settings.ensure()

    def app(self, *, active=False):
        cfg = SimpleNamespace(data={'monitor': dict(DEFAULT_SETTINGS)}, save=Mock(),
                              shared_lanly_gpu_settings=SharedLanlyGpuSettings(self.root))
        snapshot = dict(DEFAULT_SETTINGS)
        app = SimpleNamespace(cfg=cfg, _shared_lanly_gpu_settings=cfg.shared_lanly_gpu_settings,
            _shared_lanly_gpu_seen=False, lanly_use_gpu_var=Mock(),
            lanly_settings_page=SimpleNamespace(sync_saved_gpu=Mock()),
            _auto_team_session_active=active, log=Mock(),
            engine=SimpleNamespace(_lanly_planner=Mock(), _lanly_battle_settings=snapshot,
                                   _lanly_settings_battle_identity='current'))
        app._on_lanly_settings_changed = lambda: App._on_lanly_settings_changed(app)
        return app

    def test_two_assistants_apply_the_same_manager_value_but_keep_active_battle_snapshots(self):
        first, second = self.app(active=True), self.app(active=True)
        first_snapshot = first.engine._lanly_battle_settings
        second_snapshot = second.engine._lanly_battle_settings
        self.settings.set(True)
        self.assertTrue(App._sync_shared_lanly_gpu(first))
        self.assertTrue(App._sync_shared_lanly_gpu(second))
        for app, snapshot in ((first, first_snapshot), (second, second_snapshot)):
            self.assertTrue(app.cfg.data['monitor']['lanly_use_gpu'])
            app.lanly_settings_page.sync_saved_gpu.assert_called_once_with(True)
            app.cfg.save.assert_not_called()
            self.assertIs(app.engine._lanly_battle_settings, snapshot)
            app.engine._lanly_planner.invalidate.assert_not_called()
        self.assertIsNot(first.engine._lanly_planner, second.engine._lanly_planner)

    def test_top_shortcut_writes_only_shared_gpu_and_other_assistant_can_observe_it(self):
        first, second = self.app(), self.app()
        original = deepcopy(first.cfg.data['monitor'])
        self.assertTrue(App.set_lanly_use_gpu(first, True))
        self.assertTrue(self.settings.read())
        self.assertTrue(App._sync_shared_lanly_gpu(second))
        self.assertEqual(first.cfg.data['monitor'], dict(original, lanly_use_gpu=True))
        first.cfg.save.assert_not_called()
        first.engine._lanly_planner.invalidate.assert_called_once()

    def test_new_battle_reads_latest_global_value_even_before_ui_poll_and_keeps_other_options(self):
        app = self.app(active=True)
        app.cfg.data['monitor']['lanly_threads'] = 3
        app.engine.cfg = app.cfg
        app.engine._lanly_battle_settings = None
        planner = planner_for(app.engine, 'program', 'state', 'battle-a')
        self.assertFalse(planner.options['use_gpu'])
        self.settings.set(True)
        self.assertFalse(planner_for(app.engine, 'program', 'state', 'battle-a').options['use_gpu'])
        self.assertFalse(app.cfg.data['monitor']['lanly_use_gpu'])
        planner_for(app.engine, 'program', 'state', 'battle-b')
        self.assertTrue(planner.options['use_gpu'])
        self.assertEqual(planner.options['threads'], 3)

    def test_device_cache_reload_cannot_override_an_existing_shared_preference(self):
        app = self.app()
        self.settings.set(True)
        App._sync_shared_lanly_gpu(app, notify=False)
        app.cfg.data['monitor']['lanly_use_gpu'] = False
        self.assertTrue(App._sync_shared_lanly_gpu(app, notify=False))
        self.assertTrue(app.cfg.data['monitor']['lanly_use_gpu'])
        self.assertTrue(self.settings.read())


if __name__ == '__main__':
    unittest.main()
