"""Actual Boss pixels and API pool, without mocked portrait geometry or input helpers."""
import copy
import json
from pathlib import Path
import threading
import time
import types
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2

from liming_maze_assistant import (App, DEFAULT_CONFIG, DecisionEngine, cv_imread_unicode,
    get_role_template_map, normalize_frame, normalize_name, resolve_config_path)

ROOT=Path(__file__).resolve().parents[1]


def boss_row_jitter_frame():
    frame=normalize_frame(cv_imread_unicode(str(ROOT/'tests/fixtures/boss_team2_selected.png')))
    tile=frame[157:242,53:138].copy()
    frame[156:241,53:138]=tile
    frame[241:242,53:138]=frame[242:243,53:138].copy()
    return frame


def real_engine(engine_type=DecisionEngine):
    data=copy.deepcopy(DEFAULT_CONFIG)
    data['roles']=json.loads((ROOT/'config/role_weights.json').read_text(encoding='utf-8'))['roles']
    data['monitor'].update(use_ocr=False,team_decision_source='native')
    data['profession_rules']={}
    data['preset_teams']=[]
    cfg=SimpleNamespace(data=data,path=ROOT/'build/V4.46.21-page12-audit/offline_config.json',
                        device_serial='offline-fixture',save=Mock())
    frame=normalize_frame(cv_imread_unicode(str(ROOT/'tests/fixtures/boss_team2_selected.png')))
    return cfg,engine_type(cfg,logger=Mock()),frame


def real_app(cfg,engine,app_type=App):
    app=SimpleNamespace()
    for name,raw in app_type.__dict__.items():
        if name.startswith('__'):
            continue
        if isinstance(raw,staticmethod):
            setattr(app,name,getattr(app_type,name))
        elif isinstance(raw,types.FunctionType):
            setattr(app,name,types.MethodType(raw,app))
    app.cfg,app.engine=cfg,engine
    app.log=Mock()
    app.adb=SimpleNamespace(tap=Mock(),swipe=Mock())
    app._auto_input_lock=threading.RLock()
    app.stop_event=threading.Event()
    app._active_serial='offline-fixture'
    app._recognition_paused=False
    app._team_source_change_pending=False
    app._proxy_cleanup_active=False
    app._auto_end_dialog_input_blocked=False
    app._auto_login_pending=None
    app._auto_ready=lambda:True
    app._save_monitor_config=Mock()
    return app


