"""Account manager entry. Only account worker processes load the game and OCR code."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk

from app_update import APP_VERSION, MANAGER_EXECUTABLE, client_executable, is_update_installing
from adb_discovery import parse_devices
from multi_instance import MultiInstanceManager
from user_storage import initialize_user_storage, user_data_directory


def application_dir():
    return Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent


class ManagerAdbClient:
    def __init__(self, root, data_root=None):
        self.root = Path(root).resolve()
        self.data_root = Path(data_root or root).resolve()

    def executable(self):
        for relative in ('adb/adb.exe', 'adb.exe', '_internal/adb/adb.exe'):
            local = self.root / relative
            if local.is_file():
                return str(local)
        for relative in ('config/system.json', 'liming_maze_config.json'):
            path = self.data_root / relative
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            value = str(data.get('monitor', {}).get('adb_path') or '').strip()
            if value and value != 'adb':
                configured = Path(value).expanduser()
                return str(configured if configured.is_absolute() else self.root / configured)
        return 'adb'

    def run(self, args, timeout=8):
        result = subprocess.run([self.executable(), *args], cwd=str(self.root), timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
            creationflags=0x08000000 if os.name == 'nt' else 0)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or 'ADB执行失败').strip())
        return result.stdout or ''

    def devices(self):
        return parse_devices(self.run(['devices', '-l']))

    def connect(self, address, timeout=8):
        return self.run(['connect', address], timeout=timeout).strip()


def run_manager(root=None):
    root = Path(root or application_dir()).resolve()
    if is_update_installing(root):
        return
    data_root = initialize_user_storage(root)
    owner = tk.Tk()
    owner.withdraw()
    manager = None
    try:
        manager = MultiInstanceManager(owner, data_root, program_dir=root, adb=ManagerAdbClient(root, data_root))
        manager.title(f'多开账户管理 V{APP_VERSION}')
        def destroyed(event):
            if event.widget is manager:
                owner.after_idle(owner.destroy)
        manager.bind('<Destroy>', destroyed, add='+')
        owner.mainloop()
    finally:
        if manager is not None and not manager._closed:
            manager.close()
            if not manager._closed:
                manager.wait_window()
        try:
            owner.destroy()
        except tk.TclError:
            pass
    return bool(getattr(manager, '_exit_for_update', False))


def runtime_check(root=None):
    """Exercise hidden widgets with temporary profiles and a fake process launcher."""
    import multi_instance
    import time
    root = Path(root or application_dir()).resolve()
    logs = root / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    report = dict(ok=False, version=f'V{APP_VERSION}', pid=os.getpid(), real_game_actions=False)
    owner = manager = None
    load_accounts = multi_instance.load_credentials
    save_account = multi_instance.save_credentials
    process_watch = multi_instance.ProcessExitWatch
    try:
        if client_executable(root) is None:
            raise FileNotFoundError(f'客户端缺少 {MANAGER_EXECUTABLE} 或配套模块，请重新解压完整客户端')
        from app_update import (APP_ID, VERSION_FILE, file_hash, installer_script,
                                prepare_install, write_json, write_version)
        helper = installer_script(root)
        if getattr(sys, 'frozen', False) and not (Path(sys._MEIPASS) / 'apply_incremental_update.ps1').is_file():
            raise RuntimeError('打包管理器缺少内置更新安装脚本')
        report['update_installer_available'] = True
        accounts = {'runtime-check-account': {'username': 'runtime-check-user'}}
        multi_instance.load_credentials = lambda: dict(accounts)
        def save_test_account(alias, _username, _password, **_kwargs):
            accounts[alias] = {}
        multi_instance.save_credentials = save_test_account
        with tempfile.TemporaryDirectory(prefix='liming-manager-check-') as directory:
            check_root = Path(directory)
            # Exercise the real update preparation from this frozen EXE.
            # The fixture has no shared worker and never launches an installer.
            update_root = check_root / 'update-client'
            update_root.mkdir()
            (update_root / MANAGER_EXECUTABLE).write_bytes(b'runtime-check executable fixture')
            (update_root / '_internal').mkdir()
            for module in ('liming_maze_assistant', 'multi_account_manager_app'):
                (update_root / '_internal' / (module + '.pyc')).write_bytes(b'fixture')
            write_version(update_root, '0.0.0')
            stage = update_root / '.updates/update-runtime-check'
            write_version(stage / 'files', '0.0.1')
            new_version = stage / 'files' / VERSION_FILE
            manifest = dict(schema=1, app=APP_ID, version='0.0.1', base_version='0.0.0',
                files=[dict(path=VERSION_FILE, size=new_version.stat().st_size, sha256=file_hash(new_version),
                            previous_sha256=file_hash(update_root / VERSION_FILE))], delete=[])
            write_json(stage / 'manifest.json', manifest)
            worker, plan = prepare_install(update_root, stage, restart=False, restart_target='manager')
            if worker.read_bytes() != helper.read_bytes() or json.loads(plan.read_text(encoding='utf-8'))['restart_target'] != 'manager':
                raise RuntimeError('管理器更新安装准备校验失败')
            report['update_installer_prepare'] = True
            legacy = check_root / 'old-client'
            (legacy / 'data').mkdir(parents=True)
            (legacy / 'data/memory.json').write_text('{"saved":true}', encoding='utf-8')
            storage = check_root / 'documents/LmjAutoManage'
            initialize_user_storage(legacy, destination=storage, legacy_home=check_root / 'empty-home', include_siblings=False)
            migrated = storage / 'data/memory.json'
            if migrated.read_text(encoding='utf-8') != '{"saved":true}':
                raise RuntimeError('历史运行记忆未迁移')
            migrated.unlink()
            initialize_user_storage(legacy, destination=storage, legacy_home=check_root / 'empty-home', include_siblings=False)
            if migrated.exists():
                raise RuntimeError('已迁移数据不应重复导入')
            owner = tk.Tk()
            owner.withdraw()
            calls = []
            manager = MultiInstanceManager(owner, directory, launcher=lambda profile, start: calls.append((profile, start)),
                                           check_updates=False)
            manager.withdraw()
            owner.update_idletasks()
            if manager.tabs.bind('<Double-1>'):
                raise RuntimeError('账号列表不应绑定双击启动')
            if manager.editor.winfo_manager():
                raise RuntimeError('管理器初始右侧应为空')
            manager.new_profile()
            manager.serial_var.set('runtime-check-device')
            manager.alias_var.set('runtime-check-account')
            manager.operate('start')
            if calls or not all(button.instate(['disabled']) for button in manager._launch_buttons):
                raise RuntimeError('未保存配置应禁止启动')
            saved = manager.save_profile()
            if not all(group['clear_proxy'].instate(['!disabled']) for group in manager._account_controls):
                raise RuntimeError('已保存账号应可以清除该设备代理')
            clear_calls = []
            original_clear_proxy = manager.clear_profile_proxy
            try:
                manager.clear_profile_proxy = lambda row: clear_calls.append(row['id'])
                manager._account_controls[0]['clear_proxy'].invoke()
            finally:
                manager.clear_profile_proxy = original_clear_proxy
            if clear_calls != [saved['id']]:
                raise RuntimeError('清除代理按钮未对应当前账号')
            if tuple(manager.tabs['columns']) != ('tickets', 'reserved_tickets', 'status'):
                raise RuntimeError('当前票数右侧应显示保留票数')
            if manager.tabs.set(saved['id'], 'reserved_tickets') != '0':
                raise RuntimeError('新增账号的保留票数应默认为0')
            manager.ticket_store.save(accounts['runtime-check-account'], 37)
            manager._refresh_ticket_counts()
            if manager.tabs.set(saved['id'], 'tickets') != '37':
                raise RuntimeError('管理器未读取账号的最新票数')
            manager.ticket_store.save(accounts['runtime-check-account'], 0)
            manager._refresh_ticket_counts()
            if manager.tabs.set(saved['id'], 'tickets') != '0':
                raise RuntimeError('零张票应显示为0')
            manager.operate('start')
            if calls != [(saved, True)]:
                raise RuntimeError('保存后的账号未正确提交启动')
            status_file = manager.store.directory(saved['id']) / 'status.json'
            status = dict(profileId=saved['id'], runToken='runtime-check', heartbeat=time.time(),
                          state='running', windowHidden=True, recognitionPaused=False)
            multi_instance.atomic_json(status_file, status)
            manager._render_activity(status)
            if [[button.cget('text') for button in group.values()] for group in manager._account_controls] != [
                    ['启动当前', '停止', '暂停', '清除所有代理', '打开助手', '决策：Lanly109']] * 2:
                raise RuntimeError('账号操作应包含六个按钮，清除代理应在打开助手左侧，决策切换在右侧')
            manager._account_controls[0]['toggle_pause'].invoke()
            manager._account_controls[1]['toggle_window'].invoke()
            commands = list(status_file.parent.glob('command.*.json'))
            if {json.loads(path.read_text(encoding='utf-8'))['operation'] for path in commands} != {'pause', 'show'}:
                raise RuntimeError('暂停和显示指令未对应当前账号')
            manager._account_controls[0]['toggle_decision_source'].invoke()
            if manager.store.get(saved['id']).get('team_decision_source') != 'native':
                raise RuntimeError('决策切换未保存到当前账号')
            source_commands = [json.loads(path.read_text(encoding='utf-8')) for path in
                               status_file.parent.glob('command.*.json')]
            if [item for item in source_commands if item.get('operation') == 'decision_source'] != [
                    dict(runToken='runtime-check', operation='decision_source', decisionSource='native')]:
                raise RuntimeError('决策切换未通知当前账号助手')
            status.update(recognitionPaused=True, windowHidden=False)
            manager._render_activity(status)
            if [[button.cget('text') for button in group.values()] for group in manager._account_controls] != [
                    ['启动当前', '停止', '继续', '清除所有代理', '隐藏助手', '决策：内置']] * 2:
                raise RuntimeError('暂停与窗口按钮未随状态切换')
            status_file.unlink()
            manager.serial_var.set('changed-runtime-check-device')
            manager.operate('start')
            if len(calls) != 1 or not all(button.instate(['disabled']) for button in manager._launch_buttons):
                raise RuntimeError('配置修改后应重新保存')
            if not all(group['clear_proxy'].instate(['disabled']) for group in manager._account_controls):
                raise RuntimeError('未保存设备修改时应禁止清除代理')
            before = manager.store.path.read_bytes()
            manager.add_account_button.invoke()
            dialog = manager._account_dialog
            dialog.withdraw()
            dialog.alias_var.set('runtime-new-account')
            dialog.username_var.set('runtime-test-user')
            dialog.password_var.set('runtime-test-secret')
            if not dialog.save() or manager.alias_var.get() != 'runtime-new-account':
                raise RuntimeError('新增本地账号后未选中该账号')
            if manager.store.path.read_bytes() != before:
                raise RuntimeError('新增账号不应自动保存账号配置')
            class CheckProcess:
                def __init__(self, pid):
                    self.pid, self.finished = pid, False
                def poll(self):
                    return 0 if self.finished else None
                def exited(self):
                    return self.finished
                def close(self):
                    pass
            others = [manager.store.save(name=f'runtime-{index}', serial=f'runtime-{index}') for index in (2, 3)]
            rows = [saved, *others]
            workers = {10000000 + index: CheckProcess(10000000 + index) for index in range(3)}
            multi_instance.ProcessExitWatch = lambda pid, **_kwargs: workers[pid]
            for index, row in enumerate(rows):
                manager.processes[row['id']] = workers[10000000 + index]
                if index < 2:
                    multi_instance.atomic_json(manager.store.directory(row['id']) / 'status.json',
                        dict(profileId=row['id'], runToken=row['id'], pid=10000000 + index,
                             heartbeat=time.time(), state='running', windowHidden=True))
            def exit_poll():
                if manager._close_timer is not None:
                    manager.after_cancel(manager._close_timer)
                    manager._close_timer = None
                manager._poll_close()
            manager.close()
            if manager._closed:
                raise RuntimeError('管理器应先等待助手退出')
            for row in rows[:2]:
                commands = [json.loads(path.read_text(encoding='utf-8')) for path in
                            manager.store.directory(row['id']).glob('command.00000000000000000000.*.json')]
                if commands != [dict(runToken=row['id'], operation='close')]:
                    raise RuntimeError('隐藏助手未收到退出指令')
            row = rows[2]
            multi_instance.atomic_json(manager.store.directory(row['id']) / 'status.json',
                dict(profileId=row['id'], runToken=row['id'], pid=10000002, heartbeat=time.time(), state='running'))
            exit_poll()
            if not list(manager.store.directory(row['id']).glob('command.00000000000000000000.*.json')):
                raise RuntimeError('正在启动的助手注册后未收到退出指令')
            for worker in workers.values():
                worker.finished = True
            exit_poll()
            if not manager._closed:
                raise RuntimeError('助手退出后管理器未关闭')
            report.update(ok=True, initial_editor_empty=True, save_before_launch=True,
                changes_require_save=True, add_local_account_available=True, new_account_selected=True,
                double_click_launch_disabled=True, isolated_copy_once_migration=True,
                six_account_controls=True, clear_proxy_button=True, decision_source_toggle=True, pause_and_window_toggles=True,
                account_tickets_column=True, account_tickets_refresh=True, reserved_tickets_column=True,
                manager_waits_for_assistants=True,
                no_game_or_ocr_engine_loaded='liming_maze_assistant' not in sys.modules)
            manager.close()
            owner.update_idletasks()
            owner.destroy()
            manager = owner = None
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        multi_instance.load_credentials = load_accounts
        multi_instance.save_credentials = save_account
        multi_instance.ProcessExitWatch = process_watch
        if manager is not None and not manager._closed:
            manager._dispose()
        if owner is not None:
            try:
                owner.destroy()
            except tk.TclError:
                pass
        (logs / f'manager_runtime_check_{os.getpid()}.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if report['ok'] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='黎明界迷宫多账号管理')
    parser.add_argument('--runtime-check', action='store_true')
    args = parser.parse_args(argv)
    if args.runtime_check:
        return runtime_check()
    if run_manager() and os.name == 'nt' and getattr(sys, 'frozen', False):
        # Cleanup has completed; stale library threads must not hold the EXE
        # open while the installer waits to replace the manager.
        os._exit(0)
    return 0


def run_entry():
    """Start only the manager when launched without account arguments."""
    from runtime_support import install_runtime_diagnostics
    install_runtime_diagnostics((application_dir() if '--runtime-check' in sys.argv else user_data_directory()) / 'logs', 'manager')
    return main()


if __name__ == '__main__':
    raise SystemExit(run_entry())
