"""V4.46.41 offline reproductions of a moving floor entry and a sorted replacement party."""
import time
import unittest

import numpy as np

from liming_maze_assistant import App
from tests import test_route_speed_38 as route
from tests import test_verified_team_edit as edit


class FloorBackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        route.RouteBackRetryTests.setUpClass()
        cls.addClassCleanup(route.RouteBackRetryTests.doClassCleanups)

    def setUp(self):
        h = self.h = route.RouteBackRetryTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.reset()

    def reset(self):
        h = self.h
        h.reset()
        h.map = h.maps[2]
        # Both real captures are 1600x900. The shared harness otherwise
        # distinguishes the map and main menu only by their dimensions.
        h.app.engine.detect_route_map_by_retreat = lambda frame: (frame is not h.main, 'map')
        self.token = App._runtime_route_token(h.app, route.SERIAL)
        self.token['return_from'] = dict(selected=True, region=1, enter_id=13, pause_generation=0,
                                         move_started_at=time.time() - 2)
        h.app.engine.current_api_progress_context = dict(enterId=13, observedAt=time.time()-1,
            blockId=20101, area=2, column=1, row=1, maxAgeSeconds=30, statusType=0)
        self.shifted = h.map.copy()
        self.shifted[180:670] = np.roll(self.shifted[180:670], 68, axis=1)
        h.switch_at = 103.

    def run_map(self, variants):
        h = self.h

        def capture(serial):
            frame, backend = h.capture(serial)
            if frame is not h.main and not any(x == 525 for _, x, _ in h.taps):
                frame = variants(h.count).copy()
            return frame, backend

        h.app.capture.screenshot = capture
        App._runtime_recenter_map_for_position_check(h.app, route.SERIAL, _route_token=self.token)
        return [x for _, x, _ in h.taps]

    def test_new_floor_camera_settles_then_three_fresh_frames_before_one_retry(self):
        h = self.h
        sequence = self.run_map(lambda i: h.map if i < 7 else self.shifted)
        self.assertEqual(sequence, [31, 31, 525])
        # Shot 7 at +1.20s moves, shot 8 alone cannot prove it settled.
        self.assertGreaterEqual(h.taps[1][0] - h.taps[0][0], 1.49)
        self.assertLess(h.taps[1][0] - h.taps[0][0], 2.0)

    def test_ongoing_motion_header_or_arrow_change_cannot_rearm(self):
        h = self.h
        for reason in ('moving', 'header', 'arrow'):
            with self.subTest(reason=reason):
                self.reset()
                if reason == 'header':
                    self.shifted[:100, 450:1080] = 0
                elif reason == 'arrow':
                    self.shifted[:100, :100] = 0
                self.assertEqual(self.run_map(lambda i: h.map if i == 1 or
                    (reason == 'moving' and i % 2) else self.shifted), [31, 525])

    def test_nontransition_old_session_or_stale_api_cannot_rearm(self):
        for field, value in (('enter_id', 44), ('region', 2), ('selected', False),
                             ('battle_won', False), ('move_started_at', time.time()+50)):
            with self.subTest(field=field):
                self.reset()
                self.token['return_from'][field] = value
                self.assertEqual(self.run_map(lambda i: self.h.map if i == 1 else self.shifted), [31, 525])
        for field, value in (('statusType', 7), ('observedAt', 0), ('blockId', 20201), ('row', 2)):
            with self.subTest(field=field):
                self.reset()
                self.h.app.engine.current_api_progress_context[field] = value
                self.assertEqual(self.run_map(lambda i: self.h.map if i == 1 else self.shifted), [31, 525])

    def test_shop_dialog_stale_tap_and_progress_changes_veto_even_after_stability(self):
        h = self.h
        for reason in ('shop', 'modal', 'tap', 'file', 'guild', 'ticket'):
            with self.subTest(reason=reason):
                self.reset()

                def hook():
                    if reason == 'shop':
                        h.app.engine.current_api_shop_state = dict(active=True)
                    elif reason == 'modal':
                        h.app.engine.detect_shop_purchase_confirm.return_value = dict(visible=True)
                    elif reason == 'tap':
                        h.app._last_stall_input = (route.SERIAL, 'tap', (31, 30), h.now)
                    elif reason == 'file':
                        h.path.write_text('{"currentBlockId": 20201}', encoding='utf-8')
                    elif reason == 'guild':
                        h.app.engine.current_api_progress_context['guildId'] = 2
                    else:
                        h.app._auto_end_dialog_input_blocked = True

                h.hook = hook
                self.assertEqual(self.run_map(lambda i: h.map if i == 1 else self.shifted), [31, 525])


class ReorderedReplacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        edit.VerifiedTeamEditTests.setUpClass()
        cls.addClassCleanup(edit.VerifiedTeamEditTests.doClassCleanups)

    def setUp(self):
        self.flow = f = edit.VerifiedTeamEditTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.app = f.app

    def replace_one(self):
        f = self.flow
        self.assertIn('移除', f.settle()[0])
        f.h.selected.pop()
        self.assertIn('同屏1个', f.settle()[0])
        f.h.selected.reverse()
        f.h.selected.append(f.names[5])

    def test_two_new_captures_prove_exact_new_party_despite_resort(self):
        self.replace_one()
        f = self.flow
        action, result = f.settle()
        self.assertEqual(len(result['team_api_verified_slots']), 5)
        self.assertIn('特别装备', action)
        self.assertEqual(self.app._auto_team_committed_names, set(f.h.selected))
        self.app._start_team_preclear_burst.assert_not_called()
        self.assertFalse(self.app._auto_team_preclear_done)

    def test_partial_refill_retains_three_after_first_pick_resorted_then_completes(self):
        f = self.flow
        seventh = dict(f.h.roles[5], name='第七位', db_unit_id=100601)
        f.h.roles.append(seventh)
        f.engine.current_api_team_roster['ownedUnits'].append(dict(unitId=100601, unitType=1))
        self.assertIn('移除', f.settle()[0])
        f.h.selected.pop(3)
        self.assertIn('移除', f.settle()[0])
        f.h.selected.pop(3)
        f.h.visible = [seventh['name']]
        self.assertIn('同屏1个', f.settle()[0])
        f.h.selected.reverse()
        f.h.selected.insert(1, seventh['name'])
        f.h.visible = [f.names[5]]
        self.assertIn('同屏1个', f.settle()[0])
        f.h.selected.append(f.names[5])
        self.assertIn('特别装备', f.settle()[0])
        self.assertEqual(self.app._auto_team_committed_names, set(f.h.selected))
        self.app._start_team_preclear_burst.assert_not_called()

    def test_wrong_member_or_low_gap_never_authorizes_equipment(self):
        self.replace_one()
        f = self.flow
        f.gap = .02
        self.assertIsNone(f.settle()[0])
        f.gap = .1
        f.h.selected[-1] = f.names[4]
        self.assertIsNone(f.settle()[0])
        self.assertEqual(self.app._auto_tap_base.call_count, 2)
        self.app._find_team_start_battle_button.assert_not_called()
        self.assertFalse(self.app._auto_team_preclear_done)


if __name__ == '__main__':
    unittest.main()
