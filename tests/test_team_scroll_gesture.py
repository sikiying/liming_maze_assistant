"""Scroll calibration is preserved in base pixels and mapped exactly once."""
from copy import deepcopy
from pathlib import Path
import unittest

import numpy as np

from liming_maze_assistant import App, _frame_content_rect, cv_imread_unicode
from team_scroll_gesture import plan_team_scroll


class TeamScrollGestureTests(unittest.TestCase):
    distances=(3,12,24,30,44,64,80,96,120)

    def assert_plan(self,plan,distance,*,boss_mode,toward_top):
        start,end=tuple(plan['start']),tuple(plan['end'])
        top,bottom=(172,308) if boss_mode else (116,308)
        self.assertEqual(plan['requested_distance'],distance)
        self.assertEqual(plan['distance'],distance)
        self.assertEqual(abs(end[1]-start[1]),distance)
        self.assertEqual(start[0],end[0])
        self.assertTrue(55<=start[0]<=774)
        self.assertTrue(top<=start[1]<=bottom)
        self.assertTrue(top<=end[1]<=bottom)
        self.assertEqual(end[1]>start[1],toward_top)
        self.assertEqual(tuple(plan['viewport']),(top,bottom))

    def test_every_exposed_distance_is_preserved_in_both_layouts_and_directions(self):
        for boss in (False,True):
            for upward in (False,True):
                for distance in self.distances:
                    with self.subTest(boss=boss,toward_top=upward,distance=distance):
                        plan=plan_team_scroll({'x':692,'y':235},distance,boss_mode=boss,toward_top=upward)
                        self.assert_plan(plan,distance,boss_mode=boss,toward_top=upward)
                        self.assertEqual(plan['start'][0],692)

    def test_boss_eighty_pixels_translates_the_whole_gesture_without_shortening(self):
        down=plan_team_scroll({'x':692,'y':235},80,boss_mode=True)
        self.assertEqual(tuple(down['start']),(692,252))
        self.assertEqual(tuple(down['end']),(692,172))
        up=plan_team_scroll({'x':692,'y':235},80,boss_mode=True,toward_top=True)
        self.assertEqual(tuple(up['start']),(692,228))
        self.assertEqual(tuple(up['end']),(692,308))
        self.assertTrue(down['adjusted'])
        self.assertTrue(up['adjusted'])

    def test_legal_x_survives_every_vertical_boundary_adjustment(self):
        for boss in (False,True):
            for x in (55,56,400,692,748,773,774):
                for y in (-1000,0,115,116,171,172,178,235,308,309,1000,None,'invalid',float('nan')):
                    for upward in (False,True):
                        with self.subTest(boss=boss,x=x,y=y,toward_top=upward):
                            plan=plan_team_scroll({'x':x,'y':y},120,boss_mode=boss,toward_top=upward)
                            self.assert_plan(plan,120,boss_mode=boss,toward_top=upward)
                            self.assertEqual(plan['start'][0],x)

    def test_rail_and_invalid_x_fall_back_without_discarding_a_valid_y(self):
        for x in (-20,0,54,775,796,900,None,'invalid',float('nan')):
            with self.subTest(x=x):
                plan=plan_team_scroll({'x':x,'y':260},44,boss_mode=True)
                self.assertEqual(tuple(plan['start']),(748,260))
                self.assertEqual(tuple(plan['end']),(748,216))
                self.assertTrue(plan['adjusted'])

    def test_recovery_uses_inner_horizontal_origin_and_preserves_requested_distance(self):
        for boss in (False,True):
            for upward in (False,True):
                plan=plan_team_scroll({'x':692,'y':235},120,boss_mode=boss,toward_top=upward,recovery=True)
                self.assert_plan(plan,120,boss_mode=boss,toward_top=upward)
                self.assertEqual(plan['start'][0],400)
                self.assertTrue(plan['adjusted'])

    def test_only_real_viewport_capacity_can_limit_an_oversized_gesture(self):
        for boss,capacity in ((False,192),(True,136)):
            for upward in (False,True):
                plan=plan_team_scroll({'x':692,'y':235},300,boss_mode=boss,toward_top=upward)
                self.assertEqual(plan['requested_distance'],300)
                self.assertEqual(plan['distance'],capacity)
                self.assertEqual(abs(plan['end'][1]-plan['start'][1]),capacity)
                self.assertTrue(plan['adjusted'])

    def test_unchanged_valid_plan_is_reported_and_calibration_input_is_never_mutated(self):
        point={'x':692,'y':235}
        saved=deepcopy(point)
        plan=plan_team_scroll(point,44,boss_mode=True)
        self.assertEqual(tuple(plan['start']),(692,235))
        self.assertEqual(tuple(plan['end']),(692,191))
        self.assertFalse(plan['adjusted'])
        self.assertEqual(point,saved)
        plan_team_scroll(point,120,boss_mode=True)
        self.assertEqual(point,saved)

    def test_original_screenshot_geometry_scales_base_distance_once_including_letterbox_and_fixture(self):
        fixture=cv_imread_unicode(str(Path(__file__).parent/'fixtures/boss_team2_selected.png'))
        frames=[('boss-fixture',fixture)]+[
            (f'{w}x{h}',np.zeros((h,w,3),dtype=np.uint8))
            for w,h in ((833,469),(1280,720),(1600,900),(1280,800),(1600,1000),(2000,900))]
        for label,frame in frames:
            x0,y0,width,height=_frame_content_rect(frame)
            for distance in (3,44,80,120):
                for upward in (False,True):
                    with self.subTest(frame=label,distance=distance,toward_top=upward):
                        plan=plan_team_scroll({'x':692,'y':235},distance,boss_mode=True,toward_top=upward)
                        self.assert_plan(plan,distance,boss_mode=True,toward_top=upward)
                        start=App._base_to_device(frame,*plan['start'])
                        end=App._base_to_device(frame,*plan['end'])
                        self.assertAlmostEqual(abs(end[1]-start[1]),distance*height/469,delta=1)
                        self.assertAlmostEqual(start[0],x0+692*width/833,delta=.5)
                        for point in (start,end):
                            self.assertTrue(x0<=point[0]<x0+width)
                            self.assertTrue(y0<=point[1]<y0+height)


if __name__=='__main__':
    unittest.main()
