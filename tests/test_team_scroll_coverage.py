"""API inventory counts and actual view motion, independent of role names."""
import unittest

import cv2
import numpy as np

from team_scroll_coverage import TeamScrollCoverage, expected_row_count


class TeamScrollCoverageTests(unittest.TestCase):
    def setUp(self):
        self.texture=np.random.default_rng(109).integers(20,230,(256,80),dtype=np.uint8)

    def observe(self,tracker,offset=0,*,at_top=False,stable=True,last_count=3,scrollbar=None):
        rows=[]
        for index in range(6):
            top=8+96*index-offset
            bottom=top+80
            if bottom>0 and top<192:
                rows.append(dict(top=top,bottom=bottom,count=last_count if index==5 else 8,
                                 complete=top>=0 and bottom<=192,names=[]))
        frame=self.texture[offset//3:offset//3+64]
        return tracker.observe(rows=rows,viewport=(0,192),frame=frame,row_pitch=96,
                               scrollbar=scrollbar,at_top=at_top,stable=stable)

    def test_row_count_uses_all_api_cards_including_marked_and_strict_integer_validation(self):
        self.assertEqual(expected_row_count(43),6)
        self.assertEqual(expected_row_count(42),6)
        self.assertEqual(expected_row_count(40+3),6)
        self.assertEqual(expected_row_count(8),1)
        for invalid in (True,43.0,'43',-1,4097):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                expected_row_count(invalid)

    def test_no_scrollbar_can_cover_six_rows_using_actual_accepted_movements_and_geometry(self):
        tracker=TeamScrollCoverage(43)
        state=self.observe(tracker,at_top=True)
        self.assertEqual(state['covered_rows'],[1,2])
        for offset in range(48,385,48):
            self.assertTrue(tracker.record_drag(True))
            state=self.observe(tracker,offset)
            self.assertFalse(state['needs_recovery'],state)
            if offset<384:
                self.assertFalse(state['coverage_complete'])
        self.assertEqual(state['covered_rows'],list(range(1,7)))
        self.assertTrue(state['can_confirm_bottom'])
        self.assertEqual(state['actual_moves'],8)

    def test_false_bottom_at_twenty_percent_cannot_replace_unseen_rows(self):
        tracker=TeamScrollCoverage(43)
        rail=dict(detected=True,ratio=.2,at_bottom=True,thumb_h=40,track_y1=0,track_y2=192)
        state=self.observe(tracker,at_top=True,scrollbar=rail)
        for offset in (48,96,144):
            tracker.record_drag(True)
            state=self.observe(tracker,offset,scrollbar=rail)
        self.assertFalse(state['coverage_complete'])
        self.assertFalse(state['can_confirm_bottom'])
        self.assertNotIn(6,state['covered_rows'])

    def test_return_to_top_after_full_coverage_is_not_current_bottom(self):
        tracker = TeamScrollCoverage(43)
        self.observe(tracker, at_top=True)
        for offset in range(48, 385, 48):
            tracker.record_drag(True)
            state = self.observe(tracker, offset)
        self.assertTrue(state['can_confirm_bottom'])
        tracker.seek_top()
        state = self.observe(tracker, at_top=True)
        self.assertEqual(state['covered_rows'], [1, 2, 3, 4, 5, 6])
        self.assertFalse(state['can_confirm_bottom'])

    def test_thumb_jump_without_actual_movement_never_invents_coverage(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        state=self.observe(tracker,scrollbar=dict(detected=True,ratio=1,at_bottom=True))
        self.assertEqual(state['covered_rows'],[1,2])
        self.assertEqual(state['actual_moves'],0)
        self.assertFalse(state['can_confirm_bottom'])

    def test_unknown_start_requires_top_anchor_even_if_scrollbar_claims_top(self):
        tracker=TeamScrollCoverage(43)
        state=self.observe(tracker,scrollbar=dict(detected=True,ratio=0,at_top=True))
        self.assertEqual(state['covered_rows'],[])
        self.assertTrue(state['needs_recovery'])
        tracker.record_drag(True)
        state=self.observe(tracker,48)
        self.assertEqual(state['covered_rows'],[])
        self.assertIsNone(state['offset_rows'])

    def test_unchanged_accepted_drag_has_bounded_recovery_without_claiming_bottom(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        for index in range(3):
            tracker.record_drag(True)
            state=self.observe(tracker)
            self.assertEqual(state['covered_rows'],[1,2])
        self.assertTrue(state['needs_recovery'])
        self.assertFalse(state['can_confirm_bottom'])
        self.assertEqual(state['actual_moves'],0)
        self.assertEqual(state['accepted_drags'],3)

    def test_cancelled_input_and_unstable_pause_do_not_spend_budget_or_consume_pending_motion(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        for accepted in (False,None,0):
            self.assertFalse(tracker.record_drag(accepted))
        self.assertEqual(tracker.status()['accepted_drags'],0)
        tracker.record_drag(True)
        state=self.observe(tracker,48,stable=False)
        self.assertTrue(state['awaiting_observation'])
        self.assertEqual(state['actual_moves'],0)
        state=self.observe(tracker,48)
        self.assertFalse(state['awaiting_observation'])
        self.assertEqual(state['actual_moves'],1)
        self.assertEqual(state['accepted_drags'],1)

    def test_same_six_row_total_change_preserves_movement_session_and_rechecks_last_row_count(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        for offset in range(48,385,48):
            tracker.record_drag(True)
            self.observe(tracker,offset,last_count=2)
        before=tracker.status()
        self.assertFalse(before['coverage_complete'])
        self.assertFalse(tracker.update_total(42))
        after=tracker.status()
        self.assertEqual(after['actual_moves'],before['actual_moves'])
        self.assertEqual(after['accepted_drags'],before['accepted_drags'])
        self.assertEqual(after['offset_rows'],before['offset_rows'])
        self.assertTrue(after['coverage_complete'])
        self.assertTrue(tracker.update_total(49))
        self.assertEqual(tracker.status()['covered_rows'],[])

    def test_unknown_nonmatching_view_does_not_increase_coverage_and_requests_recovery(self):
        tracker=TeamScrollCoverage(43)
        before=self.observe(tracker,at_top=True)
        tracker.record_drag(True)
        unrelated=np.random.default_rng(500).integers(20,230,(64,80),dtype=np.uint8)
        state=tracker.observe(rows=[dict(top=8,bottom=88,count=8),dict(top=104,bottom=184,count=8)],
            viewport=(0,192),frame=unrelated,row_pitch=96)
        self.assertEqual(state['covered_rows'],before['covered_rows'])
        self.assertTrue(state['needs_recovery'])
        self.assertFalse(state['can_confirm_bottom'])

    def test_unknown_frame_can_recover_from_original_verified_view_without_inventing_a_row(self):
        tracker=TeamScrollCoverage(43)
        before=self.observe(tracker,at_top=True)
        tracker.record_drag(True)
        bad=np.random.default_rng(501).integers(20,230,(64,80),dtype=np.uint8)
        unknown=tracker.observe(rows=[],viewport=(0,192),frame=bad,row_pitch=96)
        self.assertTrue(unknown['anchored'])
        self.assertFalse(unknown['position_confirmed'])
        self.assertEqual(unknown['covered_rows'],before['covered_rows'])
        tracker.record_drag(True)
        recovered=self.observe(tracker,96)
        self.assertFalse(recovered['needs_recovery'],recovered)
        self.assertTrue(recovered['position_confirmed'])
        self.assertEqual(recovered['covered_rows'],[1,2,3])
        self.assertAlmostEqual(recovered['offset_rows'],1,delta=.02)
        self.assertEqual(recovered['accepted_drags'],2)
        self.assertEqual(recovered['actual_moves'],1)

    def test_short_loading_frame_recovers_on_later_stable_view_without_an_extra_drag_budget(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        tracker.record_drag(True)
        unknown=tracker.observe(rows=[],viewport=(0,192),frame=np.zeros((64,80)),row_pitch=96)
        self.assertEqual(unknown['recovery_kind'],'unknown')
        recovered=self.observe(tracker,48)
        self.assertFalse(recovered['needs_recovery'],recovered)
        self.assertEqual(recovered['actual_moves'],1)
        self.assertEqual(recovered['accepted_drags'],1)
        self.assertEqual(recovered['covered_rows'],[1,2])

    def test_visual_search_does_not_turn_relative_motion_beyond_a_gap_into_covered_rows(self):
        tracker = TeamScrollCoverage(48)
        self.observe(tracker, at_top=True)
        tracker.record_drag(True)
        unrelated = np.random.default_rng(7).integers(0, 255, (64, 80), dtype=np.uint8)
        state = tracker.observe(rows=[], viewport=(0, 192), frame=unrelated, row_pitch=96)
        self.assertEqual(state['recovery_kind'], 'unknown')
        tracker.record_visual_search_drag(self.texture[64:128])
        state = self.observe(tracker, 288)
        self.assertEqual(state['actual_moves'], 1)
        self.assertFalse(state['position_confirmed'])
        self.assertIsNone(state['offset_rows'])
        self.assertFalse(state['can_confirm_bottom'])
        self.assertEqual(state['covered_rows'], [1, 2])
        tracker.seek_top()
        awaiting = self.observe(tracker, 288)
        self.assertFalse(awaiting['anchored'])
        self.assertEqual(awaiting['accepted_drags'], 2)
        state = self.observe(tracker, at_top=True)
        self.assertTrue(state['position_confirmed'])
        self.assertEqual(state['covered_rows'], [1, 2])

    def test_three_pixel_frame_border_tolerance_can_anchor_and_cover_full_row(self):
        tracker=TeamScrollCoverage(16)
        state=tracker.observe(rows=[dict(top=-3,bottom=79,count=8,complete=True),
                                   dict(top=93,bottom=175,count=8,complete=True)],
            viewport=(0,192),frame=self.texture[:64],row_pitch=96,at_top=True)
        self.assertTrue(state['anchored'])
        self.assertEqual(state['covered_rows'],[1,2])
        self.assertTrue(state['coverage_complete'])

    def test_total_budget_is_bounded_even_when_no_scrollbar_or_progress_is_available(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        self.assertEqual(tracker.status()['max_drags'],42)
        for _ in range(42):
            tracker.record_drag(True)
            state=self.observe(tracker)
        self.assertEqual(state['recovery_kind'],'budget')
        self.assertEqual(state['covered_rows'],[1,2])
        self.assertIn('2/6',state['reason'])
        self.assertFalse(state['can_confirm_bottom'])

    def test_partial_geometry_and_zero_recognized_names_cannot_finish_six_rows(self):
        tracker=TeamScrollCoverage(43)
        state=tracker.observe(rows=[dict(top=-30,bottom=50,count=8,complete=False),
                                   dict(top=66,bottom=146,count=8,complete=True)],
            viewport=(0,192),frame=self.texture[:64],row_pitch=96,at_top=True)
        self.assertEqual(state['covered_rows'],[])
        self.assertTrue(state['needs_recovery'])
        tracker=TeamScrollCoverage(43)
        state=self.observe(tracker,at_top=True)
        self.assertEqual(state['covered_rows'],[1,2])
        self.assertFalse(state['coverage_complete'])

    def test_incomplete_api_disables_tracker_for_existing_visual_strategy(self):
        tracker=TeamScrollCoverage(43)
        self.observe(tracker,at_top=True)
        self.assertTrue(tracker.update_total(43,complete=False))
        self.assertFalse(tracker.status()['enabled'])
        self.assertFalse(tracker.status()['can_confirm_bottom'])
        self.assertFalse(tracker.status()['needs_recovery'])
        self.assertFalse(tracker.record_drag(True))

    def test_fractional_feature_motion_from_44px_drags_covers_normal_and_boss_six_rows(self):
        for viewport in ((108,316),(164,316)):
            with self.subTest(viewport=viewport):
                top,bottom=viewport
                canvas=np.full((1000,730,3),237,dtype=np.uint8)
                for index in range(43):
                    row,column=divmod(index,8)
                    y=top+2+96*row
                    x=3+91*column
                    canvas[y:y+82,x:x+82]=np.random.default_rng(100101+100*index).integers(
                        0,255,(82,82,3),dtype=np.uint8)
                def observe(offset,at_top=False):
                    rows=[]
                    for index in range(6):
                        y=top+2+96*index-offset
                        if y+82>top and y<bottom:
                            rows.append(dict(top=y,bottom=y+82,count=3 if index==5 else 8,
                                             complete=y>=top and y+82<=bottom))
                    gray=cv2.cvtColor(canvas[top+offset:bottom+offset],cv2.COLOR_BGR2GRAY)
                    view=cv2.resize(gray,(240,64),interpolation=cv2.INTER_AREA)
                    return tracker.observe(rows=rows,viewport=viewport,frame=view,row_pitch=96,at_top=at_top)
                tracker=TeamScrollCoverage(43)
                observe(0,True)
                end=top+2+5*96+82-bottom
                offset=0
                while offset<end:
                    previous=offset
                    offset=min(end,offset+44)
                    tracker.record_drag(True)
                    state=observe(offset)
                    self.assertEqual(state['motion'],'moved',state)
                    self.assertFalse(state['needs_recovery'],state)
                    self.assertTrue(state['anchored'])
                    self.assertAlmostEqual(state['offset_rows']*96,offset,delta=5)
                self.assertEqual(state['covered_rows'],[1,2,3,4,5,6])
                self.assertTrue(state['can_confirm_bottom'])

    def test_periodic_texture_cannot_pass_motion_uniqueness_after_fractional_search(self):
        before=np.tile((np.arange(64)%4*50).astype(np.float32)[:,None],(1,80))
        after=np.roll(before,-2,axis=0)
        self.assertEqual(TeamScrollCoverage._motion(before,after,'down',208,96),('unknown',0.0))

    def test_boss_120px_real_translation_is_measured_in_both_directions_without_relaxing_overlap(self):
        canvas=np.random.default_rng(120719).integers(0,255,(500,730,3),dtype=np.uint8)
        gray=cv2.cvtColor(canvas,cv2.COLOR_BGR2GRAY)
        first=cv2.resize(gray[:152],(240,64),interpolation=cv2.INTER_AREA).astype(np.float32)
        moved=cv2.resize(gray[120:272],(240,64),interpolation=cv2.INTER_AREA).astype(np.float32)
        for direction,before,after,expected in (('down',first,moved,120),('up',moved,first,-120)):
            with self.subTest(direction=direction):
                kind,delta=TeamScrollCoverage._motion(before,after,direction,152,96)
                self.assertEqual(kind,'moved')
                self.assertAlmostEqual(delta,expected,delta=1)
                self.assertGreaterEqual(64-abs(delta)/152*64,8)

    def test_large_unrelated_boss_views_still_reject_with_longer_motion_search(self):
        before=np.random.default_rng(120720).integers(0,255,(64,240)).astype(np.float32)
        after=np.random.default_rng(120721).integers(0,255,(64,240)).astype(np.float32)
        self.assertEqual(TeamScrollCoverage._motion(before,after,'down',152,96),('unknown',0.0))


if __name__=='__main__':
    unittest.main()
