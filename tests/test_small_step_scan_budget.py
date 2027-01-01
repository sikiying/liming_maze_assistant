"""Small verified motions must not exhaust a forty-gesture scan budget."""
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock

from liming_maze_assistant import App
import tests.test_native_scan_bottom_evidence as native_fixture


class SmallStepScanBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        native_fixture.NativeScanBottomEvidenceTests.setUpClass()

    def test_native_and_manual_six_pixel_scans_pass_forty_moves_and_cover_real_six_row_pixels(self):
        # Both top156/center198 and top157/center199 are valid real Boss
        # geometries. Use the former here: final offset396 is divisible by6,
        # separating the former loop cap from a1px end-clamp's unmeasurable
        # motion. No matcher, motion estimator or reliability gate is mocked.
        fixture = native_fixture.NativeScanBottomEvidenceTests()
        app, state, render = fixture.native(total=43, distance=6, origin=156)
        result = fixture.scan(app, render)
        self.assertEqual((result['total'], len(result['rows'])), (43,6))
        self.assertEqual(len(state['requests']), 66)
        self.assertTrue(all(distance == 6 for distance in state['requests']))
        self.assertTrue(app.engine.team_scan_completed)

        canvas = native_fixture.canvas_fixture.BossSingleRowContinuityTests()
        app, state, render = canvas.make_app(total=43, distance=6, origin=156)
        app.serial_var = SimpleNamespace(get=lambda: 'offline-boss-device')
        app._team_test_busy = False
        app._team_test_auto_stop = False
        app._app_closing = False
        app._team_test_pull_to_top = Mock(side_effect=lambda *_args, **_kwargs: (render(),'canvas-top',0.,True))
        app._render_team_test_seq_result = Mock()
        for name in ('_team_test_seq_reset', '_team_test_first_complete_row',
                     '_team_test_scan_next_row_worker', '_team_test_scan_single_row_layout'):
            setattr(app, name, MethodType(getattr(App,name), app))
        app._set_team_test_busy = lambda busy, text='': setattr(app, '_team_test_busy', busy)
        def post(callback=None, **kwargs):
            self.assertFalse(kwargs.get('error'), kwargs.get('error'))
            if callback:
                callback()
            if kwargs.get('unlock', True):
                app._set_team_test_busy(False)
        app._team_test_post_ui = post
        # Only worker scheduling/UI delivery are synchronous fake boundaries.
        # The real page auto-scan loop and its limit run against actual pixels.
        app._start_team_test_worker = lambda worker, _name, **_kwargs: worker()
        App.run_team_test_auto_scan(app)
        self.assertFalse(app._team_test_busy)
        self.assertTrue(app._team_test_seq_completed)
        self.assertEqual(sum(len(row['roles']) for row in app._team_test_seq_rows),43)
        self.assertEqual(len(state['requests']),66)
        self.assertEqual(len(app._team_test_seq_rows),6)


if __name__ == '__main__':
    unittest.main()