def continuation_case(app_type=App,engine_type=DecisionEngine,*,selected_count=3):
    cfg,engine,frame=real_engine(engine_type)
    visible=engine.detect_roles_on_fixed_grid(frame,'team')
    visible=[role for role in visible if not role.excluded and not role.marker_raw]
    assert len(visible)>=5
    by_name={normalize_name(role['name']):role for role in cfg.data['roles']}
    selected=[role for role in cfg.data['roles'] if normalize_name(role['name'])
              not in {normalize_name(item.name) for item in visible}][:selected_count]
    targets=selected+[by_name[normalize_name(role.name)] for role in visible[:5-selected_count]]
    owned=[]
    for role in targets+[by_name[normalize_name(role.name)] for role in visible]+cfg.data['roles']:
        if role['db_unit_id'] not in {item['db_unit_id'] for item in owned}:
            owned.append(role)
        if len(owned)==40:
            break
    target_ids={role['db_unit_id'] for role in targets}
    for role in cfg.data['roles']:
        role['weight']=100 if role['db_unit_id'] in target_ids else 0
    # The upper list remains the real screenshot. Only three empty bottom
    # slots are filled using known public portraits to model a confirmed team.
    for index,role in enumerate(selected):
        paths=get_role_template_map(role)
        path=paths.get('3') or paths.get('1') or next(path for path in paths.values() if path)
        icon=cv_imread_unicode(str(resolve_config_path(path)))
        center=(82,177,271,366,461)[index]
        frame[355:437,center-41:center+41]=cv2.resize(icon,(82,82),interpolation=cv2.INTER_AREA)
    now=time.time()
    engine.current_api_progress_context=dict(enterId=77,blockId=30501,area=3,observedAt=now,maxAgeSeconds=300)
    engine.current_api_battle_quest=dict(kind='boss',questId=770330101,observedAt=now,maxAgeSeconds=300)
    engine.current_api_team_roster=dict(complete=True,runToken='offline-boss',enterId=77,
        observedAt=now,maxAgeSeconds=300,
        ownedUnits=[dict(unitId=role['db_unit_id'],unitType=1) for role in owned],decks=[])
    app=real_app(cfg,engine,app_type)
    names=tuple(normalize_name(role['name']) for role in targets)
    committed={normalize_name(role['name']) for role in selected}
    fields=dict(_auto_team_api_selection_started=bool(selected_count),
        _auto_team_api_selection_targets=names,_auto_team_api_run_token='offline-boss',
        _auto_team_pending_name='',_auto_team_api_pending_names=(),
        _auto_team_pending_before_count=selected_count,_auto_team_pending_started=0.,
        _auto_team_committed_names=committed,_auto_team_selected_names=set(committed),
        _auto_team_confirmed_slot_count=selected_count,
        _auto_team_api_top_done=bool(selected_count),_auto_team_api_top_attempts=0,
        _auto_team_api_search_swipes=0,_auto_team_api_search_stalls=0,
        _auto_team_api_position_hits={},_auto_team_api_empty_hits=0,
        _auto_team_api_click_attempts={},_auto_team_api_bottom_hits=0,
        _auto_team_api_scroll_probe=None,_auto_team_api_bottom_probe=None,
        _auto_team_api_coverage=None,_auto_team_api_coverage_context=None,
        _auto_team_selection_halted=False,_auto_team_selection_halt_reason='',
        _auto_team_boss_layout=True,_auto_team_multi_boss_mode=False,
        _auto_team_page11_scan_summary={'source':'api','boss_mode':True})
    for key,value in fields.items():
        setattr(app,key,value)
    return app,frame,names


def second_team_case():
    """The fixture highlights tab 2, so replay it with a three-party plan."""
    app, frame, targets = continuation_case()
    engine = app.engine
    engine.current_api_progress_context.update(area=5, blockId=50501)
    engine.current_api_battle_quest.update(questId=770531601)
    configs = engine._role_configs_by_id()
    owned = [configs[row['unitId']]['name'] for row in engine.current_api_team_roster['ownedUnits']]
    canonical = {normalize_name(name): name for name in owned}
    others = [name for name in owned if normalize_name(name) not in targets]
    groups = [others[:5], [canonical[name] for name in targets], others[5:10]]
    engine.cfg.data['monitor']['team_decision_source'] = 'lanly109'
    engine._lanly_team_plan = Mock(return_value=dict(action='team', groups=groups))
    app._auto_team_multi_boss_mode = True
    app._auto_team_multi_boss_targets = [list(map(normalize_name, group)) for group in groups]
    app._auto_team_multi_boss_active_team = 2
    app._auto_team_preclear_done = app._auto_team_boss_preclear_all_completed = True
    return app, frame, targets


