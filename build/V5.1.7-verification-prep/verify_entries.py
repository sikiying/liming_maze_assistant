"""Verify single-launcher dispatch in a new interpreter for each invocation.

Run with .build_venv's Python 3.11, -B -X utf8. No EXE is launched here.
The packaged code runs through run_entry and argument parsing. The actual
manager window, crash logger and external process creation are intercepted.
"""
import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import json
import marshal
import multiprocessing
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import types
from unittest.mock import Mock, patch

from verify_results import BOOTSTRAP, CLIENT, MAIN_ENTRY, MANAGER_ENTRY, ROOT, VERSION, ClientModules, check


BLOCKED = {MAIN_ENTRY, 'cv2', 'ocr_process', 'rapidocr_onnxruntime', 'onnxruntime',
           'native_game_session', 'mitmproxy', 'stall_diagnostics',
           'selected_portrait_match', 'team_pick_receipt', 'boss_edge_portrait'}


PROBES = {
    'manager': [],
    'manager-check': ['--manager-runtime-check'],
    'assistant': ['--managed-profile', 'probe-only', '--managed-start'],
    'assistant-check': ['--runtime-check'],
    'proxy': ['--mitmdump-child'],
}


class WorkerReached(Exception):
    pass


class ManagerOnly:
    """Stop an unexpected assistant or OCR startup before it can do any work."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname in BLOCKED:
            raise RuntimeError('Unexpected no-argument import: ' + fullname)


def probe(mode):
    manager = mode in ('manager', 'manager-check')
    loader = ClientModules(manager=manager)
    binary = CLIENT / loader.binary
    code = marshal.loads(loader.exe.extract(BOOTSTRAP))
    module = types.ModuleType('__main__')
    module.__file__ = str(CLIENT / '_internal' / (BOOTSTRAP + '.py'))
    sys.modules['__main__'] = module
    sys.meta_path[:0] = [ManagerOnly(), loader] if manager else [loader]
    sys.executable = str(binary)
    sys.argv = [str(binary), *PROBES[mode]]
    sys.frozen = True
    sys._MEIPASS = str(CLIENT / '_internal')
    check(BLOCKED.isdisjoint(sys.modules), 'Expected a clean process without assistant imports')
    import runtime_support

    calls = []
    manager_stub = Mock(return_value=False)
    runtime_stub = Mock(return_value=0)
    worker = loader.get_code(MAIN_ENTRY) if not manager else None

    def intercept(frame, event, arg):
        if event != 'call':
            return
        name = frame.f_code.co_name
        origin = frame.f_globals.get('__name__')
        if origin == MANAGER_ENTRY and name == 'run_entry':
            check(freeze.call_count == 1, 'Manager entry preceded freeze_support')
            check(frame.f_globals['run_manager'].__module__ == MANAGER_ENTRY,
                  'Manager implementation is from a different module')
            frame.f_globals['run_manager'] = manager_stub
            frame.f_globals['runtime_check'] = runtime_stub
            calls.append('manager')
        elif origin == MANAGER_ENTRY and name in ('run_manager', 'runtime_check'):
            raise RuntimeError('Unintercepted manager window or self-check')
        elif not manager and origin == '__main__' and name == '<module>' and frame.f_code == worker:
            # runpy selected the shipped worker module. Stop before the first
            # instruction so the probe never starts a real worker or proxy.
            check(freeze.call_count == 1 and sys.argv[1:] == PROBES[mode], 'Worker arguments or dispatch order')
            check(frame.f_globals['__loader__'] is loader and
                  frame.f_globals['__spec__'].origin == str(loader.paths[MAIN_ENTRY]),
                  'Worker did not use the selected shipped bytecode')
            calls.append('worker')
            raise WorkerReached

    with (patch.object(runtime_support, 'install_runtime_diagnostics') as diagnostics,
          patch.object(multiprocessing, 'freeze_support', wraps=multiprocessing.freeze_support) as freeze,
          patch.object(runpy, 'run_module', wraps=runpy.run_module) as worker_entry,
          patch.object(subprocess, 'Popen', side_effect=AssertionError('Unexpected child process')) as child,
          patch('tkinter.Tk', side_effect=AssertionError('Unexpected Tk root')) as window):
        sys.setprofile(intercept)
        try:
            exec(code, module.__dict__)
        except SystemExit as status:
            check(manager and status.code == 0, f'Unexpected exit: {status.code!r}')
        except WorkerReached:
            check(not manager, 'Manager started a worker')
        else:
            raise RuntimeError('Expected manager SystemExit or a worker dispatch')
        finally:
            sys.setprofile(None)
        freeze.assert_called_once_with()
        child.assert_not_called()
        window.assert_not_called()
        if manager:
            check(calls == ['manager'], 'Did not reach manager run_entry exactly once')
            worker_entry.assert_not_called()
            if mode == 'manager':
                manager_stub.assert_called_once_with()
                runtime_stub.assert_not_called()
                logs = Path(os.environ['LIMING_MAZE_USER_DATA_DIR']) / 'logs'
            else:
                check(sys.argv[1:] == ['--runtime-check'], 'Runtime check flag was not translated')
                runtime_stub.assert_called_once_with()
                manager_stub.assert_not_called()
                logs = CLIENT / 'logs'
            diagnostics.assert_called_once_with(logs, 'manager')
            check({MANAGER_ENTRY, 'multi_instance', 'team_portrait_settings', 'shared_toggle_settings',
                   'mumu_ipc_toggle', 'runtime_support', 'app_update'} <= set(loader.loaded),
                  'Manager dependencies did not load from client bytecode')
            check(sys.modules['app_update'].APP_VERSION == VERSION, 'Unexpected frozen version')
            check(BLOCKED.isdisjoint(sys.modules), 'Manager initialized game modules')
        else:
            check(calls == ['worker'], 'Unexpected assistant dispatch')
            worker_entry.assert_called_once_with(MAIN_ENTRY, run_name='__main__', alter_sys=True)
            diagnostics.assert_not_called()
            manager_stub.assert_not_called()
            runtime_stub.assert_not_called()
    with binary.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    target = MANAGER_ENTRY if manager else MAIN_ENTRY
    return dict(binary=loader.binary, sha256=digest, entry='CArchive/' + BOOTSTRAP, mode=mode,
                manager_origin='_internal/' + MANAGER_ENTRY + '.pyc' if manager else None,
                target='_internal/' + target + '.pyc', argv=PROBES[mode], manager_calls=manager_stub.call_count,
                self_check_calls=runtime_stub.call_count, worker_calls=worker_entry.call_count,
                freeze_support_calls=freeze.call_count, diagnostics_role='manager' if manager else None,
                assistant_initialized=False, game_actions=False, frozen_modules=sorted(loader.loaded), ok=True)


def run():
    reports = []
    for name in PROBES:
        with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='entry-517-') as temp:
            env = dict(os.environ, LIMING_MAZE_USER_DATA_DIR=temp,
                       LIMING_MAZE_LEGACY_HOME=str(Path(temp) / 'legacy'), PYTHONDONTWRITEBYTECODE='1')
            process = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(Path(__file__).resolve()),
                                      '--probe', name], env=env, cwd=temp, timeout=60, check=True,
                                     stdout=subprocess.PIPE, encoding='utf-8')
            report = json.loads(process.stdout)
            check(report['ok'], 'Failed startup probe for ' + name)
            reports.append(report)
            print(report['binary'], name, '->', report['target'], 'OK', flush=True)
    output = ROOT / 'build' / (CLIENT.name + '-default-entry.json')
    result = dict(version=VERSION, checked_at=datetime.now(timezone.utc).isoformat(),
                  ok=True, mode='single CArchive launcher + external pyc', executables=reports)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', choices=tuple(PROBES), help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.probe:
        with redirect_stdout(sys.stderr):
            result = probe(options.probe)
        print(json.dumps(result, ensure_ascii=False))
    else:
        run()
