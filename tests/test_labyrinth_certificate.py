import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from mitmproxy.certs import CertStore
from labyrinth_certificate import (
    AdbTransportError, AndroidCertificateManager, CertificateError, ca_restore_script,
    certificate_fingerprint, prepare_ca_directory,
)


class PersistentCertificateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.legacy = self.root / "legacy"
        self.legacy.mkdir()
        CertStore.create_store(self.legacy, "mitmproxy", 2048)
        self.vault = self.root / "profile"

    def prepare(self):
        return prepare_ca_directory(self.vault, legacy_dirs=[self.legacy])

    def test_migration_and_device_change_keep_same_identity(self):
        initial = certificate_fingerprint((self.legacy / "mitmproxy-ca.pem").read_bytes())
        self.prepare()
        other = self.root / "different-adb-serial"
        other.mkdir()
        CertStore.create_store(other, "mitmproxy", 2048)
        prepare_ca_directory(self.vault, legacy_dirs=[other])
        self.assertEqual(certificate_fingerprint((self.vault / "mitmproxy-ca.pem").read_bytes()), initial)

    def test_missing_private_key_restores_backup_instead_of_rotating(self):
        self.prepare()
        expected = (self.vault / "mitmproxy-ca.pem").read_bytes()
        (self.vault / "mitmproxy-ca.pem").unlink()
        (self.vault / "mitmproxy-ca-cert.cer").write_bytes(b"broken public copy")
        self.prepare()
        self.assertEqual((self.vault / "mitmproxy-ca.pem").read_bytes(), expected)
        self.assertEqual(certificate_fingerprint((self.vault / "mitmproxy-ca-cert.cer").read_bytes()),
                         certificate_fingerprint(expected))

    def test_replaced_key_is_recovered_from_pinned_backup(self):
        self.prepare()
        expected = (self.vault / "mitmproxy-ca.pem").read_bytes()
        CertStore.create_store(self.vault, "mitmproxy", 2048)
        self.prepare()
        self.assertEqual((self.vault / "mitmproxy-ca.pem").read_bytes(), expected)

    def test_unrecoverable_identity_fails_without_new_key(self):
        self.prepare()
        (self.vault / "mitmproxy-ca.pem").write_bytes(b"broken")
        (self.vault / "backup/mitmproxy-ca.pem").unlink()
        with self.assertRaises(CertificateError):
            self.prepare()
        self.assertEqual((self.vault / "mitmproxy-ca.pem").read_bytes(), b"broken")

    def test_android_same_subject_different_certificate_is_not_trusted(self):
        other = self.root / "other"
        other.mkdir()
        CertStore.create_store(other, "mitmproxy", 2048)
        manager = AndroidCertificateManager(Mock(), "test")
        manager.root = Mock(side_effect=[
            SimpleNamespace(stdout="", returncode=1),
            SimpleNamespace(stdout=b"TRUST_STORE\n" + (other / "mitmproxy-ca-cert.pem").read_bytes(), returncode=0),
        ])
        self.assertFalse(manager.verify(self.legacy / "mitmproxy-ca-cert.pem"))

    def test_each_android_trust_store_must_contain_certificate(self):
        public = (self.legacy / "mitmproxy-ca-cert.pem").read_bytes()
        manager = AndroidCertificateManager(Mock(), "test")
        manager.root = Mock(side_effect=[
            SimpleNamespace(stdout="", returncode=1),
            SimpleNamespace(stdout=b"TRUST_STORE\n" + public + public + b"TRUST_STORE\n", returncode=0),
        ])
        self.assertFalse(manager.verify(self.legacy / "mitmproxy-ca-cert.pem"))

    def test_verify_checks_game_namespace_as_well_as_init(self):
        public = (self.legacy / "mitmproxy-ca-cert.pem").read_bytes()
        manager = AndroidCertificateManager(Mock(), "test")
        manager.root = Mock(side_effect=[
            SimpleNamespace(stdout="1234", returncode=0),
            SimpleNamespace(stdout=b"TRUST_STORE\n" + public, returncode=0),
            SimpleNamespace(stdout=b"TRUST_STORE\n", returncode=0),
        ])
        self.assertFalse(manager.verify(self.legacy / "mitmproxy-ca-cert.pem"))

    def test_partial_output_from_failed_namespace_probe_is_not_success(self):
        public = (self.legacy / "mitmproxy-ca-cert.pem").read_bytes()
        manager = AndroidCertificateManager(Mock(), "test")
        manager.root = Mock(side_effect=[
            SimpleNamespace(stdout="", returncode=1),
            SimpleNamespace(stdout=b"TRUST_STORE\n" + public, returncode=1),
        ])
        self.assertFalse(manager.verify(self.legacy / "mitmproxy-ca-cert.pem"))

    def test_corrupt_same_hash_certificate_does_not_hide_valid_certificate(self):
        public = (self.legacy / "mitmproxy-ca-cert.pem").read_bytes()
        broken = b"-----BEGIN CERTIFICATE-----\nbroken\n-----END CERTIFICATE-----\n"
        manager = AndroidCertificateManager(Mock(), "test")
        manager.root = Mock(side_effect=[
            SimpleNamespace(stdout="", returncode=1),
            SimpleNamespace(stdout=b"TRUST_STORE\n" + broken + public, returncode=0),
        ])
        self.assertTrue(manager.verify(self.legacy / "mitmproxy-ca-cert.pem"))

    def test_restore_script_rejects_shell_injection(self):
        with self.assertRaises(ValueError):
            ca_restore_script("a" * 63 + ";", "c8750f0d")

    def test_restore_script_preserves_android15_recursive_mounts(self):
        script = ca_restore_script("a" * 64, "c8750f0d")
        self.assertIn("ro.build.version.sdk", script)
        self.assertIn("mount --rbind", script)
        self.assertIn("mount -R", script)
        self.assertIn('[ "$SDK" -lt 35 ] || return 5', script)

    def test_root_global_uses_supported_mount_master_flag(self):
        ok = SimpleNamespace(returncode=0, stdout="uid=0(root) gid=0(root)", stderr="")
        adb = SimpleNamespace(run=Mock(return_value=ok))
        manager = AndroidCertificateManager(adb, 'device')
        manager.root_global("id")
        calls = [call.args[0] for call in adb.run.call_args_list]
        self.assertTrue(all("su -M -c id" in " ".join(call) for call in calls))
        self.assertEqual(len(calls), 2)

    def test_desktop_restores_ca_without_installing_or_starting_any_app(self):
        ok = SimpleNamespace(returncode=0, stdout='uid=0(root)', stderr='')
        adb = SimpleNamespace(run=Mock(return_value=ok))
        manager = AndroidCertificateManager(adb, 'device')
        manager.verify = Mock(side_effect=[False, True])
        result = manager.install(self.legacy / 'mitmproxy-ca-cert.pem')
        self.assertTrue(result.repaired)
        calls = [call.args[0] for call in adb.run.call_args_list]
        self.assertTrue(any('push' in call for call in calls))
        self.assertTrue(any('restore.sh' in ' '.join(call) for call in calls))
        for call in calls:
            self.assertNotIn('install', call)
            self.assertNotIn('am', call)
            self.assertNotIn('com.liming.maze.capture', ' '.join(call))
            self.assertNotIn('frida', ' '.join(call).lower())

    def test_install_retries_when_mumu_root_service_is_late(self):
        ok = SimpleNamespace(returncode=0, stdout='uid=0(root)', stderr='')
        delayed = SimpleNamespace(returncode=1, stdout='', stderr='su: not ready')
        shell = SimpleNamespace(returncode=0, stdout='uid=2000(shell)', stderr='')
        def run(args, **kwargs):
            if args[-1] == 'id':
                return shell
            if args[-1].startswith('exec ') and args[-1].endswith(' -c id'):
                return delayed
            return ok
        adb = SimpleNamespace(run=Mock(side_effect=run))
        manager = AndroidCertificateManager(adb, 'device')
        manager.root = Mock(side_effect=[delayed, ok])
        manager.verify = Mock(side_effect=[False, True])
        with patch('labyrinth_certificate.time.sleep'):
            result = manager.install(self.legacy / 'mitmproxy-ca-cert.pem')
        self.assertTrue(result.repaired)
        self.assertEqual(manager.root.call_count, 2)

    def test_root_failure_explains_mumu_shell_state(self):
        denied = SimpleNamespace(returncode=1, stdout='', stderr='su: permission denied')
        shell = SimpleNamespace(returncode=0, stdout='uid=2000(shell)', stderr='')
        adb = SimpleNamespace(run=Mock(return_value=shell))
        manager = AndroidCertificateManager(adb, 'device')
        manager.root = Mock(return_value=denied)
        manager.root_global = Mock(return_value=denied)
        with patch('labyrinth_certificate.time.sleep'):
            with self.assertRaisesRegex(CertificateError, '开启 Root 权限') as caught:
                manager.install(self.legacy / 'mitmproxy-ca-cert.cer')
        self.assertIn('ADB shell=uid=2000(shell)', str(caught.exception))
        self.assertIn('KernelSU', str(caught.exception))
        self.assertIn('com.android.shell', str(caught.exception))
        self.assertIn('当前设备=device', str(caught.exception))
        self.assertNotIn('模拟器未提供 Root 权限', str(caught.exception))

    def test_offline_install_stops_after_first_probe_without_root_diagnosis(self):
        offline = SimpleNamespace(returncode=1, stdout='', stderr='error: device offline\n')
        for failure in (offline, RuntimeError('error: device offline')):
            with self.subTest(failure=failure):
                adb = Mock()
                if isinstance(failure, Exception):
                    adb.run.side_effect = failure
                else:
                    adb.run.return_value = failure
                log = Mock()
                manager = AndroidCertificateManager(adb, 'mumu15', logger=log)
                with patch('labyrinth_certificate.time.sleep') as sleep:
                    with self.assertRaises(AdbTransportError) as caught:
                        manager.install(self.legacy / 'mitmproxy-ca-cert.pem')
                self.assertIn('device offline', str(caught.exception))
                self.assertIn('mumu15', str(caught.exception))
                self.assertNotIn('Root 权限', str(caught.exception))
                self.assertNotIn('指纹校验失败', str(caught.exception))
                self.assertEqual(adb.run.call_count, 1)
                sleep.assert_not_called()
                log.assert_not_called()

    def test_offline_binary_verification_is_not_a_missing_or_bad_certificate(self):
        adb = Mock(run=Mock(side_effect=[
            SimpleNamespace(returncode=0, stdout='1234', stderr=''),
            SimpleNamespace(returncode=1, stdout=b'', stderr=b'error: device offline\r\n'),
        ]))
        manager = AndroidCertificateManager(adb, 'device')
        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
            manager.verify(self.legacy / 'mitmproxy-ca-cert.pem')
        self.assertEqual(adb.run.call_count, 2, 'do not continue probing other namespaces')
        self.assertEqual(adb.run.call_args.args[0][2], 'exec-out')

    def test_offline_during_staging_stops_push_restore_and_cleanup(self):
        for phase in ('mkdir', 'push', 'mount_master', 'restore'):
            with self.subTest(phase=phase):
                def run(args, **kwargs):
                    hit = ((phase == 'mkdir' and 'mkdir' in args)
                        or (phase == 'push' and 'push' in args)
                        or (phase == 'mount_master' and args[-1] == 'su -M -c id')
                        or (phase == 'restore' and 'restore.sh' in args[-1]
                            and args[2] == 'shell' and args[-1].startswith('su ')))
                    return SimpleNamespace(returncode=1 if hit else 0,
                        stdout='' if hit else 'uid=0(root)', stderr='error: device offline' if hit else '')
                adb = Mock(run=Mock(side_effect=run))
                log = Mock()
                manager = AndroidCertificateManager(adb, 'device', logger=log)
                manager.verify = Mock(return_value=False)
                with self.assertRaisesRegex(AdbTransportError, 'device offline'):
                    manager.install(self.legacy / 'mitmproxy-ca-cert.pem')
                calls = [c.args[0] for c in adb.run.call_args_list]
                self.assertNotIn('rm', [arg for args in calls for arg in args])
                self.assertNotIn('rmdir', [arg for args in calls for arg in args])
                self.assertFalse(any('指纹' in str(c) for c in log.call_args_list))
                if phase in ('mkdir', 'push', 'mount_master'):
                    self.assertFalse(any(args[-1].startswith('su ') and 'restore.sh' in args[-1]
                                         for args in calls))
                if phase == 'mkdir':
                    self.assertFalse(any('push' in args for args in calls))
                if phase == 'push':
                    self.assertEqual(sum('push' in args for args in calls), 1)

    def test_disconnect_during_final_verification_keeps_offline_error(self):
        adb = Mock(run=Mock(return_value=SimpleNamespace(returncode=0, stdout='uid=0(root)', stderr='')))
        manager = AndroidCertificateManager(adb, 'device')
        manager.verify = Mock(side_effect=[False, AdbTransportError('error: device offline')])
        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
            manager.install(self.legacy / 'mitmproxy-ca-cert.pem')
        calls = [c.args[0] for c in adb.run.call_args_list]
        self.assertFalse(any('rm' in args or 'rmdir' in args for args in calls))


