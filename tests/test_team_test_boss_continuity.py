"""Manual Boss scanning must prove adjacent physical rows on real pixels."""
from copy import deepcopy
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from liming_maze_assistant import App, DecisionEngine, cv_imread_unicode, normalize_name
from tests import test_team_test_real_fixtures as fixtures


class BossSingleRowContinuityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TeamTestRealFixtureTests.setUpClass()
        cls.fixture = fixtures.TeamTestRealFixtureTests()
        cls.fixture.setUp()
        cls.base = cls.fixture.frames['boss_team2_selected.png']
        # Public role templates make a long list with distinct real identities;
        # every frame is a crop of one canvas, rather than separately composed
        # before/after pictures that could manufacture an unknown motion.
        cls.cards = []
        seen = set()
        for role, _hash, path in cls.fixture.index[1]:
            key = normalize_name(role['name'])
            if key in seen:
                continue
            image = cv_imread_unicode(path)
            if image is None:
                continue
            seen.add(key)
            card = np.full((85, 85, 3), 255, dtype=np.uint8)
            card[2:83, 2:83] = cv2.resize(image, (81, 81), interpolation=cv2.INTER_AREA)
            cls.cards.append((deepcopy(role), card))
            if len(cls.cards) == 43:
                break
        assert len(cls.cards) == 43

    def make_app(self, total=19, distance=80, origin=157):
        cfg = SimpleNamespace(data=deepcopy(self.fixture.config))
        cfg.data['monitor']['team_scroll_row_drag_distance'] = distance
        cfg.data['roles'] = [deepcopy(role) for role, _card in self.cards[:total]]
        main = DecisionEngine(cfg)
        main._ensure_fast_role_index()
        app = SimpleNamespace(cfg=cfg, engine=main, _team_test_engine=None, log=Mock(),
                              _team_test_seq_rows=[], _team_test_seq_started=True,
                              _team_test_seq_completed=False, _team_test_still_swipes=0)
        for name in ('_get_team_test_engine', '_team_test_visual_row_signature',
                     '_team_test_recognize_row', '_team_test_accept_seq_row',
                     '_team_test_seq_summary'):
            setattr(app, name, MethodType(getattr(App, name), app))
        app._team_test_distinct_top_matches = App._team_test_distinct_top_matches
        world = np.full((1100, self.base.shape[1], 3), 237, dtype=np.uint8)
        for index, (_role, card) in enumerate(self.cards[:total]):
            row, column = divmod(index, 8)
            x, y = 53 + round(91.7*column), origin + 96*row
            world[y:y+85, x:x+85] = card
        state = dict(offset=0, distance=distance, requests=[], override=None)
        state['max_offset'] = origin + 96*((total-1)//8) + 85 - 325

        def render():
            frame = self.base.copy()
            offset = state['offset']
            frame[156:325, 40:785] = world[156+offset:325+offset, 40:785]
            rail = DecisionEngine._team_scrollbar_metrics(self.base, boss_mode=True)
            if rail.get('detected'):
                x, top, bottom = rail['thumb_x'], rail['track_y1'], rail['track_y2']
                width, height = rail['thumb_w'], rail['thumb_h']
                color = self.base[rail['thumb_cy'], rail['thumb_cx']]
                frame[top:bottom, x:x+width] = 190
                ratio = offset/state['max_offset'] if state['max_offset'] > 0 else 1.
                y = top + round((bottom-top-height)*ratio)
                frame[y:y+height, x:x+width] = color
            return frame

        def drag(*_args, **kwargs):
            self.assertTrue(kwargs.get('boss_mode'))
            state['requests'].append(state['distance'])
            state['offset'] = min(state['max_offset'], state['offset'] + state['distance'])
            return True, {}, 0, state['distance']

        def wait(*_args, **_kwargs):
            frame = state['override'] if state['override'] is not None else render()
            return frame, 'public-template-canvas', 0.0, 2

        app.capture = SimpleNamespace(screenshot=lambda _serial: (render(), 'canvas'))
        app._drag_team_scrollbar = Mock(side_effect=drag)
        app._team_test_wait_stable = Mock(side_effect=wait)
        first = App._team_test_first_complete_row(app, render())
        self.assertTrue(first['ready'], first['rows'])
        self.assertEqual(first['count'], 8)
        self.assertTrue(app._team_test_single_row_layout)
        App._team_test_accept_seq_row(app, first)
        return app, state, render

    def scan(self, app):
        return App._team_test_scan_single_row_layout(app, 'offline-boss-device')[1]

    def test_120_request_skipping_middle_row_cannot_complete_short_last_row(self):
        app, state, _render = self.make_app(distance=120)
        with self.assertRaisesRegex(RuntimeError, '跳过.*第2行'):
            self.scan(app)
        self.assertEqual(state['requests'], [120])
        self.assertEqual(state['offset'], 109)
        self.assertFalse(app._team_test_seq_completed)
        self.assertEqual(len(app._team_test_seq_rows), 1)

    def test_80_then_end_clamped_29_scans_all_19_cards(self):
        app, state, _render = self.make_app(distance=80)
        first = self.scan(app)
        self.assertEqual(first['total_count'], 16)
        self.assertFalse(first['scan_completed'])
        final = self.scan(app)
        self.assertEqual(state['offset'], 109)
        self.assertEqual(final['total_count'], 19)
        self.assertTrue(final['scan_completed'])
        self.assertEqual(final['duplicate_names'], [])

    def test_small_moves_do_not_duplicate_rows_or_declare_bottom(self):
        app, state, _render = self.make_app(distance=12)
        for _step in range(6):
            snap = self.scan(app)
            self.assertFalse(snap['scan_completed'])
            self.assertLessEqual(snap['total_count'], 16)
            self.assertEqual(snap['duplicate_names'], [])
        self.assertEqual(state['offset'], 72)
        self.assertEqual(snap['total_count'], 16)

    def test_unknown_real_view_change_keeps_scan_incomplete(self):
        app, state, _render = self.make_app(distance=80)
        state['override'] = self.fixture.frames['team_setup_selected_dark.png'].copy()
        with self.assertRaisesRegex(RuntimeError, '无法可靠确认.*位移'):
            self.scan(app)
        self.assertFalse(app._team_test_seq_completed)
        self.assertEqual(len(app._team_test_seq_rows), 1)

    def test_43_card_six_row_canvas_keeps_long_sequence_inside_8px_ordinal_tolerance(self):
        app, state, _render = self.make_app(total=43, distance=80)
        counts = []
        for _step in range(5):
            snap = self.scan(app)
            counts.append(snap['total_count'])
            self.assertLess(abs(app._team_test_single_row_position['offset']-state['offset']), 8)
        self.assertEqual(state['offset'], 397)
        self.assertEqual(counts, [16, 24, 32, 40, 43])
        self.assertTrue(snap['scan_completed'])
        self.assertEqual(snap['accepted_rows'], 6)
        self.assertEqual(snap['duplicate_names'], [])


if __name__ == '__main__':
    unittest.main()
