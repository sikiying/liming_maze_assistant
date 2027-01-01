"""Drive the login monitor with real PNG frames and collect taps without ADB."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import MethodType
from unittest.mock import Mock, patch

from verify_results import ROOT, CLIENT, ClientModules, VERSION


def main():
    source = '--source' in sys.argv
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='notice-check-') as temp:
        os.environ.update(LIMING_MAZE_USER_DATA_DIR=temp, LIMING_MAZE_LEGACY_HOME=str(Path(temp) / 'empty'))
        shutil.copytree((ROOT / 'dist/V5.1.6' if source else CLIENT) / 'config', Path(temp) / 'config')
        if not source:
            modules = ClientModules(manager=False)
            sys.meta_path.insert(0, modules)
        from liming_maze_assistant import App, CONFIG_PATH, ConfigManager, DecisionEngine, cv_imread_unicode
        from tests.test_monitor_startup import MonitorStartupTests
        cfg = ConfigManager(CONFIG_PATH)
        cfg.data['monitor'].update(use_ocr=False, auto_action_wait_seconds=.4)
        cfg.data['autopcr'].update(account_alias='test', native_server_id='cn-bilibili')
        engine = DecisionEngine(cfg)
        engine._ocr_recovery_roi = Mock(return_value='')
        names = ['startup_event_notice', 'game_home_blue_background', 'adventure_menu_bright_background',
                 'liming_main_no_challenge_live']
        event, home, adventure, main_screen = [cv_imread_unicode(ROOT / 'tests/fixtures' / (n + '.png')) for n in names]
        matched, evidence = engine.detect_startup_notice(event)
        assert matched and engine.detect_limimg_main_screen(main_screen)[0], evidence
        results = []
        for attempts in (0, 10):
            harness = MonitorStartupTests()
            app = harness.app()
            try:
                app.cfg = cfg
                app.engine = engine
                app._arm_monitor_startup_recovery()
                app._startup_game_restart_done = True
                app._startup_restart_pending = False
                app._title_tap_attempts = attempts
                app._active_serial = app._autopcr_handoff_serial = 'offline'
                app._monitor_game_server_id = app._autopcr_handoff_game_server_id = 'cn-bilibili'
                app._autopcr_handoff_account_alias = 'test'
                app._autopcr_recovery_phase = 'login_navigation'
                app._auto_last_action_at = 0.
                app._base_to_device = App._base_to_device
                for method in ('_startup_navigation_result', '_auto_home_to_adventure', '_configured_click_point',
                               '_auto_ready', '_auto_tap_base'):
                    setattr(app, method, MethodType(getattr(App, method), app))
                for method in ('_invalidate_fast_reuse', '_reset_team_frame_stability', '_reset_auto_action_guard'):
                    setattr(app, method, Mock())
                app._auto_tap_base = Mock(wraps=app._auto_tap_base)
                app._send_automatic_input = Mock(return_value=True)
                app._start_startup_click_spam = Mock()
                frames = iter([event, event, home, home, adventure, main_screen, main_screen, main_screen])
                def capture(*args, **kwargs):
                    frame = next(frames, None)
                    if frame is None:
                        raise AssertionError('Monitor did not reach the main menu')
                    return frame.copy(), 'fixture'
                app.capture.screenshot.side_effect = capture
                def done(*args, **kwargs):
                    app.stop_event.set()
                    return {'state': 'liming_main'}, False
                app._analyze_with_team_stability = Mock(side_effect=done)
                with patch('liming_maze_assistant.time.monotonic', return_value=400.) as clock:
                    def advance(seconds):
                        clock.return_value += .6
                        if clock.return_value > 414.:
                            app.stop_event.set()
                        return app.stop_event.is_set()
                    app.stop_event.wait = advance
                    App._monitor_worker(app, 'offline', 100)
                base = [c.args[2:4] for c in app._auto_tap_base.call_args_list]
                sent = [c.args[2:4] for c in app._send_automatic_input.call_args_list]
                states = [c.args[1].get('state') for c in app._queue_result.call_args_list]
                print(attempts, base, sent, states, flush=True)
                assert app._monitor_liming_main_seen and app.capture.screenshot.call_count == 8
                assert base == [(416, 416), (467, 448), (755, 346)] and len(sent) == 3
                assert 381 <= sent[0][0] <= 589 and 462 <= sent[0][1] <= 509
                assert states[:5] == ['notification_dialog'] * 2 + ['game_home'] * 2 + ['adventure_main']
                app.adb.run.assert_not_called()
                results.append(dict(initial_title_taps=attempts, states=states, base=base, sent=sent, reached_main=True))
            finally:
                harness.doCleanups()
        report = dict(version=VERSION, ok=True, real_login=False, real_input=False,
                      code='source' if source else modules.shipped_path('liming_maze_assistant'),
                      evidence=evidence, fixtures=names, results=results)
        suffix = 'source' if source else 'packaged'
        path = ROOT / 'build' / f'V{VERSION}-notice-{suffix}.json'
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
