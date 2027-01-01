"""Two separate application lifetimes. Real local DPAPI and SDK client, fake game transport."""
import sys, os, json, tempfile, subprocess, shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
os.chdir(ROOT)
frozen='--source' not in sys.argv
def process(mode):
    if frozen:
        from verify_results import ClientModules
        modules=ClientModules(manager=False)
        sys.meta_path.insert(0,modules)
    from liming_maze_assistant import App,USER_DIR
    from native_opening_page import NativeOpeningPage
    from native_game_session import NativeGameSession,NativeGameError
    from native_credentials import load_login_authorization,save_credentials
    from game_servers import game_server
    from tests.test_multi_account_manager import AutomaticLoginTests
    from tests.test_login_session_516 import PROFILE, USER, PASSWORD, KEY, UID, PLAYER
    from Crypto.PublicKey import RSA
    from account_tickets import AccountTicketStore
    h=Path(os.environ['LIMING_MAZE_USER_DATA_DIR'])
    assert h==Path(USER_DIR)
    if frozen:
        assert {'native_game_session','native_opening_page','native_credentials','liming_maze_assistant'}<=set(modules.loaded)
    alias='account-a'
    profile=dict(PROFILE,device_serial='device-a')
    if mode=='cold':
        save_credentials(alias,USER,PASSWORD)
    else:
        assert load_login_authorization(alias,USER,PASSWORD,profile) is not None
    m=AutomaticLoginTests().app()
    page=m.autopcr_page
    paths,logs,sdk_calls,prompts=[],[],[],[]
    stock={'cold':8,'warm':4,'expired':3,'reserve':0,'risk':0,'network':0}[mode]
    def transport(url,body,headers):
        path=urlsplit(url).path.strip('/')
        paths.append(path)
        if path=='source_ini/index':
            d={'server':['https://test.bilibiligame.net/']}
        elif path=='source_ini/get_maintenance_status':
            d={}
        elif path=='tool/sdk_login':
            if mode=='expired' and paths.count(path)==1:
                d={'server_error':{'message':'登录授权已失效'}}
            elif mode=='network':
                from native_game_session import NativeNetworkError
                raise NativeNetworkError('test timeout')
            else:
                d={'is_risk':'1' if mode=='risk' else '0'}
        elif path=='check/game_start':
            d={'now_tutorial':True}
        elif path=='load/index':
            d={'item_list':[dict(type=2,id=99013,stock=stock)],'user_info':dict(viewer_id=PLAYER)}
        elif path=='labyrinth/top':
            d={'enter_id':0}
        else:
            raise AssertionError('Unexpected request: '+path)
        return json.dumps(dict(data=d,data_headers={'result_code':1})).encode()
    def sdk(self,path,*a,**k):
        sdk_calls.append(path)
        if path=='api/client/start_captcha':
            return dict(code=0,gt='test',challenge='test',gt_user_id='test')
        if mode not in ('cold','expired'):
            raise AssertionError('Unexpected password request')
        if path=='api/client/rsa':
            return dict(code=0,hash='salt',rsa_key=RSA.generate(1024).publickey().export_key().decode())
        assert path=='api/client/login'
        return dict(code=0,uid=UID,access_key=KEY)
    def manual(*args):
        prompts.append('cancelled')
        raise NativeGameError('测试中已取消登录验证')
    def worker(work,done,**kwargs):
        try:
            v=work()
        except NativeGameError as exc:
            page._last_login_error=str(exc)
        else:
            done(v)
    def variable(val):
        return SimpleNamespace(get=lambda:val,set=Mock())
    page.__dict__.update(selected_server=game_server(),selected_login_method='password',auto_login_var=variable(True),
        alias_var=variable(alias),username_var=variable(USER),game_password_var=variable(PASSWORD),
        can_login=lambda:True,device_provider=lambda:(None,'device-a'),reserve_device=Mock(),
        ticket_store=AccountTicketStore(h),_operation_error=lambda e:(_ for _ in ()).throw(e),
        _write_log=logs.append,after=lambda delay,fn,*a:fn(*a),_login_fields_changed=lambda:NativeOpeningPage._login_fields_changed(page),
        _persist=Mock(),_show_current=Mock(),_set_busy=Mock(),account_combo=Mock(),_notify_sync_listeners=Mock(),
        _worker=worker,login=lambda:NativeOpeningPage.login(page))
    def session(*args,**kw):
        return NativeGameSession(*args,transport=transport,**kw)
    with patch('native_opening_page.device_profile',return_value=profile),patch('native_opening_page.NativeGameSession',side_effect=session),\
         patch.object(NativeGameSession,'_sdk',sdk),patch('native_opening_page.solve_in_browser',side_effect=manual),\
         patch.object(App,'_record_ticket_stop') as stopped:
        App._start_managed_session(m,'device-a')
        assert m._auto_login_pending['action']=='start'
        for _ in range(6):
            App._poll_automatic_login(m)
        assert m._auto_login_pending is None and not m._start_autopcr_reroll.called
        assert not any(secret in str(logs) for secret in [KEY,UID,USER,PASSWORD])
        assert paths.count('tool/sdk_login')==(2 if mode=='expired' else 1)
        assert sdk_calls.count('api/client/login')==int(mode in ('cold','expired'))
        assert len(prompts)==int(mode=='risk')
        if mode in ('risk','network'):
            assert 'load/index' not in paths and not m.start_monitor.called
            if mode=='risk':
                assert any('游戏服务器要求登录验证' in l for l in logs)
        else:
            assert paths.count('load/index')==paths.count('labyrinth/top')==1
            assert page.ticket_store.count(dict(username=USER,server_id='cn-bilibili',login_method='password'))==stock
            assert m.start_monitor.call_count==int(stock>0)
            assert stopped.call_count==int(stock==0)
            assert load_login_authorization(alias,USER,PASSWORD,profile) is not None
            page.client.session.close()
    return dict(mode=mode,game_logins=paths.count('tool/sdk_login'),password_requests=sdk_calls.count('api/client/login'),
        prompts=len(prompts),tickets=stock if 'load/index' in paths else None,monitor_started=m.start_monitor.call_count,
        reserve_stopped=stopped.call_count)
if __name__=='__main__':
    if '--mode' in sys.argv:
        print(json.dumps(process(sys.argv[sys.argv.index('--mode')+1])))
    else:
        results=[]
        with tempfile.TemporaryDirectory(dir=ROOT/'build',prefix='auth-startup-517-') as tmp:
            h=Path(tmp).resolve()
            shutil.copytree('dist/V5.1.6/config',h/'user/config')
            env=dict(os.environ,LIMING_MAZE_USER_DATA_DIR=str(h/'user'),LIMING_MAZE_LEGACY_HOME=str(h/'empty'),
                PYTHONDONTWRITEBYTECODE='1',PYTHONIOENCODING='utf-8')
            for mode in ('cold','warm','expired','risk','network','reserve'):
                args=[sys.executable,'-B','-X','utf8',__file__,'--mode',mode]+([] if frozen else ['--source'])
                run=subprocess.run(args,env=env,check=True,stdout=subprocess.PIPE,encoding='utf8')
                results.append(json.loads(run.stdout.splitlines()[-1]))
                print(results[-1],flush=True)
        report=dict(version='5.1.7',ok=True,frozen=frozen,actual_game_access=False,isolated_processes=6,
            simulated_server=True,results=results)
        Path('build/V5.1.7-auth-startup'+('-frozen' if frozen else '')+'.json').write_text(
            json.dumps(report,indent=2),encoding='utf8')
