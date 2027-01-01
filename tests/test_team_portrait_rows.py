"""Real portrait frames that the white-contour detector only partly saw."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from liming_maze_assistant import (CONFIG_PATH, ConfigManager, DecisionEngine,
                                  cv_imread_unicode, normalize_frame, normalize_name)


class TeamPortraitRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = ConfigManager(CONFIG_PATH)
        cfg.save = Mock(side_effect=AssertionError('No config writes'))
        cls.engine = DecisionEngine(cfg)
        cls.frame = normalize_frame(cv_imread_unicode(str(
            Path(__file__).parent / 'fixtures/team_setup_selected_dark.png')))

    def test_actual_frame_recovers_vampy_and_luna_missed_by_white_contours(self):
        raw = self.engine._hoshino_square_candidates(self.frame, 'team')
        self.assertFalse(any(abs(x-645)<5 and abs(y-243)<5 for (x, y), *_ in raw))
        found = {normalize_name(r.name): r for r in self.engine.detect_roles_on_fixed_grid(self.frame, 'team')}
        for name in ('斑比', '露娜', '千歌（礼服）', '咲恋（新年）'):
            self.assertIn(normalize_name(name), found)
        self.assertEqual(len(found), 16)
        self.assertGreater(found[normalize_name('斑比')].match_score, .82)

    def test_card_edges_recover_rows_when_white_contours_return_nothing(self):
        with patch.object(self.engine, '_hoshino_square_candidates', return_value=[]):
            found = self.engine.detect_roles_on_fixed_grid(self.frame, 'team')
        names = {normalize_name(r.name) for r in found}
        self.assertIn(normalize_name('咲恋（新年）'), names)
        self.assertIn('斑比', names)
        self.assertTrue(all(100 < r.center[1] < 316 for r in found))

    def test_empty_cells_never_become_owned_portraits(self):
        image = np.full((469, 833, 3), 255, dtype=np.uint8)
        for col in range(8):
            cx = round(95+91.7*col)
            cv2.rectangle(image, (cx-42, 105), (cx+42, 189), (110, 120, 200), 2)
        self.assertEqual(self.engine.detect_roles_on_fixed_grid(image, 'team'), [])