class BossRealFixtureApiTests(unittest.TestCase):
    def observe_second_team(self, app, frame, targets, *, partial=False, missing_tab=False):
        for index in range(2):
            fresh = frame.copy()
            result = app.engine.analyze_api_team_setup(fresh, include_visible=True)
            if partial:
                # Model the second missing target on a later screen.
                result['team_visible_targets'] = [item for item in result['team_visible_targets']
                                                  if normalize_name(item['name']) == targets[-2]]
            result.update(team_frame_stable=True, team_multi_boss_team=2)
            with patch('liming_maze_assistant.time.monotonic', return_value=10 + index * .25):
                app._observe_team_api_view('offline-fixture', fresh, result)
                if not missing_tab or index:
                    app._apply_boss_team_tab_guard(fresh, result)
                app._auto_team_batch_selection_step('offline-fixture', fresh, result, targets, False)
            if not index:
                app.adb.tap.assert_not_called()
                app.adb.swipe.assert_not_called()
        self.assertTrue(result['team_api_boss_verified'])
        self.assertEqual(result['boss_active_team_confirmed'], 0 if missing_tab else 2)
        return result

    def test_one_pixel_card_shift_keeps_one_physical_eight_member_row(self):
        cfg,engine,_frame=real_engine()
        frame=boss_row_jitter_frame()
        centers=[center for center,_patch,_rect in engine._team_portrait_candidates(frame)]
        self.assertEqual(len(centers),8)
        self.assertEqual({center[1] for center in centers},{198,199})
        app=real_app(cfg,engine)
        row=app._team_test_recognize_row(frame,1,1,eng=engine,complete_centers=centers)
        self.assertEqual(row['count'],8)
        self.assertEqual(row['cols'],list(range(1,9)))
        self.assertTrue(row['ready'])

    def test_real_first_row_is_inside_the_portrait_viewport_and_can_anchor(self):
        cfg,engine,frame=real_engine()
        rows,pitch=engine._team_api_portrait_rows(frame,boss_mode=True)
        self.assertEqual(rows[0]['count'],8)
        self.assertLess(rows[0]['top'],164)
        self.assertTrue(rows[0]['complete'])
        from team_scroll_coverage import TeamScrollCoverage
        viewport=engine._team_portrait_viewport(True)
        observation=App._auto_team_api_scroll_observation(frame,{},True)
        state=TeamScrollCoverage(40).observe(rows=rows,viewport=viewport,
            frame=observation['view'],row_pitch=pitch,at_top=True)
        self.assertTrue(state['anchored'])
        self.assertEqual(state['covered_rows'],[1])

    def test_three_real_selected_portraits_and_two_visible_targets_do_not_force_a_return_to_top(self):
        app,frame,targets=second_team_case()
        pending=set(targets)-app._auto_team_committed_names
        result = self.observe_second_team(app, frame, targets)
        self.assertEqual(result['team_selected_slot_count'],3)
        self.assertEqual({normalize_name(name) for name in result['team_selected_names']},
                         app._auto_team_committed_names)
        self.assertEqual(app.adb.tap.call_count,2)
        app.adb.swipe.assert_not_called()
        self.assertEqual(set(app._auto_team_api_pending_names),pending)
        self.assertFalse(result['team_api_coverage_complete'])
        self.assertFalse(app._auto_team_selection_halted)

    def test_zero_member_new_session_still_requires_top_confirmation(self):
        app,frame,targets=continuation_case(selected_count=0)
        result=app.engine.analyze_api_team_setup(frame.copy(),include_visible=True)
        result['team_frame_stable']=True
        App._auto_team_api_selection_step(app,'offline-fixture',frame.copy(),result,targets,False)
        app.adb.tap.assert_not_called()
        self.assertGreater(app.adb.swipe.call_count,0)
        self.assertFalse(result['team_api_coverage_complete'])

    def test_partial_visible_set_is_selected_before_relocating_an_existing_party(self):
        app,frame,targets = second_team_case()
        result = self.observe_second_team(app, frame, targets, partial=True)
        self.assertEqual(app._auto_team_api_pending_names, (targets[-2],))
        self.assertEqual(app.adb.tap.call_count, 1)
        app.adb.swipe.assert_not_called()
        self.assertFalse(result['team_api_coverage_complete'])

    def test_verified_portraits_without_two_tab_observations_cannot_edit_team(self):
        app, frame, targets = second_team_case()
        result = self.observe_second_team(app, frame, targets, missing_tab=True)
        self.assertIn('等待顶部队伍标签确认', result['operation'])
        self.assertEqual(app._auto_team_api_pending_names, ())
        app.adb.tap.assert_not_called()
        app.adb.swipe.assert_not_called()


if __name__=='__main__':
    unittest.main()
