"""Verify ownership-scoped cleanup and persistent diagnostics without any game."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from labyrinth_proxy import LabyrinthProxyProcess
from runtime_support import OwnedProcessJob

FLAGS = 0x08000000 if os.name == 'nt' else 0
ROOT = Path(__file__).resolve().parent.parent


class RuntimeSupportTests(unittest.TestCase):
    def test_windowless_native_trace_and_python_error_are_saved_outside_bundle(self):
        script = '''
import faulthandler, sys
from pathlib import Path
from runtime_support import install_runtime_diagnostics
sys.stdout = sys.stderr = None
path = install_runtime_diagnostics(Path(sys.argv[1]), "test")
print("native initialization started", flush=True)
faulthandler.dump_traceback(file=sys.stderr)
raise RuntimeError("synthetic initialization failure")
'''
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run([sys.executable, '-c', script, directory], cwd=ROOT,
                                     capture_output=True, timeout=15, creationflags=FLAGS)
            self.assertNotEqual(process.returncode, 0)
            files = list(Path(directory).glob('crash_test_*.log'))
            self.assertEqual(len(files), 1)
            text = files[0].read_text(encoding='utf-8')
            self.assertIn('native initialization started', text)
            self.assertIn('synthetic initialization failure', text)
            self.assertIn('Current thread', text)

    @unittest.skipUnless(os.name == 'nt', 'Windows job lifetime')
    def test_closing_job_stops_only_the_owned_child(self):
        processes = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                     creationflags=FLAGS) for _ in range(2)]
        job = None
        try:
            job = OwnedProcessJob(processes[0]._handle)
            job.close()
            processes[0].wait(timeout=3)
            self.assertIsNone(processes[1].poll())
        finally:
            if job is not None:
                job.close()
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=3)

    @unittest.skipUnless(os.name == 'nt', 'Windows job lifetime')
    def test_abnormal_owner_exit_also_reaps_worker(self):
        script = '''
import os, subprocess, sys
from runtime_support import OwnedProcessJob
p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], creationflags=0x08000000)
job = OwnedProcessJob(p._handle)
print(p.pid, flush=True)
sys.stdin.readline()
os._exit(17)
'''
        owner = subprocess.Popen([sys.executable, '-c', script], cwd=ROOT, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=FLAGS)
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        api.OpenProcess.restype = ctypes.c_void_p
        api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        api.WaitForSingleObject.restype = ctypes.c_ulong
        api.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = None
        try:
            pid = int(owner.stdout.readline().strip())
            handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only.
            self.assertTrue(handle)
            owner.stdin.write('exit\n')
            owner.stdin.flush()
            self.assertEqual(owner.wait(timeout=5), 17)
            self.assertEqual(api.WaitForSingleObject(handle, 3000), 0)
        finally:
            if handle:
                api.CloseHandle(handle)
            if owner.poll() is None:
                owner.terminate()
                owner.wait(timeout=3)
            for stream in (owner.stdin, owner.stdout, owner.stderr):
                stream.close()

    def test_proxy_cleanup_closes_job_even_if_launcher_already_exited(self):
        proxy = LabyrinthProxyProcess(progress_path=ROOT/'unused.json', raw_capture_path=ROOT/'unused.body',
                                      addon_path=ROOT/'labyrinth_mitm_addon.py', confdir=ROOT)
        process = Mock()
        process.poll.return_value = 0
        job = Mock()
        proxy.process, proxy._process_job = process, job
        proxy.stop()
        job.close.assert_called_once()
        process.wait.assert_called_once_with(timeout=3)
        self.assertIsNone(proxy.process)
        self.assertIsNone(proxy._process_job)


if __name__ == '__main__':
    unittest.main()
