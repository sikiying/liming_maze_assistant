# Drive the shipping worker over every point with screen capture and taps stubbed.
from verify_route import (App,provider,r,serial,nodes,byid,load,folder,sys,Path,json,put,new_app,
    resume,profile,cfgpath,read_profile_runtime,OpeningConfig,find_routes,route_text,cfg)
class Editor:
    def __init__(self,value):self.text=value
    def get(self,*args):return self.text
    def delete(self,*args):self.text=''
    def insert(self,idx,value):self.text=value
    def set(self,value):self.text=value
app=new_app()
app.route_text=Editor(r['ruta'])
app.route_manual_region_var=Editor('2')
base=r['picked']['routeText']
clicks=0
holds=0
for n in nodes:
    cur=n['block_id']
    r['opening']['currentBlockId']=cur
    r['progress'].update(currentBlockId=cur,area=n['area'],column=n['column'],row=n['row'])
    app.engine.detect_region_from_top=lambda *_:n['area']
    app.cfg.data['route_plan']['text']=base if cur==20401 else ''
    put('session_handoff',r['hand'])
    put('selected_opening',r['picked'])
    app._auto_route_cycle_phase='verifying'
    app._auto_route_runtime_busy=True
    app._test_select_next_route_from_centered_map.reset_mock()
    app._tap_move_target_confirm_without_validation.reset_mock()
    app._runtime_recenter_map_for_position_check.reset_mock()
    app.route_text.set(r['ruta'])
    app.route_manual_region_var.set('2')
    resume()
    App._runtime_verify_route_position_worker(app,serial)
    v=app._auto_route_last_verified
    assert v and v['current_block_id']==cur,(cur,app.log.call_args_list[-3:])
    assert app._runtime_recenter_map_for_position_check.call_count==1
    steps=find_routes(nodes,cfg,current_block_id=cur)
    expected=route_text(steps,nodes)
    assert app._replanned_route_ui
    editor=App._read_route_editor(app)
    assert (editor['text'],editor['manual_region'])==(expected,0)
    assert read_profile_runtime(cfgpath.parent,profile)['route_plan']['text']==expected
    assert load(app.cfg._device_profile_path)['route_plan']['text']==expected
    if len(steps[n['area']])==n['column']:
        assert v['end'] and app._auto_route_cycle_phase=='hold_main'
        app._test_select_next_route_from_centered_map.assert_not_called()
        app._tap_move_target_confirm_without_validation.assert_not_called()
        holds+=1
    else:
        target=steps[n['area']][n['column']]['block_id']
        assert v['next_block_id']==target and target in n['next_block_id_list']
        assert app._test_select_next_route_from_centered_map.call_count==1
        assert app._tap_move_target_confirm_without_validation.call_count==1
        clicks+=1
assert clicks==73 and holds==5
print('OK',clicks,holds)
Path('build/V5.1.7-worker-anchors.json').write_text(json.dumps(dict(ok=True,frozen=True,anchors=len(nodes),simulated_next=clicks,holds=holds,valid_hash_wrong_branch=20401,editor_round_trip=True,managed_persistence=True),indent=2),encoding='utf8')