class RootEntryPointTests(unittest.TestCase):
    def setUp(self):
        self.denied = SimpleNamespace(returncode=127, stdout='', stderr='su: inaccessible or not found')
        self.shell = SimpleNamespace(returncode=0, stdout='uid=2000(shell) gid=2000(shell)', stderr='')
        self.root = SimpleNamespace(returncode=0, stdout='uid=0(root) gid=0(root)', stderr='')

    def test_kernelsu_absolute_path_is_executed_and_reused_for_binary_reads(self):
        def run(args, **kwargs):
            if args[-1] == 'exec /system/bin/su -c id':
                return self.root
            if args[-1] == 'id':
                return self.shell
            return self.denied
        adb = SimpleNamespace(run=Mock(side_effect=run))
        manager = AndroidCertificateManager(adb, 'mumu15')
        self.assertIs(manager._wait_for_root(), self.root)
        # No `which`/file-existence check should hide a kernel-managed entry point.
        self.assertEqual(adb.run.call_count, 3)
        manager.root("cat '/system/etc/security/cacerts/a b.0'", binary=True)
        call = adb.run.call_args
        self.assertEqual(call.args[0][:3], ['-s', 'mumu15', 'exec-out'])
        import shlex
        command = call.args[0][3].split(' -c ', 1)[1]
        self.assertEqual(shlex.split(command), ["cat '/system/etc/security/cacerts/a b.0'"])
        self.assertTrue(call.args[0][3].startswith('exec /system/bin/su -c '))

    def test_root_adb_shell_works_without_su(self):
        adb = SimpleNamespace(run=Mock(side_effect=lambda args, **kw:
                                      self.root if args[-1] == 'id' else self.denied))
        manager = AndroidCertificateManager(adb, 'root-adb')
        self.assertIs(manager._wait_for_root(), self.root)
        adb.run.reset_mock()
        manager.root_global('printf test', binary=True)
        adb.run.assert_called_once_with(
            ['-s', 'root-adb', 'exec-out', "/system/bin/sh -c 'printf test'"],
            timeout=20, binary=True)

    def test_legacy_absolute_path_is_supported(self):
        def run(args, **kwargs):
            if args[-1] == 'exec /system/xbin/su -c id':
                return self.root
            return self.shell if args[-1] == 'id' else self.denied
        adb = SimpleNamespace(run=Mock(side_effect=run))
        manager = AndroidCertificateManager(adb, 'legacy')
        self.assertIs(manager._wait_for_root(), self.root)
        self.assertEqual(manager._su_path, '/system/xbin/su')

    def test_probe_exception_does_not_hide_another_working_entry(self):
        def run(args, **kwargs):
            if args[-1] == 'exec /system/bin/su -c id':
                return self.root
            raise TimeoutError('root service not ready')
        manager = AndroidCertificateManager(SimpleNamespace(run=Mock(side_effect=run)), 'mumu15')
        self.assertIs(manager._wait_for_root(), self.root)

    def test_offline_normal_shell_or_absolute_su_stops_fallback_probes(self):
        offline = SimpleNamespace(returncode=1, stdout='', stderr='error: device offline')
        for before_offline in (1, 2):
            with self.subTest(before_offline=before_offline):
                adb = Mock(run=Mock(side_effect=[self.denied] * before_offline + [offline]))
                manager = AndroidCertificateManager(adb, 'device')
                with patch('labyrinth_certificate.time.sleep') as sleep:
                    with self.assertRaisesRegex(AdbTransportError, 'device offline'):
                        manager._wait_for_root()
                self.assertEqual(adb.run.call_count, before_offline + 1)
                sleep.assert_not_called()

    def test_failed_mount_master_transport_probe_does_not_cache_unsupported_flags(self):
        adb = Mock(run=Mock(return_value=SimpleNamespace(returncode=1, stdout='', stderr='error: device offline')))
        manager = AndroidCertificateManager(adb, 'device')
        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
            manager.root_global('mount test')
        self.assertFalse(manager._mount_master_checked)
        self.assertEqual(adb.run.call_count, 1)
        adb.run.return_value = self.root
        manager.root_global('mount test')
        self.assertEqual(manager._mount_master_flag, '-M')
        self.assertIn('su -M -c', adb.run.call_args.args[0][-1])

    def test_transport_errors_from_subprocess_stderr_are_not_hidden_by_root_fallbacks(self):
        import subprocess
        error = subprocess.CalledProcessError(1, ['adb', 'shell', 'id'], stderr=b'error: device offline\n')
        adb = Mock(run=Mock(side_effect=error))
        manager = AndroidCertificateManager(adb, 'device')
        with self.assertRaisesRegex(AdbTransportError, 'device offline'):
            manager._wait_for_root()
        self.assertEqual(adb.run.call_count, 1)

    def test_unavailable_transport_states_are_not_root_permission_denial(self):
        for diagnostic in ('error: device unauthorized', "adb: device 'mumu15' not found",
                           'error: no devices/emulators found'):
            with self.subTest(diagnostic=diagnostic):
                adb = Mock(run=Mock(return_value=SimpleNamespace(returncode=1, stdout='', stderr=diagnostic)))
                manager = AndroidCertificateManager(adb, 'device')
                with self.assertRaises(AdbTransportError):
                    manager._wait_for_root()
                self.assertEqual(adb.run.call_count, 1)

    def test_normal_shell_success_is_not_root_or_mount_master_support(self):
        adb = SimpleNamespace(run=Mock(return_value=self.shell))
        manager = AndroidCertificateManager(adb, 'ungranted-shell')
        with patch('labyrinth_certificate.time.sleep'):
            result = manager._wait_for_root()
        self.assertFalse(manager._root_result_is_uid0(result))
        self.assertIsNone(manager._detect_mount_master())
        self.assertFalse(manager._adb_shell_is_root)

    def test_uid_check_requires_an_actual_root_uid_field_and_success(self):
        for output in ('euid=0(root)', 'uid=01', 'otheruid=0(root)', 'uid=2000(shell)'):
            with self.subTest(output=output):
                self.assertFalse(AndroidCertificateManager._root_result_is_uid0(
                    SimpleNamespace(returncode=0, stdout=output)))
        self.assertTrue(AndroidCertificateManager._root_result_is_uid0(
            SimpleNamespace(returncode=0, stdout=b'uid=0(root) gid=0(root)\r\n')))
        self.assertFalse(AndroidCertificateManager._root_result_is_uid0(
            SimpleNamespace(returncode=1, stdout='uid=0(root)')))


if __name__ == "__main__":
    unittest.main()
