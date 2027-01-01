from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from labyrinth_handoff import handoff_path
from liming_maze_assistant import App


ROUTE = "\n".join(f"区域{i}：1合流【起点】-2中【普通怪物】" for i in range(1, 6))


def result(code=0, out="", error=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=error)


class OpeningApp(SimpleNamespace):
    _opening_backend_label = App._opening_backend_label


class ProxyLifecycleTests(unittest.TestCase):
    def test_reusing_owned_proxy_preserves_original_user_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            cert = base / "ca.cer"
            cert.write_bytes(b"public CA placeholder")
            provider = SimpleNamespace(file_path=base / "progress.json", raw_capture_path=base / "resume.body")
            proxy = SimpleNamespace(is_running=True, progress_path=provider.file_path.resolve(),
                                    raw_capture_path=provider.raw_capture_path.resolve(), confdir=base.resolve(),
                                    ca_certificate_path=cert, port=12345)
            app = SimpleNamespace(
                _labyrinth_capture_mode=lambda: "proxy", _get_route_progress_provider=lambda _: provider,
                _labyrinth_proxy=proxy, _labyrinth_proxy_serial="test-device",
                _labyrinth_proxy_previous_setting="10.0.2.2:3128", _labyrinth_proxy_host_port=12345,
                _install_labyrinth_system_ca=Mock(return_value=True), _labyrinth_ca_newly_installed=False,
                _is_unset_android_proxy_setting=App._is_unset_android_proxy_setting,
                _is_stale_labyrinth_proxy_setting=App._is_stale_labyrinth_proxy_setting,
                _restore_labyrinth_proxy_setting=Mock(), log=Mock(),
                adb=SimpleNamespace(run=Mock(side_effect=[result(out="device"),
                    result(out="127.0.0.1:8766"), result(), result()])),
            )
            with patch("liming_maze_assistant.prepare_ca_directory", return_value=base):
                App._start_labyrinth_proxy_locked(app, "test-device")
            self.assertEqual(app._labyrinth_proxy_previous_setting, "10.0.2.2:3128")
            app._restore_labyrinth_proxy_setting.assert_not_called()

    def test_already_absent_reverse_mapping_finishes_cleanup(self):
        app = SimpleNamespace(
            _labyrinth_proxy_serial="test-device", _labyrinth_proxy_previous_setting="10.0.2.2:3128",
            _is_unset_android_proxy_setting=App._is_unset_android_proxy_setting, log=Mock(),
            adb=SimpleNamespace(run=Mock(side_effect=[result(), result(1, error="listener not found"), result()])),
        )
        App._restore_labyrinth_proxy_setting(app)
        self.assertEqual(app._labyrinth_proxy_serial, "")
        self.assertEqual(app._labyrinth_proxy_previous_setting, "")

    def test_stop_waits_for_inflight_start_before_cleaning_mapping(self):
        started = threading.Event()
        release = threading.Event()
        stopped = threading.Event()
        app = SimpleNamespace(_labyrinth_proxy_lock=threading.RLock(),
                              _stop_labyrinth_proxy_locked=stopped.set)
        def start(_serial):
            started.set()
            release.wait(2)
        app._start_labyrinth_proxy_locked = start
        starting = threading.Thread(target=App._start_labyrinth_proxy, args=(app, "device"))
        stopping = threading.Thread(target=App._stop_labyrinth_proxy, args=(app,))
        starting.start()
        try:
            self.assertTrue(started.wait(1))
            stopping.start()
            self.assertFalse(stopped.wait(0.05))
        finally:
            release.set()
            starting.join(2)
            if stopping.ident is not None:
                stopping.join(2)
        self.assertTrue(stopped.is_set())


