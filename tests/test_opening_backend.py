import copy
import os
from pathlib import Path
import queue
import tempfile
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from opening_settings_page import native_opening_settings
from liming_maze_assistant import App
from native_credentials import load_credentials, save_credentials
from native_opening import OpeningConfig


SETTINGS = dict(backend='native', account_alias='native-a', native_account_alias='native-a',
                autopcr_account_alias='auto-a', base_url='http://localhost:13200/daily', qq='test-qq',
                guild_name='咲恋救济院', guild_id='3', difficulty='5', max_count='100',
                perfect_start=False, third_block_type='事件', second_block_type='遗物',
                area3_bosses=[312505], area5_bosses=[310103])
ROUTE = '\n'.join(f'区域{i}：1合流【起点】-2中【普通怪物】' for i in range(1, 6))


class OpeningHarness(SimpleNamespace):
    _opening_backend_label = App._opening_backend_label
    _game_server_for_run = App._game_server_for_run


class OpeningSettingsTests(unittest.TestCase):
    def test_migration_preserves_all_filters_and_native_alias(self):
        for backend in ('native', 'autopcr'):
            source = dict(SETTINGS, backend=backend, account_alias='external' if backend == 'autopcr' else 'native-a',
                          native_reroll_until_found=True, recovery_click_interval_ms=250)
            before = copy.deepcopy(source)
            result = native_opening_settings(source)
            self.assertEqual(source, before)
            self.assertEqual(OpeningConfig.from_settings(result), OpeningConfig.from_settings(source))
            self.assertEqual(result['recovery_click_interval_ms'], 250)
            self.assertEqual(result['account_alias'], 'native-a')
            self.assertEqual(result['backend'], 'native')
            for key in ('base_url', 'qq', 'channel', 'autopcr_account_alias', 'autopcr_server_id'):
                self.assertNotIn(key, result)

    def test_migration_never_uses_external_account_as_game_account(self):
        result = native_opening_settings(dict(backend='autopcr', account_alias='external'))
        self.assertEqual(result['account_alias'], '')
        self.assertEqual(native_opening_settings(dict(account_alias='local'))['account_alias'], 'local')

    def test_worker_uses_captured_native_page_and_cancellation_event(self):
        page = SimpleNamespace(is_native=True, run_configured_reroll=Mock(return_value={'log': ROUTE, 'enter_id': 12}))
        wrong_page = SimpleNamespace(run_configured_reroll=Mock(side_effect=AssertionError('wrong page')))
        stop = threading.Event()
        app = OpeningHarness(_autopcr_reroll_page=page, autopcr_page=wrong_page,
            _autopcr_handoff_progress_path=Path('unused.json'), _autopcr_handoff_account_alias='account',
            _native_reroll_stop_event=stop, _queue_log_line=Mock(), _queue_operation_status=Mock())
        with patch('liming_maze_assistant.begin_handoff') as handoff:
            App._autopcr_reroll_worker(app)
        self.assertIs(page.run_configured_reroll.call_args.kwargs['stop_event'], stop)
        self.assertEqual(page.run_configured_reroll.call_args.kwargs['account_alias'], 'account')
        wrong_page.run_configured_reroll.assert_not_called()
        handoff.assert_called_once()
        self.assertEqual(app._autopcr_recovery_phase, 'wait_route')


class OpeningUiTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from tkinter import ttk
        root_path = Path(__file__).resolve().parents[1]
        if (root_path / '.build_tcl/tcl8.6/init.tcl').exists():
            os.environ['TCL_LIBRARY'] = str(root_path / '.build_tcl/tcl8.6')
            os.environ['TK_LIBRARY'] = str(root_path / '.build_tcl/tk8.6')
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.accounts = {'native-a': {'username': 'user-a', 'password': 'pass-a'},
                         'native-b': {'username': 'user-b', 'password': 'pass-b'}}
        for target, kwargs in (
            ('native_opening_page.load_credentials', {'side_effect': lambda: copy.deepcopy(self.accounts)}),
        ):
            p = patch(target, **kwargs); p.start(); self.addCleanup(p.stop)
        self.app = OpeningHarness(cfg=SimpleNamespace(data={'autopcr': copy.deepcopy(SETTINGS)}, save=Mock()),
            tab_autopcr=ttk.Frame(self.root), tab_monitor=ttk.Frame(self.root),
            serial_var=tk.StringVar(value='device-a'), adb=None, log=Mock(), _start_autopcr_reroll=Mock(return_value=True))
        for method in ('_build_autopcr_tab', '_start_native_opening_from_ui',
                       '_save_autopcr_settings', '_render_monitor_opening_login', '_sync_monitor_autopcr_panel',
                       '_monitor_autopcr_account_selected', '_build_monitor_autopcr_panel'):
            setattr(self.app, method, MethodType(getattr(App, method), self.app))
        self.app._build_autopcr_tab()
        self.app._build_monitor_autopcr_panel()
        self.root.update_idletasks()

    def tearDown(self):
        # 模拟登录会排队输出日志，避免销毁窗口后回调到下一个测试的 Tk 事件循环。
        for timer in self.root.tk.call('after', 'info'):
            self.root.tk.call('after', 'cancel', timer)

    def test_ticket_updates_stay_with_the_login_account_after_selection_changes(self):
        from account_tickets import AccountTicketStore
        page = self.app.autopcr_page
        with tempfile.TemporaryDirectory() as directory:
            page.ticket_store = AccountTicketStore(directory)
            tasks = {}
            with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(work=work)):
                page.login()
            with patch('native_opening_page.device_profile', return_value={}), \
                 patch('native_opening_page.NativeGameSession') as session, \
                 patch('native_opening_page.NativeOpeningClient'), \
                 patch('native_opening_page.save_credentials'):
                tasks['work']()
                publish = session.call_args.kwargs['on_ticket_update']
            page.alias_var.set('native-b')
            page.username_var.set('user-b')
            page.game_password_var.set('pass-b')
            publish(88)
            self.assertEqual(page.ticket_store.count(self.accounts['native-a']), 88)
            self.assertIsNone(page.ticket_store.count(self.accounts['native-b']))
            publish(0)
            self.assertEqual(page.ticket_store.count(self.accounts['native-a']), 0)
            self.root.update()





    def test_native_continuous_switch_syncs_persists_and_stays_available_while_running(self):
        native = self.app.autopcr_page
        monitor_check = self.app.monitor_native_until_found_check
        self.assertFalse(native.reroll_until_found_var.get())
        self.assertEqual(monitor_check.cget('text'), '刷开局直到刷出开局才停止')
        self.assertEqual(str(monitor_check.cget('variable')), str(native.reroll_until_found_check.cget('variable')))
        self.assertTrue(native.auto_login_var.get())
        self.assertEqual(str(self.app.monitor_auto_login_check.cget('variable')),
                         str(native.auto_login_check.cget('variable')))
        self.assertIs(self.app.monitor_auto_login_check.master, monitor_check.master)
        self.assertIs(native.auto_login_check.master, native.reroll_until_found_check.master)
        monitor_check.invoke()
        self.assertTrue(native.reroll_until_found_var.get())
        self.assertTrue(native._native_snapshot['native_reroll_until_found'])
        self.assertTrue(self.app.cfg.data['autopcr']['native_reroll_until_found'])
        native._set_busy(True)
        self.assertFalse(native.reroll_until_found_check.instate(['disabled']))
        self.assertFalse(monitor_check.instate(['disabled']))
        native.reroll_until_found_check.invoke()
        self.assertFalse(native._native_snapshot['native_reroll_until_found'])
        self.assertFalse(self.app.cfg.data['autopcr']['native_reroll_until_found'])
        native._set_busy(False)

    def test_all_filters_survive_save_reload_and_reach_native_reroll(self):
        from native_opening_page import NativeOpeningPage
        page = self.app.autopcr_page
        page.guild_name_var.set('拉比林斯')
        page._guild_selection_changed()
        page.difficulty_var.set('4')
        page.max_count_var.set('2000')
        page.perfect_start_var.set(True)
        page.third_block_type_var.set('遗物')
        page.second_block_type_var.set('商店')
        page.recovery_interval_var.set('230')
        for area, chosen in ((3, 319604), (5, 302501)):
            for boss, variable in page.boss_option_vars[area].items():
                variable.set(boss == chosen)
        page.reroll_until_found_var.set(True)
        page._persist()
        saved = copy.deepcopy(self.app.cfg.data['autopcr'])
        reloaded = NativeOpeningPage(self.root, settings=saved, device_provider=lambda: (None, 'device-a'), on_run=Mock())
        self.addCleanup(reloaded.destroy)
        reloaded.client = SimpleNamespace(alias='native-a', logged_in=True, reroll=Mock(return_value={}))
        with patch.object(reloaded.guild_id_var, 'get', side_effect=AssertionError('worker accessed Tk')):
            reloaded.run_configured_reroll(account_alias='native-a')
        config = reloaded.client.reroll.call_args.args[0]
        self.assertEqual(config, OpeningConfig(5, 4, 2000, True, '遗物', '商店', (319604,), (302501,), True))
        self.assertEqual(reloaded.recovery_interval_var.get(), '230')
        self.assertEqual(sum(map(len, reloaded.boss_option_vars.values())), 10)
        self.assertTrue(reloaded.client.reroll.call_args.kwargs['until_found']())
        self.assertFalse(hasattr(reloaded, 'base_url_var'))
        self.assertFalse(hasattr(reloaded, 'import_old_account'))

    def test_continue_flag_is_read_from_snapshot_without_thread_access_to_tk(self):
        native = self.app.autopcr_page
        native.client = SimpleNamespace(alias='native-a', logged_in=True, reroll=Mock(return_value={}))
        native.run_configured_reroll(account_alias='native-a')
        mode = native.client.reroll.call_args.kwargs['until_found']
        self.assertFalse(mode())
        native.reroll_until_found_var.set(True)
        with patch.object(native.reroll_until_found_var, 'get', side_effect=AssertionError('Tk read on worker')):
            self.assertTrue(mode())

    def test_new_guilds_save_reload_switch_device_and_reach_worker_snapshot(self):
        from native_opening_page import NativeOpeningPage
        for guild, name in ((6, '慈乐之音'), (7, '恶魔伪王国军'), (8, '伊丽莎白牧场'),
                            (9, '墨丘利财团'), (10, '暮光流星群')):
            with self.subTest(guild=guild):
                page = self.app.autopcr_page
                page.guild_name_var.set(name)
                page._guild_selection_changed()
                saved = copy.deepcopy(self.app.cfg.data['autopcr'])
                self.assertEqual(saved['guild_id'], str(guild))
                reloaded = NativeOpeningPage(self.root, settings=saved, device_provider=lambda: (None, 'device-a'), on_run=Mock())
                try:
                    self.assertEqual(reloaded.guild_name_var.get(), name)
                    reloaded.apply_device_settings(dict(saved, guild_name='美食殿堂'))
                    self.assertEqual(reloaded.guild_name_var.get(), name)
                    reloaded.client = SimpleNamespace(alias='native-a', logged_in=True, reroll=Mock(return_value={}))
                    with patch.object(reloaded.guild_id_var, 'get', side_effect=AssertionError('worker accessed Tk')):
                        reloaded.run_configured_reroll(account_alias='native-a')
                    self.assertEqual(reloaded.client.reroll.call_args.args[0].guild_id, guild)
                finally:
                    reloaded.destroy()

    def test_manual_start_is_available_after_confirmed_limit(self):
        self.app._autopcr_recovery_phase = 'reroll_limit'
        self.app._autopcr_reroll_handled = True
        self.app._start_native_opening_from_ui('native')
        self.app._start_autopcr_reroll.assert_called_once_with('第23页手动开始')
        self.assertFalse(self.app._autopcr_reroll_handled)









    def test_native_saved_accounts_can_switch_without_login_or_password_reentry(self):
        self.assertEqual(str(self.app.monitor_autopcr_account_combo.cget('state')), 'readonly')
        self.app.monitor_autopcr_account_combo.set('native-b')
        self.app._monitor_autopcr_account_selected()
        page = self.app.autopcr_page
        self.assertEqual(page.username_var.get(), 'user-b')
        self.assertEqual(page.game_password_var.get(), 'pass-b')
        self.assertEqual(self.app.cfg.data['autopcr']['native_account_alias'], 'native-b')
        self.assertIsNotNone(self.app.monitor_native_add_account_btn)

    def test_new_local_account_is_saved_and_selected_without_network(self):
        def save(alias, username, password, **kwargs):
            self.assertFalse(kwargs['allow_replace'])
            self.accounts[alias] = dict(username=username, password=password)
        page = self.app.autopcr_page
        with patch('native_opening_page.save_credentials', side_effect=save), patch.object(page, '_worker') as network:
            page.save_new_local_account('native-c', 'user-c', 'pass-c')
        network.assert_not_called()
        self.assertEqual(page.alias_var.get(), 'native-c')
        self.assertEqual(page.game_password_var.get(), 'pass-c')
        self.assertIn('native-c', self.app.monitor_autopcr_account_combo.cget('values'))

    def test_other_windows_new_accounts_refresh_without_touching_selected_login(self):
        page = self.app.autopcr_page
        self.accounts['other-window'] = dict(username='other-user', password='other-pass')
        page.reload_local_accounts()
        self.assertIn('other-window', self.app.monitor_autopcr_account_combo.cget('values'))
        self.assertEqual(page.alias_var.get(), 'native-a')
        self.assertEqual(page.game_password_var.get(), 'pass-a')

    def test_channel_account_restores_server_and_both_pages_share_fields(self):
        self.accounts['xiaomi'] = dict(username='channel-uid', password='channel-token', server_id='cn-xiaomi')
        page = self.app.autopcr_page
        page.reload_local_accounts()
        self.app.monitor_autopcr_account_combo.set('xiaomi')
        self.app._monitor_autopcr_account_selected()
        self.assertEqual(page.selected_server.id, 'cn-xiaomi')
        self.assertEqual(page.password_label_var.get(), 'access_key：')
        self.assertEqual(page.game_password_var.get(), 'channel-token')
        self.assertEqual(str(self.app.monitor_game_server_combo.cget('textvariable')), str(page.server_var))
        self.assertEqual(self.app.cfg.data['autopcr']['native_server_id'], 'cn-xiaomi')
        self.assertNotIn('channel-token', str(self.app.cfg.data))
        self.assertEqual(str(self.app.monitor_native_import_game_btn.cget('state')), 'normal')
        self.assertEqual(page.import_game_btn.cget('text'), '从游戏登录导入')

    def test_server_switch_clears_token_and_releases_previous_session(self):
        page = self.app.autopcr_page
        session = Mock()
        page.client = SimpleNamespace(alias='native-a', logged_in=True, session=session)
        self.app.monitor_game_server_combo.set('华为渠道服')
        self.assertIsNone(page.client)
        session.close.assert_called_once()
        self.assertEqual(page.game_password_var.get(), '')
        self.assertEqual(page._native_snapshot['native_server_id'], 'cn-huawei')
        self.assertEqual(page.login_id_label_var.get(), '渠道 uid：')

    def test_4399_method_switch_syncs_both_pages_clears_credentials_and_releases_session(self):
        page = self.app.autopcr_page
        self.app.monitor_game_server_combo.set('4399渠道服')
        combo = self.app.monitor_native_login_method_combo
        self.assertEqual(tuple(combo['values']), ('uid / access_key', '账号密码'))
        self.assertEqual(str(combo['textvariable']), str(page.login_method_var))
        self.assertEqual(page.selected_login_method, 'credentials')
        page.username_var.set('uid')
        page.game_password_var.set('secret-key')
        combo.set('uid / access_key')
        self.assertEqual(page.username_var.get(), 'uid')
        self.assertEqual(page.game_password_var.get(), 'secret-key')
        session = Mock()
        page.client = SimpleNamespace(alias='native-a', logged_in=True, session=session)
        combo.set('账号密码')
        session.close.assert_called_once()
        self.assertIsNone(page.client)
        self.assertEqual(page.username_var.get(), '')
        self.assertEqual(page.game_password_var.get(), '')
        self.assertEqual(page.alias_var.get(), '')
        self.assertEqual(page.password_label_var.get(), '4399 密码：')
        self.assertEqual(page.login_method_combo.get(), '账号密码')
        self.assertEqual(self.app.cfg.data['autopcr']['native_login_method'], 'password')
        page.login_method_combo.set('uid / access_key')
        self.assertEqual(combo.get(), 'uid / access_key')
        self.assertEqual(page.password_label_var.get(), 'access_key：')

    def test_4399_saved_accounts_restore_their_method_and_legacy_tokens_remain_tokens(self):
        self.accounts['4399-password'] = dict(username='platform', password=' platform-secret ',
                                              server_id='cn-4399', login_method='password')
        self.accounts['4399-old-token'] = dict(username='uid', password='key', server_id='cn-4399')
        page = self.app.autopcr_page
        page.reload_local_accounts()
        for alias, method, label, secret in (('4399-password', 'password', '4399 密码：', ' platform-secret '),
                                           ('4399-old-token', 'credentials', 'access_key：', 'key')):
            self.app.monitor_autopcr_account_combo.set(alias)
            self.app._monitor_autopcr_account_selected()
            self.assertEqual(page.selected_login_method, method)
            self.assertEqual(page.password_label_var.get(), label)
            self.assertEqual(page.game_password_var.get(), secret)
        self.assertNotIn('platform-secret', str(self.app.cfg.data))
        self.app.monitor_game_server_combo.set('小米渠道服')
        self.assertEqual(tuple(self.app.monitor_native_login_method_combo['values']), ('uid / access_key',))
        self.assertEqual(str(self.app.monitor_native_login_method_combo['state']), 'disabled')

    def test_running_monitor_or_login_prevents_method_change(self):
        page = self.app.autopcr_page
        self.app.monitor_game_server_combo.set('4399渠道服')
        page.game_password_var.set('existing-key')
        self.app.monitor_thread = SimpleNamespace(is_alive=lambda: True)
        self.app.monitor_native_login_method_combo.set('账号密码')
        self.assertEqual(page.selected_login_method, 'credentials')
        self.assertEqual(page.game_password_var.get(), 'existing-key')
        self.app.monitor_thread = None
        page._set_busy(True)
        self.assertEqual(str(self.app.monitor_native_login_method_combo['state']), 'disabled')
        page.login_method_combo.set('账号密码')
        self.assertEqual(page.selected_login_method, 'credentials')
        page._set_busy(False)

    def test_4399_password_login_exchanges_credentials_before_game_login_and_saves_original_mode(self):
        page = self.app.autopcr_page
        page.server_var.set('4399渠道服')
        page.login_method_var.set('账号密码')
        page.username_var.set('platform-user')
        page.game_password_var.set(' platform-password ')
        page.alias_var.set('4399-password')
        self.app.adb = Mock()
        self.app.adb.run.return_value = SimpleNamespace(returncode=0)
        tasks = {}
        with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(work=work, done=done)):
            page.login()
        credentials = dict(uid='game-uid', access_key='game-key')
        session = Mock(logged_in=True)
        client = SimpleNamespace(session=session, logged_in=True, alias='4399-password',
                                 current_opening=Mock(return_value=dict(top={'enter_id': 0})))
        def save(alias, username, password, **kwargs):
            self.accounts[alias] = dict(username=username, password=password,
                                        server_id=kwargs['server_id'], login_method=kwargs['login_method'])
        with patch('native_opening_page.device_profile', return_value={}), \
             patch('native_opening_page.NativeGameSession', return_value=session), \
             patch('native_opening_page.NativeOpeningClient', return_value=client), \
             patch('native_opening_page.M4399PasswordLogin') as channel, \
             patch('native_opening_page.save_credentials', side_effect=save) as store:
            channel.return_value.login.return_value = credentials
            value = tasks['work']()
            channel.return_value.login.assert_called_once_with('platform-user', ' platform-password ')
            session.login.assert_called_once_with('game-uid', 'game-key')
            channel.return_value.close.assert_called_once()
            session.close.assert_not_called()
            store.assert_called_once_with('4399-password', 'platform-user', ' platform-password ',
                                          server_id='cn-4399', login_method='password', require_same_identity=True)
        self.assertEqual(credentials, {})
        self.assertEqual(self.app.adb.run.call_args.args[0][-1], 'com.bilibili.priconne.m4399')
        tasks['done'](value)
        self.assertIs(page.client, client)
        self.assertIn('游戏登录成功', page.status_var.get())
        self.assertNotIn('platform-password', str(self.app.cfg.data))

    def test_4399_failed_password_authentication_never_calls_game_or_saves_account(self):
        from native_game_session import NativeGameError
        page = self.app.autopcr_page
        page.server_var.set('4399渠道服')
        page.login_method_var.set('账号密码')
        page.username_var.set('platform-user')
        page.game_password_var.set('password')
        self.app.adb = Mock()
        self.app.adb.run.return_value = SimpleNamespace(returncode=0)
        tasks = {}
        with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(work=work)):
            page.login()
        with patch('native_opening_page.device_profile', return_value={}), \
             patch('native_opening_page.NativeGameSession') as session, \
             patch('native_opening_page.M4399PasswordLogin') as channel, \
             patch('native_opening_page.save_credentials') as store:
            channel.return_value.login.side_effect = NativeGameError('密码认证失败')
            with self.assertRaisesRegex(NativeGameError, '密码认证失败'):
                tasks['work']()
            session.return_value.login.assert_not_called()
            session.return_value.close.assert_called_once()
            channel.return_value.close.assert_called_once()
            store.assert_not_called()

    def test_4399_token_login_never_treats_access_key_as_platform_password(self):
        page = self.app.autopcr_page
        self.app.adb = Mock(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='')))
        page.server_var.set('4399渠道服')
        page.username_var.set('uid')
        page.game_password_var.set(' key ')
        page.alias_var.set('4399-token')
        tasks = {}
        with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(work=work)):
            page.login()
        with patch('native_opening_page.device_profile', return_value={}), \
             patch('native_opening_page.NativeGameSession') as session, \
             patch('native_opening_page.NativeOpeningClient'), \
             patch('native_opening_page.M4399PasswordLogin') as channel, \
             patch('native_opening_page.save_credentials') as store:
            tasks['work']()
            channel.assert_not_called()
            self.assertTrue(any('force-stop' in call.args[0] for call in self.app.adb.run.call_args_list))
            self.assertTrue(any('pidof' in call.args[0] for call in self.app.adb.run.call_args_list))
            session.return_value.login.assert_called_once_with('uid', 'key')
            self.assertEqual(store.call_args.kwargs['login_method'], 'credentials')

    def test_running_monitor_prevents_channel_or_provider_switch(self):
        page = self.app.autopcr_page
        self.app.monitor_thread = SimpleNamespace(is_alive=lambda: True)
        self.app.monitor_game_server_combo.set('小米渠道服')
        self.assertEqual(page.selected_server.id, 'cn-bilibili')
        self.assertEqual(page.game_password_var.get(), 'pass-a')

    def test_import_dialog_blocks_account_server_and_provider_changes(self):
        page = self.app.autopcr_page
        page.server_var.set('小米渠道服')
        self.app._native_login_import = object()
        page.server_var.set('华为渠道服')
        self.assertEqual(page.selected_server.id, 'cn-xiaomi')
        with patch.object(page, 'on_import_login') as import_action:
            page.import_game_login()
        import_action.assert_not_called()

    def test_saved_import_reloads_key_even_when_current_alias_is_unchanged(self):
        page = self.app.autopcr_page
        self.accounts['mi'] = dict(username='uid', password='old-key', server_id='cn-xiaomi')
        page.reload_local_accounts()
        page.alias_var.set('mi')
        page._account_selected()
        session = Mock()
        page.client = SimpleNamespace(alias='mi', session=session, logged_in=True)
        self.app._prepare_login_import_proxy = Mock()
        self.app._stop_labyrinth_proxy = Mock()
        self.app._reserve_login_device = Mock()
        with patch('liming_maze_assistant.NativeLoginImportDialog') as dialog:
            App._open_native_login_import(self.app, page)
        callbacks = dialog.call_args.kwargs
        self.accounts['mi']['password'] = 'new-key'
        callbacks['on_closed']()
        callbacks['on_saved']('mi')
        session.close.assert_called_once()
        self.assertIsNone(page.client)
        self.assertEqual(page.game_password_var.get(), 'new-key')



    def test_new_channel_account_is_saved_with_channel_id(self):
        def save(alias, username, password, **kwargs):
            self.assertFalse(kwargs['allow_replace'])
            self.assertEqual(kwargs['server_id'], 'cn-oppo')
            self.accounts[alias] = dict(username=username, password=password, server_id=kwargs['server_id'])
        page = self.app.autopcr_page
        with patch('native_opening_page.save_credentials', side_effect=save):
            page.save_new_local_account('oppo', 'uid', 'token', server_id='cn-oppo')
        self.assertEqual(page.selected_server.id, 'cn-oppo')
        self.assertEqual(page.game_password_var.get(), 'token')

    def test_legacy_official_account_does_not_inherit_saved_channel_choice(self):
        from native_opening_page import NativeOpeningPage
        page = NativeOpeningPage(self.root, device_provider=lambda: (None, 'device-a'), on_run=Mock(),
            settings=dict(SETTINGS, native_server_id='cn-xiaomi'), on_settings_change=Mock())
        try:
            self.assertEqual(page.selected_server.id, 'cn-bilibili')
            self.assertEqual(page.password_label_var.get(), '游戏密码：')
        finally:
            page.destroy()

    def test_completed_login_from_old_device_is_not_accepted(self):
        page = self.app.autopcr_page
        tasks = {}
        with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(done=done)):
            page.login()
        self.app.serial_var.set('device-other')
        client = SimpleNamespace(session=Mock())
        tasks['done']((client, {}))
        client.session.close.assert_called_once()
        self.assertIsNone(page.client)
        self.assertIn('模拟器已变化', page.status_var.get())

    def test_completed_login_after_token_edit_is_not_accepted(self):
        page = self.app.autopcr_page
        tasks = {}
        with patch.object(page, '_worker', side_effect=lambda work, done, **kwargs: tasks.update(done=done)):
            page.login()
        page.game_password_var.set('changed-secret')
        client = SimpleNamespace(session=Mock())
        tasks['done']((client, {}))
        client.session.close.assert_called_once()
        self.assertIsNone(page.client)
        self.assertNotIn('changed-secret', page.status_var.get())




