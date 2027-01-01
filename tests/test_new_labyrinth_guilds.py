"""New CN guilds must reach the real request and initial selection flows."""
import copy
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from config_data_sync import validate_dataset
from guild_initial_roles import ensure_guild_initial_profiles, guild_initial_roles
from labyrinth_api_test import role_selection_rule
from liming_maze_assistant import DecisionEngine
from native_game_session import NativeGameError
from native_opening import NativeOpeningClient, OpeningConfig
from test_native_opening import full_map


NEW_GUILDS = (
    (6, 13000004, '慈乐之音', 13),
    (7, 13000007, '恶魔伪王国军', 17),
    (8, 13000011, '伊丽莎白牧场', 11),
    (9, 13000012, '墨丘利财团', 14),
    (10, 13000013, '暮光流星群', 17),
)


class NewGuildTests(unittest.TestCase):
    def test_new_guild_settings_send_exact_selected_id_once(self):
        for guild, _ticket, _name, _count in NEW_GUILDS:
            with self.subTest(guild=guild):
                config = OpeningConfig.from_settings(dict(guild_id=str(guild), difficulty='5', max_count='1',
                    second_block_type='任意', third_block_type='任意'))
                session = SimpleNamespace(request=Mock(side_effect=[{}, {'enter_id': 42, 'map_list': full_map()}]),
                    reconnect=Mock(), release_to_game=Mock(), viewer_id=123, logged_in=True,
                    _sdk_session=('fixture-uid', 'fixture-key'))
                result = NativeOpeningClient(session, 'fixture').reroll(config)
                self.assertEqual(result['enter_id'], 42)
                calls = [(c.args[0], c.args[1]) for c in session.request.call_args_list if c.args[0] == 'labyrinth/enter']
                self.assertEqual(calls, [('labyrinth/enter', {'guild_id': guild, 'difficulty': 5})])
                self.assertFalse(any(c.args[0] == 'labyrinth/retire' for c in session.request.call_args_list))
                session.release_to_game.assert_called_once()
        for invalid in (0, -1, 11):
            with self.subTest(invalid=invalid), self.assertRaises(NativeGameError):
                OpeningConfig.from_settings(dict(guild_id=str(invalid), difficulty='5', max_count='1'))

    def test_new_initial_tickets_choose_three_from_actual_guild_despite_old_target(self):
        frame = np.zeros((469, 833, 3), dtype=np.uint8)
        for guild, ticket, name, count in NEW_GUILDS:
            with self.subTest(guild=guild):
                roles = guild_initial_roles(guild)
                self.assertEqual(len(roles), count)
                engine = object.__new__(DecisionEngine)
                engine.cfg = SimpleNamespace(data={'roles': [], 'monitor': {}, 'autopcr': {'guild_id': '1'}})
                ensure_guild_initial_profiles(engine.cfg.data)
                engine.detect_autopcr_error_dialog = Mock(return_value=(False, ''))
                engine._choice_controls_visible = Mock(return_value=True)
                engine._initial_role_select_dual_anchor = Mock(side_effect=AssertionError('API must decide'))
                engine.current_api_progress_context = {'guildId': 1, 'observedAt': time.time()}
                engine.current_api_choice_selection = dict(active=True, observedAt=time.time(),
                    selectionKind='role_selection', itemId=ticket,
                    candidateUnits=[{'unitId': role['db_unit_id']} for role in roles])
                self.assertEqual(role_selection_rule({'itemId': ticket}), ('grid', 3))
                self.assertEqual(engine.detect_state(frame)[0], 'initial_role_select')
                profile = engine.active_guild_initial_profile()
                self.assertEqual((profile['guild_id'], profile['name']), (guild, name))
                root = Path(__file__).resolve().parents[1]
                for role in roles:
                    self.assertTrue(any((root / path).is_file() for path in role['templates'].values() if path), role['name'])

    def test_old_presets_survive_expansion_and_new_presets_validate_for_cloud(self):
        data = {}
        profiles = ensure_guild_initial_profiles(data)
        for guild in (1, 3, 5, 6, 10):
            profiles[guild - 1]['roles'] = [r['name'] for r in guild_initial_roles(guild)[-3:]]
            profiles[guild - 1]['enabled'] = guild != 10
        expected = copy.deepcopy(profiles)
        data['guild_initial_profiles'] = profiles[:5]
        expanded = ensure_guild_initial_profiles(data)
        self.assertEqual(expanded[:5], expected[:5])
        self.assertEqual(len(expanded), 10)
        data['guild_initial_profiles'] = expected
        self.assertEqual(ensure_guild_initial_profiles(data), expected)
        validate_dataset('guilds', expected)
        for invalid in (11, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_dataset('guilds', [dict(expected[-1], guild_id=invalid)])


if __name__ == '__main__':
    unittest.main()
