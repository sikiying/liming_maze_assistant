import base64
import unittest

from Crypto.Cipher import AES
import msgpack

from labyrinth_protocol import decode_pcr_api_body


class PcrRequestPacketTests(unittest.TestCase):
    def test_binary_request_with_nonhex_key_and_base64_response(self):
        payload = {"enter_id": 42, "block_id": 10305, "viewer_id": 7}
        key = b"ABCDEFGHIJKLMNOPQRSTUVWXabcdefgh"
        packed = msgpack.packb(payload, use_bin_type=True)
        padding = 16 - len(packed) % 16
        ciphertext = AES.new(key, AES.MODE_CBC, b"7Fk9Lm3Np8Qr4Sv2").encrypt(
            packed + bytes([padding]) * padding
        )
        packet = ciphertext + key
        self.assertEqual(decode_pcr_api_body(packet), payload)
        self.assertEqual(decode_pcr_api_body(base64.b64encode(packet)), payload)
        encoded = base64.b64encode(packet)
        for count in range(1, 17):
            with self.subTest(newlines=count):
                wrapped = encoded[:12] + b"\n" * count + encoded[12:]
                self.assertEqual(decode_pcr_api_body(wrapped), payload)
        exported = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n" + encoded
        self.assertEqual(decode_pcr_api_body(exported), payload)


if __name__ == "__main__":
    unittest.main()
