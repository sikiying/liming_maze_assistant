"""Selected-channel restart and SDK UI assistance using synthetic ADB/XML only."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock
from xml.sax.saxutils import escape

from game_servers import game_server
from labyrinth_certificate import AdbTransportError
from native_channel_game_login import (ChannelGameLoginAssistant, ChannelGameLoginError,
    display_dimensions, foreground_package, match_jiuyou_login_history, parse_ui_dump)


ACCOUNT = 'fixture-private-account'
SERIAL = 'selected-emulator'


def result(code=0, out='', error=''):
    return SimpleNamespace(returncode=code, stdout=out, stderr=error)


def hierarchy(account=ACCOUNT, *, package=None, second=False, bounds='[100,200][800,320]',
              rotation=0, recent_clickable=False):
    package = package or game_server('cn-aligames').package
    row = (f'<node package="{package}" text="" clickable="true" enabled="true" bounds="{bounds}">'
           f'<node package="{package}" text="{escape(account)}" bounds="[120,220][600,270]"/>'
           f'<node package="{package}" text="最近登录" clickable="{str(recent_clickable).lower()}" '
           'bounds="[620,220][760,270]"/></node>')
    return (f'<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="{rotation}">'
            f'<node package="{package}" text="" bounds="[0,0][1920,1080]">'
            f'<node package="{package}" text="登录历史" bounds="[100,100][800,180]"/>'
            f'{row}{row if second else ""}</node></hierarchy>')


class FakeAdb:
    def __init__(self, package):
        self.package = package
        self.calls = []
        self.xml = hierarchy(package=package)
        self.focus = package
        self.size = '1920x1080'
        self.pid = ''
        self.stopped_code = 0
        self.on_dump = None
        self.dump_count = 0
        self.after_command = None

    def run(self, args, **kwargs):
        self.calls.append((args, kwargs))
        command = args[2:]
        if command[:3] == ['shell', 'am', 'force-stop']:
            response = result(self.stopped_code)
        elif command[:2] == ['shell', 'pidof']:
            response = result(0 if self.pid else 1, self.pid)
        elif command == ['shell', 'dumpsys', 'window', 'displays']:
            response = result(out='Display: init=1920x1080 cur=' + self.size)
        elif command == ['shell', 'dumpsys', 'window', 'windows']:
            response = result(out=f'mCurrentFocus=Window{{abcd u0 {self.focus}/.MainActivity}}')
        elif command[:2] == ['exec-out', 'uiautomator']:
            self.dump_count += 1
            response = result(out=self.on_dump(self.dump_count) if self.on_dump else self.xml)
        else:
            response = result()
        if self.after_command:
            self.after_command(command)
        return response


class ChannelGameLoginTests(unittest.TestCase):
    def assistant(self, server_id='cn-aligames', expected=ACCOUNT, **kwargs):
        server = game_server(server_id)
        adb = FakeAdb(server.package)
        cancel, now, messages = threading.Event(), [100.], []
        helper = ChannelGameLoginAssistant(adb, SERIAL, server_id, cancel,
            report=messages.append, expected_account=expected, clock=lambda: now[0], **kwargs)
        return helper, adb, cancel, now, messages

    def launched(self, **kwargs):
        helper, adb, cancel, now, messages = self.assistant(**kwargs)
        self.assertTrue(helper.cold_stop())
        self.assertTrue(helper.launch())
        return helper, adb, cancel, now, messages

    @staticmethod
    def taps(adb):
        return [args for args, _ in adb.calls if args[2:5] == ['shell', 'input', 'tap']]

    def test_restart_touches_only_bound_serial_and_selected_package(self):
        for server_id in ('cn-aligames', 'cn-vivo', 'cn-4399', 'cn-mumu', 'cn-tencent', 'cn-oppo'):
            with self.subTest(server=server_id):
                helper, adb, *_ = self.launched(server_id=server_id)
                commands = [args for args, _ in adb.calls]
                package = game_server(server_id).package
                self.assertEqual(commands, [
                    ['-s', SERIAL, 'shell', 'am', 'force-stop', package],
                    ['-s', SERIAL, 'shell', 'pidof', package],
                    ['-s', SERIAL, 'shell', 'monkey', '-p', package,
                     '-c', 'android.intent.category.LAUNCHER', '1']])
                self.assertTrue(all(args[:2] == ['-s', SERIAL] for args in commands))

    def test_failed_or_unconfirmed_stop_never_launches_old_session(self):
        for stop_code, pid in ((1, ''), (0, '1234')):
            with self.subTest(code=stop_code, pid=pid):
                helper, adb, *_ = self.assistant()
                adb.stopped_code, adb.pid = stop_code, pid
                with self.assertRaises(ChannelGameLoginError):
                    helper.cold_stop()
                with self.assertRaises(ChannelGameLoginError):
                    helper.launch()
                self.assertFalse(any('monkey' in args for args, _ in adb.calls))

    def test_cancel_before_or_during_stop_blocks_following_commands(self):
        helper, adb, cancel, *_ = self.assistant()
        cancel.set()
        self.assertFalse(helper.cold_stop())
        self.assertFalse(helper.launch())
        self.assertEqual(adb.calls, [])
        helper, adb, cancel, *_ = self.assistant()
        adb.after_command = lambda command: cancel.set()
        self.assertFalse(helper.cold_stop())
        self.assertFalse(helper.launch())
        self.assertEqual(len(adb.calls), 1)

    def test_process_probe_failure_and_reused_stop_receipt_cannot_launch(self):
        helper, adb, *_ = self.assistant()
        adb.run = Mock(side_effect=[result(), result(1, error='pidof: permission denied')])
        with self.assertRaises(ChannelGameLoginError):
            helper.cold_stop()
        self.assertEqual(adb.run.call_count, 2)
        helper, adb, *_ = self.launched()
        count = len(adb.calls)
        with self.assertRaises(ChannelGameLoginError):
            helper.launch()
        self.assertEqual(len(adb.calls), count)

    def test_changed_task_or_mutated_binding_cannot_send_an_adb_command(self):
        helper, adb, *_ = self.assistant(guard=lambda: False)
        with self.assertRaisesRegex(ChannelGameLoginError, '已变化'):
            helper.cold_stop()
        self.assertEqual(adb.calls, [])
        helper, adb, *_ = self.assistant()
        helper.serial = 'other-emulator'
        with self.assertRaisesRegex(ChannelGameLoginError, '已变化'):
            helper.cold_stop()
        self.assertEqual(adb.calls, [])

    def test_recent_login_requires_explicit_unique_exact_account(self):
        package = game_server('cn-aligames').package
        self.assertEqual(match_jiuyou_login_history(hierarchy(), ACCOUNT, package).center, (450, 260))
        for xml, expected in ((hierarchy(), None), (hierarchy(), ACCOUNT[:-1]),
                              (hierarchy(second=True), ACCOUNT),
                              (hierarchy(account='different-account'), ACCOUNT),
                              (hierarchy(package='other.package'), ACCOUNT),
                              (hierarchy(recent_clickable=True), ACCOUNT)):
            with self.subTest(expected=expected):
                self.assertIsNone(match_jiuyou_login_history(xml, expected, package))

    def test_two_stable_samples_then_fresh_ui_and_foreground_recheck_precede_one_tap(self):
        helper, adb, _, now, messages = self.launched()
        self.assertEqual(helper.poll().state, 'confirming')
        self.assertEqual(self.taps(adb), [])
        now[0] += .6
        self.assertEqual(helper.poll().state, 'clicked')
        self.assertEqual(adb.dump_count, 3)
        self.assertEqual(self.taps(adb), [['-s', SERIAL, 'shell', 'input', 'tap', '450', '260']])
        self.assertNotIn(ACCOUNT, ' '.join(messages))
        self.assertTrue(all('/sdcard' not in ' '.join(args) for args, _ in adb.calls))

    def test_no_account_or_multiple_accounts_remain_manual(self):
        for expected, xml in ((None, hierarchy()), (ACCOUNT, hierarchy(second=True))):
            with self.subTest(expected=expected):
                helper, adb, _, now, _ = self.launched(expected=expected)
                adb.xml = xml
                for _ in range(4):
                    self.assertEqual(helper.poll().state, 'manual_account')
                    now[0] += 1
                self.assertEqual(self.taps(adb), [])

    def test_moved_row_foreign_foreground_or_cancel_before_dispatch_never_taps(self):
        for change in ('move', 'foreground', 'cancel'):
            with self.subTest(change=change):
                helper, adb, cancel, now, _ = self.launched()
                helper.poll()
                now[0] += .6
                def dump(number):
                    if number == 3:
                        if change == 'move':
                            return hierarchy(bounds='[120,200][820,320]')
                        if change == 'foreground':
                            adb.focus = 'unrelated.app'
                        if change == 'cancel':
                            cancel.set()
                    return hierarchy()
                adb.on_dump = dump
                helper.poll()
                self.assertEqual(self.taps(adb), [])

    def test_click_retries_have_four_second_cooldown_and_three_attempt_cap(self):
        helper, adb, _, now, _ = self.launched()
        for _ in range(45):
            helper.poll()
            now[0] += .6
        self.assertEqual(len(self.taps(adb)), 3)
        self.assertEqual(helper.poll().state, 'manual_account')

    def test_vivo_portrait_wait_keeps_same_launch_and_settles_after_landscape(self):
        helper, adb, _, now, _ = self.launched(server_id='cn-vivo')
        adb.size = '1080x1920'
        self.assertEqual(helper.poll().state, 'portrait')
        now[0] += 5
        self.assertTrue(helper.poll().hold_game_actions)
        adb.size = '1920x1080'
        now[0] += 1
        self.assertEqual(helper.poll().state, 'settling')
        now[0] += 1.1
        self.assertEqual(helper.poll().state, 'waiting')
        self.assertEqual(len([args for args, _ in adb.calls if 'monkey' in args]), 1)
        self.assertEqual(self.taps(adb), [])
        self.assertEqual(adb.dump_count, 0)

    def test_portrait_deadline_and_fast_polls_are_bounded(self):
        helper, adb, _, now, _ = self.launched(server_id='cn-vivo')
        adb.size = '1080x1920'
        helper.poll()
        count = len(adb.calls)
        now[0] += .1
        self.assertEqual(helper.poll().state, 'throttled')
        self.assertEqual(len(adb.calls), count)
        now[0] += 121
        with self.assertRaisesRegex(ChannelGameLoginError, '120秒'):
            helper.poll()

    def test_offline_errors_are_typed_without_ui_or_account_material(self):
        helper, adb, *_ = self.assistant()
        adb.run = Mock(return_value=result(1, hierarchy(), 'error: device offline ' + ACCOUNT))
        with self.assertRaises(AdbTransportError) as caught:
            helper.cold_stop()
        self.assertIn('device offline', str(caught.exception))
        self.assertNotIn(ACCOUNT, str(caught.exception))
        self.assertNotIn('hierarchy', str(caught.exception))

    def test_xml_entities_oversized_or_invalid_trees_never_produce_a_click_match(self):
        package = game_server('cn-aligames').package
        for raw in ('<!DOCTYPE hierarchy [<!ENTITY x "secret">]>' + hierarchy(),
                    '<hierarchy><node>', 'x' * (2 * 1024 * 1024 + 1),
                    '<hierarchy>' + '<node>' * 66 + '</node>' * 66 + '</hierarchy>'):
            with self.subTest(length=len(raw)):
                self.assertIsNone(parse_ui_dump(raw))
                self.assertIsNone(match_jiuyou_login_history(raw, ACCOUNT, package))
        self.assertIsNone(match_jiuyou_login_history(
            hierarchy().replace('text="最近登录"', 'text="最近登录" enabled="false"'), ACCOUNT, package))

    def test_window_and_display_parsers_do_not_guess_an_ambiguous_foreground(self):
        self.assertEqual(foreground_package('mCurrentFocus=null\nmFocusedApp=foo package.name/.Main'), '')
        self.assertEqual(foreground_package('mCurrentFocus=x package.name/.Main'), 'package.name')
        self.assertEqual(foreground_package('mCurrentFocus=x package.name/.Main\nmCurrentFocus=x other.app/.Main'), '')
        self.assertEqual(display_dimensions('init=1920x1080 cur=1080x1920'), (1080, 1920))
        self.assertIsNone(display_dimensions('no display geometry'))


if __name__ == '__main__':
    unittest.main()
