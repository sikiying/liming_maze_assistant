"""Transient services can recover; obsolete or dripping responses stay bounded."""
import json
import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

from lanly_planner import AsyncLanlyPlanner
from lanly_team_decision import LanlyDecisionError, LanlyTeamDecisionClient
from tests.test_lanly_team_decision import PARTY, state


class PlannerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock=[0.]
        self.client=Mock()
        self.planner=AsyncLanlyPlanner('program','state',endpoint='http://127.0.0.1:8081',
            client_factory=Mock(return_value=self.client),clock=lambda:self.clock[0])

    def ready(self):
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            result=self.planner.poll(101,state(),'run')
            if result['action']!='pending':
                return result
            time.sleep(.001)
        self.fail('worker did not complete')

    def test_transient_service_recovers_after_cooldown_without_new_game_input(self):
        self.client.decide.side_effect=[LanlyDecisionError('service unavailable',retryable=True),
                                        {'action':'team','parties':[PARTY]}]
        first=self.ready()
        self.assertIn('2秒',first['message'])
        for _ in range(50):
            self.assertEqual(self.ready(),first)
        self.assertEqual(self.client.decide.call_count,1)
        self.clock[0]=2
        self.assertEqual(self.ready()['action'],'team')
        self.assertEqual(self.client.decide.call_count,2)

    def test_transient_retry_budget_is_finite_and_explicit_invalidation_resets_it(self):
        self.client.decide.side_effect=LanlyDecisionError('service unavailable',retryable=True)
        self.ready()
        self.clock[0]=2
        self.ready()
        self.clock[0]=6
        result=self.ready()
        self.assertIn('连续3次失败',result['message'])
        self.assertIn('第27页',result['message'])
        self.clock[0]=1000
        self.assertEqual(self.ready(),result)
        self.assertEqual(self.client.decide.call_count,3)
        self.planner.invalidate()
        self.assertIn('2秒',self.ready()['message'])
        self.assertEqual(self.client.decide.call_count,4)
        self.client.clear.assert_not_called()

    def test_protocol_failure_and_manual_decisions_never_retry(self):
        for reply in ({'action':'manual'},{'action':'noop'},{'action':'retry_run'},
                      LanlyDecisionError('invalid input')):
            with self.subTest(reply=reply):
                self.planner.invalidate()
                self.client.decide.reset_mock()
                if isinstance(reply,Exception):
                    self.client.decide.side_effect=reply
                else:
                    self.client.decide.side_effect=None
                    self.client.decide.return_value=reply
                result=self.ready()
                self.clock[0]+=1000
                self.assertEqual(self.ready(),result)
                self.assertEqual(self.client.decide.call_count,1)


class InterruptibleSocket:
    def __init__(self):
        self.cancelled=threading.Event()
        self.shutdowns=0

    def shutdown(self,_how):
        self.shutdowns+=1
        self.cancelled.set()

    def settimeout(self,_timeout):
        pass


class ConnectionWithClosedHeader:
    def __init__(self,*,blocked=False,dripping=False):
        self.original_socket=InterruptibleSocket()
        self.sock=None
        self.entered=threading.Event()
        self.blocked,self.dripping=blocked,dripping
        self.closed=False

    def connect(self):
        self.sock=self.original_socket

    def request(self,_method,_path,*,body,headers):
        self.body=json.loads(body)

    def getresponse(self):
        self.sock=None  # http.client does this for Connection: close.
        return self

    status=200

    def read(self,_limit):
        self.entered.set()
        if self.blocked and self.original_socket.cancelled.wait(4):
            raise OSError('interrupted retained response socket')
        if self.dripping:
            # Each receive-like wait is shorter than socket timeout, but the
            # complete body takes two seconds without the total deadline.
            for _ in range(8):
                if self.original_socket.cancelled.wait(.25):
                    raise OSError('interrupted slow body')
        return json.dumps({'request_id':self.body['request_id'],'action':'team','parties':[PARTY]}).encode()

    def close(self):
        self.closed=True


