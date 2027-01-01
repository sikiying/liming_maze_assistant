"""Concurrent planners never share failures, delayed results or device input."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock
from uuid import uuid4

from lanly_integration import engine_plan
from lanly_planner import AsyncLanlyPlanner
from lanly_team_decision import LanlyDecisionError, LanlyTeamDecisionClient
from liming_maze_assistant import App


def state(offset=0):
    return dict(enter_id=42, region=1, block_id=10101, difficulty=5, gold=0,
                owned_unit_ids=list(range(100101+offset, 100111+offset)),
                owned_relic_ids=[], quest_id=770110101, party_count=1)


class WireClient(LanlyTeamDecisionClient):
    """Exercise real validation/history/cache against a deterministic wire peer."""
    def __init__(self, *args, barrier=None, entered=None, release=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.requests = []
        self.barrier, self.entered, self.release = barrier, entered, release

    def _post(self, uid, body):
        self.requests.append((uid, deepcopy(body)))
        if len(self.requests) == 1:
            if self.entered:
                self.entered.set()
            if self.release:
                self.release.wait(2)
            if self.barrier:
                self.barrier.wait(2)
        start = 5 if body['past_attempts'] else 0
        return dict(request_id=body['request_id'], action='team',
                    parties=[body['owned_unit_ids'][start:start+5]])


class MultiInstanceLanlyIsolationTests(unittest.TestCase):
    def ready(self, planner, uid=101, snapshot=None, token='same-token'):
        snapshot = state() if snapshot is None else snapshot
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = planner.poll(uid, snapshot, token)
            if result['action'] != 'pending':
                return result
            time.sleep(.001)
        self.fail('planner did not finish')

    def idle(self, planner):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with planner._lock:
                if planner._thread is None:
                    return
            time.sleep(.001)
        self.fail('old worker did not finish')

    def planner(self, identity, *, factory=None, runtime=None):
        return AsyncLanlyPlanner(Path('program'), Path('data') / identity,
            runtime_factory=runtime or Mock(return_value='http://127.0.0.1:8081'),
            client_factory=factory or WireClient)

    def test_concurrent_instances_with_identical_uid_and_battle_ids_keep_history_and_cache_private(self):
        barrier = threading.Barrier(2)
        a = self.planner('device-a', factory=lambda **kw: WireClient(barrier=barrier, **kw))
        b = self.planner('device-b', factory=lambda **kw: WireClient(barrier=barrier, **kw))
        self.assertEqual(a.poll(101, state(), 'same-token')['action'], 'pending')
        self.assertEqual(b.poll(101, state(), 'same-token')['action'], 'pending')
        first_a, first_b = self.ready(a), self.ready(b)
        self.assertEqual(first_a['parties'], first_b['parties'])
        self.assertIsNot(a._client, b._client)
        a.record_attempt(101, state(), first_a['parties'], event_id='loss-a')
        second_a = self.ready(a)
        still_b = self.ready(b)
        self.assertNotEqual(second_a['parties'], first_a['parties'])
        self.assertEqual(still_b, first_b)
        self.assertEqual(len(a._client.requests[-1][1]['past_attempts']), 1)
        self.assertEqual(b._client.requests[-1][1]['past_attempts'], [])
        self.assertEqual(len(b._client.requests), 1)
        a.invalidate(clear_history=True)
        self.assertEqual(self.ready(b), first_b)
        self.assertEqual(len(b._client.requests), 1)

    def test_delayed_device_a_reply_cannot_be_published_as_device_b_after_context_switch(self):
        entered, release = threading.Event(), threading.Event()
        planner = self.planner('device-switch',
            factory=lambda **kw: WireClient(entered=entered, release=release, **kw))
        planner.poll(101, state(), 'run-a')
        self.assertTrue(entered.wait(1))
        for _ in range(20):
            self.assertEqual(planner.poll(202, state(1000), 'run-b')['action'], 'pending')
        self.assertEqual(len(planner._client.requests), 1)
        release.set()
        self.idle(planner)
        self.assertIsNone(planner._ready)
        result = self.ready(planner, uid=202, snapshot=state(1000), token='run-b')
        self.assertTrue(set(result['parties'][0]) <= set(state(1000)['owned_unit_ids']))
        self.assertFalse(set(result['parties'][0]) & set(state()['owned_unit_ids']))
        self.assertEqual(planner._client.requests[-1][0], 202)
        self.assertEqual(planner._client.requests[-1][1]['past_attempts'], [])

    def test_runtime_restart_transfers_only_owned_history_and_keeps_other_instance_alive(self):
        endpoints = iter(['http://127.0.0.1:18081', 'http://127.0.0.1:18082'])
        a = self.planner('device-a', runtime=lambda *args, **kw: next(endpoints))
        b = self.planner('device-b')
        first_a, first_b = self.ready(a), self.ready(b)
        old_client = a._client
        a.record_attempt(101, state(), first_a['parties'], event_id='loss-a')
        a.options['threads'] = 3
        second_a = self.ready(a)
        self.assertIsNot(a._client, old_client)
        self.assertNotEqual(second_a['parties'], first_a['parties'])
        self.assertEqual(a._client.requests[0][1]['past_attempts'],
                         [{'parties': first_a['parties'], 'outcome': 'defeat'}])
        old_client.clear()
        self.assertEqual(self.ready(a), second_a)
        self.assertEqual(len(a._client.export_history()['contexts']), 1)
        self.assertEqual(self.ready(b), first_b)
        self.assertEqual(b._client.export_history()['contexts'], [])

    def engine(self, serial, offset):
        snapshot = state(offset)
        roster = dict(complete=True, runToken='same-token', enterId=42, observedAt=time.time(),
                      ownedUnits=[dict(unitId=unit, unitType=1) for unit in snapshot['owned_unit_ids']],
                      decisionContext=dict(relicsComplete=True, gold=0, difficulty=5, ownedRelicIds=[]))
        cfg = SimpleNamespace(device_serial=serial, path=Path('shared-config.json'),
                              data={'monitor': {'team_decision_source': 'lanly109'}, 'autopcr': {}})
        roles = {unit: {'name': serial + ':' + str(unit)} for unit in snapshot['owned_unit_ids']}
        return SimpleNamespace(cfg=cfg, current_api_team_roster=roster,
            _api_progress_snapshot=lambda: dict(enterId=42, blockId=10101, area=1),
            _api_battle_quest_snapshot=lambda: dict(questId=770110101, kind='normal'),
            _role_configs_by_id=lambda: roles, _lanly_planner=self.planner(serial))

    def engine_ready(self, engine):
        deadline = time.monotonic()+3
        while time.monotonic() < deadline:
            result = engine_plan(engine, 'program', 'data')
            if result['action'] != 'pending':
                return result
            time.sleep(.001)
        self.fail('engine did not finish')

    def test_two_engine_contexts_use_distinct_synthetic_uids_and_role_maps_even_same_run_ids(self):
        a, b = self.engine('emulator-a', 0), self.engine('emulator-b', 1000)
        result_a, result_b = self.engine_ready(a), self.engine_ready(b)
        self.assertTrue(all(name.startswith('emulator-a:') for name in result_a['groups'][0]))
        self.assertTrue(all(name.startswith('emulator-b:') for name in result_b['groups'][0]))
        self.assertNotEqual(a._lanly_current_plan['uid'], b._lanly_current_plan['uid'])
        a._lanly_planner.record_attempt(a._lanly_current_plan['uid'], a._lanly_current_plan['state'],
                                      a._lanly_current_plan['parties'], event_id='loss-a')
        self.assertNotEqual(self.engine_ready(a)['groups'], result_a['groups'])
        self.assertEqual(self.engine_ready(b)['groups'], result_b['groups'])

    def test_final_automatic_input_gate_cannot_target_another_device_or_a_switched_source(self):
        adb = Mock()
        app = SimpleNamespace(_auto_input_lock=threading.RLock(), stop_event=threading.Event(),
                              _active_serial='emulator-a', adb=adb)
        self.assertFalse(App._send_automatic_input(app, 'tap', 'emulator-b', 1, 2))
        adb.tap.assert_not_called()
        self.assertTrue(App._send_automatic_input(app, 'tap', 'emulator-a', 1, 2))
        adb.tap.assert_called_once_with('emulator-a', 1, 2)
        adb.tap.reset_mock()
        app._team_source_change_pending = True
        self.assertFalse(App._send_automatic_input(app, 'tap', 'emulator-a', 1, 2))
        adb.tap.assert_not_called()

    def test_history_import_is_validated_atomic_and_independent_of_old_client(self):
        a, b = WireClient(), WireClient()
        a.record_attempt(101, state(), [state()['owned_unit_ids'][:5]], event_id='loss-a')
        exported = a.export_history()
        b.import_history(exported)
        exported['contexts'][0]['attempts'].clear()
        self.assertEqual(len(b.export_history()['contexts'][0]['attempts']), 1)
        bad = b.export_history()
        bad['contexts'][0]['attempts'][0]['parties'][0][0] = True
        with self.assertRaises(LanlyDecisionError):
            b.import_history(bad)
        self.assertEqual(len(b.export_history()['contexts'][0]['attempts']), 1)
        a.clear()
        self.assertEqual(len(b.export_history()['contexts']), 1)


_REAL_CHILD = r'''
import json, os, sys, time
from pathlib import Path
from lanly_planner import AsyncLanlyPlanner
from lanly_runtime import _runtimes, close_lanly_runtime
root, shared, index = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
label = 'a' if index == 0 else 'b'
directory = shared / label
directory.mkdir()
metadata = json.loads((root/'integrations/lanly109/models/metadata.json').read_text(encoding='utf-8'))
units = metadata['unit_ids'][index*35:index*35+35]
snapshot = dict(enter_id=42, region=1, block_id=10101, difficulty=5, gold=0,
                owned_unit_ids=units, owned_relic_ids=[], quest_id=metadata['quest_ids'][0], party_count=1)
planner = AsyncLanlyPlanner(root, directory, options={'candidates':16})
def ready():
    deadline = time.monotonic()+35
    while time.monotonic()<deadline:
        result = planner.poll(101,snapshot,'same-run-token')
        if result['action']!='pending':
            if result['action']!='team': raise RuntimeError(str(result))
            return result
        time.sleep(.02)
    raise RuntimeError('real inference timeout')
def publish(name, value):
    target = directory/name
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(value),encoding='utf-8')
    temporary.replace(target)
def wait(path):
    deadline=time.monotonic()+40
    while not path.exists():
        if time.monotonic()>deadline: raise RuntimeError('peer signal timeout')
        time.sleep(.02)
try:
    first=ready()
    runtime=next(iter(_runtimes.values()))
    publish('ready.json',dict(pid=os.getpid(),servicePid=runtime.process.pid,
        endpoint=planner._client.endpoint,configDir=str(runtime.state_dir),
        owned=units,parties=first['parties']))
    wait(shared/'go')
    if index==0:
        planner.record_attempt(101,snapshot,first['parties'],event_id='a-first-loss')
        second=ready()
        if second['parties']==first['parties']: raise RuntimeError('failed team repeated')
        publish('result.json',dict(before=first,after=second,history=planner._client.export_history()))
        close_lanly_runtime(root,directory)
        (shared/'a-closed').touch()
    else:
        if ready()!=first: raise RuntimeError('other instance changed cached team')
        wait(shared/'a-closed')
        snapshot['gold']=1
        fresh=ready()
        if planner._client.export_history()['contexts']: raise RuntimeError('other account loss leaked')
        publish('result.json',dict(before=first,afterPeerClosed=fresh,history=planner._client.export_history(),
                                  ownServiceAlive=runtime.process.poll() is None))
finally:
    close_lanly_runtime(root,directory)
'''


@unittest.skipUnless(os.environ.get('LIMING_LANLY_REAL_ISOLATION') == '1',
                     'set LIMING_LANLY_REAL_ISOLATION=1 for two real native CPU model processes')
class RealProcessLanlyIsolationTests(unittest.TestCase):
    def test_two_real_assistant_processes_have_private_ports_pools_histories_and_lifetimes(self):
        root = Path(__file__).resolve().parents[1]
        shared = (root/'build'/('lanly-isolation-'+uuid4().hex[:10])).resolve()
        self.assertTrue(shared.is_relative_to(root/'build'))
        shared.mkdir(parents=True)
        processes = [subprocess.Popen([sys.executable,'-c',_REAL_CHILD,str(root),str(shared),str(index)],
                     cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) for index in range(2)]
        try:
            deadline=time.monotonic()+40
            while not all((shared/label/'ready.json').is_file() for label in ('a','b')):
                if time.monotonic()>deadline or any(process.poll() is not None for process in processes):
                    self.fail('real process startup failed: '+str([process.poll() for process in processes]))
                time.sleep(.02)
            ready=[json.loads((shared/label/'ready.json').read_text()) for label in ('a','b')]
            self.assertNotEqual(ready[0]['pid'],ready[1]['pid'])
            self.assertNotEqual(ready[0]['servicePid'],ready[1]['servicePid'])
            self.assertNotEqual(ready[0]['endpoint'],ready[1]['endpoint'])
            self.assertNotEqual(ready[0]['configDir'],ready[1]['configDir'])
            self.assertFalse(set(ready[0]['owned']) & set(ready[1]['owned']))
            (shared/'go').touch()
            for process in processes:
                output,_=process.communicate(timeout=45)
                self.assertEqual(process.returncode,0,output.decode('utf-8',errors='replace'))
            a,b=[json.loads((shared/label/'result.json').read_text()) for label in ('a','b')]
            self.assertNotEqual(a['before']['parties'],a['after']['parties'])
            self.assertTrue(set(a['after']['parties'][0]) <= set(ready[0]['owned']))
            self.assertTrue(set(b['afterPeerClosed']['parties'][0]) <= set(ready[1]['owned']))
            self.assertTrue(b['ownServiceAlive'])
            self.assertEqual(b['history']['contexts'],[])
            evidence=dict(status='PASS',ready=ready,firstFailureChangesA=True,
                          bHistoryUnchanged=True,bServiceSurvivesAClosed=True,
                          evidenceDirectory=str(shared))
            (root/'build'/'lanly_multi_instance_audit.json').write_text(
                json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps(evidence),flush=True)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
