"""Two processes, both using the shipped bytecode. No physical device or game access."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk

from verify_results import ROOT, CLIENT, VERSION, ClientModules, check

sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')

def worker(identity):
    modules = ClientModules(manager=False)
    sys.meta_path.insert(0, modules)
    from liming_maze_assistant import App, USER_DIR
    from multi_instance import ProfileStore, atomic_json
    from native_opening import NativeOpeningClient
    from tests.test_multi_account_manager import AutomaticLoginTests
    check({'multi_instance', 'liming_maze_assistant', 'native_opening'} <= set(modules.loaded),
          'Missing shipped assistant modules')
    home = Path(os.environ['LIMING_MAZE_USER_DATA_DIR'])
    check(home == Path(USER_DIR), 'Unexpected user directory')
    app = AutomaticLoginTests().app()
    app._managed_run_token = 'new-517-worker'
    app._managed_profile = ProfileStore(home).get(identity)
    app._managed_connection_queue = queue.Queue()
    app._managed_start_generation = 0
    app.latest_analysis = {}
    app.autopcr_page.selected_server = SimpleNamespace(id='cn-bilibili')
    app._managed_start = lambda: App._managed_start(app)
    app._apply_managed_play_settings = Mock()
    app.withdraw = Mock()
    app.device_combo = {}
    app.serial_var.set = Mock()
    app.adb = SimpleNamespace(devices=lambda: [('device-a', 'device')])
    session = SimpleNamespace(logged_in=True, _sdk_session=object(), labyrinth_ticket_count=31,
        profile={'device_serial': 'device-a'}, game_server=app.autopcr_page.selected_server,
        request=Mock(return_value={'labyrinth_point': 0}))
    actions = []
    def login():
        actions.append(app._auto_login_pending['action'])
        app.autopcr_page.client = NativeOpeningClient(session, 'account-a')
        app.autopcr_page.client.current_opening()
    app.autopcr_page.login.side_effect = login
    App._restore_login_verification(app, app._managed_profile)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        App._poll_managed_instance_once(app)
        app._poll_automatic_login()
        if app.start_monitor.called:
            check((home / 'manual-start').is_file(), 'Unexpected start during verification')
            check(actions == ['verify_only'], 'Unexpected login or continuation')
            app.start_monitor.assert_called_once()
            app._start_autopcr_reroll.assert_not_called()
            session.request.assert_called_once_with('labyrinth/top')
            atomic_json(home/'child-result.json', dict(pid=os.getpid(), requests=['labyrinth/top'],
                worker_binary=modules.binary, worker_module=modules.shipped_path('liming_maze_assistant'),
                shared_module=modules.shipped_path('multi_instance'),
                logins=actions, start_calls=app.start_monitor.call_count, reroll_calls=0))
            return
        if (home/'abort').exists():
            return
        time.sleep(.05)
    raise TimeoutError('Missing IPC command')

def manager(home):
    modules = ClientModules(manager=True)
    sys.meta_path.insert(0, modules)
    from multi_instance import MultiInstanceManager, ProfileStore, atomic_json
    check('multi_instance' in modules.loaded, 'Manager source fallback')
    store = ProfileStore(home)
    row = store.save(name='Restart fixture', serial='device-a', account_alias='account-a')
    identity = row['id']
    atomic_json(store.verification_path(row), {'server':'cn-bilibili'})
    atomic_json(store.directory(identity)/'status.json',
        dict(profileId=identity, runToken='previous-worker', state='closed', heartbeat=time.time()))
    children = []
    def launch(actual, start):
        check(not start and actual['id'] == identity and not children, 'Invalid launch intent')
        # On Windows venv's python.exe is a forwarding stub. Launch the actual
        # interpreter so we can verify the manager's child PID binding directly.
        env = dict(os.environ, PYTHONPATH=str(ROOT/'.build_venv/Lib/site-packages'))
        p = subprocess.Popen([sys._base_executable, '-B', '-X', 'utf8', __file__, identity], cwd=ROOT, env=env)
        children.append(p)
        return p
    owner = tk.Tk()
    owner.withdraw()
    with (patch('multi_instance.load_credentials', return_value={'account-a':{}}),
          patch.object(MultiInstanceManager, 'refresh_devices')):
        win = MultiInstanceManager(owner, home, launcher=launch, program_dir=CLIENT, check_updates=False)
        win.withdraw()
        try:
            win.refresh_profiles(select=identity)
            button = win._account_controls[0]['start']
            check(button.cget('text') == '验证核对' and button.instate(['!disabled']), 'Inert offline button')
            button.invoke()
            check(len(children) == 1, 'No worker')
            child = children[0]
            deadline = time.monotonic() + 40
            last = None
            while time.monotonic() < deadline:
                owner.update()
                check(child.poll() is None, 'Worker exited during verification')
                status = win._statuses.get(identity) or {}
                progress = (status.get('pid'), status.get('label'), bool(status.get('verificationRevision')),
                            identity in win._verification_launches)
                if last != progress:
                    print('Worker PID from Popen:', child.pid, 'status:', progress, flush=True)
                    last = progress
                if status.get('pid'):
                    check(status['pid'] == child.pid, 'Worker PID differs from Popen')
                if status.get('label') == '已核对':
                    break
                time.sleep(.04)
            check(status.get('label') == '已核对' and status.get('pid') == child.pid,
                  'Worker did not verify: ' + str(status.get('detail')))
            check(not store.verification_path(row).exists(), 'Verification marker remains')
            check(button.cget('text') == '启动当前' and button.instate(['!disabled']), 'Start did not recover')
            (home/'manual-start').touch()
            button.invoke()
            check(child.wait(12) == 0, 'Worker did not start')
            result = json.loads((home/'child-result.json').read_text('utf8'))
            check(result['worker_binary'] == modules.binary and
                  result['shared_module'] == modules.shipped_path('multi_instance'),
                  'Manager and worker used different launcher or account bytecode')
            result.update(ok=True, version=VERSION, login_and_adb='simulated', manager_binary=modules.binary,
                          shared_status_and_commands='two live processes in isolated data directory')
            atomic_json(ROOT/'build'/f'V{VERSION}-restart-integration.json', result)
            print(result)
        finally:
            (home/'abort').touch()
            for p in children:
                p.wait(12)
            win._dispose()
            owner.destroy()

if __name__ == '__main__':
    if len(sys.argv) == 2:
        worker(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory(dir=ROOT/'build', prefix='restart-test-517-') as temp:
            os.environ['LIMING_MAZE_USER_DATA_DIR'] = temp
            os.environ['LIMING_MAZE_LEGACY_HOME'] = str(Path(temp)/'empty-legacy')
            shutil.copytree(CLIENT/'config', Path(temp)/'config')
            manager(Path(temp))
