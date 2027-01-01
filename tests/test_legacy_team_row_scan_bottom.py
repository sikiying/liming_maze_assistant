"""Recent-screenshot diagnostics cannot contradict an observed middle rail."""
import unittest

import cv2

from liming_maze_assistant import App, DecisionEngine
from tests import test_team_test_real_fixtures as fixtures


class LegacyTeamRowBottomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TeamTestRealFixtureTests.setUpClass()

    def setUp(self):
        self.h = fixtures.TeamTestRealFixtureTests()
        self.h.setUp()
        self.app, self.engine = self.h.app, self.h.engine
        self.frame = self.h.frames['team_setup_selected_dark.png'].copy()

    def rail(self, frame, bottom):
        result = frame.copy()
        if bottom:
            result[100:325, 790:802] = 237
            cv2.rectangle(result, (793, 108), (799, 315), (160, 160, 160), -1)
            cv2.rectangle(result, (793, 224), (799, 315), (255, 160, 80), -1)
        metrics = DecisionEngine._team_scrollbar_metrics(result)
        self.assertTrue(metrics['detected'])
        self.assertEqual(metrics['at_bottom'], bottom)
        return result

    def snapshot(self, frame):
        return App._team_test_snapshot(self.app, frame)

    def initial_shape(self, shape):
        frame = self.frame.copy()
        if shape in ('first-short', 'second-empty'):
            frame[195:325, 50:780] = 237
        if shape == 'first-short':
            frame[100:195, 327:780] = 237
        if shape == 'second-short':
            frame[195:325, 327:780] = 237
        return frame

    def assert_initial_shape(self, shape, counts):
        for bottom in (False, True):
            with self.subTest(bottom=bottom):
                self.engine.reset_team_role_scan()
                result = self.snapshot(self.rail(self.initial_shape(shape), bottom))
                self.assertEqual((result['row1_count'], result['row2_count']), counts)
                self.assertEqual(result['scan_completed'], bottom,
                                 'A trusted rail away from its end contradicts a short/empty-row terminal guess')
                self.assertGreater(result['total_count'], 0)
                if not bottom:
                    self.assertTrue(result['need_scroll'])
                    self.assertIn('未到底', result['status'])

    def test_short_first_row_at_middle_does_not_report_a_complete_pool(self):
        self.assert_initial_shape('first-short', (3, 0))

    def test_empty_second_row_at_middle_does_not_report_a_complete_pool(self):
        self.assert_initial_shape('second-empty', (8, 0))

    def test_short_second_row_at_middle_does_not_report_a_complete_pool(self):
        self.assert_initial_shape('second-short', (8, 3))

    def test_without_a_detected_rail_the_existing_small_roster_diagnostic_remains_supported(self):
        for shape, counts in (('first-short', (3, 0)), ('second-empty', (8, 0)),
                              ('second-short', (8, 3))):
            with self.subTest(shape=shape):
                self.engine.reset_team_role_scan()
                frame = self.initial_shape(shape)
                frame[96:325, 780:817] = 237
                self.assertFalse(DecisionEngine._team_scrollbar_metrics(frame)['detected'])
                result = self.snapshot(frame)
                self.assertEqual((result['row1_count'], result['row2_count']), counts)
                self.assertTrue(result['scan_completed'])

    def test_same_screen_probe_requires_a_rail_end_before_completion(self):
        for bottom in (False, True):
            with self.subTest(bottom=bottom):
                self.engine.reset_team_role_scan()
                frame = self.rail(self.frame, bottom)
                first = self.snapshot(frame)
                self.assertFalse(first['scan_completed'])
                # The legacy overlap mode is retained for diagnostic consumers.
                # The formal App explicitly uses its external sequence instead.
                self.engine.team_row_scan_wait_overlap = True
                self.engine.team_row_scan_need_scroll = False
                result = self.snapshot(frame.copy())
                self.assertTrue(result['same_screen'])
                self.assertEqual(result['scan_completed'], bottom)
                if not bottom:
                    self.assertIn('未到底', result['status'])

    def assert_overlap_tail(self, short):
        for bottom in (False, True):
            with self.subTest(bottom=bottom):
                self.engine.reset_team_role_scan()
                first = self.snapshot(self.frame)
                self.assertEqual(first['accepted_rows'], 2)
                current = self.frame.copy()
                current[100:196, 50:780] = self.frame[196:292, 50:780]
                current[196:325, 50:780] = 237
                if short:
                    current[201:286, 50:327] = self.frame[105:190, 50:327]
                self.engine.team_row_scan_wait_overlap = True
                self.engine.team_row_scan_need_scroll = False
                result = self.snapshot(self.rail(current, bottom))
                self.assertTrue(result['overlap_ok'], result['status'])
                self.assertEqual(result['row2_count'], 3 if short else 0)
                self.assertEqual(result['scan_completed'], bottom)
                if not bottom:
                    self.assertIn('未到底', result['status'])

    def test_verified_overlap_with_empty_tail_still_cannot_override_a_middle_rail(self):
        self.assert_overlap_tail(short=False)

    def test_verified_overlap_with_short_tail_still_cannot_override_a_middle_rail(self):
        self.assert_overlap_tail(short=True)


if __name__ == '__main__':
    unittest.main()
