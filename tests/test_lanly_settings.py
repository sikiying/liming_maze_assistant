"""Settings reject ambiguous values; probing never reconfigures active models."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import Mock

from lanly_settings import (DEFAULT_SETTINGS, check_lanly_service, runtime_options,
                            validate_endpoint, validate_settings)
from lanly_team_decision import LanlyDecisionError
from lanly_runtime import LanlyRuntimeError


class LanlySettingsTests(unittest.TestCase):
    def test_ui_strings_normalize_without_mutating_monitor_or_retaining_other_settings(self):
        source = dict(lanly_candidates=' 128 ', lanly_threads='3', lanly_use_gpu=True,
                      lanly_third_boss_party_count='2', lanly_on_limit='manual',
                      battle_failure_retry_limit='0', lanly_endpoint=' http://localhost:8081/ ',
                      unrelated='SECRET')
        before = deepcopy(source)
        result = validate_settings(source)
        self.assertEqual(source, before)
        self.assertEqual(result, dict(lanly_candidates=128, lanly_threads=3, lanly_use_gpu=True,
                         lanly_third_boss_party_count=2, lanly_on_limit='manual',
                         battle_failure_retry_limit=0, lanly_endpoint='http://localhost:8081'))
        self.assertEqual(set(result), set(DEFAULT_SETTINGS))
        self.assertEqual(runtime_options(source), dict(candidates=128,threads=3,use_gpu=True,
                         third_boss_party_count=2,on_limit='manual',max_retries=0))

    def test_empty_monitor_uses_portable_defaults(self):
        self.assertEqual(validate_settings({}), DEFAULT_SETTINGS)
        self.assertEqual(runtime_options({})['on_limit'], 'restart')
        self.assertEqual(validate_endpoint(''), '')

    def test_invalid_numbers_and_booleans_never_silently_coerce(self):
        for name in ('lanly_candidates','lanly_threads','lanly_third_boss_party_count','battle_failure_retry_limit'):
            for value in (True,False,1.5,float('nan'),float('inf'),'1.0','1e2','-1','+1','１',''):
                with self.subTest(name=name,value=value), self.assertRaises(LanlyDecisionError):
                    validate_settings({name:value})
        for name,value in [('lanly_candidates',0),('lanly_candidates',1025),
                           ('lanly_candidates',129),
                           ('lanly_threads',0),('lanly_threads',65),
                           ('lanly_third_boss_party_count',4),('battle_failure_retry_limit',100),
                           ('lanly_use_gpu','False'),('lanly_use_gpu',1),('lanly_on_limit','unknown')]:
            with self.subTest(name=name,value=value), self.assertRaises(LanlyDecisionError):
                validate_settings({name:value})

    def test_endpoint_supports_http_https_exact_path_and_ipv6(self):
        for source,expected in [
            ('HTTP://LOCALHOST:8081/', 'http://localhost:8081'),
            ('https://model.example/labyrinth/decision', 'https://model.example/labyrinth/decision'),
            ('http://[::1]:8081/', 'http://[::1]:8081'),
            ('http://例子.test/', 'http://xn--fsqu00a.test'),
        ]:
            with self.subTest(source=source):
                self.assertEqual(validate_endpoint(source),expected)

    def test_credentials_query_fragment_control_and_invalid_urls_are_rejected_without_echo(self):
        for value in ('http://name:SECRET@host','https://host?token=SECRET','http://host/#SECRET',
                      'http://host/path','ftp://host','http://host:0','http://host:65536',
                      'http://host:bad','http://[::1','http://local host','http://host\nSECRET',
                      '//host','http://host?','http://host#',None):
            with self.subTest(value=value), self.assertRaises(LanlyDecisionError) as error:
                validate_endpoint(value)
            self.assertNotIn('SECRET',str(error.exception))


class LanlyServiceCheckTests(unittest.TestCase):
    def dependencies(self):
        client = Mock()
        client.decide.return_value = dict(action='team',parties=[[100101,100201,100301,100401,100501]])
        factory = Mock(return_value=client)
        runtime = Mock(return_value='http://127.0.0.1:18081/labyrinth/decision')
        closer = Mock()
        return client,factory,runtime,closer

    def test_draft_probe_uses_separate_uuid_namespace_and_closes_only_its_own_runtime(self):
        client,factory,runtime,closer = self.dependencies()
        monitor = dict(DEFAULT_SETTINGS,lanly_threads=4,lanly_on_limit='manual')
        before = deepcopy(monitor)
        result = check_lanly_service('program','active-state',monitor,
                    client_factory=factory,runtime_factory=runtime,runtime_closer=closer)
        self.assertTrue(result['ready'])
        self.assertEqual(result['mode'],'bundled')
        self.assertEqual(result['tested_unit_count'],8)
        probe_dir = runtime.call_args.args[1]
        self.assertTrue(probe_dir.is_relative_to(Path('active-state')/'service-checks'))
        self.assertNotEqual(probe_dir,Path('active-state'))
        closer.assert_called_once_with('program',probe_dir)
        self.assertEqual(runtime.call_args.kwargs['options']['threads'],4)
        self.assertEqual(monitor,before)
        factory.assert_called_once_with(endpoint='http://127.0.0.1:18081/labyrinth/decision',timeout=30)
        uid,snapshot = client.decide.call_args.args
        self.assertEqual(uid,1)
        self.assertEqual(snapshot['party_count'],1)
        self.assertEqual(snapshot['owned_unit_ids'],[100101,100201,100301,100401,100501,100601,100701,100801])

    def test_custom_endpoint_does_not_start_stop_or_reconfigure_bundled_service(self):
        client,factory,runtime,closer = self.dependencies()
        result = check_lanly_service('program','active-state',{'lanly_endpoint':'http://localhost:8081/'},
                    client_factory=factory,runtime_factory=runtime,runtime_closer=closer)
        self.assertEqual(result['mode'],'custom')
        runtime.assert_not_called()
        closer.assert_not_called()
        factory.assert_called_once_with(endpoint='http://localhost:8081',timeout=30)

    def test_protocol_noop_is_not_reported_as_successful_inference_and_probe_still_closes(self):
        client,factory,runtime,closer = self.dependencies()
        client.decide.return_value = {'action':'noop'}
        with self.assertRaisesRegex(LanlyDecisionError,'未返回测试队伍'):
            check_lanly_service('program','active-state',{},
                client_factory=factory,runtime_factory=runtime,runtime_closer=closer)
        closer.assert_called_once()

    def test_failed_startup_also_closes_only_probe_and_hides_internal_exception_text(self):
        client,factory,runtime,closer = self.dependencies()
        runtime.side_effect = RuntimeError('SECRET')
        with self.assertRaises(LanlyDecisionError) as error:
            check_lanly_service('program','active-state',{},
                client_factory=factory,runtime_factory=runtime,runtime_closer=closer)
        self.assertNotIn('SECRET',str(error.exception))
        closer.assert_called_once_with('program',runtime.call_args.args[1])
        factory.assert_not_called()

    def test_local_config_failure_shows_specific_diagnostic_without_retrying(self):
        client,factory,runtime,closer = self.dependencies()
        runtime.side_effect = LanlyRuntimeError('Invalid labyrinth config: 首领目标队伍数应为 1 或 3')
        with self.assertRaisesRegex(LanlyDecisionError, '首领目标队伍数应为 1 或 3') as caught:
            check_lanly_service('program', 'active-state', {}, client_factory=factory,
                                runtime_factory=runtime, runtime_closer=closer)
        self.assertFalse(caught.exception.retryable)
        runtime.assert_called_once()
        closer.assert_called_once()
        factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
