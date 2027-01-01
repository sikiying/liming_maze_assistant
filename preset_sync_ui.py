"""Page 4 server preset comparison controls."""
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from preset_sync import MAX_BYTES, apply_sync_plan, build_sync_plan, describe_team, download_presets, fingerprint, validate_presets


STATUS = {'same': '内容一致', 'update': '服务器更新', 'new': '服务器新增', 'conflict': '内容有差异', 'local': '仅本地'}


class PresetSyncBar(ttk.LabelFrame):
    def __init__(self, parent, *, get_local, get_settings, save_settings, apply_result,
                 before_check, can_apply, default_url):
        super().__init__(parent, text='对策阵容同步与导入', padding=8)
        self.get_local, self.get_settings, self.save_settings = get_local, get_settings, save_settings
        self.apply_result, self.before_check, self.can_apply = apply_result, before_check, can_apply
        self.url_var = tk.StringVar(value=str(get_settings().get('url') or default_url))
        self.status_var = tk.StringVar(value='检查服务器最新阵容；有差异时可选择保留本地或使用服务器。')
        self._events = queue.Queue()
        self._busy = False
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text='阵容接口：').grid(row=0, column=0, sticky='e', padx=3)
        ttk.Entry(self, textvariable=self.url_var, width=45).grid(row=0, column=1, sticky='ew', padx=3)
        self.check_button = ttk.Button(self, text='检查并同步', command=self.check)
        self.check_button.grid(row=0, column=2, padx=4)
        self.import_button = ttk.Button(self, text='导入编队文件', command=self.import_file)
        self.import_button.grid(row=0, column=3, padx=4)
        ttk.Button(self, text='导出第4页阵容', command=self.export).grid(row=0, column=4, padx=4)
        ttk.Label(self, textvariable=self.status_var, wraplength=900, foreground='#305080').grid(
            row=1, column=0, columnspan=5, sticky='w', pady=(5, 0))
        self._timer = self.after(100, self._poll)

    def _prepare_check(self):
        if self._busy:
            return None
        if not self.can_apply():
            self.status_var.set('请先停止实时识别和刷开局，再同步对策阵容')
            return None
        try:
            if self.before_check() is False:
                self.status_var.set('当前编辑的队伍配置无效，请先检查并保存后再同步')
                return None
            return copy.deepcopy(self.get_local()), copy.deepcopy(self.get_settings())
        except Exception as exc:
            self.status_var.set(f'同步检查失败：{exc}')
            return None

    def check(self):
        prepared = self._prepare_check()
        if prepared is None:
            return
        local, settings = prepared
        try:
            url = self.url_var.get().strip()
            settings['url'] = url
            self.save_settings(settings)
            prior = copy.deepcopy(settings.get('sources', {}).get(url, {}).get('teams', {}))
        except Exception as exc:
            self.status_var.set(f'同步检查失败：{exc}')
            return
        self._busy = True
        self.check_button.configure(state='disabled')
        self.import_button.configure(state='disabled')
        self.status_var.set('正在读取服务器最新阵容…')
        def work():
            try:
                remote = download_presets(url)
                plan = build_sync_plan(local, remote['preset_teams'], prior)
                self._events.put(('ok', (url, local, prior, remote, plan)))
            except Exception as exc:
                self._events.put(('error', str(exc)))
        threading.Thread(target=work, daemon=True, name='preset-sync-download').start()

    def import_file(self):
        prepared = self._prepare_check()
        if prepared is None:
            return
        local, settings = prepared
        target = filedialog.askopenfilename(parent=self.winfo_toplevel(), title='导入编队文件并核对差异',
            initialfile='team_presets.json', filetypes=[('JSON 编队文件', '*.json'), ('全部文件', '*.*')])
        if not target:
            return
        try:
            path = Path(target).expanduser().resolve()
            with path.open('rb') as source:
                raw = source.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('编队文件超过2 MiB，未导入')
            try:
                payload = json.loads(raw.decode('utf-8-sig'))
            except (ValueError, UnicodeError) as exc:
                raise ValueError('编队文件不是有效JSON') from exc
            teams = validate_presets(payload)
            if not teams:
                raise ValueError('编队文件没有可导入的阵容')
            source_key = 'local-file:' + hashlib.sha256(os.path.normcase(str(path)).encode('utf-8')).hexdigest()
            prior = copy.deepcopy(settings.get('sources', {}).get(source_key, {}).get('teams', {}))
            remote = {'preset_teams': teams, 'revision': fingerprint(teams)}
            plan = build_sync_plan(local, teams, prior)
            self.status_var.set(f'已读取本地编队文件「{path.name}」，共{len(teams)}套；请核对后应用')
            self._preview(source_key, local, prior, remote, plan)
        except Exception as exc:
            self.status_var.set(f'本地编队文件导入失败：{exc}；现有阵容未替换')

    def _poll(self):
        try:
            while True:
                kind, value = self._events.get_nowait()
                self._busy = False
                self.check_button.configure(state='normal')
                self.import_button.configure(state='normal')
                if kind == 'error':
                    self.status_var.set(f'同步检查失败：{value}；本地阵容未替换')
                else:
                    self._preview(*value)
        except queue.Empty:
            pass
        self._timer = self.after(100, self._poll)

    def _preview(self, url, local, prior, remote, plan):
        source_label = '文件' if url.startswith('local-file:') else '服务器'
        labels = dict(STATUS, update=source_label + '更新', new=source_label + '新增')
        dialog = tk.Toplevel(self)
        dialog.title(('导入编队文件' if source_label == '文件' else '同步对策阵容') + '：核对差异')
        dialog.transient(self.winfo_toplevel())
        width = min(1000, dialog.winfo_screenwidth() - 40)
        height = min(730, dialog.winfo_screenheight() - 80)
        dialog.geometry(f'{width}x{height}')
        dialog.grab_set()
        outer = ttk.Frame(dialog, padding=10)
        outer.pack(fill='both', expand=True)
        counts = {status: sum(row['status'] == status for row in plan) for status in STATUS}
        ttk.Label(outer, text='  '.join(f'{labels[key]}：{value}' for key, value in counts.items())).pack(anchor='w')
        ttk.Label(outer, text='仅本地的阵容保留。差异项默认保留本地；点击条目可查看两边的配置。').pack(anchor='w', pady=(3, 8))
        table = ttk.Frame(outer); table.pack(fill='both', expand=True)
        tree = ttk.Treeview(table, columns=('name', 'stage', 'status', 'choice'), show='headings', height=9, selectmode='extended')
        for key, title, width in (('name', '阵容', 220), ('stage', '关卡', 140), ('status', '比较结果', 120), ('choice', '本次处理', 140)):
            tree.heading(key, text=title); tree.column(key, width=width)
        scroll = ttk.Scrollbar(table, orient='vertical', command=tree.yview)
        scroll.pack(side='right', fill='y')
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side='left', fill='both', expand=True)
        def redraw():
            for i, row in enumerate(plan):
                team = row['remote'] or row['local']
                values = (team['name'], team.get('ex_stage') or '通用', labels[row['status']],
                          ('忽略新增' if row['local'] is None else '保留本地') if row['choice'] == 'keep'
                          else '保持一致' if row['status'] == 'same' else '使用' + source_label)
                if tree.exists(str(i)):
                    tree.item(str(i), values=values)
                else:
                    tree.insert('', 'end', iid=str(i), values=values)
        redraw()
        actions = ttk.Frame(outer); actions.pack(fill='x', pady=6)
        def choose(choice, all_conflicts=False):
            indices = range(len(plan)) if all_conflicts else [int(x) for x in tree.selection()]
            for i in indices:
                row = plan[i]
                if row['remote'] is not None and (not all_conflicts or row['status'] == 'conflict'):
                    row['choice'] = choice
            redraw()
        for title, callback in (
            ('选中项保留本地', lambda: choose('keep')), ('选中项使用' + source_label, lambda: choose('server')),
            ('差异项全部保留', lambda: choose('keep', True)), ('差异项全部使用' + source_label, lambda: choose('server', True))):
            ttk.Button(actions, text=title, command=callback).pack(side='left', padx=3)
        details = ttk.Panedwindow(outer, orient='horizontal'); details.pack(fill='both', expand=True)
        previews = []
        for title in ('现有配置', source_label + '配置'):
            box = ttk.LabelFrame(details, text=title, padding=5); details.add(box, weight=1)
            view = tk.Text(box, width=1, height=12, wrap='word', state='disabled')
            view.pack(fill='both', expand=True); previews.append(view)
        def select(_event=None):
            if not tree.selection():
                return
            row = plan[int(tree.selection()[0])]
            for view, team in zip(previews, (row['local'], row['remote'])):
                view.configure(state='normal'); view.delete('1.0', 'end')
                view.insert('1.0', describe_team(team)); view.configure(state='disabled')
        tree.bind('<<TreeviewSelect>>', select)
        if plan:
            tree.selection_set('0'); select()
        message = tk.StringVar(value='确认后先备份本地配置，再应用以上选择。')
        ttk.Label(outer, textvariable=message, wraplength=900).pack(anchor='w', pady=6)
        footer = ttk.Frame(outer); footer.pack(fill='x')
        def apply():
            try:
                if not self.can_apply():
                    raise ValueError('程序正在运行，请先停止实时识别和刷开局')
                if fingerprint(self.get_local()) != fingerprint(local):
                    raise ValueError('本地阵容在预览期间发生变化，请关闭并重新检查')
                teams, metadata, totals = apply_sync_plan(local, plan, prior)
                if url.startswith('local-file:'):
                    # Analysis files are already ordered by reference speed.
                    # Promote only accepted analysis rows; kept conflicts retain
                    # their existing content and relative place among other teams.
                    preferred = [str((row['local'] or row['remote'])['id']) for row in plan
                                 if row['remote'] is not None and row.get('choice') == 'server'
                                 and str(row['remote'].get('id', '')).startswith('analysis_')]
                    priority = {team_id: index for index, team_id in enumerate(preferred)}
                    teams.sort(key=lambda item: priority.get(str(item['id']), len(priority)))
                self.apply_result(url, teams, metadata, remote['revision'], local)
            except Exception as exc:
                message.set(f'尚未应用：{exc}')
                return
            operation = '本地编队文件导入完成' if source_label == '文件' else '同步完成'
            self.status_var.set(f'{operation}：更新{totals["updated"]}，新增{totals["added"]}，保持一致{totals["same"]}，保留本地{totals["kept"]}；原配置已备份')
            dialog.destroy()
        ttk.Button(footer, text='应用本次选择', command=apply).pack(side='right', padx=4)
        ttk.Button(footer, text='取消', command=dialog.destroy).pack(side='right', padx=4)

    def export(self):
        try:
            if self.before_check() is False:
                self.status_var.set('请先检查并保存当前队伍配置')
                return
            teams = validate_presets({'preset_teams': self.get_local()})
            target = filedialog.asksaveasfilename(parent=self.winfo_toplevel(), title='导出服务器阵容文件',
                initialfile='team_presets.json', defaultextension='.json', filetypes=[('JSON', '*.json')])
            if target:
                Path(target).write_text(json.dumps({'schemaVersion': 1, 'preset_teams': teams}, ensure_ascii=False, indent=2), encoding='utf-8')
                self.status_var.set(f'已导出{len(teams)}个阵容；将文件放到记录服务端 EXE 旁即可发布更新')
        except Exception as exc:
            self.status_var.set(f'导出失败：{exc}')

    def destroy(self):
        if self._timer:
            self.after_cancel(self._timer)
        super().destroy()
