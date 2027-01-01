"""Offline regressions for APK metadata reads. No real ADB or account requests."""
import datetime
import hashlib
import io
import shlex
import struct
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from cryptography.x509.oid import NameOID

from native_apk_metadata import _RemoteApk
from native_game_session import NativeGameError, device_profile
from native_opening_page import NativeOpeningPage
from game_servers import game_server, resolve_login_method


APK_PATH = "/data/app/~~test=/com.bilibili.priconne-test==/base.apk"


def make_apk(certificate, *, name="META-INF/CERT.RSA", compression=zipfile.ZIP_DEFLATED,
             padding=0, comment=b"", zip64=False):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("assets/payload", b"x" * padding, compress_type=zipfile.ZIP_STORED)
        archive.writestr("AndroidManifest.xml", b"fixture", compress_type=zipfile.ZIP_STORED)
        info = zipfile.ZipInfo(name)
        info.compress_type = compression
        with archive.open(info, "w", force_zip64=zip64) as target:
            target.write(certificate)
        archive.comment = comment
    return stream.getvalue()


class ApkAdb:
    """Interpret only the supported public, read-only metadata commands."""
    def __init__(self, apk, path=APK_PATH):
        self.apk, self.path = apk, path
        self.commands = []
        self.ranges = []
        self.fail = ""
        self.short = False
        self.on_command = None

    def run(self, args, timeout, binary):
        assert args[:2] == ["-s", "fixture-device"]
        wrapper = shlex.split(args[-1])
        assert wrapper[:2] == ["sh", "-c"]
        command = shlex.split(wrapper[2])
        self.commands.append((command, args[2], timeout))
        if self.on_command:
            self.on_command(command)
        if command[0] == self.fail or command[0] == "unzip":
            raise subprocess.TimeoutExpired(command, timeout)
        if command[:2] == ["dumpsys", "package"]:
            output = "versionName=11.7.2\nversionCode=352\n"
        elif command[:2] == ["pm", "path"]:
            output = "package:" + self.path + "\npackage:/data/app/test/split_config.apk\n"
        elif command[:3] == ["stat", "-c", "%s"]:
            assert command[3] == self.path
            output = str(len(self.apk)) + "\n"
        elif command[0] == "dd":
            assert binary and args[2] == "exec-out"
            assert command[-1] == "2>/dev/null", "dd stderr must not corrupt the APK bytes"
            fields = dict(part.split("=", 1) for part in command[1:-1])
            assert fields["if"] == self.path
            block = int(fields["bs"])
            start, count = int(fields["skip"]) * block, int(fields["count"]) * block
            self.ranges.append((start, count))
            output = self.apk[start:start + count]
            if self.short:
                output = output[:-1]
        elif command[0] == "getprop":
            output = "brand\nmodel\n12\nx86_64\nfixture-android-id\n"
        else:
            raise AssertionError(command)
        return SimpleNamespace(returncode=0, stdout=output, stderr=b"" if binary else "")


class DeviceProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Offline APK fixture")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
        cls.certificate = (pkcs7.PKCS7SignatureBuilder().set_data(b"fixture")
                           .add_signer(cert, key, hashes.SHA256()).sign(
                               Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature]))
        cls.expected_digest = hashlib.md5(cert.public_bytes(Encoding.DER)).hexdigest()

    def test_official_profile_survives_unzip_timeout_and_preserves_certificate_digest(self):
        # This fake always times out on old unzip commands; reading by position works.
        adb = ApkAdb(make_apk(self.certificate, padding=24 * 1024 * 1024))
        progress = []
        profile = device_profile(adb, "fixture-device", progress=progress.append)
        self.assertEqual(profile["apk_sign"], self.expected_digest)
        self.assertEqual(profile["version"], "11.7.2")
        self.assertEqual(profile["version_code"], "352")
        self.assertEqual(profile["android_id"], "fixture-android-id")
        self.assertTrue(all(timeout == 15 for _, _, timeout in adb.commands))
        self.assertNotIn("unzip", [command[0] for command, _, _ in adb.commands])
        self.assertLess(sum(count for _, count in adb.ranges), 128 * 1024)
        self.assertTrue(all(start > 20 * 1024 * 1024 for start, _ in adb.ranges))
        self.assertTrue(any("公开签名读取完成" in item for item in progress))
        self.assertNotIn(self.expected_digest, "\n".join(progress))

    def test_zip_variants_and_binary_newlines_preserve_signature(self):
        for name, compression, comment, zip64 in (
            ("META-INF/CERT.RSA", zipfile.ZIP_STORED, b"", False),
            ("META-INF/signature.EC", zipfile.ZIP_DEFLATED, b"comment\r\n" * 7000, False),
            ("meta-inf/SIGN.DSA", zipfile.ZIP_DEFLATED, b"", True),
        ):
            with self.subTest(name=name, zip64=zip64):
                adb = ApkAdb(make_apk(self.certificate, name=name, compression=compression,
                                      comment=comment, zip64=zip64))
                self.assertEqual(device_profile(adb, "fixture-device")["apk_sign"], self.expected_digest)

    def test_installed_path_is_shell_quoted(self):
        adb = ApkAdb(make_apk(self.certificate), path="/data/app/a'b $(not-a-command)/base.apk")
        self.assertEqual(device_profile(adb, "fixture-device")["apk_sign"], self.expected_digest)

    def test_timeouts_report_exact_stage_without_replaying_or_login(self):
        for command, stage in (("dumpsys", "读取游戏版本"), ("pm", "读取 APK 位置"),
                               ("stat", "读取 APK 文件长度"), ("dd", "读取 APK 签名片段"),
                               ("getprop", "读取模拟器设备信息")):
            with self.subTest(command=command):
                adb = ApkAdb(make_apk(self.certificate))
                adb.fail = command
                with self.assertRaisesRegex(NativeGameError, stage + "超时") as error:
                    device_profile(adb, "fixture-device")
                self.assertIn("尚未登录游戏或提交刷开局", str(error.exception))
                self.assertEqual(sum(c[0][0] == command for c in adb.commands), 1)

    def test_short_read_and_invalid_certificate_are_rejected(self):
        adb = ApkAdb(make_apk(self.certificate))
        adb.short = True
        with self.assertRaisesRegex(NativeGameError, "片段读取不完整"):
            device_profile(adb, "fixture-device")
        for apk in (b"bad zip" * 100, make_apk(b"bad certificate"),
                    make_apk(b"no signature", name="assets/other.file")):
            with self.subTest(size=len(apk)):
                with self.assertRaises(NativeGameError):
                    device_profile(ApkAdb(apk), "fixture-device")

    def test_corrupt_certificate_crc_is_rejected(self):
        apk = bytearray(make_apk(self.certificate, compression=zipfile.ZIP_STORED))
        index = apk.index(self.certificate)
        apk[index] ^= 1
        with self.assertRaisesRegex(NativeGameError, "无法解析"):
            device_profile(ApkAdb(bytes(apk)), "fixture-device")

    def test_oversized_directory_and_certificate_are_rejected_before_transfer(self):
        apk = bytearray(make_apk(self.certificate))
        end = apk.rindex(b"PK\x05\x06")
        struct.pack_into("<I", apk, end + 12, _RemoteApk.MAX_READ + 1)
        # Keep the claimed directory within a synthetic large APK.
        padding = b"x" * (_RemoteApk.MAX_READ + 4096)
        adb = ApkAdb(padding + bytes(apk))
        with self.assertRaisesRegex(NativeGameError, "超过读取上限"):
            device_profile(adb, "fixture-device")
        self.assertLess(sum(count for _, count in adb.ranges), 128 * 1024)
        adb = ApkAdb(make_apk(b"x" * (1024 * 1024 + 1)))
        with self.assertRaisesRegex(NativeGameError, "公开签名文件超过读取上限"):
            device_profile(adb, "fixture-device")

    def test_cancellation_before_and_during_read_stops_commands(self):
        stop = threading.Event()
        stop.set()
        adb = ApkAdb(make_apk(self.certificate))
        with self.assertRaisesRegex(NativeGameError, "已停止"):
            device_profile(adb, "fixture-device", stop_event=stop)
        self.assertEqual(adb.commands, [])
        stop.clear()
        adb.on_command = lambda command: stop.set() if command[0] == "dd" else None
        with self.assertRaisesRegex(NativeGameError, "已停止"):
            device_profile(adb, "fixture-device", stop_event=stop)
        self.assertEqual(adb.commands[-1][0][0], "dd")

    def test_device_disconnection_reports_stage_and_does_not_restart_adb(self):
        adb = SimpleNamespace(run=Mock(return_value=SimpleNamespace(
            returncode=1, stdout="", stderr="error: device offline\n")))
        with self.assertRaisesRegex(NativeGameError, "读取游戏版本失败：error: device offline"):
            device_profile(adb, "fixture-device")
        adb.run.assert_called_once()

    def test_login_failure_before_profile_completion_creates_no_session(self):
        adb = ApkAdb(make_apk(self.certificate))
        adb.fail = "dd"
        queued = []
        page = SimpleNamespace(_busy=False, can_login=lambda: True, selected_server=game_server("cn-bilibili"),
            selected_login_method=resolve_login_method('cn-bilibili', None),
            auto_login_var=SimpleNamespace(get=lambda: False),
            ticket_store=SimpleNamespace(save=Mock()), _operation_error=Mock(side_effect=AssertionError),
            username_var=SimpleNamespace(get=lambda: "fake-user"),
            game_password_var=SimpleNamespace(get=lambda: "fake-password"),
            alias_var=SimpleNamespace(get=lambda: "fixture"),
            device_provider=lambda: (adb, "fixture-device"), _login_fields_changed=Mock(),
            _login_cancel=threading.Event(), _write_log=Mock(),
            after=lambda *args: queued.append(args),
            _worker=lambda work, done, **kwargs: work())
        with patch("native_opening_page.load_credentials", return_value={}), \
             patch("native_opening_page.NativeGameSession") as session, \
             patch("native_opening_page.save_credentials") as save:
            with self.assertRaisesRegex(NativeGameError, "读取 APK 签名片段超时"):
                NativeOpeningPage.login(page)
        session.assert_not_called()
        save.assert_not_called()
        page._write_log.assert_not_called()  # Worker posts logs to the Tk thread.
        self.assertTrue(queued)
        self.assertTrue(all(call[0] == 0 and call[1] == page._write_log for call in queued))


if __name__ == "__main__":
    unittest.main()
