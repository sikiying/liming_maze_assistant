"""CN DB labels must keep profession scoring and portable exports usable."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from config_data_sync import validate_dataset
from liming_maze_assistant import ConfigManager, PROFESSION_DB_NAME_MAP
from release_config import portable_config


CN_NAMES = ('攻击型', '破防型', '增益型', '减益型', '强化型', '治疗型', '坦克型', '干扰型')
LOCAL_NAMES = ('输出', '破防', '增益', '弱体', '充能', '治疗', '坦克', '干扰')


def roles():
    return [dict(unit_id=str(1001+i), name='角色'+str(i), profession=profession, weight=17.5+i)
            for i, profession in enumerate(CN_NAMES)]


class RoleProfessionTests(unittest.TestCase):
    def test_portable_and_cloud_exports_normalize_cn_labels_without_editing_source(self):
        source = {'roles': roles(), 'owned_role_keys': ['private']}
        before = copy.deepcopy(source)
        exported = portable_config('role_weights.json', source)
        self.assertEqual([r['profession'] for r in exported['roles']], list(LOCAL_NAMES))
        self.assertEqual([r['weight'] for r in exported['roles']], [r['weight'] for r in source['roles']])
        self.assertEqual(validate_dataset('roles', source['roles']), exported['roles'])
        self.assertEqual(source, before)

    def test_saved_cn_configuration_loads_as_same_roles_and_weights_with_valid_professions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'config').mkdir()
            (root/'config/role_weights.json').write_text(json.dumps({'roles': roles()}), encoding='utf-8')
            config = ConfigManager(root/'liming_maze_config.json')
            self.assertEqual([r['profession'] for r in config.data['roles']], list(LOCAL_NAMES))
            for old, new in zip(roles(), config.data['roles']):
                self.assertEqual({k:v for k,v in old.items() if k!='profession'},
                                 {k:v for k,v in new.items() if k!='profession'})

    def test_database_import_mapping_accepts_cn_jp_and_english_labels_and_rejects_unknown(self):
        self.assertEqual([PROFESSION_DB_NAME_MAP[name] for name in CN_NAMES], list(LOCAL_NAMES))
        self.assertEqual(PROFESSION_DB_NAME_MAP['ブースター'], '充能')
        self.assertEqual(PROFESSION_DB_NAME_MAP['Attacker'], '输出')
        with self.assertRaises(ValueError):
            validate_dataset('roles', [dict(roles()[0], profession='未知职业')])


if __name__ == '__main__':
    unittest.main()
