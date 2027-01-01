if __name__ == '__main__':
    """Replay a local, anonymized run in an isolated user directory. No emulator or network."""
    import os,sys,json
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    os.chdir(root)
    sys.path.insert(0,str(root))
    sys.dont_write_bytecode=True
    def load(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    import tempfile,shutil,subprocess,atexit
    temp=tempfile.TemporaryDirectory(dir='build',prefix='test-main-517-')
    atexit.register(temp.cleanup)
    home=Path(temp.name).resolve()
    shutil.copytree('dist/V5.1.6/config', home/'userdata/config')
    os.environ.update(LIMING_MAZE_USER_DATA_DIR=str(home/'userdata'),LIMING_MAZE_LEGACY_HOME=str(home/'empty'),PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',TCL_LIBRARY=str(Path('.build_tcl/tcl8.6').resolve()),TK_LIBRARY=str(Path('.build_tcl/tk8.6').resolve()))
    frozen='--source' not in sys.argv
    if frozen:
     sys.path.insert(0,'build/V5.1.7-verification-prep')
     from verify_results import ClientModules
     modules=ClientModules(manager=False)
     sys.meta_path.insert(0,modules)
    from tests.test_team_test_real_fixtures import TeamTestRealFixtureTests,normalize_frame,cv_imread_unicode
    from liming_maze_assistant import normalize_name,App,DecisionEngine

    TeamTestRealFixtureTests.setUpClass()
    c=TeamTestRealFixtureTests()
    c.setUp()
    e=c.engine
    from liming_maze_assistant import USER_DIR
    assert Path(USER_DIR).is_relative_to(home)
    items=[]
    directory=Path.home()/'Documents/LmjAutoManage/logs/stalls'
    for when in ('20261221_020654','20261222_180611','20261223_033047','20261223_065343','20261223_103433','20261223_103640','20261223_104933'):
     f=next(directory.glob('*/stall_'+when+'_*.png'))
     assert '列表向下移动无进展' in load(f.with_suffix('.json'))['reason']
     items.append((when,f,False))
    fixture=Path('tests/fixtures')
    for name in ('liming_main_no_challenge_live','liming_main_no_challenge_reported',
                 'boss_team2_selected','team_setup_retry_live','team_setup_selected_dark','team_role_detail_508',
                 'adventure_menu_blue_tab','adventure_menu_bright_background','chest_open_rewards_20261019',
                 'chest_open_rewards','startup_event_notice','startup_notice'):
     items.append((name,fixture/(name+'.png'),name.startswith('liming_main')))
    if fixture.is_dir():
     existing={f.name for _,f,_ in items}
     for f in sorted(fixture.glob('*.png')):
      if f.name not in existing: items.append((f.stem,f,False))
    cases=[]
    for key,f,expected in items:
     frame=cv_imread_unicode(str(f))
     assert frame is not None
     row=[e.detect_limimg_main_screen(frame,require_depart_text=strict) for strict in (False,True)]
     print(key,[(r[0],round(float(r[1]),3)) for r in row],flush=True)
     cases.append(dict(key=key,expected=expected,observed=[bool(r[0]) for r in row],scores=[round(float(r[1]),4) for r in row]))
    if frozen: assert 'liming_maze_assistant' in modules.loaded
    failed=[r['key'] for r in cases if r['observed']!=[r['expected']]*2]
    assert len(cases)==56 and not failed,(len(cases),failed)
    report=dict(version='5.1.7',ok=True,frozen=frozen,cases=cases)
    Path('build/V5.1.7-editor-replay'+('-frozen' if frozen else '')+'.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('ok',len(cases)*2,'checks')
