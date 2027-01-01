"""Remember device/account tabs and control isolated assistant processes."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk
from uuid import uuid4

from native_credentials import credential_revision, edit_credentials, load_credentials, prepare_edit, save_credentials
from account_tickets import AccountTicketStore, nonnegative_ticket_count
from app_update import MANAGER_EXECUTABLE, client_executable, launch_installer
from update_page import UpdatePage, UpdateStatusBar
from adb_discovery import scan_devices as scan_adb_devices
from runtime_support import atomic_json, ConfigurationBusyError, ProcessExitWatch
from decision_source import SOURCES, normalize_decision_source, decision_source_label, next_decision_source
from battle_role_rules import normalized_disabled_ids
from disabled_roles_page import DisabledRolesPage
from device_proxy_cleanup import clear_idle_device_proxy
from lanly_gpu_settings import SharedLanlyGpuSettings
from team_portrait_settings import SharedTeamPortraitSettings
from mumu_ipc_toggle import MuMuIpcToggle
from labyrinth_score import target_score as parse_target_score
from settlement_history import history_path, read_settlements
from result_duration_logs import legacy_result_durations


RUN_SETTINGS_DEFAULTS = dict(reserved_tickets=0, target_score_enabled=False, target_score=0)


def _run_settings_values(changes):
    values = dict(changes)
    if set(values) - RUN_SETTINGS_DEFAULTS.keys():
        raise ValueError('不支持的账号运行设置')
    if 'reserved_tickets' in values:
        values['reserved_tickets'] = nonnegative_ticket_count(values['reserved_tickets'])
        if values['reserved_tickets'] is None:
            raise ValueError('保留票数须填写大于或等于 0 的整数')
    if 'target_score' in values:
        raw = values['target_score']
        values['target_score'] = parse_target_score(raw)
        if not values['target_score'] and str(raw).strip() not in ('', '0'):
            raise ValueError('目标分数须填写最多 9 位的正整数')
    if 'target_score_enabled' in values:
        values['target_score_enabled'] = bool(values['target_score_enabled'])
    return values


def profile_id(value):
    value = str(value or "")
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("账号标签标识无效")
    return value


def profile_display_name(profile):
    return str(profile.get('account_alias') or '').strip() or str(profile.get('serial') or '').strip() or '未选择本地账号'


def _format_result_duration(seconds):
    if (type(seconds) not in (int, float) or seconds < 0
            or (isinstance(seconds, float) and not math.isfinite(seconds))):
        return '—'
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours}:{minutes:02d}:{seconds:02d}' if hours else f'{minutes:02d}:{seconds:02d}'


@contextmanager
def _store_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as stream:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + 3
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError("另一个窗口正在保存标签，请稍后重试")
                time.sleep(.04)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


class ProfileStore:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "data" / "multi_instance_profiles.json"

    def _read(self):
        if not self.path.exists():
            return []
        payload = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict) or not isinstance(payload.get("profiles"), list):
            raise ValueError("多账号标签配置格式无效，原文件已保留")
        rows = payload["profiles"]
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or profile_id(row.get("id")) in seen:
                raise ValueError("多账号标签标识重复或无效")
            seen.add(row["id"])
            row['team_decision_source'] = normalize_decision_source(row.get('team_decision_source'))
            row['disabled_role_ids'] = normalized_disabled_ids(row.get('disabled_role_ids', []))
        return rows

    def _migrate_legacy_rows(self, rows):
        from account_settings_copy import read_device_settings, read_shared_section
        shared = None
        for row in rows:
            if RUN_SETTINGS_DEFAULTS.keys() <= row.keys():
                continue
            if 'target_score' not in row or 'target_score_enabled' not in row:
                monitor = read_device_settings(self.root, row['serial']).get('monitor', {})
                if shared is None:
                    shared = read_shared_section(self.root, 'system').get('monitor', {})
                row.setdefault('target_score', parse_target_score(monitor.get('target_score', shared.get('target_score'))))
                row.setdefault('target_score_enabled', bool(monitor.get('target_score_enabled', shared.get('target_score_enabled'))))
            row.setdefault('reserved_tickets', 0)
        return rows

    def load(self):
        rows = self._read()
        if any(not RUN_SETTINGS_DEFAULTS.keys() <= row.keys() for row in rows):
            with _store_lock(self.path):
                rows = self._migrate_legacy_rows(self._read())
                atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
        return rows

    def get(self, identity):
        identity = profile_id(identity)
        return next((dict(row) for row in self.load() if row["id"] == identity), None)

    def save(self, *, identity=None, name, serial, account_alias="", auto_login=True, baseline=None, account_label=False,
             reserved_tickets=None, target_score_enabled=None, target_score=None, disabled_role_ids=None,
             copy_from=None, copy_disabled_roles=False, account_scope=None):
        identity = profile_id(identity) if identity else uuid4().hex
        serial = str(serial).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.:\[\]-]{1,128}", serial) or serial.startswith("-"):
            raise ValueError("请填写有效的 ADB 地址或设备序列号，例如 127.0.0.1:16384")
        name = str(name).strip()
        if not name or (not account_label and len(name) > 64):
            raise ValueError("请填写 1～64 个字的标签名称")
        edits = dict(name=name, serial=serial, account_alias=str(account_alias).strip(), auto_login=bool(auto_login))
        if disabled_role_ids is not None:
            edits['disabled_role_ids'] = normalized_disabled_ids(disabled_role_ids)
        if not copy_from:
            settings = dict(reserved_tickets=reserved_tickets, target_score_enabled=target_score_enabled, target_score=target_score)
            edits.update(_run_settings_values({key: value for key, value in settings.items() if value is not None}))
        with _store_lock(self.path):
            rows = self._migrate_legacy_rows(self._read())
            index = next((i for i, old in enumerate(rows) if old["id"] == identity), len(rows))
            current = rows[index] if index < len(rows) else None
            if copy_from:
                source_id = profile_id(copy_from)
                source = next((item for item in rows if item['id'] == source_id), None)
                if source is None or source_id == identity:
                    raise ValueError('请选择另一个已保存的来源账号')
                if copy_disabled_roles:
                    edits['disabled_role_ids'] = list(source['disabled_role_ids'])
            if baseline is not None:
                if current is None:
                    raise ValueError("该标签已被另一个窗口删除，请重新选择")
                for key, value in edits.items():
                    if account_label and key == 'name':
                        continue
                    explicit_sync = copy_from and copy_disabled_roles and key == 'disabled_role_ids'
                    if value == baseline.get(key) and not explicit_sync:
                        edits[key] = current[key]
                    elif current[key] != baseline.get(key) and current[key] != value:
                        raise ValueError("另一个窗口已修改此标签，请重新选择后再编辑；已有配置未覆盖")
            row = {**RUN_SETTINGS_DEFAULTS, 'team_decision_source': normalize_decision_source(None), 'disabled_role_ids': [],
                   **(current or {}), **edits, 'id': identity}
            if not current or current['account_alias'] != row['account_alias']:
                row.pop('account_scope', None)
                if account_scope and account_scope != row['account_alias']:
                    row['account_scope'] = account_scope
            if copy_from:
                from account_settings_copy import capture_settings
                if not row['account_alias']:
                    raise ValueError('请先为目标配置选择本地账号')
                row['copied_settings'] = capture_settings(self.root, source)
                for key in (*RUN_SETTINGS_DEFAULTS, 'auto_login', 'team_decision_source'):
                    row[key] = source[key]
            if account_label:
                row['name'] = profile_display_name(row)
            if current is None:
                rows.append(row)
            else:
                rows[index] = row
            atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
        return row

    def account_workers(self, rows, alias, processes):
        workers = {}
        for row in rows:
            identity = row['id']
            status = self.status(identity)
            if row['account_alias'] != alias and (status or {}).get('accountAlias') != alias:
                continue
            process = processes.get(identity)
            if status or (process is not None and process.poll() is None):
                workers[identity] = status
        return workers

    def edit_account(self, original, alias, username, password, *, revision, server_id, login_method, processes):
        from account_settings_copy import capture_settings
        alias = alias.strip()
        with _store_lock(self.path):
            rows = self._migrate_legacy_rows(self._read())
            if alias != original and any(row['account_alias'] == alias for row in rows):
                raise ValueError('该账号名称已绑定其他标签，请使用不同的名称')
            if self.account_workers(rows, original, processes):
                raise ValueError('对应助手还在运行，请等待助手关闭后保存')
            with edit_credentials(original, alias, username, password, revision=revision,
                                  server_id=server_id, login_method=login_method) as (scope, changed):
                bound = [row for row in rows if row['account_alias'] == original]
                for row in bound:
                    if changed and not row.get('copied_settings'):
                        row['copied_settings'] = capture_settings(self.root, row)
                    if row.get('name') == original:
                        row['name'] = alias
                    row['account_alias'] = alias
                    if scope != alias:
                        row['account_scope'] = scope
                    else:
                        row.pop('account_scope', None)
                if bound and (changed or alias != original):
                    atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
        return rows

    def delete(self, identity):
        identity = profile_id(identity)
        with _store_lock(self.path):
            rows = [row for row in self._migrate_legacy_rows(self._read()) if row["id"] != identity]
            atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})

    def set_decision_source(self, identity, source):
        identity = profile_id(identity)
        if source not in SOURCES:
            raise ValueError("不支持的编队决策来源")
        with _store_lock(self.path):
            rows = self._migrate_legacy_rows(self._read())
            row = next((row for row in rows if row['id'] == identity), None)
            if row is None:
                raise ValueError("该账号标签已删除，请重新选择")
            row['team_decision_source'] = source
            atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
            return dict(row)

    def set_run_settings(self, identity, changes, *, serial, account_alias):
        identity = profile_id(identity)
        values = _run_settings_values(changes)
        with _store_lock(self.path):
            rows = self._migrate_legacy_rows(self._read())
            row = next((item for item in rows if item['id'] == identity), None)
            if row is None or (row['serial'], row['account_alias']) != (serial, account_alias):
                raise ValueError('当前账号绑定已更改，请重新选择后保存')
            row.update(values)
            atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
            return dict(row)

    def finish_settings_copy(self, identity, token):
        identity = profile_id(identity)
        with _store_lock(self.path):
            rows = self._migrate_legacy_rows(self._read())
            row = next((item for item in rows if item['id'] == identity), None)
            if not token or row is None or (row.get('copied_settings') or {}).get('token') != token:
                return False
            del row['copied_settings']
            atomic_json(self.path, {"schemaVersion": 1, "profiles": rows})
            return True

    def directory(self, identity):
        return self.root / "data" / "managed_instances" / profile_id(identity)

    def verification_path(self, row):
        # A profile can be rebound to another account/device while its old worker exits.
        binding = json.dumps([row['serial'], row.get('account_scope', row['account_alias'])], ensure_ascii=False).encode('utf-8')
        return self.directory(row['id']) / ('verify-' + hashlib.sha256(binding).hexdigest()[:24] + '.json')

    def display_status(self, row):
        status = self.status(row['id'])
        if status or not self.verification_path(row).is_file():
            return status
        # Never use this offline reminder as a live worker heartbeat or command target.
        return dict(state='error', label='需人工验证', verificationRequired=True, offline=True,
                    accountAlias=row['account_alias'], deviceSerial=row['serial'], windowHidden=True,
                    detail='登录验证未完成。点击“验证核对”可打开助手并查询当前对局，不会刷开局。')

    def verification_stamp(self, row):
        marker = self.verification_path(row).stat()
        return row['serial'], row['account_alias'], marker.st_ino, marker.st_size, marker.st_mtime_ns

    def verify_opening(self, row, shown):
        if (not shown.get('runToken') or shown.get('accountAlias') != row['account_alias']
                or shown.get('deviceSerial') != row['serial']):
            return False
        return self.command(row['id'], 'verify_opening', verification_revision=shown.get('verificationRevision'),
                            expected_run_token=shown['runToken'])

    def shutdown_status(self, identity):
        try:
            value = json.loads((self.directory(identity) / "status.json").read_text(encoding="utf-8"))
            if not isinstance(value, dict) or value.get('profileId') != identity or not isinstance(value.get('runToken'), str) or not value['runToken']:
                return None
            return value
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def status(self, identity):
        value = self.shutdown_status(identity)
        try:
            if value and 0 <= time.time() - float(value['heartbeat']) < 8 and value.get('state') != 'closed':
                return value
        except (ValueError, TypeError, KeyError):
            pass
        return None

    def request_close(self, identity, run_token):
        status = self.shutdown_status(identity)
        if not status or status['runToken'] != run_token:
            return False
        path = self.directory(identity) / f'command.00000000000000000000.{uuid4().hex[:8]}.json'
        atomic_json(path, dict(runToken=run_token, operation='close'))
        return True

    def command(self, identity, operation, *, decision_source=None, device_serial=None, verification_revision=None,
                expected_run_token=None):
        if operation not in ("start", "stop", "pause", "resume", "show", "hide", "close", "decision_source", "clear_proxy", "run_settings", "verify_opening"):
            raise ValueError("不支持的管理操作")
        if operation == 'decision_source' and decision_source not in SOURCES:
            raise ValueError("不支持的编队决策来源")
        if operation == 'clear_proxy' and not str(device_serial or '').strip():
            raise ValueError('清除代理指令缺少目标设备')
        status = self.status(identity)
        if not status or (expected_run_token is not None and status['runToken'] != expected_run_token):
            return False
        path = self.directory(identity) / f"command.{time.time_ns():020d}.{uuid4().hex[:8]}.json"
        payload = {"runToken": status["runToken"], "operation": operation}
        if operation == 'verify_opening':
            if (not status.get('verificationRequired') or not verification_revision
                    or status.get('verificationRevision') != verification_revision):
                return False
            payload['verificationRevision'] = verification_revision
        if operation == 'decision_source':
            payload['decisionSource'] = decision_source
        if operation == 'clear_proxy':
            payload['deviceSerial'] = str(device_serial).strip()
        atomic_json(path, payload)
        return True


def _assistant_command(root):
    root = Path(root).resolve()
    if getattr(sys, 'frozen', False):
        executable = client_executable(root)
        if executable is None:
            raise FileNotFoundError(f'找不到 {MANAGER_EXECUTABLE} 或助手模块，请重新解压完整客户端。')
        return [str(executable)]
    return [sys.executable, str(root / 'liming_maze_assistant.py')]


def launch_profile(root, profile, *, start=False):
    args = _assistant_command(root)
    args.extend(["--managed-profile", profile_id(profile["id"]), "--serial", profile["serial"]])
    if start:
        args.extend(["--managed-start", "--managed-hidden"])
    return subprocess.Popen(args, cwd=str(root), creationflags=0x08000000 if os.name == "nt" else 0)


def managed_launch(root, args=None):
    args = list(sys.argv[1:] if args is None else args)
    if "--managed-profile" not in args:
        return None
    index = args.index("--managed-profile")
    if index + 1 >= len(args):
        raise ValueError("缺少账号标签标识")
    row = ProfileStore(root).get(args[index + 1])
    if row is None:
        raise ValueError("该账号标签已删除，请在多账号管理中重新选择")
    row["start_requested"] = "--managed-start" in args
    row["hidden_requested"] = "--managed-hidden" in args
    return row


class MultiInstanceManager(tk.Toplevel):
    def __init__(self, owner, root, *, adb=None, initial=None, launcher=None, program_dir=None,
                 check_updates=True):
        super().__init__(owner)
        self.title("多开账户管理 · 自动黎明界")
        self.geometry("1040x700")
        self.minsize(780, 600)
        self.store = ProfileStore(root)
        self.program_dir = Path(program_dir or root).resolve()
        self.ticket_store = AccountTicketStore(root)
        self.adb = adb
        self.launcher = launcher or (lambda row, start: launch_profile(program_dir or root, row, start=start))
        self.processes = {}
        self._verification_launches = {}
        self.current_id = None
        self._editor_baseline = None
        self._closed = False
        self._exit_for_update = False
        self._update_window = None
        self.update_page = None
        self._closing = False
        self._close_timer = None
        self._close_targets = {}
        self._timer = None
        self._poll_pending = False
        self._poll_results = queue.Queue()
        self._poll_generation = 0
        self._filling_editor = False
        self._profile_rows = {}
        self._accounts = {}
        self._ticket_counts = {}
        self._statuses = {}
        self._table_states = {}
        self._controls_state = None
        self._batch_timers = []
        self._connection_results = queue.Queue()
        self._proxy_clear_pending = set()
        self._proxy_clear_results = queue.Queue()
        self._device_results = queue.Queue()
        self._device_serials = []
        self._device_refresh_busy = False
        self._device_refresh_pending = False
        self._launch_buttons = []
        self._account_controls = []
        self._saved_profile_count = 0
        self.name_var = tk.StringVar(master=self)
        self.serial_var = tk.StringVar(master=self)
        self.alias_var = tk.StringVar(master=self)
        self.auto_login_var = tk.BooleanVar(master=self, value=True)
        self.reserved_tickets_var = tk.StringVar(master=self, value="0")
        self.target_score_enabled_var = tk.BooleanVar(master=self, value=False)
        self.target_score_var = tk.StringVar(master=self)
        self.status_var = tk.StringVar(master=self, value="选择左侧账号标签，或新增一个标签")
        self.detail_var = tk.StringVar(master=self, value="配置会保存在本机，下次打开可直接使用。")
        self.save_state_var = tk.StringVar(master=self)
        self.update_notice = UpdateStatusBar(
            self, app_dir=self.program_dir, data_dir=self.store.root,
            on_open=self.open_updates, auto_check=check_updates)
        self.update_notice.pack(fill='x')
        self._build_shared_toggles()
        style = ttk.Style(self)
        style.configure('AccountManager.Treeview', rowheight=29, font=('Microsoft YaHei UI', 9))
        style.configure('AccountManager.Treeview.Heading', font=('Microsoft YaHei UI', 9, 'bold'))
        style.configure('AccountManager.TNotebook.Tab', padding=(12, 5), font=('Microsoft YaHei UI', 9))
        style.configure('AccountManager.TLabelframe.Label', foreground='#254963', font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('AccountPrimary.TButton', foreground='#145d65', font=('Microsoft YaHei UI', 9, 'bold'))
        header = tk.Frame(self, background='#18384c', padx=18, pady=9)
        header.pack(fill="x", before=self.update_notice)
        tk.Label(header, text="多开账户管理", font=("Microsoft YaHei UI", 17, "bold"),
                 foreground='white', background='#18384c').pack(side='left')
        self.summary_var = tk.StringVar(master=self, value='0 个账号')
        tk.Label(header, textvariable=self.summary_var, font=('Microsoft YaHei UI', 10),
                 foreground='#c3e2e4', background='#18384c').pack(side='left', padx=12)
        batch = ttk.Frame(header)
        batch.pack(side='right')
        self.start_all_button = ttk.Button(batch, text='启动全部', style='AccountPrimary.TButton',
                                           command=lambda: self.operate_all('start'))
        self.start_all_button.pack(side='left')
        ttk.Button(batch, text='停止全部', command=lambda: self.operate_all('stop')).pack(side='left')
        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12, pady=(3, 4))
        left = ttk.Frame(body, padding=(0, 0, 12, 0))
        self.editor_container = ttk.Frame(body, width=600)
        self.empty_tip = ttk.Label(self.editor_container, text='选择左侧账号查看运行日志、对局结果和账号配置。',
                                   foreground='#546a79', anchor='center', wraplength=320)
        self.editor = ttk.Notebook(self.editor_container, style='AccountManager.TNotebook')
        self.config_page = ttk.Frame(self.editor, padding=(10, 7))
        self.activity_page = ttk.Frame(self.editor, padding=12)
        self.editor.add(self.config_page, text='账号配置')
        self.editor.add(self.activity_page, text='当前操作与日志')
        self.scores_page = ttk.Frame(self.editor, padding=12)
        self.editor.add(self.scores_page, text='最新20场结果')
        self.disabled_roles_page = DisabledRolesPage(
            self.editor, self.store.root, self.program_dir, self._update_launch_controls, self.save_profile,
            sync_command=self.sync_disabled_roles)
        self.editor.add(self.disabled_roles_page, text='禁用角色')
        self.editor.bind('<<NotebookTabChanged>>', self._editor_page_changed)
        self.scores_page.columnconfigure(0, weight=1)
        self.scores_page.rowconfigure(1, weight=1)
        self.scores_caption = tk.StringVar(master=self)
        ttk.Label(self.scores_page, textvariable=self.scores_caption, foreground='#254963',
                  font=('Microsoft YaHei UI', 11, 'bold')).grid(row=0, column=0, sticky='w', pady=(0, 8))
        self.score_table = ttk.Treeview(self.scores_page, columns=('time', 'duration', 'score'),
                                        show='headings', style='AccountManager.Treeview')
        self.score_table.tag_configure('alternate', background='#eef5f6')
        self.score_table.tag_configure('failure', foreground='#a13c28')
        self.score_table.heading('time', text='结束时间')
        self.score_table.heading('duration', text='耗时')
        self.score_table.heading('score', text='结算分数 / 失败原因')
        self._result_font = tkfont.Font(root=self, font=style.lookup('AccountManager.Treeview', 'font'))
        heading_font = tkfont.Font(root=self, font=style.lookup('AccountManager.Treeview.Heading', 'font'))
        self._score_min_width = heading_font.measure(self.score_table.heading('score', 'text')) + 24
        time_width = self._result_font.measure('2000-00-00 00:00:00') + 18
        duration_width = self._result_font.measure('约1:59:59') + 18
        self.score_table.column('time', width=time_width, minwidth=time_width, stretch=False, anchor='center')
        self.score_table.column('duration', width=duration_width, minwidth=duration_width, stretch=False, anchor='center')
        self.score_table.column('score', width=self._score_min_width, minwidth=self._score_min_width, anchor='center')
        self.score_table.grid(row=1, column=0, sticky='nsew')
        score_scroll = ttk.Scrollbar(self.scores_page, orient='vertical', command=self.score_table.yview)
        score_scroll.grid(row=1, column=1, sticky='ns')
        score_across = ttk.Scrollbar(self.scores_page, orient='horizontal', command=self.score_table.xview)
        score_across.grid(row=2, column=0, sticky='ew')
        self.score_table.configure(yscrollcommand=score_scroll.set,
                                   xscrollcommand=lambda a, b: self._fit_scrollbar(score_across, a, b))
        self._scores_signature = None
        self._scores_for = None
        self._need_scores = False
        self._activity_signature = None
        self.current_operation_var = tk.StringVar(master=self, value='未启动')
        self.activity_account_var = tk.StringVar(master=self, value='')
        self.activity_page.columnconfigure(0, weight=1)
        self.activity_page.rowconfigure(4, weight=1)
        ttk.Label(self.activity_page, textvariable=self.activity_account_var,
                  font=('Microsoft YaHei UI', 11, 'bold'), wraplength=550).grid(row=0, column=0, sticky='w', pady=(0, 10))
        operation_label = tk.Label(self.activity_page, textvariable=self.current_operation_var, foreground='#164e55',
                                   background='#e1efee', padx=10, pady=6, anchor='w', justify='left',
                                   font=('Microsoft YaHei UI', 10, 'bold'))
        operation_label.grid(row=1, column=0, sticky='ew', pady=(0, 7))
        operation_label.bind('<Configure>', lambda e: operation_label.configure(wraplength=max(80, e.width - 24)))
        activity_detail = ttk.Label(self.activity_page, textvariable=self.detail_var, foreground='#607080')
        activity_detail.grid(row=2, column=0, sticky='ew', pady=(0, 2))
        activity_detail.bind('<Configure>', lambda e: activity_detail.configure(wraplength=max(80, e.width - 4)))
        activity_controls = ttk.Frame(self.activity_page)
        activity_controls.grid(row=3, column=0, sticky='w', pady=(0, 10))
        self._build_account_controls(activity_controls)
        log_frame = ttk.LabelFrame(self.activity_page, text='当前账号实时日志', padding=6)
        log_frame.grid(row=4, column=0, sticky='nsew')
        log_frame.columnconfigure(0, weight=1); log_frame.rowconfigure(0, weight=1)
        self.activity_log = tk.Text(log_frame, wrap='word', height=12, state='disabled', relief='flat',
                                    padx=8, pady=7, spacing1=2, background='#f8fafb', foreground='#203846',
                                    font=('Microsoft YaHei UI', 9))
        self.activity_log.grid(row=0, column=0, sticky='nsew')
        log_scroll = ttk.Scrollbar(log_frame, orient='vertical', command=self.activity_log.yview)
        log_scroll.grid(row=0, column=1, sticky='ns')
        self.activity_log.configure(yscrollcommand=log_scroll.set)
        body.add(left, weight=1)
        body.add(self.editor_container, weight=3)
        list_header = ttk.Frame(left)
        list_header.pack(fill='x', pady=(0, 5))
        ttk.Label(list_header, text="账号列表", foreground='#254963', font=("Microsoft YaHei UI", 11, "bold")).pack(side='left')
        ttk.Button(list_header, text='＋ 新建', width=-1, command=self.new_profile).pack(side='right')
        table_frame = ttk.Frame(left)
        table_frame.pack(fill='both', expand=True)
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        self.tabs = ttk.Treeview(table_frame, columns=("tickets", "reserved_tickets", "status"), show="tree headings",
                                 selectmode="browse", height=12, style='AccountManager.Treeview')
        self.tabs.tag_configure('active', foreground='#176c62')
        self.tabs.tag_configure('attention', foreground='#965a18')
        self.tabs.heading("#0", text="账户名称")
        self.tabs.heading("tickets", text="当前票数")
        self.tabs.heading("reserved_tickets", text="保留票数")
        self.tabs.heading("status", text="运行状态")
        self.tabs.column("#0", width=132, minwidth=64)
        self.tabs.column("tickets", width=68, minwidth=60, anchor="center", stretch=False)
        self.tabs.column("reserved_tickets", width=68, minwidth=60, anchor="center", stretch=False)
        self.tabs.column("status", width=80, minwidth=68, anchor="center", stretch=False)
        self.tabs.grid(row=0, column=0, sticky='nsew')
        across = ttk.Scrollbar(table_frame, orient='horizontal', command=self.tabs.xview)
        across.grid(row=1, column=0, sticky='ew')
        down = ttk.Scrollbar(table_frame, orient='vertical', command=self.tabs.yview)
        down.grid(row=0, column=1, sticky='ns')
        self.tabs.configure(xscrollcommand=lambda a, b: self._fit_scrollbar(across, a, b),
                            yscrollcommand=lambda a, b: self._fit_scrollbar(down, a, b))
        self.tabs.bind("<<TreeviewSelect>>", self._selected)
        tools = ttk.Frame(left)
        tools.pack(fill="x", pady=(10, 0))
        ttk.Button(tools, text="删除", command=self.delete_profile).pack(side="right")
        self._build_config_editor()
        footer = ttk.Frame(self, padding=(12, 2, 12, 6))
        footer.pack(fill='x')
        self.close_status_var = tk.StringVar(master=self, value='关闭管理器会先退出所有账号助手。')
        ttk.Label(footer, textvariable=self.close_status_var, foreground="#607080").pack(side="right")
        portrait_note = ttk.Label(footer, textvariable=self.team_portrait_notice_var, foreground='#965a18')
        portrait_note.pack(side='left', fill='x', expand=True)
        portrait_note.bind('<Configure>', lambda e: portrait_note.configure(wraplength=max(80, e.width - 4)))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.alias_var.trace_add('write', self._account_label_changed)
        self.serial_var.trace_add('write', self._account_label_changed)
        self.auto_login_var.trace_add('write', self._update_launch_controls)
        self.reserved_tickets_var.trace_add('write', self._update_launch_controls)
        self.target_score_enabled_var.trace_add('write', self._update_launch_controls)
        self.target_score_var.trace_add('write', self._update_launch_controls)
        self.refresh_accounts()
        if initial and initial.get("serial"):
            existing = next((row for row in self.store.load() if row["serial"] == initial["serial"] and row["account_alias"] == initial.get("account_alias", "")), None)
            if existing is None:
                initial = self.store.save(**initial)
            else:
                initial = existing
        self.initial_profile_id = (initial or {}).get("id")
        self.refresh_profiles()
        self.refresh_devices()
        self._timer = self.after(1000, self._poll)

    @staticmethod
    def _fit_scrollbar(scrollbar, first, last):
        scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            scrollbar.grid_remove()
        else:
            scrollbar.grid()

    def _build_config_editor(self):
        page = self.config_page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(0, weight=1)
        canvas = tk.Canvas(page, highlightthickness=0, bd=0,
                           background=ttk.Style(page).lookup('TFrame', 'background'))
        canvas.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(page, orient='vertical', command=canvas.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        canvas.configure(yscrollcommand=lambda a, b: self._fit_scrollbar(scroll, a, b))
        form = ttk.Frame(canvas)
        form.columnconfigure(0, weight=1)
        window = canvas.create_window(0, 0, window=form, anchor='nw')
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(window, width=e.width))
        form.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))

        binding = ttk.LabelFrame(form, text='设备与登录', style='AccountManager.TLabelframe', padding=(8, 4))
        binding.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        binding.columnconfigure(1, weight=1)
        ttk.Label(binding, text='ADB 地址 / 序列号').grid(row=0, column=0, sticky='w', padx=(0, 8))
        device_bar = ttk.Frame(binding)
        device_bar.grid(row=0, column=1, sticky='ew')
        device_bar.columnconfigure(0, weight=1)
        self.serial_combo = ttk.Combobox(device_bar, textvariable=self.serial_var, width=14,
                                         state='normal', postcommand=self.refresh_devices)
        self.serial_combo.grid(row=0, column=0, sticky='ew')
        self.device_refresh_button = ttk.Button(device_bar, text='刷新设备', width=-1, command=self.refresh_devices)
        self.device_refresh_button.grid(row=0, column=1, padx=(5, 0))
        ttk.Label(binding, text='本地账号').grid(row=1, column=0, sticky='w', pady=3)
        account_bar = ttk.Frame(binding)
        account_bar.grid(row=1, column=1, sticky='ew', pady=3)
        account_bar.columnconfigure(0, weight=1)
        self.account_combo = ttk.Combobox(account_bar, textvariable=self.alias_var, width=6, state='readonly')
        self.account_combo.grid(row=0, column=0, sticky='ew')
        self.add_account_button = ttk.Button(account_bar, text='新增账号', width=-1, command=self.add_local_account)
        self.add_account_button.grid(row=0, column=1, padx=(5, 0))
        self.edit_account_button = ttk.Button(account_bar, text='编辑账号', width=-1, state='disabled',
                                              command=self.edit_local_account)
        self.edit_account_button.grid(row=0, column=2, padx=(5, 0))
        ttk.Checkbutton(binding, text='同意自动登录已配置账号', variable=self.auto_login_var).grid(
            row=2, column=0, columnspan=2, sticky='w')

        limits = ttk.LabelFrame(form, text='票数与分数', style='AccountManager.TLabelframe', padding=(8, 4))
        limits.grid(row=1, column=0, sticky='ew', pady=(0, 4))
        ttk.Label(limits, text='保留票数').pack(side='left')
        ttk.Entry(limits, width=7, textvariable=self.reserved_tickets_var).pack(side='left', padx=(6, 16))
        ttk.Checkbutton(limits, text='目标分数', variable=self.target_score_enabled_var).pack(side='left')
        self.target_score_entry = ttk.Entry(limits, width=9, textvariable=self.target_score_var, state='disabled')
        self.target_score_entry.pack(side='left', padx=4)

        copy_bar = ttk.LabelFrame(form, text='从其他账号复制设置', style='AccountManager.TLabelframe', padding=(8, 4))
        copy_bar.grid(row=2, column=0, sticky='ew', pady=(0, 4))
        copy_bar.columnconfigure(1, weight=1)
        ttk.Label(copy_bar, text='来源账号').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.copy_source_combo = ttk.Combobox(copy_bar, state='readonly', width=12)
        self.copy_source_combo.grid(row=0, column=1, sticky='ew')
        self.copy_disabled_roles_var = tk.BooleanVar(self, value=False)
        self.copy_disabled_roles_check = ttk.Checkbutton(
            copy_bar, text='包含禁用角色', variable=self.copy_disabled_roles_var)
        self.copy_disabled_roles_check.grid(row=0, column=2, padx=(6, 0))
        self.copy_button = ttk.Button(copy_bar, text='一键复制', width=-1, command=self.copy_profile_settings)
        self.copy_button.grid(row=0, column=3, padx=(6, 0))

        def scroll_form(event):
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
                return 'break'
        save_bar = ttk.Frame(form)
        save_bar.grid(row=3, column=0, sticky='ew', pady=(7, 4))
        ttk.Button(save_bar, text='保存配置', style='AccountPrimary.TButton', command=self.save_profile).pack(side='left', padx=(0, 5))
        ttk.Button(save_bar, text='刷新账号', width=-1, command=self.refresh_accounts).pack(side='left', padx=(0, 5))
        ttk.Button(save_bar, text='检测连接', width=-1, command=self.check_connection).pack(side='left')
        save_note = ttk.Label(form, textvariable=self.save_state_var, foreground='#47616e')
        save_note.grid(row=4, column=0, sticky='ew')
        detail = ttk.Label(form, textvariable=self.detail_var, foreground='#47616e')
        detail.grid(row=5, column=0, sticky='ew', pady=(0, 4))
        def wrap_notes(event):
            width = max(130, event.width - 28)
            save_note.configure(wraplength=width)
            detail.configure(wraplength=width)
        page.bind('<Configure>', wrap_notes)
        widgets = [form, canvas]
        while widgets:
            widget = widgets.pop()
            if not isinstance(widget, ttk.Combobox):
                widget.bind('<MouseWheel>', scroll_form, add='+')
            widgets.extend(widget.winfo_children() if widget is not canvas else ())
        ttk.Separator(page).grid(row=1, column=0, columnspan=2, sticky='ew', pady=(4, 5))
        ttk.Label(page, textvariable=self.status_var, foreground='#254963',
                  font=('Microsoft YaHei UI', 10, 'bold')).grid(row=2, column=0, sticky='ew')
        controls = ttk.Frame(page)
        controls.grid(row=3, column=0, columnspan=2, sticky='w', pady=(3, 0))
        self._build_account_controls(controls)

    def _build_shared_toggles(self):
        self.lanly_gpu_settings = SharedLanlyGpuSettings(self.store.root)
        self._lanly_gpu_saved = False
        try:
            self._lanly_gpu_saved = self.lanly_gpu_settings.ensure()
        except Exception as exc:
            self.detail_var.set('读取所有账户的 GPU 推理设置失败：' + str(exc))
        self.lanly_use_gpu_var = tk.BooleanVar(master=self, value=self._lanly_gpu_saved)
        self.lanly_gpu_toggle = ttk.Checkbutton(
            self.update_notice, text='启用 GPU 推理（所有账户）',
            variable=self.lanly_use_gpu_var, command=self.toggle_lanly_gpu)
        self.team_portrait_settings = SharedTeamPortraitSettings(self.store.root)
        self.team_portrait_var = tk.BooleanVar(master=self, value=False)
        self.team_portrait_notice_var = tk.StringVar(master=self)
        self._refresh_team_portrait_toggle()
        self.team_portrait_toggle = ttk.Checkbutton(
            self.update_notice, text='编队头像校验（所有账户）',
            variable=self.team_portrait_var, command=self.toggle_team_portrait)
        label = self.update_notice.status_label
        self.team_portrait_toggle.pack(side='right', padx=(12, 0), before=label)
        self.lanly_gpu_toggle.pack(side='right', padx=(12, 0), before=label)
        self.force_mumu_ipc_toggle = MuMuIpcToggle(self.update_notice, self.detail_var.set)
        self.force_mumu_ipc_toggle.pack(side='right', padx=(8, 0), before=label)

        def fit_status(event):
            reserved = (self.force_mumu_ipc_toggle.winfo_reqwidth()
                        + self.lanly_gpu_toggle.winfo_reqwidth()
                        + self.team_portrait_toggle.winfo_reqwidth()
                        + self.update_notice.update_button.winfo_reqwidth() + 76)
            label.configure(wraplength=max(80, event.width - reserved))
        self.update_notice.bind('<Configure>', fit_status, add='+')

    def _apply_team_portrait_setting(self, enabled):
        self._team_portrait_saved = enabled
        self.team_portrait_var.set(enabled)
        self.team_portrait_notice_var.set(
            '' if enabled else '头像校验已关。仍排除禁用角色和 NPC 并核对人数，误点其他角色可能无法发现。')

    def _refresh_team_portrait_toggle(self):
        try:
            enabled = self.team_portrait_settings.read()
        except (OSError, ValueError) as exc:
            enabled = True
            self.detail_var.set('读取编队头像校验设置失败，已按开启处理。' + str(exc))
        self._apply_team_portrait_setting(enabled)

    def toggle_team_portrait(self):
        if self._closed or self._closing:
            return
        self._poll_generation += 1
        try:
            enabled = self.team_portrait_settings.set(self.team_portrait_var.get())
        except (OSError, ValueError) as exc:
            self._refresh_team_portrait_toggle()
            self.detail_var.set('保存编队头像校验设置失败。' + str(exc))
            messagebox.showerror('保存编队头像校验设置失败', str(exc), parent=self)
            return False
        self._apply_team_portrait_setting(enabled)
        self.detail_var.set('所有账户已' + ('开启' if enabled else '关闭') + '编队头像校验。')
        return True

    def _refresh_lanly_gpu_toggle(self):
        try:
            self._lanly_gpu_saved = self.lanly_gpu_settings.read()
        except Exception as exc:
            self.lanly_use_gpu_var.set(self._lanly_gpu_saved)
            self.detail_var.set('读取所有账户的 GPU 推理设置失败：' + str(exc))
            return False
        self.lanly_use_gpu_var.set(self._lanly_gpu_saved)
        return True

    def toggle_lanly_gpu(self):
        if self._closed or self._closing:
            return
        try:
            self._lanly_gpu_saved = self.lanly_gpu_settings.set(self.lanly_use_gpu_var.get())
        except Exception as exc:
            self._refresh_lanly_gpu_toggle()
            self.detail_var.set('保存所有账户的 GPU 推理设置失败：' + str(exc))
            messagebox.showerror('保存 GPU 推理设置失败', str(exc), parent=self)
            return False
        self.lanly_use_gpu_var.set(self._lanly_gpu_saved)
        self._poll_generation += 1
        self.detail_var.set('GPU 推理设置已' + ('开启' if self._lanly_gpu_saved else '关闭')
                            + '，所有账户统一使用；正在编队或战斗的账户从下一场生效。')
        return True

    def open_updates(self):
        if self._closed or self._closing:
            return
        if self._update_window is not None and self._update_window.winfo_exists():
            self._update_window.deiconify()
            self._update_window.lift()
            return
        window = self._update_window = tk.Toplevel(self)
        window.title('多开账户管理 · 更新软件')
        window.geometry('860x700')
        window.minsize(720, 600)
        self.update_page = UpdatePage(
            window, app_dir=self.program_dir, data_dir=self.store.root,
            on_install=self.install_update, restart_label='安装完成后重新打开多账户管理器',
            on_channel_changed=self.update_notice.check)
        self.update_page.pack(fill='both', expand=True)
        self.update_page.help_label.configure(text=(
            '更新助手和多账户管理器，保留本地配置、账号和历史记录。'
            '点击“退出并安装”后会关闭管理器及同目录的账号助手，再安装更新。'))
        window.protocol('WM_DELETE_WINDOW', self._close_updates)
        self.update_page.check()

    def _close_updates(self):
        if self.update_page is not None:
            self.update_page.close()
            self.update_page = None
        if self._update_window is not None:
            self._update_window.destroy()
            self._update_window = None

    def install_update(self, stage, restart):
        if self._closed or self._closing:
            return
        launch_installer(self.program_dir, stage, restart=restart, restart_target='manager')
        self._exit_for_update = True
        owner = self.master
        if callable(getattr(owner, 'on_close', None)):
            owner._exit_for_update = True
        self.close()

    def _build_account_controls(self, parent):
        buttons = {}
        for label, operation in (("启动当前", "start"), ("停止", "stop"),
                                 ("暂停", "toggle_pause"), ("清除所有代理", "clear_proxy"),
                                 ("打开助手", "toggle_window"),
                                 (decision_source_label(None), "toggle_decision_source")):
            style = 'AccountPrimary.TButton' if operation == 'start' else 'TButton'
            button = ttk.Button(parent, text=label, width=-1, style=style, command=lambda op=operation: self.operate(op))
            button.pack(side='left', padx=(0, 4))
            buttons[operation] = button
            if operation in ('start', 'toggle_window'):
                self._launch_buttons.append(button)
        self._account_controls.append(buttons)

    @staticmethod
    def _paused(status):
        return bool(status and status.get('recognitionPaused', status.get('state') == 'paused'))

    def _update_account_controls(self, status):
        saved = bool(self.current_id and self._editor_baseline is not None and not self._has_unsaved_changes())
        visible = bool(status and not status.get('windowHidden', False))
        paused = self._paused(status)
        can_pause = bool(status and not status.get('verificationRequired') and (paused or status.get('state') in
                                    ('running', 'paused', 'connecting', 'login', 'opening', 'reroll')))
        profile = self._profile_rows.get(self.current_id)
        source = normalize_decision_source((profile or {}).get('team_decision_source'))
        clearing_proxy = self.current_id in getattr(self, '_proxy_clear_pending', set())
        verify = bool(status and status.get('verificationRequired'))
        waiting = self.current_id in self._verification_launches
        ready = not waiting and (not verify or bool(status.get('offline') or status.get('verificationRevision')))
        online = bool(status and not status.get('offline'))
        state = (saved, visible, paused, can_pause, online, source, bool(profile), clearing_proxy, verify, ready, waiting)
        if state == self._controls_state:
            return
        self._controls_state = state
        for buttons in self._account_controls:
            buttons['start'].configure(text='准备核对' if waiting else ('验证核对' if verify else '启动当前'))
            buttons['start'].state(['!disabled'] if saved and ready and not clearing_proxy else ['disabled'])
            buttons['stop'].state(['!disabled'] if online or waiting else ['disabled'])
            buttons['toggle_pause'].configure(text='继续' if paused else '暂停')
            buttons['toggle_pause'].state(['!disabled'] if can_pause else ['disabled'])
            buttons['clear_proxy'].state(['!disabled'] if saved and not clearing_proxy else ['disabled'])
            buttons['toggle_window'].configure(text='隐藏助手' if visible else '打开助手')
            buttons['toggle_window'].state(['!disabled'] if (saved or visible) and not clearing_proxy else ['disabled'])
            buttons['toggle_decision_source'].configure(text=decision_source_label(source))
            buttons['toggle_decision_source'].state(['!disabled'] if profile else ['disabled'])

    def refresh_accounts(self):
        try:
            self._accounts = self._read_accounts()
            self.account_combo.configure(values=["", *self._accounts])
            self._poll_generation += 1
        except Exception as exc:
            self.detail_var.set("读取本地账号失败：" + str(exc))

    @staticmethod
    def _read_accounts():
        # The display only needs identity fields to resolve ticket/history files.
        return {alias: {k: row[k] for k in ('username', 'server_id', 'login_method', 'account_scope') if k in row}
                for alias, row in load_credentials().items() if isinstance(row, dict)}

    def save_new_local_account(self, alias, username, password, *, server_id, login_method=None):
        alias = str(alias).strip() or str(username).strip()
        save_credentials(alias, username, password, allow_replace=False, server_id=server_id, login_method=login_method)
        self.refresh_accounts()
        self.alias_var.set(alias)
        self.detail_var.set('账号已加密保存到本地，请点击“保存配置”后启动。')

    def add_local_account(self):
        self._open_local_account()

    def edit_local_account(self):
        self._open_local_account(edit=True)

    def _open_local_account(self, *, edit=False):
        from local_account_dialog import LocalAccountDialog
        from game_servers import DEFAULT_SERVER
        dialog = getattr(self, '_account_dialog', None)
        if dialog is not None and dialog.winfo_exists():
            dialog.lift()
            return
        try:
            alias = self.alias_var.get().strip()
            account = load_credentials().get(alias, {})
            options = dict(on_save=self.save_new_local_account)
            if edit:
                if not account:
                    self.refresh_accounts()
                    raise ValueError('当前本地账号不存在，请重新选择')
                revision = credential_revision(account)
                options.update(edit_alias=alias, username=account.get('username', ''),
                    bindings=sum(row['account_alias'] == alias for row in self.store.load()),
                    on_save=lambda *args, **kwargs: self._save_account_edit(alias, revision, *args, **kwargs))
            self._account_dialog = LocalAccountDialog(self, **options,
                server_id=account.get('server_id', DEFAULT_SERVER), login_method=account.get('login_method'))
        except Exception as exc:
            self.detail_var.set(('编辑账号失败：' if edit else '新增账号失败：') + str(exc))

    def _save_account_edit(self, original, revision, alias, username, password, **options):
        if self._closing:
            return False
        alias = alias.strip()
        rows = self.store.load()
        workers = self.store.account_workers(rows, original, self.processes)
        if workers:
            accounts = load_credentials()
            updated, _, _ = prepare_edit(accounts, original, alias, username, password, revision=revision, **options)
            if alias == original and updated == accounts[original]:
                return True
            if alias != original and any(row['account_alias'] == alias for row in rows):
                raise ValueError('该账号名称已绑定其他标签，请使用不同的名称')
            self._close_for_account_edit(original, workers)
            return False
        rows = self.store.edit_account(original, alias, username, password, revision=revision,
                                       processes=self.processes, **options)
        # Refresh just the saved account binding. Other fields may still be drafts.
        self.refresh_accounts()
        self._profile_rows = {row['id']: row for row in rows}
        for row in rows:
            if row['account_alias'] != alias:
                continue
            identity = row['id']
            self._verification_launches.pop(identity, None)
            self._statuses[identity] = self.store.display_status(row)
            if self.tabs.exists(identity):
                self.tabs.item(identity, text=profile_display_name(row))
            baseline = self._editor_baseline
            if identity == self.current_id and baseline and baseline['account_alias'] == original:
                baseline.update(account_alias=alias, name=row['name'])
                baseline.pop('account_scope', None)
                if 'account_scope' in row:
                    baseline['account_scope'] = row['account_scope']
        self.alias_var.set(alias)
        if original != alias:
            self._refresh_copy_sources(keep_selection=True)
        self._refresh_ticket_counts(rows)
        self.detail_var.set('本地账号已更新。' + ('其他配置尚未保存。' if self._has_unsaved_changes() else ''))
        return True

    def _close_for_account_edit(self, original, workers):
        dialog = self._account_dialog
        if not all(workers.values()):
            raise ValueError('助手正在启动或退出，请稍后再保存')
        if not messagebox.askyesno('关闭关联助手',
                f'此账号有 {len(workers)} 个助手已打开。是否停止任务并关闭这些助手？关闭后将自动保存修改。',
                parent=dialog):
            dialog.status_var.set('未关闭助手，账号未修改。')
            return
        for identity, status in workers.items():
            self._verification_launches.pop(identity, None)
            if not self.store.request_close(identity, status['runToken']):
                raise ValueError('助手状态已变化，请重新保存')
        dialog.wait_for_workers(lambda: bool(self.store.account_workers(self.store.load(), original, self.processes)))

    def refresh_profiles(self, select=None):
        rows = self.store.load()
        self._poll_generation += 1
        self._profile_rows = {row['id']: row for row in rows}
        self._statuses = {row['id']: self.store.display_status(row) for row in rows}
        self._dispatch_verification_launches()
        self._table_states.clear()
        self._saved_profile_count = len(rows)
        self._update_device_choices(rows)
        self.tabs.delete(*self.tabs.get_children())
        for row in rows:
            status = self._statuses[row['id']]
            self.tabs.insert("", "end", iid=row["id"], text=profile_display_name(row),
                             values=("--", row['reserved_tickets'], status.get('label', '就绪') if status else '未运行'))
        self._apply_ticket_counts(rows, self._collect_counts(self.ticket_store, rows, self._accounts, self.alias_var.get().strip()))
        wanted = select or self.current_id
        if wanted and self.tabs.exists(wanted):
            self.tabs.selection_set(wanted)
            self.tabs.focus(wanted)
            self._selected()
        else:
            self.current_id = None
            self._editor_baseline = None
            self.editor.pack_forget()
            self.empty_tip.configure(text='选择左侧账号查看运行日志、对局结果和账号配置。' if rows
                                     else '点击账号列表旁的“＋ 新建”绑定设备和本地账号。')
            self.empty_tip.pack(fill='both', expand=True)
        self._update_launch_controls()

    def _refresh_ticket_counts(self, rows=None):
        try:
            self._accounts = self._read_accounts()
        except Exception:
            self._accounts = {}
        rows = self.store.load() if rows is None else rows
        self._apply_ticket_counts(rows, self._collect_counts(self.ticket_store, rows, self._accounts, self.alias_var.get().strip()))
        if self.editor.select() == str(self.scores_page):
            self._refresh_score_history(self._accounts)

    @staticmethod
    def _collect_counts(tickets, rows, accounts, preview_alias):
        aliases = {row.get('account_alias', '') for row in rows} | {preview_alias}
        return {alias: tickets.count(accounts.get(alias)) for alias in aliases if alias}

    def _apply_ticket_counts(self, rows, counts):
        self._ticket_counts = counts
        for row in rows:
            identity = row['id']
            if not self.tabs.exists(identity):
                continue
            alias = (self.alias_var.get().strip() if identity == self.current_id
                     else row.get('account_alias', ''))
            count = counts.get(alias)
            tickets = str(count) if count is not None else '--'
            if self.tabs.set(identity, 'tickets') != tickets:
                self.tabs.set(identity, 'tickets', tickets)
            reserve = str(row['reserved_tickets'])
            if self.tabs.set(identity, 'reserved_tickets') != reserve:
                self.tabs.set(identity, 'reserved_tickets', reserve)
            baseline = self._editor_baseline
            if (identity == self.current_id and baseline and not self._has_unsaved_changes()
                    and (row['serial'], row['account_alias']) == (baseline['serial'], baseline['account_alias'])
                    and any(row[key] != baseline[key] for key in (*RUN_SETTINGS_DEFAULTS, 'disabled_role_ids'))):
                baseline.update({key: row[key] for key in RUN_SETTINGS_DEFAULTS})
                self._filling_editor = True
                try:
                    self._set_run_fields(row)
                    if row['disabled_role_ids'] != baseline['disabled_role_ids']:
                        baseline['disabled_role_ids'] = row['disabled_role_ids']
                        self.disabled_roles_page.set_profile(profile_display_name(row), row['disabled_role_ids'])
                finally:
                    self._filling_editor = False
                self._update_launch_controls()

    def _refresh_score_history(self, accounts):
        row = self._editor_baseline or {}
        self._display_scores(self._read_scores(self.store.root, row, accounts))

    @staticmethod
    def _read_scores(root, row, accounts, *, include_logs=False):
        alias = row.get('account_alias') or ''
        path = None
        label = profile_display_name(row) if row else '请选择已保存的账号'
        try:
            path = history_path(root, account=accounts.get(alias), alias=alias, profile_id=row.get('id'))
            rows = read_settlements(path)
            caption = label if rows or not row else f'{label} · 暂无对局结果'
            if rows:
                caption += ' · 耗时不含刷开局'
                if include_logs:
                    rows = legacy_result_durations(root, alias, rows)
                if any(r.get('duration_from_log') for r in rows):
                    caption += ' · “约”表示根据旧日志估算'
        except (OSError, ValueError) as exc:
            rows, caption = [], f'{label} · 读取结算记录失败：{exc}'
        return path, caption, rows

    def _display_scores(self, signature):
        if self._scores_signature != signature:
            self._scores_signature = signature
            _, caption, rows = signature
            self.scores_caption.set(caption)
            self.score_table.delete(*self.score_table.get_children())
            # Allow horizontal scrolling at high DPI instead of clipping the cause.
            longest = max((self._result_font.measure(row['reason']) for row in rows if 'reason' in row), default=0)
            score_width = max(self._score_min_width, longest + 24)
            self.score_table.column('score', width=score_width, minwidth=score_width)
            for index, entry in enumerate(rows):
                timestamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(entry['time']))
                tags = ('alternate',) if index % 2 else ()
                if 'score' not in entry:
                    tags += ('failure',)
                value = entry['score'] if 'score' in entry else entry['reason']
                duration = _format_result_duration(entry.get('duration_seconds'))
                if duration != '—' and entry.get('duration_from_log'):
                    duration = '约' + duration
                self.score_table.insert('', 'end', values=(timestamp, duration, value), tags=tags)

    def _editor_page_changed(self, _event=None):
        if self._closed or self._closing:
            return
        page = self.editor.select()
        if page == str(self.disabled_roles_page):
            self.disabled_roles_page.refresh()
        elif not self.current_id:
            return
        elif page == str(self.scores_page):
            self._request_scores()
        elif page == str(self.activity_page):
            self._render_activity(self._statuses.get(self.current_id))

    def _request_scores(self):
        row = self._editor_baseline or {}
        key = tuple(row.get(field) for field in ('id', 'account_alias', 'serial'))
        if key == self._scores_for:
            return
        self._scores_for = key
        self._display_scores((None, profile_display_name(row) + ' · 正在读取对局结果…', []))
        self._need_scores = True
        if not self._poll_pending:
            if self._timer is not None:
                self.after_cancel(self._timer)
            self._timer = self.after_idle(self._poll)

    def _update_device_choices(self, rows=None):
        rows = self.store.load() if rows is None else rows
        choices = list(dict.fromkeys([*self._device_serials, *(row["serial"] for row in rows)]))
        self.serial_combo.configure(values=choices)

    def refresh_devices(self):
        self._update_device_choices()
        if self.adb is None or self._closed or self._closing:
            return
        if self._device_refresh_busy:
            self._device_refresh_pending = True
            return
        self._device_refresh_busy = True
        self.device_refresh_button.configure(text="刷新中…", state="disabled")
        adb, results = self.adb, self._device_results
        addresses = [self.serial_var.get().strip(), *(row['serial'] for row in self.store.load())]
        def worker():
            try:
                rows = scan_adb_devices(adb, addresses=addresses)
                results.put(([serial for serial, state in rows if state == "device"], ""))
            except Exception as exc:
                results.put((None, "刷新设备失败：" + str(exc)))
        threading.Thread(target=worker, daemon=True, name="profile-adb-devices").start()

    def _selected(self, _event=None):
        if self._closing:
            return
        selection = self.tabs.selection()
        if not selection:
            return
        if _event is not None and selection[0] == self.current_id and self._editor_baseline is not None:
            return
        row = self._profile_rows.get(selection[0])
        if row is None:
            return
        prior_page = self.editor.select() if self.current_id and self.editor.winfo_manager() else ''
        self.current_id = row["id"]
        self._editor_baseline = dict(row)
        self._fill_profile(row)
        self._refresh_copy_sources()
        if not self.editor.winfo_manager():
            self.empty_tip.pack_forget()
            self.editor.pack(fill="both", expand=True)
        if not prior_page:
            self.editor.select(self.activity_page)
        self._show_status(row)
        if prior_page == str(self.scores_page):
            self._request_scores()
        elif prior_page == str(self.disabled_roles_page):
            self.disabled_roles_page.refresh()
        self._update_launch_controls()

    def new_profile(self):
        if self._closing:
            return
        self.current_id = None
        self._editor_baseline = None
        self._scores_for = None
        self._refresh_score_history({})
        self.tabs.selection_remove(*self.tabs.selection())
        self._fill_profile(None)
        self._refresh_copy_sources()
        self.status_var.set("新建账号标签")
        self.detail_var.set("填写 ADB 地址并选择本地账号，然后保存。")
        self.empty_tip.pack_forget()
        self.editor.pack(fill="both", expand=True)
        self.editor.select(self.config_page)
        self._render_activity(None)
        self._update_launch_controls()

    def _fill_profile(self, row):
        self._filling_editor = True
        try:
            self.name_var.set(profile_display_name(row) if row else '')
            self.serial_var.set(row['serial'] if row else '')
            self.alias_var.set(row['account_alias'] if row else '')
            self.auto_login_var.set(row['auto_login'] if row else True)
            self._set_run_fields(row or RUN_SETTINGS_DEFAULTS)
            self.disabled_roles_page.set_profile(self.name_var.get(), (row or {}).get('disabled_role_ids', []))
        finally:
            self._filling_editor = False

    def _set_run_fields(self, settings):
        self.reserved_tickets_var.set(str(settings['reserved_tickets']))
        self.target_score_enabled_var.set(settings['target_score_enabled'])
        self.target_score_var.set(str(settings['target_score'] or ''))

    def _refresh_copy_sources(self, *, keep_selection=False):
        controls = (self.copy_source_combo, self.disabled_roles_page.source_combo)
        selected = {}
        if keep_selection:
            for combo in controls:
                index = combo.current()
                if 0 <= index < len(self._copy_source_ids):
                    selected[combo] = self._copy_source_ids[index]
        sources = [row for identity, row in self._profile_rows.items() if identity != self.current_id]
        self._copy_source_ids = [row['id'] for row in sources]
        labels = [f"{profile_display_name(row)} · {row['serial']}" for row in sources]
        if len(set(labels)) != len(labels):
            labels = [f'{index}. {label}' for index, label in enumerate(labels, 1)]
        self.disabled_roles_page.set_sources(labels)
        self.copy_source_combo.configure(values=labels)
        if not keep_selection:
            self.copy_disabled_roles_var.set(False)
        self.copy_disabled_roles_check.state(['!disabled'] if sources else ['disabled'])
        if sources:
            self.copy_source_combo.current(0)
        else:
            self.copy_source_combo.set('')
        for combo, identity in selected.items():
            if identity in self._copy_source_ids:
                combo.current(self._copy_source_ids.index(identity))
        self.copy_button.state(['!disabled'] if sources else ['disabled'])

    def sync_disabled_roles(self):
        if self._closing:
            return
        page = self.disabled_roles_page
        index = page.source_combo.current()
        try:
            if not 0 <= index < len(self._copy_source_ids):
                raise ValueError('请选择另一个已保存的来源账号')
            source = self.store.get(self._copy_source_ids[index])
            if not source or source['id'] == self.current_id:
                raise ValueError('来源账号已失效，请重新选择')
            page.preview_sync(source['disabled_role_ids'])
        except (OSError, ValueError) as exc:
            page.status_var.set(str(exc))
            self.detail_var.set(str(exc))

    def copy_profile_settings(self):
        index = self.copy_source_combo.current()
        if index < 0 or index >= len(self._copy_source_ids):
            self.detail_var.set('请选择另一个已保存的来源账号')
            return
        return self.save_profile(copy_from=self._copy_source_ids[index])

    def _has_unsaved_changes(self):
        if self._editor_baseline is None:
            return bool(self.editor.winfo_manager())
        values = dict(serial=self.serial_var.get().strip(), account_alias=self.alias_var.get().strip(),
                      disabled_role_ids=self.disabled_roles_page.disabled_ids,
                      auto_login=bool(self.auto_login_var.get()), target_score_enabled=self.target_score_enabled_var.get())
        if (self.reserved_tickets_var.get().strip() != str(self._editor_baseline['reserved_tickets'])
                or self.target_score_var.get().strip() != str(self._editor_baseline['target_score'] or '')):
            return True
        return any(value != self._editor_baseline.get(key) for key, value in values.items())

    def _update_launch_controls(self, *_args):
        if self._closing or self._filling_editor:
            return
        self.target_score_entry.configure(state='normal' if self.target_score_enabled_var.get() else 'disabled')
        self.edit_account_button.state(['!disabled'] if self.alias_var.get().strip() else ['disabled'])
        dirty = self._has_unsaved_changes()
        if dirty:
            self._verification_launches.pop(self.current_id, None)
        self.disabled_roles_page.set_dirty(dirty)
        selected_saved = bool(self.current_id and self._editor_baseline is not None and not dirty)
        self._update_account_controls(self._statuses.get(self.current_id))
        self.start_all_button.state(['!disabled'] if self._saved_profile_count and not dirty else ['disabled'])
        if dirty:
            self.save_state_var.set('配置未保存，请先点击“保存配置”，再启动账号。')
        elif selected_saved:
            self.save_state_var.set('配置已保存。')
        else:
            self.save_state_var.set('请选择已保存的账号，或新建并保存配置。')

    def save_profile(self, *, copy_from=None):
        if self._closing:
            return
        try:
            selected_page = self.editor.select()
            name = profile_display_name(dict(account_alias=self.alias_var.get(), serial=self.serial_var.get()))
            baseline = self._editor_baseline
            include_roles = bool(copy_from and self.copy_disabled_roles_var.get())
            if not copy_from and self.target_score_enabled_var.get() and not parse_target_score(self.target_score_var.get()):
                raise ValueError('启用目标分数时须填写最多 9 位的正整数')
            row = self.store.save(identity=self.current_id, name=name, serial=self.serial_var.get(),
                                  account_alias=self.alias_var.get(), auto_login=self.auto_login_var.get(),
                                  account_scope=self._accounts.get(self.alias_var.get().strip(), {}).get('account_scope'),
                                  reserved_tickets=self.reserved_tickets_var.get(), target_score=self.target_score_var.get(),
                                  disabled_role_ids=self.disabled_roles_page.disabled_ids,
                                  target_score_enabled=self.target_score_enabled_var.get(), baseline=baseline,
                                  account_label=True, copy_from=copy_from, copy_disabled_roles=include_roles)
            self.current_id = row["id"]
            self.refresh_profiles(select=self.current_id)
            if selected_page:
                self.editor.select(selected_page)
            if copy_from:
                note = ('来源账号尚无独立保存的玩法设置，路线、刷开局和决策参数采用本机默认值。'
                        if row['copied_settings'].get('used_shared_defaults') else '')
                role_note = '禁用名单已同步，下次编队生效。' if include_roles else ''
                self.detail_var.set('来源设置已复制并保存，下次启动目标账号时生效。' + role_note + note)
            elif (baseline and (row['serial'], row['account_alias']) == (baseline['serial'], baseline['account_alias'])
                    and any(row[key] != baseline[key] for key in RUN_SETTINGS_DEFAULTS)
                    and self.store.command(row['id'], 'run_settings')):
                self.detail_var.set('已保存，已通知当前助手更新保留票数和目标分数。')
            elif (baseline and (row['serial'], row['account_alias']) == (baseline['serial'], baseline['account_alias'])
                  and row['disabled_role_ids'] != baseline['disabled_role_ids']):
                self.detail_var.set('禁用角色已保存，助手将在下次编队时使用新名单。')
            else:
                self.detail_var.set('配置已保存，下次启动账号时生效。')
            return row
        except Exception as exc:
            self.detail_var.set(str(exc))
            self.save_state_var.set(str(exc))
            self.disabled_roles_page.status_var.set(str(exc))
            return None

    def _account_label_changed(self, *_args):
        if self._filling_editor:
            return
        label = profile_display_name(dict(account_alias=self.alias_var.get(), serial=self.serial_var.get()))
        self.name_var.set(label)
        self.disabled_roles_page.set_display_name(label)
        if self.current_id and self.tabs.exists(self.current_id):
            self.tabs.item(self.current_id, text=label)
            count = self._ticket_counts.get(self.alias_var.get().strip())
            self.tabs.set(self.current_id, 'tickets', str(count) if count is not None else '--')
        self._update_launch_controls()

    def delete_profile(self):
        if self._closing:
            return
        if not self.current_id:
            return
        if self.store.status(self.current_id):
            self.detail_var.set("请先停止并关闭对应助手，再删除标签。")
            return
        self.store.delete(self.current_id)
        self.current_id = None
        self.refresh_profiles()

    def _launch_verification(self, row):
        identity = row['id']
        if self.store.status(identity):
            self.detail_var.set('助手已上线，请等待状态刷新后再核对。')
            return
        process = self.processes.get(identity)
        if process is not None and process.poll() is None:
            self.detail_var.set('助手正在启动，请等待状态刷新后再核对。')
            return
        stamp = self.store.verification_stamp(row)
        # Launch without --managed-start. Only this click authorizes one read on
        # this child, after the worker restores the same on-disk reminder.
        process = self.processes[identity] = self.launcher(row, False)
        self._verification_launches[identity] = (process, stamp, time.monotonic() + 60)
        self._poll_generation += 1
        self._show_status(row)

    def _dispatch_verification_launches(self):
        for identity, (process, stamp, deadline) in list(self._verification_launches.items()):
            row = self._profile_rows.get(identity)
            status = self._statuses.get(identity)
            try:
                if (time.monotonic() >= deadline or not row or not row.get('auto_login')
                        or identity in self._proxy_clear_pending or self.processes.get(identity) is not process
                        or process.poll() is not None or self.store.verification_stamp(row) != stamp):
                    self._verification_launches.pop(identity)
                    continue
                if status and status.get('offline'):
                    continue
                # Consume before writing IPC. A late heartbeat or a second worker
                # can never inherit the user's original verification request.
                self._verification_launches.pop(identity)
                if (status and status.get('pid') == process.pid and status.get('verificationRequired')
                        and self.store.verify_opening(row, status)):
                    status['verificationRevision'] = None
            except (OSError, ValueError):
                self._verification_launches.pop(identity, None)

    def operate(self, operation, row=None):
        if self._closed or self._closing:
            return
        try:
            identity = row.get('id') if row is not None else self.current_id
            if not identity:
                self.detail_var.set('请先点击“保存配置”，再启动账号。')
                return
            if operation in ('stop', 'clear_proxy', 'close') and self._verification_launches.pop(identity, None):
                self._update_account_controls(self._statuses.get(self.current_id))
                if operation == 'stop' and not self.store.status(identity):
                    self.detail_var.set('已取消本次核对。')
                    return
            if operation == 'toggle_decision_source':
                saved = self.store.get(identity)
                if saved is None:
                    raise ValueError('该账号配置尚未保存或已被删除，请重新选择。')
                source = next_decision_source(saved.get('team_decision_source'))
                saved = self.store.set_decision_source(identity, source)
                self._profile_rows[identity] = saved
                self._poll_generation += 1
                if self._editor_baseline is not None and identity == self.current_id:
                    self._editor_baseline['team_decision_source'] = source
                live = self.store.command(identity, 'decision_source', decision_source=source)
                self.detail_var.set(f"已切换为{decision_source_label(source)[3:]}决策；" +
                                    ('已通知当前助手。' if live else '下次打开助手时生效。'))
                self._update_account_controls(self.store.display_status(saved))
                return
            if operation in ('toggle_pause', 'toggle_window'):
                status = self.store.status(identity)
                if operation == 'toggle_pause':
                    if not status:
                        self.detail_var.set('该账号当前没有运行中的助手。')
                        return
                    operation = 'resume' if self._paused(status) else 'pause'
                else:
                    operation = 'hide' if status and not status.get('windowHidden', False) else 'show'
            if operation in ('start', 'show') and identity == self.current_id and self._has_unsaved_changes():
                self.detail_var.set('配置已修改，请先点击“保存配置”，再启动账号。')
                self.editor.select(self.config_page)
                return
            if operation in ('start', 'show') and identity in self._proxy_clear_pending:
                self.detail_var.set('代理清理尚未完成，请等待设备重启后再启动助手。')
                return
            single_start = operation == 'start' and row is None
            row = self.store.get(identity)
            if row is None:
                self.detail_var.set('该账号配置尚未保存或已被删除，请重新选择或保存配置。')
                return
            if operation == 'clear_proxy':
                self.clear_profile_proxy(row)
                return
            if operation == 'start':
                shown = self._statuses.get(identity) or {}
                if single_start and shown.get('verificationRequired'):
                    if (shown.get('accountAlias'), shown.get('deviceSerial')) != (row['account_alias'], row['serial']):
                        self.detail_var.set('账号或设备已变更，请重新选择原账号核对。')
                    elif not row.get('auto_login'):
                        self.detail_var.set('请先在账号配置中同意自动登录并保存。')
                    elif shown.get('offline'):
                        if identity not in self._verification_launches:
                            self._launch_verification(row)
                    elif not self.store.verify_opening(row, shown):
                        self.detail_var.set('助手状态已变化，请等待状态刷新后再核对。')
                    else:
                        shown['verificationRevision'] = None
                    return
                # A batch start must never acknowledge a challenge or create a login loop.
                if shown.get('verificationRequired') or self.store.verification_path(row).is_file():
                    return
            if operation in ("start", "show"):
                if self.store.command(row["id"], operation):
                    return
                process = self.processes.get(row["id"])
                if process is not None and process.poll() is None:
                    self.detail_var.set("该账号助手正在启动，请稍候。")
                    return
                self.processes[row["id"]] = self.launcher(row, operation == "start")
                self.tabs.set(row["id"], "status", "启动中")
            elif not self.store.command(row["id"], operation):
                self.detail_var.set("该账号当前没有运行中的助手。")
        except Exception as exc:
            self.detail_var.set("操作失败：" + str(exc))

    def clear_profile_proxy(self, row):
        identity, serial = row['id'], str(row.get('serial') or '').strip()
        if not serial or (identity == self.current_id and self._has_unsaved_changes()):
            self.detail_var.set('请先保存当前设备配置，再清除代理。')
            return
        if identity in self._proxy_clear_pending:
            self.detail_var.set('该设备正在清除代理，请稍候。')
            return
        status = self.store.status(identity)
        active_states = {'running', 'paused', 'connecting', 'login', 'opening', 'reroll'}
        for profile in self.store.load():
            other = self.store.status(profile['id'])
            active_serial = str((other or {}).get('deviceSerial') or profile.get('serial') or '').strip()
            if other and active_serial == serial and (profile['id'] != identity or other.get('state') in active_states):
                self.detail_var.set('目标设备正被助手使用，请先停止该设备上的任务并等待清理完成。')
                return
        if status and str(status.get('deviceSerial') or serial) != serial:
            self.detail_var.set('当前助手与保存的设备不同，请先关闭助手并重新打开。')
            return
        process = self.processes.get(identity)
        if not status and process is not None and process.poll() is None:
            self.detail_var.set('助手正在启动或关闭，请等待状态确认后再清除代理。')
            return
        if not messagebox.askyesno('确认清除当前设备代理',
                f'只会清除并重启下面这一台设备：\n\n{serial}\n\n其它模拟器不受影响，是否继续？', parent=self):
            return
        # A live assistant must perform its own cleanup so its proxy process
        # and restore bookkeeping cannot write the old proxy back afterwards.
        if status:
            if self.store.command(identity, 'clear_proxy', device_serial=serial):
                self.detail_var.set('已通知当前助手清除代理；结果会显示在该助手及运行日志中。')
            else:
                self.detail_var.set('助手状态已变化，请重新确认设备后再试。')
            return
        self._proxy_clear_pending.add(identity)
        self._update_account_controls(None)
        adb, results = self.adb, self._proxy_clear_results
        def worker():
            try:
                text = clear_idle_device_proxy(adb, serial)
            except Exception as exc:
                text = '清除代理失败：' + str(exc)
            results.put((identity, serial, text))
        try:
            threading.Thread(target=worker, daemon=True, name='manager-clear-device-proxy').start()
        except Exception as exc:
            self._proxy_clear_pending.discard(identity)
            self._update_account_controls(None)
            self.detail_var.set('无法启动代理清理任务：' + str(exc))
            return
        self.detail_var.set('正在清除当前设备代理：' + serial)

    def operate_all(self, operation):
        if self._closed or self._closing:
            return
        if operation == 'stop':
            self._verification_launches.clear()
        if operation == 'start' and self._has_unsaved_changes():
            self.detail_var.set('当前配置未保存，请先点击“保存配置”，再启动全部账号。')
            self.editor.select(self.config_page)
            return
        rows = self.store.load()
        for index, row in enumerate(rows):
            self._batch_timers.append(self.after(index * 350, lambda item=row: self.operate(operation, item)))

    def check_connection(self):
        if self.adb is None:
            return
        serial = self.serial_var.get().strip()
        self.detail_var.set("正在检测所选设备…")
        adb = self.adb
        results = self._connection_results
        def worker():
            try:
                if ":" in serial:
                    adb.connect(serial)
                online = any(device == serial and state == "device" for device, state in adb.devices())
                message = "设备在线，可以启动。" if online else "尚未发现该设备，请检查 ADB 地址和模拟器。"
            except Exception as exc:
                message = "连接失败：" + str(exc)
            results.put((serial, message))
        threading.Thread(target=worker, daemon=True, name="profile-adb-check").start()

    def _show_status(self, row):
        status = self._statuses.get(row['id'])
        self.status_var.set(f"{profile_display_name(row)} · {status.get('label', '就绪') if status else '未运行'}")
        self.detail_var.set(status.get("detail", "") if status else f"{row['serial']}  ·  {row['account_alias'] or '尚未选择账号'}")
        self._render_activity(status)

    def _render_activity(self, status, fallback='未启动'):
        self._update_account_controls(status)
        configured = self.alias_var.get().strip() or self.serial_var.get().strip() or '未选择本地账号'
        alias = str((status or {}).get('accountAlias') or configured)
        serial = str((status or {}).get('deviceSerial') or self.serial_var.get().strip())
        header = f'{alias}  ·  {serial}' if serial else alias
        if status and alias != configured:
            header += f'（当前助手账号；新配置“{configured}”下次启动生效）'
        if status and status.get('windowHidden') and not status.get('offline'):
            header += '（助手已隐藏）'
        self.activity_account_var.set(header)
        operation = str((status or {}).get('currentOperation') or (status or {}).get('detail') or fallback)
        if self.current_id in self._verification_launches:
            operation = '正在打开助手，准备核对当前对局。点击“停止”可取消。'
            self.detail_var.set(operation)
        self.current_operation_var.set('当前操作：' + operation)
        if self.current_id and self.editor.select() != str(self.activity_page):
            return
        raw = (status or {}).get('logTail', [])
        lines = [line[:1200] for line in raw[-80:] if isinstance(line, str)] if isinstance(raw, list) else []
        signature = (self.current_id, (status or {}).get('runToken'), tuple(lines))
        if signature == self._activity_signature:
            return
        previous = self._activity_signature
        self._activity_signature = signature
        view = self.activity_log.yview()
        changed_account = previous is None or previous[:2] != signature[:2]
        self.activity_log.configure(state='normal')
        overlap = 0
        if not changed_account and lines:
            old = previous[2]
            for size in range(min(len(old), len(lines)), 0, -1):
                if old[-size:] == signature[2][:size]:
                    overlap = size
                    break
        if overlap:
            removed = sum(s.count('\n') + 1 for s in old[:-overlap])
            if removed:
                self.activity_log.delete('1.0', f'{removed + 1}.0')
            if len(lines) > overlap:
                self.activity_log.insert('end', '\n' + '\n'.join(lines[overlap:]))
        else:
            self.activity_log.delete('1.0', 'end')
            self.activity_log.insert('end', '\n'.join(lines) if lines else '暂无运行日志，启动当前账号后会自动更新。')
        self.activity_log.configure(state='disabled')
        if changed_account or not view or view[1] >= .99:
            self.activity_log.see('end')
        elif not overlap:
            self.activity_log.yview_moveto(view[0])

    def _drain_proxy_clear_results(self):
        while True:
            try:
                identity, serial, text = self._proxy_clear_results.get_nowait()
            except queue.Empty:
                return
            self._proxy_clear_pending.discard(identity)
            if identity == self.current_id:
                self.detail_var.set(text)
                if not self._closing:
                    self._update_account_controls(self.store.status(identity))

    @staticmethod
    def _read_poll(store, tickets, gpu_settings, results, generation, preview_alias, score_row, portrait_settings):
        try:
            rows = store.load()
            statuses = {row['id']: store.display_status(row) for row in rows}
            try:
                accounts = MultiInstanceManager._read_accounts()
            except Exception:
                accounts = {}
            counts = MultiInstanceManager._collect_counts(tickets, rows, accounts, preview_alias)
            scores = MultiInstanceManager._read_scores(store.root, score_row, accounts, include_logs=True) if score_row else None
            gpu = None
            error = ''
            try:
                gpu = gpu_settings.poll()
            except (ConfigurationBusyError, FileNotFoundError, PermissionError):
                pass
            except (ValueError, OSError) as exc:
                error = '读取所有账户的 GPU 推理设置失败：' + str(exc)
            portrait = None
            try:
                portrait = portrait_settings.poll()
            except ConfigurationBusyError:
                pass
            except (ValueError, OSError) as exc:
                portrait = True
                error += '读取编队头像校验设置失败，已按开启处理。' + str(exc)
            result = (rows, statuses, accounts, counts, score_row, scores, gpu, portrait)
            results.put((generation, result, error))
        except Exception as exc:
            results.put((generation, None, '读取账号状态失败：' + str(exc)))

    def _apply_poll(self, result):
        rows, self._statuses, self._accounts, counts, score_row, scores, gpu, portrait = result
        if portrait is not None and self._team_portrait_saved != portrait:
            self._apply_team_portrait_setting(portrait)
        if gpu is not None and self._lanly_gpu_saved != gpu:
            self._lanly_gpu_saved = gpu
            self.lanly_use_gpu_var.set(gpu)
        self._profile_rows = {row['id']: row for row in rows}
        self._dispatch_verification_launches()
        self._apply_ticket_counts(rows, counts)
        current = self._editor_baseline or {}
        if (score_row and self.editor.select() == str(self.scores_page) and
                all(score_row.get(key) == current.get(key) for key in ('id', 'account_alias', 'serial'))):
            self._display_scores(scores)
        active_count = 0
        identities = self.tabs.get_children()
        for identity in identities:
            status = self._statuses.get(identity)
            process = self.processes.get(identity)
            label = status.get('label', '就绪') if status else ('启动中' if process is not None and process.poll() is None else '未运行')
            state = (status or {}).get('state')
            active = state in ('running', 'connecting', 'login', 'reroll', 'opening')
            paused = self._paused(status)
            active_count += int(active and not paused)
            tag = 'attention' if paused or state == 'error' else ('active' if active else '')
            if self._table_states.get(identity) != (label, tag):
                self._table_states[identity] = (label, tag)
                self.tabs.set(identity, 'status', label)
                self.tabs.item(identity, tags=(tag,) if tag else ())
            if identity == self.current_id:
                self.status_var.set(self.name_var.get() + ' · ' + label)
                if status:
                    self.detail_var.set(status.get('detail', ''))
                self._render_activity(status, label)
        self.summary_var.set(f'{len(identities)} 个账号 · {active_count} 个运行中')

    def _poll(self):
        if self._closed or self._closing:
            return
        try:
            self.force_mumu_ipc_toggle.poll()
            self._drain_proxy_clear_results()
            while not self._device_results.empty():
                serials, error = self._device_results.get_nowait()
                self._device_refresh_busy = False
                self.device_refresh_button.configure(text="刷新设备", state="normal")
                if serials is not None:
                    self._device_serials = serials
                    self._update_device_choices()
                elif error:
                    self.detail_var.set(error)
                if self._device_refresh_pending:
                    self._device_refresh_pending = False
                    self.refresh_devices()
            while not self._connection_results.empty():
                serial, message = self._connection_results.get_nowait()
                if self.serial_var.get().strip() == serial:
                    self.detail_var.set(message)
            if not self._poll_pending:
                row = dict(self._editor_baseline or {}) if self.editor.select() == str(self.scores_page) else {}
                self._need_scores = False
                self._poll_pending = True
                args = (self.store, self.ticket_store, self.lanly_gpu_settings, self._poll_results,
                        self._poll_generation, self.alias_var.get().strip(), row, self.team_portrait_settings)
                threading.Thread(target=self._read_poll, args=args, daemon=True, name='manager-account-refresh').start()
            else:
                try:
                    generation, result, error = self._poll_results.get_nowait()
                except queue.Empty:
                    return
                self._poll_pending = False
                if generation == self._poll_generation:
                    if result is not None:
                        self._apply_poll(result)
                    if error:
                        self.detail_var.set(error)
        finally:
            delay = 40 if self._poll_pending else (0 if self._need_scores else 1000)
            self._timer = self.after(delay, self._poll)

    def close(self):
        if self._closed or self._closing:
            return
        self._closing = True
        self.update_notice.close()
        self._close_updates()
        self.close_status_var.set('正在关闭全部助手，请稍候…')
        self.title('正在关闭全部助手…')
        self.configure(cursor='watch')
        self._cancel_timers()
        def disable(parent):
            for widget in parent.winfo_children():
                if isinstance(widget, (ttk.Button, ttk.Entry, ttk.Combobox, ttk.Checkbutton, ttk.Treeview)):
                    widget.state(['disabled'])
                disable(widget)
        disable(self)
        self._poll_close()
        owner = self.master
        if getattr(owner, '_managed_profile', None) and not getattr(owner, '_app_closing', False):
            owner.after_idle(owner.on_close)

    def _cancel_timers(self):
        self._verification_launches.clear()
        for timer in (self._timer, self._close_timer, *self._batch_timers):
            if timer is not None:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
        self._timer = self._close_timer = None
        self._batch_timers.clear()

    def _poll_close(self):
        self._close_timer = None
        if self._closed:
            return
        try:
            self._drain_proxy_clear_results()
            identities = set(self.tabs.get_children()) | set(self.processes)
            directory = self.store.root / 'data/managed_instances'
            if directory.is_dir():
                identities.update(path.name for path in directory.iterdir()
                                  if path.is_dir() and re.fullmatch('[a-f0-9]{32}', path.name))
            errors = []
            for identity in identities:
                try:
                    status = self.store.shutdown_status(identity)
                    if not status:
                        continue
                    pid = status.get('pid')
                    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
                        continue
                    key = (identity, status['runToken'])
                    target = self._close_targets.get(key)
                    if target is None:
                        if status.get('state') == 'closed':
                            continue
                        target = self._close_targets[key] = dict(
                            watch=ProcessExitWatch(pid, started_before=status.get('heartbeat')), requested=False)
                    if not target['watch'].exited() and not target['requested']:
                        target['requested'] = (status.get('state') in ('closing', 'closed') or
                                               self.store.request_close(identity, status['runToken']))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    errors.append(str(exc))
            running = sum(not target['watch'].exited() for target in self._close_targets.values())
            starting = sum(process is not None and process.poll() is None for process in self.processes.values())
            clearing = len(self._proxy_clear_pending)
            if not running and not starting and not clearing and not errors:
                self._dispose()
                return
            if errors:
                self.close_status_var.set('退出助手尚未完成，正在重试：' + errors[0])
            elif clearing:
                self.close_status_var.set(f'正在等待 {clearing} 台设备完成代理清理；'
                                          f'{max(running, starting)} 个助手退出中…')
            else:
                self.close_status_var.set(f'正在等待 {max(running, starting)} 个助手完成清理并退出…')
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.close_status_var.set('退出助手尚未完成，正在重试：' + str(exc))
        self._close_timer = self.after(250, self._poll_close)

    def _dispose(self):
        if self._closed:
            return
        self._closed = True
        self.update_notice.close()
        self._close_updates()
        self._cancel_timers()
        for target in self._close_targets.values():
            target['watch'].close()
        self.destroy()
