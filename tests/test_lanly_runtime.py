from pathlib import Path
import hashlib
import json
import shutil
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import lanly_runtime


class LanlyRuntimeTests(unittest.TestCase):
    def setUp(self):
        job_patch = patch('runtime_support.OwnedProcessJob')
        job_patch.start()
        self.addCleanup(job_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'app with spaces'
        self.bundle = self.root / 'integrations' / 'lanly109'
        (self.bundle / 'models').mkdir(parents=True)
        (self.bundle / 'config').mkdir()
        (self.bundle / 'data').mkdir()
        (self.bundle / 'labyrinth_server.exe').write_bytes(b'fake-executable')
        (self.bundle / 'data' / 'game_catalog.json').write_text('{}')
        manifest = {'format': 'labyrinth_single_onnx_v2', 'files': {}}
        for name in ('transformer.onnx', 'critic.onnx', 'metadata.json', 'export_verification.json'):
            data = name.encode()
            (self.bundle / 'models' / name).write_bytes(data)
            manifest['files'][name] = hashlib.sha256(data).hexdigest()
        (self.bundle / 'models' / 'manifest.json').write_text(json.dumps(manifest))
        self.write_bundle_index()
        config = dict(server={}, model={}, policies={
            'team': {}, 'unit_choice_targets': {'boss_targets': {
                '3': {'parties': 1, 'weight': 3}, '5': {'parties': 3, 'weight': 2}}}})
        (self.bundle / 'config' / 'labyrinth.json').write_text(json.dumps(config))
        self.state = Path(self.temp.name) / 'account private state'
        self.addCleanup(lanly_runtime.close_lanly_runtime)

    def write_bundle_index(self):
        files = {name: hashlib.sha256((self.bundle / name).read_bytes()).hexdigest()
                 for name in ('labyrinth_server.exe', 'data/game_catalog.json', 'models/manifest.json')}
        (self.bundle / 'UPSTREAM_VERSION.json').write_text(json.dumps(dict(version='v1.1', files=files)))

    def test_rejects_old_network_or_manifest(self):
        stale = self.bundle / 'models' / 'decoder.onnx'
        stale.write_bytes(b'old')
        with self.assertRaises(lanly_runtime.LanlyRuntimeError):
            lanly_runtime._verify_models(self.bundle)
        stale.unlink()
        manifest = self.bundle / 'models' / 'manifest.json'
        data = json.loads(manifest.read_text())
        data['format'] = 'labyrinth_single_onnx_v1'
        manifest.write_text(json.dumps(data))
        self.write_bundle_index()
        with self.assertRaises(lanly_runtime.LanlyRuntimeError):
            lanly_runtime._verify_models(self.bundle)

    def test_rejects_mismatched_release_files(self):
        for name in ('models/transformer.onnx', 'data/game_catalog.json', 'labyrinth_server.exe'):
            with self.subTest(name=name):
                path = self.bundle / name
                original = path.read_bytes()
                path.write_bytes(b'mismatched')
                with self.assertRaises(lanly_runtime.LanlyRuntimeError):
                    lanly_runtime._verify_models(self.bundle)
                path.write_bytes(original)

    def test_private_service_uses_own_loopback_port_and_config_and_cleans_up(self):
        process = MagicMock()
        process.poll.return_value = None
        def start_owned(args, **kwargs):
            port = args[args.index('--port') + 1]
            kwargs['stdout'].write(f'Listening on 127.0.0.1:{port}/labyrinth/decision\n'.encode())
            return process
        with patch('lanly_runtime.subprocess.Popen', side_effect=start_owned) as launch, \
                patch('lanly_runtime.socket.create_connection'):
            url = lanly_runtime.ensure_lanly_runtime(self.root, self.state,
                dict(third_boss_party_count=3, max_retries=7))
            self.assertTrue(url.startswith('http://127.0.0.1:'))
            self.assertTrue(url.endswith('/labyrinth/decision'))
            self.assertNotIn(':8081/', url)
            args, kwargs = launch.call_args
            self.assertIsInstance(args[0], list)
            self.assertEqual(Path(kwargs['cwd']).resolve(), self.bundle.resolve())
            self.assertNotIn('shell', kwargs)
            config_path = Path(args[0][args[0].index('--config') + 1])
            self.assertTrue(config_path.is_relative_to(self.state.resolve()))
            config = json.loads(config_path.read_text(encoding='utf-8'))
            self.assertFalse(config['model']['use_gpu'])
            self.assertEqual(config['policies']['team']['battle_retry']['max_retries'], 7)
            self.assertEqual(config['policies']['team']['third_boss_party_count'], 3)
            self.assertEqual(config['policies']['unit_choice_targets']['boss_targets']['3']['parties'], 1)
            self.assertEqual(lanly_runtime.ensure_lanly_runtime(self.root, self.state,
                             dict(third_boss_party_count=3, max_retries=7)), url)
            self.assertEqual(launch.call_count, 1)
            lanly_runtime.close_lanly_runtime(self.root, self.state)
            process.terminate.assert_called_once()
            process.wait.assert_called_once()

    def test_corrupt_model_is_rejected_before_starting(self):
        (self.bundle / 'models' / 'critic.onnx').write_bytes(b'corrupted')
        with patch('lanly_runtime.subprocess.Popen') as launch:
            with self.assertRaisesRegex(lanly_runtime.LanlyRuntimeError, '校验失败'):
                lanly_runtime.ensure_lanly_runtime(self.root, self.state)
            launch.assert_not_called()

    def test_dead_service_releases_log_file_and_does_not_return_url(self):
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state)
        process = MagicMock()
        process.poll.return_value = 2
        with patch('lanly_runtime.subprocess.Popen', return_value=process):
            with self.assertRaisesRegex(lanly_runtime.LanlyRuntimeError, '启动失败'):
                runtime.start()
        self.assertIsNone(runtime.process)
        self.assertIsNone(runtime.output)
        self.assertIsNone(runtime.endpoint)

    def test_a_foreign_listener_cannot_satisfy_owned_service_readiness(self):
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state)
        process = MagicMock()
        process.poll.return_value = None
        with patch('lanly_runtime.subprocess.Popen', return_value=process), \
                patch('lanly_runtime.socket.create_connection') as connect:
            with self.assertRaisesRegex(lanly_runtime.LanlyRuntimeError, '启动超时'):
                runtime.start(timeout=0.1)
            connect.assert_not_called()
        process.terminate.assert_called_once()

    def test_invalid_configuration_cannot_enable_external_bind_or_unbounded_workers(self):
        for options in ({'threads': 0}, {'max_retries': -1}, {'third_boss_party_count': 4},
                        {'on_limit': 'other'}, {'candidates': True}, {'candidates': 129},
                        {'candidates': 1024}, {'use_gpu': 'false'}):
            with self.assertRaises(lanly_runtime.LanlyRuntimeError):
                lanly_runtime.LanlyRuntime(self.root, self.state, options)

    def test_actual_two_party_boss_setting_does_not_corrupt_independent_recruit_targets(self):
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state, {'third_boss_party_count': 2})
        process = MagicMock()
        process.poll.return_value = None
        def launch(args, **kwargs):
            port = args[args.index('--port') + 1]
            kwargs['stdout'].write(f'Listening on 127.0.0.1:{port}/labyrinth/decision\n'.encode())
            return process
        with patch('lanly_runtime.subprocess.Popen', side_effect=launch), \
                patch('lanly_runtime.socket.create_connection'):
            runtime.start()
        config = json.loads((runtime.state_dir / 'labyrinth.json').read_text(encoding='utf-8'))
        self.assertEqual(config['policies']['team']['third_boss_party_count'], 2)
        self.assertEqual(config['policies']['unit_choice_targets']['boss_targets'], {
            '3': {'parties': 1, 'weight': 3}, '5': {'parties': 3, 'weight': 2}})
        runtime.close()

    def test_invalid_recruit_goal_is_reported_with_its_path_before_launch_even_if_disabled(self):
        path = self.bundle / 'config' / 'labyrinth.json'
        config = json.loads(path.read_text())
        config['policies']['unit_choice_targets']['enabled'] = False
        config['policies']['unit_choice_targets']['boss_targets']['3']['parties'] = 2
        path.write_text(json.dumps(config))
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state)
        with patch('lanly_runtime.subprocess.Popen') as launch:
            with self.assertRaisesRegex(lanly_runtime.LanlyRuntimeError,
                    r'unit_choice_targets\.boss_targets\.3\.parties 应为 1 或 3') as caught:
                runtime.start()
        self.assertFalse(caught.exception.retryable)
        launch.assert_not_called()

    def test_native_config_rejection_is_specific_nonretryable_and_ignores_old_log(self):
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state)
        runtime.state_dir.mkdir(parents=True)
        (runtime.state_dir / 'service.log').write_text('[ERROR] previous unrelated failure\n')
        process = MagicMock()
        process.poll.return_value = 2
        def launch(*args, **kwargs):
            kwargs['stdout'].write('[ERROR] Invalid labyrinth config: 首领目标队伍数应为 1 或 3\n'.encode())
            return process
        with patch('lanly_runtime.subprocess.Popen', side_effect=launch):
            with self.assertRaises(lanly_runtime.LanlyRuntimeError) as caught:
                runtime.start()
        self.assertIn('首领目标队伍数应为 1 或 3', str(caught.exception))
        self.assertIn('配置错误不会自动重试', str(caught.exception))
        self.assertNotIn('previous unrelated failure', str(caught.exception))
        self.assertFalse(caught.exception.retryable)
        self.assertIsNone(runtime.output)
        self.assertIsNone(runtime.process)

    def test_unexpected_child_exit_keeps_bounded_transient_retry_and_its_new_reason(self):
        runtime = lanly_runtime.LanlyRuntime(self.root, self.state)
        process = MagicMock()
        process.poll.return_value = 2
        def launch(*args, **kwargs):
            kwargs['stdout'].write(b'[ERROR] local port bind failed\n')
            return process
        with patch('lanly_runtime.subprocess.Popen', side_effect=launch):
            with self.assertRaises(lanly_runtime.LanlyRuntimeError) as caught:
                runtime.start()
        self.assertTrue(caught.exception.retryable)
        self.assertIn('local port bind failed', str(caught.exception))

    def test_planner_does_not_retry_a_deterministic_native_configuration_error(self):
        from lanly_planner import AsyncLanlyPlanner
        from tests.test_lanly_team_decision import state
        failure = lanly_runtime.LanlyRuntimeError('Invalid labyrinth config: specific goal error')
        factory = MagicMock(side_effect=failure)
        clock = [0.]
        planner = AsyncLanlyPlanner(self.root, self.state, runtime_factory=factory, clock=lambda: clock[0])
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = planner.poll(101, state(), 'run')
            if result['action'] != 'pending':
                break
            time.sleep(.001)
        self.assertEqual(result['action'], 'error')
        self.assertIn('specific goal error', result['message'])
        self.assertNotIn('自动重试', result['message'])
        clock[0] = 10000.
        for _ in range(20):
            self.assertEqual(planner.poll(101, state(), 'run'), result)
        factory.assert_called_once()

    def test_portable_runtime_and_source_are_included_in_existing_update_format(self):
        from app_update import write_version
        from build_incremental_update import build_update
        base = Path(self.temp.name) / 'base'
        target = Path(self.temp.name) / 'target'
        base.mkdir()
        (base / '自动黎明界.exe').write_bytes(b'old')
        write_version(base, '4.46.10')
        shutil.copytree(base, target)
        write_version(target, '4.46.11')
        portable = target / '_internal' / 'integrations' / 'lanly109'
        shutil.copytree(self.bundle, portable)
        (portable / 'UPSTREAM_SOURCE_v1.1.zip').write_bytes(b'public corresponding source')
        result = build_update(base, target, Path(self.temp.name) / 'package')
        with zipfile.ZipFile(result['package']) as archive:
            names = archive.namelist()
            self.assertIn('files/_internal/integrations/lanly109/labyrinth_server.exe', names)
            self.assertIn('files/_internal/integrations/lanly109/models/critic.onnx', names)
            self.assertIn('files/_internal/integrations/lanly109/UPSTREAM_SOURCE_v1.1.zip', names)
        self.assertEqual(lanly_runtime.runtime_directory(target), portable.resolve())


if __name__ == '__main__':
    unittest.main()
