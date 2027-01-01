"""Offline manager -> saved list -> already running assistant, with the shipped modules."""
from pathlib import Path
from unittest.mock import Mock, patch
import datetime
import json
import os
import shutil
import sys
import tempfile
import tkinter as tk

from verify_results import ROOT, CLIENT, VERSION, ClientModules, check

sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')
with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='sync-preview-') as work:
    work = Path(work)
    os.environ['LIMING_MAZE_USER_DATA_DIR'] = str(work)
    os.environ['LIMING_MAZE_LEGACY_HOME'] = str(work/'legacy')
    shutil.copytree(CLIENT / 'config', work / 'config')
    shipped = ClientModules(manager=False)
    sys.meta_path.insert(0, shipped)
    from multi_instance import MultiInstanceManager, ProfileStore
    from tests.test_disabled_battle_roles import BattleRoleFormationTests, App, disabled_role_ids
    check({'multi_instance','team_portrait_settings','shared_toggle_settings','mumu_ipc_toggle',
           'disabled_roles_page','battle_role_rules','liming_maze_assistant'} <= set(shipped.loaded),
          'Unexpected source fallback')
    BattleRoleFormationTests.setUpClass()
    case = BattleRoleFormationTests()
    case.setUp()
    try:
        store = ProfileStore(work)
        source = store.save(name='source', serial='offline-A', account_alias='source',
                            disabled_role_ids=case.ids[:1], reserved_tickets=9)
        target = store.save(name='target', serial='offline-B', account_alias='target',
                            disabled_role_ids=[], reserved_tickets=1)
        case.cfg.path = work / 'config.json'
        case.cfg._managed_play_profile = dict(target)
        case.app._auto_team_target_signature = tuple(case.flow.selected)
        check(not App._sync_disabled_roles(case.app), 'Unexpected initial role change')
        owner = tk.Tk()
        owner.withdraw()
        launcher = Mock()
        with (patch('multi_instance.load_credentials', return_value={}),
              patch.object(MultiInstanceManager, 'refresh_devices')):
            manager = MultiInstanceManager(owner, work, launcher=launcher, program_dir=CLIENT, check_updates=False)
            try:
                manager.attributes('-alpha',0.0)
                check(manager.force_mumu_ipc_toggle.instate(['selected']) and not manager.team_portrait_var.get(),
                      'Incorrect global toggle defaults in an empty profile')
                manager.refresh_profiles(select=target['id'])
                page = manager.disabled_roles_page
                layouts = []
                for size in ('780x600','1040x700'):
                    manager.geometry(size+'+0+0')
                    for tab,controls in [(manager.config_page, [manager.copy_button,manager.copy_disabled_roles_check,manager.copy_source_combo]),
                                         (page, [page.source_combo,page.sync_button,page.tree,page.save_button])]:
                        manager.editor.select(tab)
                        owner.update()
                        for control in controls:
                            x = control.winfo_rootx()-tab.winfo_rootx()
                            y = control.winfo_rooty()-tab.winfo_rooty()
                            check(control.winfo_ismapped() and x>=0 and y>=0 and
                                  x+control.winfo_width()<=tab.winfo_width() and y+control.winfo_height()<=tab.winfo_height(),
                                  f'Hidden or clipped control at {size}: {control}')
                    layouts.append(size)
                page.sync_button.invoke()
                check(page.disabled_ids == case.ids[:1] and store.get(target['id']) == target,
                      'Preview wrote to disk or selected the wrong source')
                check(not App._sync_disabled_roles(case.app, before_start=True) and not disabled_role_ids(case.cfg),
                      'Preview leaked into running assistant')
                page.save_button.invoke()
                check(store.get(target['id']) == dict(target, disabled_role_ids=case.ids[:1]), 'Unrelated field changed')
                check(store.get(source['id'])==source, 'Source was changed')
                check(case.app._auto_team_start_battle('offline-B',case.flow.frame,'开始战斗') is None,
                      'Old lineup could have started')
                case.app._auto_tap_base.assert_not_called()
                check(case.flow.result()['team_target_names']==case.names[1:], 'Disabled member not replaced')
                launcher.assert_not_called()
                report = dict(ok=True, version=VERSION, layouts=layouts, draft_isolated=True,
                              binary=shipped.binary, account_module=shipped.shipped_path('multi_instance'),
                              assistant_module=shipped.shipped_path('liming_maze_assistant'),
                              default_ipc_forced=True, default_portraits=False,
                              source_preserved=True, other_target_fields_preserved=True, stale_start_blocked=True,
                              next_formation_omits_synced_role=True, real_game_actions=False,
                              checked_at=datetime.datetime.now().astimezone().isoformat())
            finally:
                manager._dispose()
                owner.destroy()
    finally:
        case.doCleanups()
        BattleRoleFormationTests.tearDownClass()
        BattleRoleFormationTests.doClassCleanups()
    (ROOT/'build'/f'V{VERSION}-sync-verified.json').write_text(json.dumps(report,indent=2), 'utf8')
    print(report)
