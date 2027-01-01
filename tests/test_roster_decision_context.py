"""Publish actual same-run relics and difficulty for Lanly team decisions."""
import json
from pathlib import Path
import tempfile
import unittest

from labyrinth_mitm_addon import LabyrinthMitmAddon
from labyrinth_roster import LabyrinthRosterStore, roster_path
from tests.test_labyrinth_proxy_binary import flow


def choice(number, relic, kind=26, count=1):
    return dict(choice_num=number, reward_type=kind, reward_id=relic, reward_count=count)


def goods(number, relic, kind=26):
    return dict(lineup_id=number, reward_type=kind, reward_id=relic,
                reward_count=1, is_sold=0, availability=1, price=100)


class RosterDecisionContextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'progress.json'
        self.store = LabyrinthRosterStore(self.path)

    def resume(self, **values):
        data = dict(enter_id=42, difficulty=5, alpha_rupee=2000,
                    unit_list=[dict(unit_id=100101, unit_type=1)],
                    relic_list=[dict(relic_id=11003)])
        data.update(values)
        return self.store.observe('/labyrinth/resume', {'data': data})

    def observe(self, endpoint, data, request=None):
        return self.store.observe('/labyrinth/' + endpoint, {'data': data}, request)['decisionContext']

    def test_snapshot_contains_only_actual_metadata_and_preserves_duplicate_relics(self):
        state = self.resume(relic_list=[dict(relic_id=11003), dict(relic_id=11003), dict(relic_id=50003)],
                            sid='PRIVATE', viewer_id=123, status={'choices': [choice(1, 99999)]})
        self.assertEqual(state['decisionContext'], dict(
            difficulty=5, gold=2000, goldObserved=True,
            ownedRelicIds=[11003, 11003, 50003], relicsComplete=True))
        published = roster_path(self.path).read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE', published)
        self.assertNotIn('viewer_id', published)
        self.assertNotIn('99999', published)

    def test_difficulty_from_enter_request_survives_same_run_updates(self):
        context = self.observe('enter', {'unit_list': [], 'relic_list': []},
                               {'difficulty': 5, 'enter_id': 42})
        self.assertEqual(context['difficulty'], 5)
        context = self.observe('update_deck', {}, {'deck_number': 131, 'unit_id_list': []})
        self.assertEqual(context['difficulty'], 5)
        self.assertTrue(context['relicsComplete'])

    def test_only_selected_previous_relic_is_added_before_next_panel_is_remembered(self):
        self.resume()
        self.observe('battle_finish', {'status': {'choices': [choice(1, 12001), choice(2, 12002)]}})
        context = self.observe('choice_reward', {'status': {'choices': [choice(1, 13001), choice(2, 13002)]}},
                               {'choice_num': 2})
        self.assertEqual(context['ownedRelicIds'], [11003, 12002])
        self.assertTrue(context['relicsComplete'])
        context = self.observe('choice_reward', {}, {'choice_num': 1})
        self.assertEqual(context['ownedRelicIds'], [11003, 12002, 13001])
        # An attribute choice changes no relics, including when its ID happens
        # to look like a relic identifier.
        self.observe('move', {'status': {'choices': [choice(1, 11003, kind=25)]}})
        context = self.observe('choice_reward', {}, {'choice_num': 1})
        self.assertEqual(context['ownedRelicIds'], [11003, 12002, 13001])
        self.assertTrue(context['relicsComplete'])

    def test_shop_candidates_are_not_owned_and_multi_purchase_uses_stable_ids(self):
        self.resume()
        context = self.observe('move', {'status': {'type': 7, 'shop_lineup_list': [
            goods(9, 12001), goods(2, 12002), goods(7, 31002000, kind=25)]}})
        self.assertEqual(context['ownedRelicIds'], [11003])
        context = self.observe('shop_buy', {'after_currency_num': 1700}, {'lineup_ids': [2, 7]})
        self.assertEqual(context['ownedRelicIds'], [11003, 12002])
        self.assertTrue(context['relicsComplete'])
        self.assertEqual(context['gold'], 1700)
        self.assertTrue(context['goldObserved'])

    def test_actual_purchase_reward_and_explicit_inventory_do_not_double_count(self):
        self.resume()
        context = self.observe('shop_buy', {'purchase_list': [dict(type=26, id=12001, count=2)]})
        self.assertEqual(context['ownedRelicIds'], [11003, 12001, 12001])
        context = self.observe('shop_buy', {'relic_list': [dict(relic_id=50003)],
                                          'purchase_list': [dict(type=26, id=50003, count=1)]})
        self.assertEqual(context['ownedRelicIds'], [50003])
        self.assertTrue(context['relicsComplete'])

    def test_unknown_acquisition_revokes_completeness_and_only_full_inventory_restores(self):
        self.resume()
        context = self.observe('choice_reward', {}, {'choice_num': 1})
        self.assertFalse(context['relicsComplete'])
        context = self.observe('summon_unit', {'relic_info_list': [dict(relic_id=12001)]})
        self.assertEqual(context['ownedRelicIds'], [11003, 12001])
        self.assertFalse(context['relicsComplete'])
        self.resume(relic_list=[])
        context = self.observe('shop_buy', {}, {'lineup_id': 999})
        self.assertFalse(context['relicsComplete'])
        context = self.resume()['decisionContext']
        self.assertTrue(context['relicsComplete'])
        context = self.observe('event_effect', {})
        self.assertFalse(context['relicsComplete'])

    def test_known_event_rewards_and_explicit_additions_update_actual_inventory(self):
        self.resume()
        context = self.observe('event_effect', {'reward_list': [dict(type=26, id=12001, count=1)]})
        self.assertTrue(context['relicsComplete'])
        self.assertEqual(context['ownedRelicIds'], [11003, 12001])
        context = self.observe('event_effect', {'relic_info_list': [dict(relic_id=13001)]})
        self.assertTrue(context['relicsComplete'])
        self.assertEqual(context['ownedRelicIds'], [11003, 12001, 13001])

    def test_choice_reward_uses_explicit_awards_once_without_needing_cached_candidates(self):
        for field in ('reward_list', 'rewards', 'relic_info_list'):
            with self.subTest(field=field):
                self.resume()
                rows = ([dict(relic_id=12001, count=2)] if field == 'relic_info_list'
                        else [dict(type=26, id=12001, count=2), dict(type=25, id=31002000, count=1)])
                context = self.observe('choice_reward', {field: rows})
                self.assertTrue(context['relicsComplete'])
                self.assertEqual(context['ownedRelicIds'], [11003, 12001, 12001])
        self.resume(status={'choices': [choice(1, 12001), choice(2, 12002)]})
        context = self.observe('choice_reward', {
            'reward_list': [dict(type=26, id=12001, count=1)],
            'status': {'choices': [choice(1, 13001)]}}, {'choice_num': 1})
        self.assertEqual(context['ownedRelicIds'], [11003, 12001])
        self.assertTrue(context['relicsComplete'])
        # The awarded list and inventory/addition lists describe the same
        # acquisition. Their precedence must never add it twice.
        context = self.observe('choice_reward', {
            'relic_info_list': [dict(relic_id=13001)],
            'reward_list': [dict(type=26, id=13001, count=1)]}, {'choice_num': 1})
        self.assertEqual(context['ownedRelicIds'], [11003, 12001, 13001])
        context = self.observe('choice_reward', {
            'relic_list': [dict(relic_id=50003)],
            'reward_list': [dict(type=26, id=50003, count=1)]})
        self.assertEqual(context['ownedRelicIds'], [50003])

    def test_malformed_explicit_choice_reward_never_guesses_from_cached_options(self):
        for rewards in (None, {}, [dict(type=26, id='bad', count=1)]):
            with self.subTest(rewards=rewards):
                self.resume(status={'choices': [choice(1, 12001)]})
                context = self.observe('choice_reward', {'reward_list': rewards}, {'choice_num': 1})
                self.assertFalse(context['relicsComplete'])
                self.assertEqual(context['ownedRelicIds'], [11003])

    def test_known_gold_ticket_and_confirmed_battle_events_preserve_relics(self):
        for choice_id in (11011, 11072, 11073, 11082, 11103, 11111, 11122, 23152, 33161):
            with self.subTest(choice_id=choice_id):
                self.resume()
                context = self.observe('event_effect', {}, {'choice_id': choice_id})
                self.assertTrue(context['relicsComplete'])
                self.assertEqual(context['ownedRelicIds'], [11003])
        self.resume()
        context = self.observe('event_effect', {'status': {'type': 5, 'quest_id': 770120101}},
                               {'event_id': 1105, 'choice_id': 11052})
        self.assertTrue(context['relicsComplete'])
        for request, response in (({'choice_id': 11052}, {}),
                                  ({'choice_id': 11052}, {'status': {'type': 5}}),
                                  ({'event_id': 9999, 'choice_id': 11073}, {}),
                                  ({'choice_id': 11112}, {}), ({'choice_id': 13141}, {})):
            self.resume()
            self.assertFalse(self.observe('event_effect', response, request)['relicsComplete'])

    def test_same_run_observed_arena_preserves_relics_when_effect_request_is_unreadable(self):
        for status_type in (5, 6):
            with self.subTest(status_type=status_type):
                self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
                context = self.observe('event_effect', {'status': {
                    'type': status_type, 'quest_id': 770120101}})
                self.assertTrue(context['relicsComplete'])
                self.assertEqual(context['ownedRelicIds'], [11003])

    def test_arena_context_from_move_survives_deck_update_and_same_battle_response_repeat(self):
        self.resume(block_id=20101)
        self.observe('move', {'status': {'type': 4, 'event_id': 1113}}, {'block_id': 20302})
        self.observe('update_deck', {}, {'deck_number': 131, 'unit_id_list': [100101]})
        battle = {'status': {'type': 5, 'quest_id': 770120101}}
        for _ in range(2):
            self.assertTrue(self.observe('event_effect', battle)['relicsComplete'])
        self.assertEqual(self.store._publish('test')['decisionContext']['ownedRelicIds'], [11003])
        self.resume(block_id=20302)
        self.assertTrue(self.observe('event_effect', battle, {'choice_id': 11132})['relicsComplete'])
        self.assertTrue(self.observe('event_effect', battle)['relicsComplete'])

    def test_arena_observation_requires_actual_battle_status_and_a_positive_quest(self):
        for status in ({}, {'type': 5}, {'type': 5, 'quest_id': 0},
                       {'type': 4, 'quest_id': 770120101}, {'type': 5, 'quest_id': 'invalid'}):
            with self.subTest(status=status):
                self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
                self.assertFalse(self.observe('event_effect', {'status': status})['relicsComplete'])

    def test_observed_arena_never_overrides_conflicting_or_malformed_request(self):
        requests = ({'event_id': 1105}, {'choice_id': 11052},
                    {'event_id': 1113, 'choice_id': 11052},
                    {'choice_id': 'broken'}, {'event_id': 'broken'},
                    {'choice_id': 11132, 'block_id': 20401})
        for request in requests:
            with self.subTest(request=request):
                self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
                context = self.observe('event_effect', {'status': {'type': 5, 'quest_id': 770120101}}, request)
                self.assertFalse(context['relicsComplete'])

    def test_arena_context_is_consumed_and_cannot_survive_other_nodes_or_new_run(self):
        transitions = (
            ('move', {'status': {'type': 4, 'event_id': 1111}}, {'block_id': 20401}),
            ('move', {'status': {'type': 0}}, {'block_id': 20401}),
            ('battle_start', {}, {}),
            ('battle_finish', {}, {}),
            ('choice_reward', {'relic_info_list': []}, {}),
        )
        for endpoint, data, request in transitions:
            with self.subTest(endpoint=endpoint, data=data):
                self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
                self.observe(endpoint, data, request)
                context = self.observe('event_effect', {'status': {'type': 5, 'quest_id': 770120101}})
                self.assertFalse(context['relicsComplete'])
        self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
        self.observe('event_effect', {'status': {'type': 5, 'quest_id': 770120101}})
        # An identical repeat is harmless, but a different quest cannot reuse
        # the consumed event observation.
        self.assertFalse(self.observe('event_effect', {
            'status': {'type': 5, 'quest_id': 770120102}})['relicsComplete'])
        self.resume(block_id=20302, status={'type': 4, 'event_id': 1113})
        self.store.observe('/labyrinth/resume', {'data': {
            'enter_id': 43, 'block_id': 10101, 'unit_list': [], 'relic_list': []}})
        self.assertFalse(self.observe('event_effect', {
            'status': {'type': 5, 'quest_id': 770120101}})['relicsComplete'])

    def test_unknown_event_is_not_reclassified_as_arena_and_prior_invalid_inventory_stays_invalid(self):
        for event_id in (1111, 1314, 9999):
            with self.subTest(event_id=event_id):
                self.resume(block_id=20302, status={'type': 4, 'event_id': event_id})
                self.assertFalse(self.observe('event_effect', {
                    'status': {'type': 5, 'quest_id': 770120101}})['relicsComplete'])
        self.resume(block_id=20302)
        self.observe('event_effect', {}, {'choice_id': 13141})
        self.observe('move', {'status': {'type': 4, 'event_id': 1113}}, {'block_id': 20401})
        self.assertFalse(self.observe('event_effect', {
            'status': {'type': 5, 'quest_id': 770120101}})['relicsComplete'])

    def test_relic_invalid_source_survives_updates_until_full_inventory_restores_it(self):
        initial = self.store._publish('test')
        self.assertTrue(initial['relicsInvalidReason'])
        full = self.resume()
        self.assertEqual((full['relicsInvalidReason'], full['relicsInvalidEndpoint']), ('', ''))
        self.observe('event_effect', {}, {'choice_id': 13141})
        failed = self.store._publish('test')
        self.assertEqual(failed['relicsInvalidEndpoint'], '/labyrinth/event_effect')
        self.assertTrue(failed['relicsInvalidReason'])
        self.observe('update_deck', {}, {'deck_number': 131, 'unit_id_list': [100101]})
        self.assertEqual(self.store._publish('test')['relicsInvalidReason'], failed['relicsInvalidReason'])
        restored = self.resume(relic_list=[])
        self.assertTrue(restored['decisionContext']['relicsComplete'])
        self.assertEqual((restored['relicsInvalidReason'], restored['relicsInvalidEndpoint']), ('', ''))

    def test_proxy_keeps_confirmed_arena_inventory_when_actual_effect_request_cannot_decode(self):
        addon = LabyrinthMitmAddon(progress_path=self.path)
        self.addCleanup(addon.done)
        addon.response(flow('/labyrinth/resume', {'enter_id': 42}, {'data': {
            'enter_id': 42, 'block_id': 20302, 'difficulty': 5,
            'unit_list': [dict(unit_id=100101, unit_type=1)],
            'relic_list': [dict(relic_id=11003)],
            'status': {'type': 4, 'event_id': 1113}}}))
        effect = flow('/labyrinth/event_effect', {}, {'data': {
            'status': {'type': 5, 'quest_id': 770120101}}})
        effect.request.content = b'unsupported request wrapper'
        addon.response(effect)
        published = json.loads(roster_path(self.path).read_text(encoding='utf-8'))
        self.assertTrue(published['complete'])
        self.assertTrue(published['decisionContext']['relicsComplete'])
        self.assertEqual(published['decisionContext']['ownedRelicIds'], [11003])
        self.assertEqual(published['relicsInvalidReason'], '')

    def test_new_run_and_resume_with_missing_inventory_never_reuse_old_state(self):
        self.resume(status={'choices': [choice(1, 12001)]})
        context = self.observe('enter', {'unit_list': []}, {'enter_id': 43, 'difficulty': 4})
        self.assertEqual(context['difficulty'], 4)
        self.assertEqual(context['gold'], 0)
        self.assertFalse(context['goldObserved'])
        self.assertEqual(context['ownedRelicIds'], [])
        self.assertFalse(context['relicsComplete'])
        self.observe('choice_reward', {}, {'choice_num': 1})
        state = json.loads(roster_path(self.path).read_text(encoding='utf-8'))
        self.assertEqual(state['decisionContext']['ownedRelicIds'], [])
        self.resume()
        context = self.observe('resume', {'enter_id': 42, 'unit_list': []})
        self.assertFalse(context['relicsComplete'])

    def test_proxy_decodes_actual_choice_and_ignores_failed_purchase(self):
        addon = LabyrinthMitmAddon(progress_path=self.path)
        self.addCleanup(addon.done)
        addon.response(flow('/labyrinth/resume', {'enter_id': 42, 'difficulty': 5}, {'data': {
            'unit_list': [], 'relic_list': [], 'status': {'choices': [choice(1, 12001)]}}}))
        addon.response(flow('/labyrinth/choice_reward', {'choice_num': 1}, {'data': {}}))
        state = json.loads(roster_path(self.path).read_text(encoding='utf-8'))
        self.assertEqual(state['decisionContext']['ownedRelicIds'], [12001])
        self.assertTrue(state['decisionContext']['relicsComplete'])
        addon.response(flow('/labyrinth/shop_buy', {'lineup_id': 1}, {'data': {
            'purchase_list': [dict(type=26, id=99999, count=1)]}, 'data_headers': {'result_code': 2}}))
        self.assertEqual(json.loads(roster_path(self.path).read_text(encoding='utf-8')), state)
        decoded = addon._decode_request_payload(b'enter_id=43&difficulty=5&choice_num=2&lineup_ids=%5B2%2C9%5D&sid=SECRET')
        self.assertEqual(decoded, {'enter_id': 43, 'difficulty': 5, 'choice_num': 2, 'lineup_ids': [2, 9]})
        aliases = addon._decode_request_payload(b'eventId=1113&choiceId=11132&sid=SECRET')
        self.assertEqual(aliases, {'eventId': 1113, 'choiceId': 11132})


if __name__ == '__main__':
    unittest.main()
