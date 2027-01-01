import base64
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from Crypto.Cipher import AES
import msgpack

from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_handoff import begin_handoff, confirm_handoff
from labyrinth_progress import LabyrinthProgressProvider


def packet(payload, *, binary=False):
    key = b"ABCDEFGHIJKLMNOPQRSTUVWXabcdefgh"
    packed = msgpack.packb(payload, use_bin_type=True)
    padding = 16 - len(packed) % 16
    data = AES.new(key, AES.MODE_CBC, b"7Fk9Lm3Np8Qr4Sv2").encrypt(
        packed + bytes([padding]) * padding
    ) + key
    return data if binary else base64.b64encode(data)


def flow(endpoint, request, response):
    return SimpleNamespace(
        request=SimpleNamespace(pretty_host="game.example", path=endpoint,
                                content=packet(request, binary=True)),
        response=SimpleNamespace(status_code=200, content=packet(response)),
    )


class BinaryProxyRequestTests(unittest.TestCase):
    def test_resume_and_move_update_map_and_position(self):
        with tempfile.TemporaryDirectory() as directory:
            progress = Path(directory) / "progress.json"
            addon = LabyrinthMitmAddon(progress_path=progress)
            nodes = [{"block_id": 100 + area, "area": area, "column": 1, "row": 1,
                      "block_type": 1, "quest_id": 9000 + area}
                     for area in range(1, 6)]
            nodes.insert(1, {"block_id": 111, "area": 1, "column": 2, "row": 1,
                             "block_type": 1, "quest_id": 9011})
            nodes[0]["next_block_id_list"] = [111]
            route = "\n".join(f"区域{i}：1合流【起点】-2中【普通怪物】" for i in range(1, 6))
            begin_handoff(progress, route, expected_enter_id=42)
            addon.response(flow("/labyrinth/resume", {"enter_id": 42},
                                {"data": {"block_id": 101, "guild_id": 3, "map_list": nodes}, "result_code": 1}))
            initial = json.loads(progress.with_name("labyrinth_initial_map.json").read_text(encoding="utf-8"))
            self.assertEqual(initial["enterId"], 42)
            provider = LabyrinthProgressProvider(file_path=progress)
            snapshot = provider.read()
            self.assertEqual(snapshot.guild_id, 3)
            self.assertEqual(snapshot.map_nodes[0].next_block_id_list, (111,))
            self.assertTrue(confirm_handoff(progress, route, snapshot)[0])
            addon.response(flow("/labyrinth/move", {"enter_id": 42, "block_id": 111},
                                {"data": {"status": {"type": 5, "quest_id": 9011}}, "result_code": 1}))
            current = json.loads(progress.read_text(encoding="utf-8"))
            self.assertEqual(current["currentBlockId"], 111)
            self.assertEqual(current["enterId"], 42)
            self.assertEqual(current["guildId"], 3)
            self.assertEqual(current["currentQuestId"], 9011)
            # Metadata must survive proxy publication and desktop reloading,
            # including after a move that does not contain a complete map.
            moved = provider.read()
            self.assertEqual(moved.guild_id, 3)
            self.assertTrue(confirm_handoff(progress, route, moved)[0])


if __name__ == "__main__":
    unittest.main()