class AutoPcrResultDeliveryTests(unittest.TestCase):
    def test_full_frame_queue_and_stopped_proxy_do_not_lose_successful_route(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "device-a" / "progress.json"
            app = OpeningApp(
                autopcr_page=SimpleNamespace(run_configured_reroll=Mock(return_value={"log": ROUTE}),
                                             _write_log=Mock(), status_var=Mock()),
                _autopcr_handoff_progress_path=path, _autopcr_handoff_account_alias="account-a",
                _autopcr_handoff_serial="device-a", _labyrinth_proxy_serial="", _active_serial="",
                _queue_operation_status=Mock(), _queue_log_line=Mock(), log=Mock(),
                _apply_autopcr_route_ui=Mock(), serial_var=SimpleNamespace(get=lambda: "device-a"),
                ui_queue=queue.Queue(maxsize=1),
            )
            app.ui_queue.put_nowait(("result", "ordinary frame"))
            App._autopcr_reroll_worker(app)
            self.assertTrue(handoff_path(path).is_file())
            self.assertEqual(app._autopcr_pending_route_text, ROUTE)
            App._consume_pending_autopcr_route_ui(app)
            app._apply_autopcr_route_ui.assert_called_once_with(ROUTE)
            self.assertEqual(app._autopcr_recovery_phase, "restart_game")
            app._autopcr_recovery_phase = "wait_error"
            App._consume_pending_autopcr_route_ui(app)
            self.assertEqual(app._autopcr_recovery_phase, "wait_error")

    def test_pending_route_does_not_apply_to_different_device(self):
        app = SimpleNamespace(_autopcr_pending_route_text=ROUTE, _autopcr_handoff_serial="device-a",
                              serial_var=SimpleNamespace(get=lambda: "device-b"), _apply_autopcr_route_ui=Mock())
        App._consume_pending_autopcr_route_ui(app)
        app._apply_autopcr_route_ui.assert_not_called()
        self.assertEqual(app._autopcr_pending_route_text, ROUTE)

    def test_route_write_error_reports_failure_instead_of_waiting_forever(self):
        app = OpeningApp(_autopcr_pending_route_text=ROUTE, _autopcr_handoff_serial="",
                              _apply_autopcr_route_ui=Mock(side_effect=OSError("unwritable config")), log=Mock())
        App._consume_pending_autopcr_route_ui(app)
        self.assertEqual(app._autopcr_recovery_phase, "handoff_error")
        self.assertEqual(app._autopcr_pending_route_text, "")

    def test_submitted_task_with_lost_response_is_not_resubmitted(self):
        def submit_then_fail(**kwargs):
            kwargs["on_submitted"]()
            raise TimeoutError("response lost")
        app = OpeningApp(
            autopcr_page=SimpleNamespace(run_configured_reroll=submit_then_fail),
            _autopcr_handoff_progress_path=Path("unused-progress.json"),
            _autopcr_handoff_account_alias="account-a",
            _queue_log_line=Mock(), _queue_operation_status=Mock(),
        )
        App._autopcr_reroll_worker(app)
        self.assertTrue(app._autopcr_reroll_handled)
        self.assertTrue(app._autopcr_reroll_result_pending)
        self.assertFalse(app._autopcr_reroll_in_progress)
        self.assertEqual(app._autopcr_recovery_phase, "handoff_error")
        self.assertFalse(App._start_autopcr_reroll(app))

    def test_submitted_task_waits_for_user_reconciliation_instead_of_claiming_route_failure(self):
        app = OpeningApp(
            _autopcr_recovery_phase="handoff_error",
            _autopcr_reroll_page=SimpleNamespace(),
            _autopcr_reroll_result_pending=True,
            _autopcr_reroll_error="刷开局已停止，当前服务端开局保持不变",
        )
        handled, status = App._handle_autopcr_recovery(app, "device-a", None, {})
        self.assertTrue(handled)
        self.assertIn("结果待确认", status)
        self.assertIn("第23页", status)
        self.assertNotIn("路线交接失败", status)

    def test_invalid_config_before_submission_still_allows_retry(self):
        app = OpeningApp(
            autopcr_page=SimpleNamespace(run_configured_reroll=Mock(side_effect=ValueError("bad config"))),
            _autopcr_handoff_progress_path=Path("unused-progress.json"),
            _queue_log_line=Mock(), _queue_operation_status=Mock(),
        )
        App._autopcr_reroll_worker(app)
        self.assertFalse(app._autopcr_reroll_handled)

    def test_switching_device_mid_recovery_cannot_click_new_device(self):
        app = SimpleNamespace(_autopcr_recovery_phase="click_role", _autopcr_handoff_serial="device-a")
        handled, status = App._handle_autopcr_recovery(app, "device-b", None, {"state": "liming_main"})
        self.assertTrue(handled)
        self.assertIn("device-a", status)
        self.assertEqual(app._autopcr_recovery_phase, "click_role")

    def test_real_route_save_failure_keeps_recovery_paused(self):
        app = OpeningApp(
            _autopcr_pending_route_text=ROUTE, _autopcr_handoff_serial="", log=Mock(),
            cfg=SimpleNamespace(data={}, save=Mock(side_effect=OSError("disk full"))),
            engine=SimpleNamespace(),
        )
        app._apply_autopcr_route_ui = lambda text: App._apply_autopcr_route_ui(app, text)
        App._consume_pending_autopcr_route_ui(app)
        self.assertEqual(app._autopcr_recovery_phase, "handoff_error")


if __name__ == "__main__":
    unittest.main()
