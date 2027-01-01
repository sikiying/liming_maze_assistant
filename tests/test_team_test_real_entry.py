"""Page-12 button callbacks using actual fixture recognition, with no real UI/device."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import liming_maze_assistant as module
from tests.test_boss_real_fixture_api import boss_row_jitter_frame, real_app, real_engine


class TeamTestRealEntryTests(unittest.TestCase):
    def app(self, fixture):
        cfg,engine,_frame=real_engine()
        frame=(module.normalize_frame(module.cv_imread_unicode(str(
            Path(__file__).parent/'fixtures'/(fixture+'.png'))))
            if isinstance(fixture,str) else fixture.copy())
        app=real_app(cfg,engine)
        app.after=lambda _delay,callback:callback()
        app.serial_var=SimpleNamespace(get=lambda:cfg.device_serial)
        app.latest_frame=frame.copy()
        app.capture=SimpleNamespace(screenshot=Mock(side_effect=lambda _serial:(frame.copy(),'offline fixture')))
        app.team_test_canvas=None
        app.team_test_tree=Mock()
        app.team_test_tree.get_children.return_value=[]
        app.team_test_text=Mock()
        app.status=''
        app.team_test_status_var=SimpleNamespace(set=lambda text:setattr(app,'status',text))
        app._team_test_engine=None
        app._team_test_busy=False
        app._app_closing=False
        for kind in ('capture','latest','scroll','auto','reset'):
            setattr(app,'team_test_'+kind+'_btn',Mock())
        errors=SimpleNamespace(showerror=Mock(),showwarning=Mock(),showinfo=Mock())
        self.enterContext(patch.object(module,'messagebox',errors))
        clock=[100.]
        def monotonic():
            clock[0]+=.1
            return clock[0]
        virtual_time=SimpleNamespace(**dict(vars(module.time),monotonic=monotonic,sleep=lambda _seconds:None))
        self.enterContext(patch.object(module,'time',virtual_time))
        return app,errors

    def finished(self,app):
        worker=app._team_test_worker
        self.assertIsNotNone(worker)
        worker.join(15)
        if worker.is_alive():
            app._team_test_auto_stop=True
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(app._team_test_busy)
        for kind in ('capture','latest','scroll','auto','reset'):
            self.assertEqual(getattr(app,'team_test_'+kind+'_btn').configure.call_args.kwargs['state'],'normal')

    def test_latest_real_normal_frame_renders_all_sixteen_cards_without_touching_formal_scan(self):
        app,errors=self.app('team_setup_selected_dark')
        app.run_team_test_latest()
        self.finished(app)
        errors.showerror.assert_not_called()
        snapshot=app._team_test_snapshot_data
        self.assertEqual((snapshot['row1_count'],snapshot['row2_count']),(8,8))
        self.assertEqual(len(snapshot['rows']),16)
        self.assertEqual(app.team_test_tree.insert.call_count,16)
        self.assertIsNot(app._team_test_engine,app.engine)
        self.assertEqual(app.engine.team_seen_roles,{})
        self.assertEqual(app.engine.team_seen_excluded_roles,{})
        app.adb.swipe.assert_not_called()
        app.adb.tap.assert_not_called()

    def test_boss_capture_button_accepts_first_actual_complete_row(self):
        app,errors=self.app('boss_team2_selected')
        app.run_team_test_capture()
        self.finished(app)
        errors.showerror.assert_not_called()
        self.assertTrue(app._team_test_seq_started)
        self.assertEqual(len(app._team_test_seq_rows),1)
        first=app._team_test_seq_rows[0]
        self.assertEqual(first['global_row'],1)
        self.assertEqual(first['count'],8)
        self.assertTrue(first['ready'])
        self.assertGreater(app.adb.swipe.call_count,0)
        app.adb.tap.assert_not_called()
        app.cfg.save.assert_not_called()

    def test_boss_capture_one_pixel_row_variation_does_not_publish_one_member_bottom(self):
        app,errors=self.app(boss_row_jitter_frame())
        app.run_team_test_capture()
        self.finished(app)
        errors.showerror.assert_not_called()
        self.assertEqual(len(app._team_test_seq_rows),1)
        self.assertEqual(app._team_test_seq_rows[0]['count'],8)
        self.assertTrue(app._team_test_seq_rows[0]['ready'])
        self.assertFalse(app._team_test_seq_completed)

    def test_next_row_without_a_first_row_reports_the_reason_and_releases_controls(self):
        app,errors=self.app('boss_team2_selected')
        app._team_test_seq_rows=[]
        app.run_team_test_scroll_one_row()
        self.finished(app)
        self.assertIn('第一行',errors.showerror.call_args.args[1])
        app.adb.swipe.assert_not_called()
        app.adb.tap.assert_not_called()


if __name__=='__main__':
    unittest.main()
