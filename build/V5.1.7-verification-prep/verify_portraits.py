"""Exercise the shipped manager page with the shipped public catalog in an isolated profile."""
import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tkinter as tk

from verify_results import ROOT, VERSION, CLIENT, ClientModules, check

os.environ['TCL_LIBRARY'] = str(ROOT / '.build_tcl/tcl8.6')
os.environ['TK_LIBRARY'] = str(ROOT / '.build_tcl/tk8.6')
with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='portrait-check517-') as temp:
    data = Path(temp)
    os.environ['LIMING_MAZE_USER_DATA_DIR'] = str(data)
    os.environ['LIMING_MAZE_LEGACY_HOME'] = str(data / 'empty')
    shutil.copytree(CLIENT / 'config', data / 'config')
    loader = ClientModules(manager=True)
    sys.meta_path.insert(0, loader)
    from multi_instance import ProfileStore, DisabledRolesPage
    check({'multi_instance', 'team_portrait_settings', 'shared_toggle_settings', 'mumu_ipc_toggle',
           'disabled_roles_page', 'battle_role_rules'} <= set(loader.loaded), 'Wrong module origin')
    check(sys.modules['app_update'].APP_VERSION == VERSION, 'Wrong frozen manager version')
    store = ProfileStore(data)
    left = store.save(name='A', serial='offline-A', auto_login=False)
    right = store.save(name='B', serial='offline-B', auto_login=False)
    win = tk.Tk()
    win.attributes('-alpha', 0.0)
    win.geometry('600x460+0+0')
    errors = []
    win.report_callback_exception = lambda kind, exc, trace: errors.append(str(exc))
    def save_left():
        store.save(name='A', identity=left['id'], serial='offline-A', auto_login=False,
                   disabled_role_ids=page.disabled_ids)
    page = DisabledRolesPage(win, data, CLIENT, lambda: None, save_left)
    page.pack(fill='both', expand=True)
    page.set_profile('A', [])
    page.refresh()
    win.update()
    rows = page.tree.get_children()
    catalog = json.loads((CLIENT / 'config/role_weights.json').read_text(encoding='utf-8-sig'))
    expected = {str(row['db_unit_id']) for row in catalog['roles']}
    check(rows and len(rows) == len(catalog['roles']) == len(expected) and set(rows) == expected,
          'Manager role IDs do not match the public roster')
    for row in rows:
        if int(row) not in page._photos:
            page.tree.see(row)
            win.update()
    check(all(page._photos.get(int(row)) for row in rows), 'Missing bundled portrait')
    page.query_var.set(rows[0])
    win.update()
    check(page.tree.get_children()==(rows[0],), 'ID search mismatch')
    x,y,w,h = page.tree.bbox(rows[0], '#0')
    page.tree.event_generate('<Button-1>', x=x+w//2, y=y+h//2)
    page.save_button.invoke()
    stored = ProfileStore(data)
    check(stored.get(left['id'])['disabled_role_ids']==[int(rows[0])], 'Excluded unit not saved')
    check(stored.get(right['id'])['disabled_role_ids']==[], 'Exclusion transferred to another profile')
    page.set_profile('A', stored.get(left['id'])['disabled_role_ids'])
    page.only_disabled.invoke()
    check(page.tree.get_children()==(rows[0],), 'Disabled filter mismatch')
    page.clear_button.invoke()
    page.save_button.invoke()
    check(stored.get(left['id'])['disabled_role_ids']==[] and not errors, str(errors))
    win.destroy()
    report=dict(version=VERSION, checked_at=datetime.datetime.now().astimezone().isoformat(),
                binary=loader.binary, roles_module=loader.shipped_path('disabled_roles_page'),
                ok=True, frozen_manager=True, portraits_verified=len(rows), id_search=True,
                saved_and_reopened=True, separate_profiles=True, only_disabled=True, clear_saved=True,
                real_game_actions=False)
    (ROOT / 'build' / (CLIENT.name + '-portraits.json')).write_text(json.dumps(report,indent=2), 'utf-8')
    print(report)