class LocalAccountsTests(unittest.TestCase):
    def test_duplicate_new_alias_does_not_replace_existing_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'accounts.dpapi'
            save_credentials('first', 'user', 'secret', path=path)
            with self.assertRaisesRegex(ValueError, '已存在'):
                save_credentials('first', 'new-user', 'new-secret', path=path, allow_replace=False)
            self.assertEqual(load_credentials(path)['first']['username'], 'user')
            self.assertNotIn(b'secret', path.read_bytes())

    def test_concurrent_saves_keep_every_local_account(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'accounts.dpapi'
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = [pool.submit(save_credentials, f'account-{i}', f'user-{i}', f'pass-{i}', path=path,
                                    allow_replace=False) for i in range(8)]
                for job in jobs:
                    job.result()
            self.assertEqual(len(load_credentials(path)), 8)


class MonitorLayoutTests(unittest.TestCase):
    def test_complete_app_groups_timing_on_page28_and_preserves_run_controls(self):
        import tkinter as tk
        from contextlib import ExitStack
        import liming_maze_assistant as module
        root_path = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(root_path / '.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(root_path / '.build_tcl/tk8.6')
        original_init = tk.Tk.__init__
        def hidden_init(root, *args, **kwargs):
            original_init(root, *args, **kwargs)
            root.withdraw()
        def texts(widget):
            result = []
            for child in widget.winfo_children():
                try:
                    result.append(str(child.cget('text')))
                except tk.TclError:
                    pass
                result.extend(texts(child))
            return result
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            base = Path(directory)
            stack.enter_context(patch.object(module, 'CONFIG_PATH', base / 'config.json'))
            stack.enter_context(patch.object(module, 'LOG_DIR', base / 'logs'))
            stack.enter_context(patch.object(tk.Tk, '__init__', hidden_init))
            stack.enter_context(patch('native_opening_page.load_credentials', return_value={}))
            stack.enter_context(patch('update_page.latest_release_version', return_value=module.APP_VERSION))
            for name in ('refresh_devices_safe', 'warm_fast_role_index_async', '_auto_import_local_priwiki_html',
                         '_auto_import_hoshino_names'):
                stack.enter_context(patch.object(App, name))
            app = App()
            try:
                app.update_idletasks()
                monitor_text = '\n'.join(texts(app._tab_pages['monitor']))
                settings_text = '\n'.join(texts(app._tab_pages['runtime_settings']))
                opening_text = '\n'.join(texts(app._tab_pages['autopcr']))
                timing_text = '\n'.join(texts(app._tab_pages['timing_settings']))
                for label in ('目标公会', '难度', '最大重开次数', '完美开局', '区域 3/5 第 3 格',
                              '区域 2 第 4 格', '区域 3 Boss', '区域 5 Boss', '开始直连刷开局'):
                    self.assertIn(label, opening_text)
                for removed in ('AutoPCR', '安装 APK', '抓取组件', 'VPN', '模拟器中解析'):
                    self.assertNotIn(removed, monitor_text + settings_text + opening_text)
                self.assertFalse(hasattr(app, 'opening_backend_page'))
                self.assertTrue(app.auto_login_var.get())
                self.assertEqual(str(app.monitor_auto_login_check.cget('variable')), str(app.auto_login_var))
                self.assertIn('同意自动登录已配置账号', monitor_text)
                self.assertIn('同意自动登录已配置账号', opening_text)
                for label in ('开始实时识别', '停止', '内置直连游戏登录', '新增账号', '运行设备 / 路线'):
                    self.assertIn(label, monitor_text)
                for label in ('刷新 ADB 服务', '彻底重启 ADB'):
                    self.assertIn(label, monitor_text)
                    self.assertNotIn(label, settings_text)
                self.assertIn('页面模板采集', settings_text)
                self.assertIn('角色页面首次拖动距离', settings_text)
                self.assertIn('timing_settings', app.menu_visibility_vars)
                self.assertEqual(app._tab_labels['timing_settings'], '28. 等待时间与校验次数')
                for key in ('autopcr', 'runtime_settings', 'validation_settings', 'team_test', 'lanly_settings'):
                    old_text = '\n'.join(texts(app._tab_pages[key]))
                    self.assertIn(app._tab_labels['timing_settings'], old_text)
                    for label in ('识别间隔', '自动点击/滑动后等待', '编队前清空角色点击间隔',
                                  '返回标题点击间隔', '战斗失败重试次数', '页面类型确认', '进入编队找顶部兜底',
                                  '移动目标未识别时等待', '路线状态文件有效期', '遗物图标确认'):
                        self.assertNotIn(label, old_text, key)
                        self.assertIn(label, timing_text)
                app.auto_action_wait_var.set('0.7')
                app._save_monitor_config()
                self.assertEqual(app.cfg.data['monitor']['auto_action_wait_seconds'], 0.7)
                self.assertIn('runtime_settings', app.menu_visibility_vars)
                self.assertEqual(app._tab_labels['autopcr'], '23. 黎明界刷开局')
                page = app.timing_settings_page
                self.assertEqual(len(page.inputs), 21)
                before = copy.deepcopy(app.cfg.data)
                page.variables['battle_failure_retry_limit'].set('4')
                with patch.object(app.cfg, 'save', side_effect=OSError('写入失败')):
                    page.save_button.invoke()
                self.assertIn('写入失败', page.status.cget('text'))
                self.assertEqual(app.cfg.data, before)
                for key, value in dict(interval_ms=900, auto_state_confirm_frames=4,
                                       team_preclear_click_interval_seconds=0.2,
                                       team_scroll_entry_top_swipe_count=7, team_scroll_bottom_top_swipe_count=4,
                                       battle_failure_retry_limit=3, team_role_confirm_frames=6,
                                       move_target_unknown_cancel_seconds=4.5, relic_icon_keep_miss_frames=0,
                                       role_choice_confirm_frames=4, role_choice_ambiguous_confirm_frames=3,
                                       max_age_seconds=600, recovery_click_interval_ms=250).items():
                    page.variables[key].set(str(value))
                page.save_button.invoke()
                self.assertIn('已保存', page.status.cget('text'))
                self.assertEqual(app.autopcr_page._native_snapshot['recovery_click_interval_ms'], 250)
                self.assertEqual(app._autopcr_recovery_interval_seconds(), .25)
                self.assertEqual(app._battle_failure_retry_limit(), 3)
                with patch.object(module.messagebox, 'showinfo'):
                    app._reset_validation_mappings()
                app.lanly_settings_page.restore_defaults()
                self.assertTrue(app.lanly_settings_page.save_settings())
                app.autopcr_page._persist()
                restored = module.ConfigManager(base / 'config.json').data
                self.assertEqual(restored['autopcr']['recovery_click_interval_ms'], 250)
                self.assertEqual(restored['route_plan']['progress_source']['max_age_seconds'], 600)
                for key, value in dict(interval_ms=900, auto_action_wait_seconds=.7, auto_state_confirm_frames=4,
                                       team_preclear_click_interval_seconds=.2, team_scroll_top_swipe_count=7,
                                       team_scroll_entry_top_swipe_count=7, team_scroll_bottom_top_swipe_count=4,
                                       battle_failure_retry_limit=3, team_role_confirm_frames=6,
                                       move_target_unknown_cancel_seconds=4.5, relic_icon_keep_miss_frames=0,
                                       role_choice_confirm_frames=4, role_choice_ambiguous_confirm_frames=5).items():
                    self.assertEqual(restored['monitor'][key], value, key)
                for device, retry, interval, age in [('device-a', 7, 110, 30), ('device-b', 0, 290, 700)]:
                    app.serial_var.set(device)
                    self.assertEqual(app.cfg.device_serial, device)
                    page.variables['battle_failure_retry_limit'].set(str(retry))
                    page.variables['recovery_click_interval_ms'].set(str(interval))
                    page.variables['max_age_seconds'].set(str(age))
                    page.save_button.invoke()
                app.serial_var.set('device-a')
                self.assertEqual(app._device_configuration_error, '')
                self.assertEqual(page.variables['battle_failure_retry_limit'].get(), '7')
                self.assertEqual(page.variables['recovery_click_interval_ms'].get(), '110')
                self.assertEqual(float(page.variables['max_age_seconds'].get()), 30)
                self.assertEqual(app._save_monitor_config(), 900)
                self.assertEqual(app.cfg.data['monitor']['battle_failure_retry_limit'], 7)
                app.serial_var.set('device-b')
                self.assertEqual(page.variables['battle_failure_retry_limit'].get(), '0')
                self.assertEqual(page.variables['recovery_click_interval_ms'].get(), '290')
                self.assertEqual(float(page.variables['max_age_seconds'].get()), 700)
            finally:
                for timer in app.tk.call('after', 'info'):
                    app.tk.call('after', 'cancel', timer)
                app.destroy()


if __name__ == '__main__':
    unittest.main()
