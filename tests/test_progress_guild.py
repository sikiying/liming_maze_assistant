"""The opening guild follows API progress for its own labyrinth run."""
import unittest

from labyrinth_progress import LabyrinthProgressStore


NODES = [
    {'block_id': 10101, 'area': 1, 'column': 1, 'row': 1},
    {'block_id': 10201, 'area': 1, 'column': 2, 'row': 1},
]


def resume(enter_id=42, **fields):
    return {'request': {'enter_id': enter_id}, 'response': {
        'data': dict(block_id=10101, map_list=NODES, **fields)}}


class ProgressGuildTests(unittest.TestCase):
    def test_response_guild_is_published_and_round_trips(self):
        payload = resume(guild_id=3)
        payload['request']['guild_id'] = 5
        snapshot = LabyrinthProgressStore().ingest(payload, observed_at=100)
        self.assertEqual(snapshot.guild_id, 3)
        public = snapshot.to_public_dict()
        self.assertEqual(public['guildId'], 3)
        self.assertEqual(LabyrinthProgressStore().ingest(public).guild_id, 3)

    def test_request_guild_does_not_supply_authoritative_guild(self):
        payload = resume()
        payload['request']['guild_id'] = 5
        self.assertIsNone(LabyrinthProgressStore().ingest(payload).guild_id)

    def test_move_and_status_update_retain_same_run_guild(self):
        store = LabyrinthProgressStore()
        store.ingest(resume(guild_id=3))
        moved = store.ingest({'request': {'enter_id': 42, 'block_id': 10201},
                              'response': {'data': {'status': {'type': 4}}}})
        self.assertEqual(moved.guild_id, 3)
        self.assertEqual(store.update_status({'data': {'status': {'type': 0}}}).guild_id, 3)

    def test_new_run_cannot_inherit_previous_guild(self):
        store = LabyrinthProgressStore()
        store.ingest(resume(guild_id=3))
        self.assertIsNone(store.ingest(resume(43)).guild_id)
        self.assertEqual(store.ingest(resume(43, guild_id=5)).guild_id, 5)

    def test_nonpositive_and_missing_guild_are_optional(self):
        for fields in ({}, {'guild_id': 0}, {'guild_id': -1}, {'guild_id': None},
                       {'guild_id': True}, {'guild_id': 'invalid'}):
            with self.subTest(fields=fields):
                self.assertIsNone(LabyrinthProgressStore().ingest(resume(**fields)).guild_id)


if __name__ == '__main__':
    unittest.main()