class HttpCancellationTests(unittest.TestCase):
    def test_windows_buffered_recv_is_closed_even_if_shutdown_does_not_wake_it(self):
        old,new=ConnectionWithClosedHeader(blocked=True),ConnectionWithClosedHeader()
        old.original_socket.shutdown=Mock()  # Windows can keep recv pending.
        old.original_socket.detach=Mock(side_effect=[987654,-1])
        self.addCleanup(old.original_socket.cancelled.set)
        def close_handle(handle):
            self.assertEqual(handle,987654)
            old.original_socket.cancelled.set()
        with patch('lanly_team_decision.http.client.HTTPConnection',side_effect=[old,new]), \
                patch('lanly_team_decision.socket.close',side_effect=close_handle) as close:
            planner=AsyncLanlyPlanner('program','state',endpoint='http://127.0.0.1:8081')
            planner.poll(101,state(),'old')
            self.assertTrue(old.entered.wait(1))
            deadline=time.monotonic()+1.5
            while time.monotonic()<deadline:
                result=planner.poll(101,state(enter_id=43),'new')
                if result['action']!='pending':
                    break
                time.sleep(.001)
            self.assertEqual(result['action'],'team',result)
            close.assert_called_once_with(987654)
            self.assertTrue(old.closed)

    def test_changed_game_state_interrupts_retained_response_socket_and_unblocks_single_worker(self):
        old,new=ConnectionWithClosedHeader(blocked=True),ConnectionWithClosedHeader()
        self.addCleanup(old.original_socket.cancelled.set)
        with patch('lanly_team_decision.http.client.HTTPConnection',side_effect=[old,new]):
            planner=AsyncLanlyPlanner('program','state',endpoint='http://127.0.0.1:8081')
            planner.poll(101,state(),'run-a')
            self.assertTrue(old.entered.wait(1))
            self.assertIsNone(old.sock)
            self.assertEqual(planner.poll(101,state(enter_id=43),'run-b')['action'],'pending')
            deadline=time.monotonic()+1.5
            while time.monotonic()<deadline:
                result=planner.poll(101,state(enter_id=43),'run-b')
                if result['action']!='pending':
                    break
                time.sleep(.001)
            self.assertEqual(result['action'],'team',result)
            self.assertGreater(old.original_socket.shutdowns,0)
            self.assertTrue(old.closed)
            self.assertTrue(new.closed)
            self.assertFalse(planner._client._active_requests)

    def test_slow_dripping_body_cannot_extend_total_request_deadline(self):
        connection=ConnectionWithClosedHeader(dripping=True)
        started=time.monotonic()
        with patch('lanly_team_decision.http.client.HTTPConnection',return_value=connection):
            client=LanlyTeamDecisionClient(timeout=1)
            with self.assertRaisesRegex(LanlyDecisionError,'总时限') as error:
                client.decide(101,state())
        self.assertTrue(error.exception.retryable)
        self.assertLess(time.monotonic()-started,1.8)
        self.assertTrue(connection.closed)
        self.assertFalse(client._active_requests)

    @unittest.skipUnless(os.environ.get('LIMING_LANLY_REAL_HTTP')=='1',
                         'controlled localhost HTTP probe is opt-in')
    def test_real_response_cancel_and_total_deadline(self):
        import http.server
        entered,release=threading.Event(),threading.Event()
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if body['enter_id']==42:
                    entered.set()
                    release.wait(4)
                payload=json.dumps({'action':'team','parties':[PARTY],
                                    'request_id':body['request_id']}).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(payload)))
                self.send_header('Connection','close')
                self.end_headers()
                try:
                    if body['enter_id']==44:
                        chunk=max(1,len(payload)//8)
                        for n in range(0,len(payload),chunk):
                            self.wfile.write(payload[n:n+chunk])
                            self.wfile.flush()
                            time.sleep(.25)
                    else:
                        self.wfile.write(payload)
                except OSError:
                    pass
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.daemon_threads=True
        threading.Thread(target=server.serve_forever,daemon=True).start()
        endpoint='http://127.0.0.1:'+str(server.server_port)
        planner=AsyncLanlyPlanner('program','state',endpoint=endpoint)
        try:
            planner.poll(101,state(enter_id=42))
            self.assertTrue(entered.wait(2))
            started=time.monotonic()
            while time.monotonic()-started<1.5:
                result=planner.poll(101,state(enter_id=43))
                if result['action']!='pending':
                    break
                time.sleep(.005)
            self.assertEqual(result['action'],'team',result)
            self.assertLess(time.monotonic()-started,1.5)
            started=time.monotonic()
            client=LanlyTeamDecisionClient(endpoint=endpoint,timeout=1)
            with self.assertRaises(LanlyDecisionError) as error:
                client.decide(101,state(enter_id=44))
            self.assertTrue(error.exception.retryable)
            self.assertLess(time.monotonic()-started,1.5)
        finally:
            release.set()
            planner.invalidate()
            server.shutdown()
            server.server_close()


if __name__=='__main__':
    unittest.main()
