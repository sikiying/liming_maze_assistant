import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from labyrinth_proxy import LabyrinthProxyProcess
from liming_maze_assistant import _run_embedded_mitmdump


class ProxyOutputTests(unittest.TestCase):
    def test_embedded_child_gbk_streams_reach_utf8_reader_without_mojibake(self):
        message = 'EX/Boss通关记录上传已启用：http://example.invalid/api/records；配置=E:\\客户端\\config\\battle_records.json'
        raw_output, raw_error = io.BytesIO(), io.BytesIO()
        output = io.TextIOWrapper(raw_output, encoding='gbk')
        error = io.TextIOWrapper(raw_error, encoding='gbk')
        self.addCleanup(output.close)
        self.addCleanup(error.close)
        def mitmdump(_args):
            print('LIMING_PROXY_RECORD ' + message, flush=True)
            return 0
        with patch('sys.stdout', output), patch('sys.stderr', error), \
             patch('mitmproxy.tools.main.mitmdump', side_effect=mitmdump):
            self.assertEqual(_run_embedded_mitmdump(), 0)
        logs = []
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            proxy = LabyrinthProxyProcess(progress_path=base/'progress.json', raw_capture_path=base/'raw',
                                          addon_path=base/'addon.py', confdir=base/'ca', logger=logs.append)
            process = SimpleNamespace(stdout=io.StringIO(raw_output.getvalue().decode('utf-8')),
                                      poll=lambda: None)
            proxy._read_output(process)
        self.assertEqual(logs, [message])
        self.assertEqual(error.encoding, 'utf-8')

    def test_child_overrides_inherited_legacy_output_encoding(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            addon = base/'addon.py'
            addon.touch()
            proxy = LabyrinthProxyProcess(progress_path=base/'progress.json', raw_capture_path=base/'raw',
                                          addon_path=addon, confdir=base/'ca')
            process = SimpleNamespace(poll=lambda: None, _handle=1)
            with patch('labyrinth_proxy.importlib.util.find_spec', return_value=object()), \
                 patch.object(proxy, '_find_mitmdump', return_value=base/'mitmdump.exe'), \
                 patch('labyrinth_proxy.subprocess.Popen', return_value=process) as popen, \
                 patch('labyrinth_proxy.OwnedProcessJob'), \
                 patch('labyrinth_proxy.threading.Thread'), \
                 patch.object(proxy._ready_event, 'is_set', return_value=True), \
                 patch('labyrinth_proxy.socket.create_connection'), \
                 patch.dict('os.environ', {'PYTHONIOENCODING': 'gbk'}):
                proxy.start()
            self.assertEqual(popen.call_args.kwargs['env']['PYTHONIOENCODING'], 'utf-8')

    def test_readiness_acknowledges_only_the_current_owned_child(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            proxy = LabyrinthProxyProcess(progress_path=base/'progress.json', raw_capture_path=base/'raw',
                                          addon_path=base/'addon.py', confdir=base/'ca')
            proxy._ready_token = 'a' * 32
            wrong = SimpleNamespace(stdout=io.StringIO('LIMING_PROXY_READY ' + 'b' * 32 + '\n'),
                                    poll=lambda: None)
            proxy._read_output(wrong)
            self.assertFalse(proxy._ready_event.is_set())
            owned = SimpleNamespace(stdout=io.StringIO('LIMING_PROXY_READY ' + 'a' * 32 + '\n'),
                                    poll=lambda: None)
            proxy._read_output(owned)
            self.assertTrue(proxy._ready_event.is_set())

    def test_addon_running_hook_acknowledges_launch_without_touching_game_state(self):
        from labyrinth_mitm_addon import LabyrinthMitmAddon
        addon = object.__new__(LabyrinthMitmAddon)
        with patch.dict('os.environ', {'LIMING_MAZE_PROXY_READY_TOKEN': 'a' * 32}), \
                patch('builtins.print') as emit:
            addon.running()
        emit.assert_called_once_with('LIMING_PROXY_READY ' + 'a' * 32, flush=True)


if __name__ == '__main__':
    unittest.main()
