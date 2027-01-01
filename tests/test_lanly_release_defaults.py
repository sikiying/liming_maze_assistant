"""Page 27 release seeds are complete, portable, and never overwrite user GPU."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from lanly_settings import DEFAULT_SETTINGS
from release_config import portable_config, export_release_config, validate_release_config
from user_storage import initialize_user_storage


class LanlyReleaseDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.directory=self.enterContext(tempfile.TemporaryDirectory())
        self.root=Path(self.directory)

    def export(self,monitor=None,gpu=None):
        source=self.root/'source'
        (source/'config').mkdir(parents=True,exist_ok=True)
        if monitor is not None:
            (source/'config/system.json').write_text(json.dumps({'monitor':monitor}),encoding='utf-8')
        if gpu is not None:
            (source/'config/lanly_gpu.json').write_text(json.dumps(gpu),encoding='utf-8')
        client=self.root/'release'
        for name in ('adb/adb.exe','priwiki_character_names.json'):
            path=client/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.touch()
        original={path.name:path.read_bytes() for path in (source/'config').glob('*.json')}
        result=export_release_config(source,client)
        self.assertEqual({path.name:path.read_bytes() for path in (source/'config').glob('*.json')},original)
        return client,result

    def test_portable_page27_preserves_saved_model_policy_and_forces_safe_installation_defaults(self):
        original={'monitor':dict(lanly_candidates=128,lanly_threads=4,lanly_use_gpu=True,
            lanly_third_boss_party_count=2,lanly_on_limit='manual',battle_failure_retry_limit=7,
            lanly_endpoint='https://PRIVATE-SERVICE.example/decision?token=PRIVATE-TOKEN',
            team_decision_source='native',unrelated=123)}
        before=deepcopy(original)
        monitor=portable_config('system.json',original)['monitor']
        self.assertEqual(original,before)
        self.assertEqual({key:monitor[key] for key in DEFAULT_SETTINGS},dict(DEFAULT_SETTINGS,
            lanly_candidates=128,lanly_threads=4,lanly_third_boss_party_count=2,
            lanly_on_limit='manual',battle_failure_retry_limit=7))
        self.assertEqual(monitor['team_decision_source'],'lanly109')
        self.assertEqual(monitor['unrelated'],123)
        self.assertNotIn('PRIVATE',json.dumps(monitor))

    def test_missing_page27_fields_are_filled_and_invalid_saved_numeric_policy_is_rejected(self):
        monitor=portable_config('system.json',{'monitor':{}})['monitor']
        self.assertEqual({key:monitor[key] for key in DEFAULT_SETTINGS},DEFAULT_SETTINGS)
        for key,value in (('lanly_candidates',0),('lanly_candidates',129),('lanly_threads',True),
                          ('lanly_third_boss_party_count',4),('lanly_on_limit','bad')):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError,'第27页'):
                portable_config('system.json',{'monitor':{key:value}})

    def test_actual_export_always_contains_full_page27_and_explicit_false_shared_gpu_seed(self):
        client,result=self.export({'lanly_candidates':96,'lanly_use_gpu':True},
                                  {'schemaVersion':1,'useGpu':True,'unused':'private'})
        monitor=json.loads((client/'config/system.json').read_text(encoding='utf-8'))['monitor']
        self.assertEqual(monitor['lanly_candidates'],96)
        self.assertTrue(set(DEFAULT_SETTINGS).issubset(monitor))
        self.assertEqual(json.loads((client/'config/lanly_gpu.json').read_text()),
                         {'schemaVersion':1,'useGpu':False})
        self.assertTrue(result['lanly_settings_checked'])
        self.assertFalse(result['lanly_gpu_default'])
        manifest=json.loads((client/'release_config_manifest.json').read_text(encoding='utf-8'))
        self.assertIn('system.json',manifest['config_sha256'])
        self.assertIn('lanly_gpu.json',manifest['config_sha256'])

    def test_export_with_no_source_system_still_seeds_page27_and_shared_switch(self):
        client,_=self.export()
        monitor=json.loads((client/'config/system.json').read_text(encoding='utf-8'))['monitor']
        self.assertEqual({key:monitor[key] for key in DEFAULT_SETTINGS},DEFAULT_SETTINGS)
        self.assertEqual(monitor['team_decision_source'],'lanly109')

    def test_release_gate_rejects_missing_page27_field_or_enabled_gpu_seed(self):
        client,_=self.export({})
        path=client/'config/system.json'
        original=json.loads(path.read_text(encoding='utf-8'))
        broken=deepcopy(original)
        broken['monitor'].pop('lanly_threads')
        path.write_text(json.dumps(broken),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'第27页'):
            validate_release_config(client)
        path.write_text(json.dumps(original),encoding='utf-8')
        (client/'config/lanly_gpu.json').write_text('{'+'"schemaVersion":1,"useGpu":true'+'}',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'全局 GPU'):
            validate_release_config(client)

    def test_new_release_defaults_do_not_replace_existing_user_shared_gpu_or_page27_settings(self):
        client,_=self.export({})
        user=self.root/'user'
        (user/'config').mkdir(parents=True)
        saved_gpu={'schemaVersion':1,'useGpu':True}
        saved_monitor=dict(DEFAULT_SETTINGS,lanly_use_gpu=True,lanly_candidates=512,
                           lanly_endpoint='http://localhost:19001',team_decision_source='native')
        (user/'config/lanly_gpu.json').write_text(json.dumps(saved_gpu),encoding='utf-8')
        (user/'config/system.json').write_text(json.dumps({'monitor':saved_monitor}),encoding='utf-8')
        initialize_user_storage(client,destination=user,legacy_home=self.root/'no-legacy',include_siblings=False)
        self.assertEqual(json.loads((user/'config/lanly_gpu.json').read_text()),saved_gpu)
        self.assertEqual(json.loads((user/'config/system.json').read_text())['monitor'],saved_monitor)


if __name__=='__main__':
    unittest.main()
