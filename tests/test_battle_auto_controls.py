"""Battle switches must stay blue; references are the user's actual crops."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import App, DecisionEngine


def frame(immediate, auto):
    result = np.zeros((469, 833, 3), dtype=np.uint8)
    for index, (kind, cx, cy) in enumerate(((immediate, 794, 298), (auto, 794, 362))):
        image = cv2.imread(str(Path(__file__).parent / 'fixtures' / f'battle_controls_{kind}_reference.png'))
        x, y = {'off': [(44, 44), (44, 109)], 'on': [(40, 35), (40, 99)]}[kind][index]
        x1, y1, x2, y2 = max(0, x-33), max(0, y-32), min(image.shape[1], x+33), min(image.shape[0], y+32)
        result[cy+y1-y:cy+y2-y, cx+x1-x:cx+x2-x] = image[y1:y2, x1:x2]
    return result


class BattleAutoControlsTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(_auto_tap_base=Mock(return_value=True), _auto_pending_click=None)
        self.now = 100.0
        self.enterContext(patch('liming_maze_assistant.time.monotonic', side_effect=lambda: self.now))

    def step(self, image):
        return App._auto_battle_enable_controls(self.app, 'fake-device', image, {})

    def test_user_reference_colors_detect_both_real_states(self):
        for kind, expected in [('off', 'off'), ('on', 'on')]:
            states = DecisionEngine.battle_auto_controls(frame(kind, kind))
            self.assertEqual({k: v['state'] for k, v in states.items()}, dict(immediate=expected, auto=expected))

    def test_two_blue_buttons_never_receive_a_click(self):
        for _ in range(8):
            self.step(frame('on', 'on'))
        self.app._auto_tap_base.assert_not_called()

    def test_only_white_button_is_clicked_and_blue_confirmation_prevents_retoggling(self):
        image = frame('on', 'off')
        self.assertIsNone(self.step(image))
        self.assertIn('自动', self.step(image))
        self.assertGreater(self.app._auto_tap_base.call_args.args[3], 340)
        self.now += .1
        self.step(image)
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        for _ in range(4):
            self.now += 1
            self.step(frame('on', 'on'))
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        self.assertIsNone(self.app._auto_pending_click)

    def test_enables_both_sequentially_waiting_for_each_confirmation(self):
        self.step(frame('off', 'off'))
        self.assertIn('立即发动', self.step(frame('off', 'off')))
        self.now += .7
        self.step(frame('on', 'off'))
        self.assertEqual(self.app._auto_tap_base.call_count, 1)
        self.assertIn('自动', self.step(frame('on', 'off')))
        self.now += .7
        self.step(frame('on', 'on'))
        self.step(frame('on', 'on'))
        self.assertEqual(self.app._auto_tap_base.call_count, 2)

    def test_missing_circles_or_one_off_frame_never_triggers_a_click(self):
        self.step(frame('off', 'off'))
        self.step(frame('on', 'on'))
        self.step(frame('off', 'off'))
        self.step(np.zeros((469, 833, 3), dtype=np.uint8))
        self.app._auto_tap_base.assert_not_called()

    def test_failed_click_has_a_bounded_retry(self):
        image = frame('off', 'on')
        for _ in range(8):
            self.step(image)
            self.now += 3
        self.assertEqual(self.app._auto_tap_base.call_count, 2)


if __name__ == '__main__':
    unittest.main()
