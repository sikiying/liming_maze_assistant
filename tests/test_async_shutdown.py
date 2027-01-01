"""Account workers finish before lease release while Tk remains responsive."""
import threading
import time
import os
from pathlib import Path
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from liming_maze_assistant import App
from opening_settings_page import OpeningSettingsPage


class AsyncShutdownTests(unittest.TestCase):
    def app(self):
        return SimpleNamespace(
            _managed_profile=None, stop_event=threading.Event(), download_stop_event=threading.Event(),
            cfg=SimpleNamespace(save=Mock()), _save_monitor_config=Mock(),
            save_attr_weights_silent=Mock(), save_profession_rules=Mock(),
            _cancel_monitor_startup_recovery=Mock(), _stop_labyrinth_proxy=Mock(),
            capture=SimpleNamespace(release=Mock()),
            engine=SimpleNamespace(ocr=SimpleNamespace(close=Mock()), _lanly_planner=None),
            _device_session_lease=SimpleNamespace(close=Mock()),
            _managed_owner_lease=SimpleNamespace(close=Mock()),
            log=Mock(), after=Mock(return_value='exit-timer'), destroy=Mock())

    def finish(self, app):
        worker = app._exit_cleanup_thread
        if worker is not None:
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
        App._poll_exit_cleanup(app)

    def test_close_returns_without_joining_ui_and_retains_lease_until_account_worker_and_resources_finish(self):
        app = self.app()
        release, entered = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        main_thread = threading.get_ident()
        cleanup_threads, order = [], []
        def account_work():
            entered.set()
            release.wait(2)
            order.append('account finished')
        app.monitor_thread = threading.Thread(target=account_work, name='fixture-account', daemon=True)
        app.monitor_thread.start()
        self.assertTrue(entered.wait(1))
        app._stop_labyrinth_proxy.side_effect = lambda: order.append('proxy stopped')
        app.capture.release.side_effect = lambda: cleanup_threads.append(threading.get_ident())
        lease, owner_lease = app._device_session_lease, app._managed_owner_lease
        lease.close.side_effect = lambda: order.append('device released')
        started = time.monotonic()
        App.on_close(app)
        self.assertLess(time.monotonic()-started, .5)
        self.assertTrue(app.stop_event.is_set())
        app.cfg.save.assert_called_once_with()
        lease.close.assert_not_called()
        owner_lease.close.assert_not_called()
        app.destroy.assert_not_called()
        app._stop_labyrinth_proxy.assert_not_called()
        self.assertEqual(app.after.call_args.args[0], 100)
        # A second close request cannot launch another cleanup worker.
        first_cleanup = app._exit_cleanup_thread
        App.on_close(app)
        self.assertIs(app._exit_cleanup_thread, first_cleanup)
        release.set()
        self.finish(app)
        self.assertEqual(order, ['account finished', 'proxy stopped', 'device released'])
        self.assertNotEqual(cleanup_threads, [main_thread])
        owner_lease.close.assert_called_once_with()
        app.destroy.assert_called_once_with()

    def test_child_manager_wait_uses_polling_without_wait_window_and_releases_owner_only_after_exit(self):
        app = self.app()
        app._multi_instance_manager = SimpleNamespace(_closed=False, close=Mock(), wait_window=Mock())
        owner_lease = app._managed_owner_lease
        App.on_close(app)
        self.finish(app)
        app._multi_instance_manager.close.assert_called_once_with()
        app._multi_instance_manager.wait_window.assert_not_called()
        owner_lease.close.assert_not_called()
        app.destroy.assert_not_called()
        app._multi_instance_manager._closed = True
        App._poll_exit_cleanup(app)
        owner_lease.close.assert_called_once_with()
        app.destroy.assert_called_once_with()

    def test_resource_failure_keeps_device_lease_and_retries_from_ui_poll(self):
        app = self.app()
        app.engine.ocr.close.side_effect = [OSError('fixture OCR close failure'), None]
        lease = app._device_session_lease
        App.on_close(app)
        self.finish(app)
        self.assertFalse(app._exit_cleanup_done)
        lease.close.assert_not_called()
        app.destroy.assert_not_called()
        self.assertIn('重试', app._exit_cleanup_detail)
        app._exit_cleanup_retry_at = 0
        App._poll_exit_cleanup(app)
        self.finish(app)
        lease.close.assert_called_once_with()
        app.destroy.assert_called_once_with()

    def test_page_timer_close_failure_does_not_abort_resource_cleanup_or_lose_saved_settings(self):
        app = self.app()
        app.update_page = SimpleNamespace(close=Mock(side_effect=RuntimeError('fixture page error')))
        App.on_close(app)
        self.finish(app)
        app.cfg.save.assert_called_once_with()
        app.capture.release.assert_called_once_with()
        app.engine.ocr.close.assert_called_once_with()
        app.destroy.assert_called_once_with()

    def test_cleanup_thread_start_failure_leaves_a_responsive_retry_and_preserves_leases(self):
        app = self.app()
        lease = app._device_session_lease
        with patch('liming_maze_assistant.threading.Thread') as worker:
            worker.return_value.start.side_effect = RuntimeError('fixture thread start failure')
            App.on_close(app)
        self.assertIsNone(app._exit_cleanup_thread)
        self.assertIn('重试', app._exit_cleanup_detail)
        self.assertEqual(app.after.call_args.args[0], 100)
        lease.close.assert_not_called()
        app.destroy.assert_not_called()

    def test_does_not_wait_for_isolated_native_capture_guard_that_can_never_send_game_input(self):
        app = self.app()
        app.capture._mumu_guard_thread = Mock(is_alive=lambda: True)
        App.on_close(app)
        self.finish(app)
        app.capture._mumu_guard_thread.join.assert_not_called()
        app.destroy.assert_called_once_with()

    def test_real_tk_loop_processes_callbacks_while_account_worker_is_stopping(self):
        project = Path(__file__).resolve().parents[1]
        os.environ['TCL_LIBRARY'] = str(project/'.build_tcl/tcl8.6')
        os.environ['TK_LIBRARY'] = str(project/'.build_tcl/tk8.6')
        app = App.__new__(App)
        tk.Tk.__init__(app)
        app.attributes('-alpha', 0.0)
        app.withdraw()
        fixture = self.app()
        for name, value in vars(fixture).items():
            if name not in ('after', 'destroy'):
                setattr(app, name, value)
        release, ticked = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def destroy():
            release.set()
            for worker in (getattr(app, 'monitor_thread', None), getattr(app, '_exit_cleanup_thread', None)):
                if worker is not None:
                    worker.join(timeout=2)
            try:
                app.destroy()
            except tk.TclError:
                pass
        self.addCleanup(destroy)
        app.monitor_thread = threading.Thread(target=lambda: release.wait(2), daemon=True)
        app.monitor_thread.start()
        App.on_close(app)
        app.after(10, ticked.set)
        deadline = time.monotonic()+1
        while not ticked.is_set() and time.monotonic() < deadline:
            app.update()
            time.sleep(.005)
        self.assertTrue(ticked.is_set(), 'Tk must service callbacks before the account worker finishes')
        self.assertFalse(app._exit_cleanup_done)
        self.assertEqual(app._exit_shield.winfo_manager(), 'place')
        release.set()
        deadline = time.monotonic()+2
        while not getattr(app, '_exit_cleanup_finalized', False) and time.monotonic() < deadline:
            app.update()
            time.sleep(.005)
        self.assertTrue(app._exit_cleanup_finalized)

    def test_old_stop_cleanup_cannot_release_device_lease_while_exit_is_waiting_for_account_workers(self):
        app = self.app()
        app._labyrinth_proxy_lock = threading.RLock()
        app._stop_labyrinth_proxy_locked = Mock()
        app._app_closing = True
        lease = app._device_session_lease
        App._stop_labyrinth_proxy(app)
        lease.close.assert_not_called()
        self.assertIs(app._device_session_lease, lease)

    def test_proxy_cleanup_thread_start_failure_releases_device_and_unlocks_controls(self):
        app = self.app()
        app.serial_var = SimpleNamespace(get=lambda: 'fixture-device')
        app.adb = SimpleNamespace(devices=Mock(return_value=[('fixture-device', 'device')]))
        app._clear_selected_device_proxy_worker = Mock()
        app.clear_selected_device_proxy_btn, app.device_combo = Mock(), Mock()
        lease = app._device_session_lease
        lease.serial = 'fixture-device'
        with patch('liming_maze_assistant.threading.Thread') as worker, \
                patch('liming_maze_assistant.messagebox.showerror') as showerror:
            worker.return_value.start.side_effect = RuntimeError('fixture thread unavailable')
            App.clear_selected_device_proxy_ui(app, confirm=False, expected_serial='fixture-device')
        lease.close.assert_called_once_with()
        self.assertFalse(app._proxy_cleanup_active)
        self.assertIsNone(app._proxy_cleanup_lease)
        app.clear_selected_device_proxy_btn.configure.assert_called_with(state='normal')
        app.device_combo.configure.assert_called_with(state='readonly')
        showerror.assert_called_once()

    def test_cancelled_native_login_error_during_exit_never_opens_a_modal_dialog(self):
        page = SimpleNamespace(_busy=False, _closing_for_exit=True, _set_busy=Mock(),
                               _operation_error=Mock(), after=Mock())
        OpeningSettingsPage._worker(page, Mock(side_effect=RuntimeError('cancelled login')), Mock(), status='fixture')
        page._worker_thread.join(timeout=1)
        self.assertFalse(page._worker_thread.is_alive())
        page.after.call_args.args[1]()
        page._operation_error.assert_not_called()

    def test_finishing_device_cleanup_during_exit_does_not_show_a_dialog_or_reenable_controls(self):
        app = self.app()
        app._app_closing = True
        app.adb = SimpleNamespace(devices=Mock(return_value=[]))
        lease = app._proxy_cleanup_lease = SimpleNamespace(close=Mock())
        app.clear_selected_device_proxy_btn, app.device_combo = Mock(), Mock()
        App._clear_selected_device_proxy_worker(app, 'offline-fixture-device')
        lease.close.assert_called_once_with()
        with patch('liming_maze_assistant.messagebox.showerror') as error, \
                patch('liming_maze_assistant.messagebox.showinfo') as info:
            app.after.call_args.args[1]()
        error.assert_not_called()
        info.assert_not_called()
        app.clear_selected_device_proxy_btn.configure.assert_not_called()
        app.device_combo.configure.assert_not_called()


if __name__ == '__main__':
    unittest.main()
