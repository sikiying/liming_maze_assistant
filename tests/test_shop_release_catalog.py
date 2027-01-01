"""Page 19 DB fallback must survive distribution to a computer without that DB."""
import copy
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import liming_maze_assistant as app
from release_config import materialize_release_settings, shop_configuration_signature, export_release_config


def combine(payloads):
    result = {}
    for data in payloads.values():
        result.update(data)
    return result


class ShopReleaseCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / 'main.db'
        with closing(sqlite3.connect(self.db)) as con:
            con.execute('CREATE TABLE labyrinth_summon_unit(item_id INTEGER, name TEXT, price INTEGER, summon_type INTEGER, summon_num INTEGER)')
            con.executemany('INSERT INTO labyrinth_summon_unit VALUES(?,?,?,?,?)', [
                (1, '人物甲', 1200, 1, 1), (2, '人物乙', 1800, 2, 1),
                (3, '人物丙', 2800, 3, 1), (4, '数据库新增商品', 3600, 4, 1),
                (5, '非售卖奖励', 99999999, 1, 3)])
            con.commit()
        self.payloads = {
            'system.json': {'database': {'main_db_path': str(self.db)}},
            'shop_character_products.json': {'shop_character_products': [
                {'id': i, 'name': '待填写', 'price': 0} for i in (1, 2, 3, 5, 6)]},
            'relic_catalog.json': {
                'relic_catalog': [{'id': f'r{i}', 'star': i, 'price': price, 'mark': '弱体'}
                                  for i, price in enumerate((1800, 2800, 3800, 9999), 1)],
                'shop_runtime': {'has_discount_node_25': True, 'is_relief_center_10': True},
                'relic_strategies': [{'id': 'score', 'name': '凹分模式',
                    'shop_product_type_ids': ['relic_star_1', 'character_star_1', 'relic_star_2'],
                    'shop_product_type_order': ['character_star_1', 'relic_star_1', 'relic_star_2'],
                    'shop_product_type_selection_explicit': True}]},
        }

    def test_nine_types_and_all_effective_rows_survive_removing_source_database(self):
        original = copy.deepcopy(self.payloads)
        exported, before = materialize_release_settings(self.payloads, self.root)
        self.assertEqual(self.payloads, original)
        self.assertEqual(exported['relic_catalog.json']['shop_runtime'], {})
        self.assertEqual(len(before['types']), 9)
        self.db.unlink()
        app._SHOP_CHARACTER_DB_CACHE.clear()
        after = shop_configuration_signature(combine(exported))
        self.assertEqual(after, before)
        self.assertEqual({row['id'] for row in after['types']}, {
            'relic_star_1', 'relic_star_2', 'relic_star_3', 'relic_star_4', 'relic_mark_weak',
            'character_star_1', 'character_star_2', 'character_star_3', 'character_star_4'})
        rows = {row['id']: row for row in after['characters']}
        self.assertEqual(rows[4]['name'], '数据库新增商品')
        self.assertEqual(rows[4]['price'], 3600)
        self.assertEqual(rows[4]['summon_type'], 4)
        self.assertEqual(rows[5]['star'], 0)
        self.assertEqual(rows[6]['star'], 0)
        self.assertEqual(after['strategies'][0]['list_prices'], [1200, 1800, 2800])

    def test_manual_names_prices_and_explicit_empty_strategy_are_preserved(self):
        row = self.payloads['shop_character_products.json']['shop_character_products'][0]
        row.update(name='我的商品名称', price=1300)
        strategy = self.payloads['relic_catalog.json']['relic_strategies'][0]
        strategy['shop_product_type_ids'] = []
        exported, signature = materialize_release_settings(self.payloads, self.root)
        row = next(row for row in exported['shop_character_products.json']['shop_character_products'] if row['id'] == 1)
        self.assertEqual((row['name'], row['price']), ('我的商品名称', 1300))
        self.assertEqual(row['db_price'], 1200)
        self.assertEqual(signature['strategies'][0]['selected'], [])
        self.assertEqual(signature['strategies'][0]['list_prices'], [])

    def test_unreadable_db_uses_saved_json_instead_of_stale_cached_database_rows(self):
        complete, _ = materialize_release_settings(self.payloads, self.root)
        complete['shop_character_products.json']['shop_character_products'] = [
            row for row in complete['shop_character_products.json']['shop_character_products']
            if row['id'] != 4]
        expected = shop_configuration_signature(combine(complete))
        complete['system.json']['database']['main_db_path'] = str(self.db)
        with patch.object(app.sqlite3, 'connect', side_effect=sqlite3.OperationalError('unable to open database file')):
            exported, actual = materialize_release_settings(complete, self.root)
        self.assertEqual(actual, expected)
        self.assertEqual(exported['system.json']['database']['main_db_path'], '')
        self.assertNotIn(4, {row['id'] for row in actual['characters']})

    def test_incomplete_json_still_reports_unresolved_selected_types(self):
        self.payloads['system.json']['database']['main_db_path'] = str(self.root / 'gone.db')
        with self.assertRaisesRegex(ValueError, 'character_star_1'):
            materialize_release_settings(self.payloads, self.root)
        self.payloads['system.json']['database']['main_db_path'] = str(self.db)
        with closing(sqlite3.connect(self.db)) as con:
            con.execute('DROP TABLE labyrinth_summon_unit')
            con.commit()
        with self.assertRaisesRegex(ValueError, 'character_star_1'):
            materialize_release_settings(self.payloads, self.root)

    def test_missing_db_does_not_block_export_of_existing_json_settings(self):
        self.db.unlink()
        self.payloads['relic_catalog.json']['relic_strategies'][0]['shop_product_type_ids'] = ['relic_star_1']
        original = copy.deepcopy(self.payloads)
        exported, signature = materialize_release_settings(self.payloads, self.root)
        self.assertEqual(self.payloads, original)
        self.assertEqual(exported['system.json']['database']['main_db_path'], '')
        self.assertEqual(signature, shop_configuration_signature(combine(exported)))
        self.assertEqual(signature['strategies'][0]['selected'], ['relic_star_1'])

    def test_no_db_and_unresolved_selected_character_type_is_rejected(self):
        self.payloads['system.json']['database']['main_db_path'] = ''
        with self.assertRaisesRegex(ValueError, 'character_star_1'):
            materialize_release_settings(self.payloads, self.root)

    def test_complete_json_can_be_repacked_without_database(self):
        complete, expected = materialize_release_settings(self.payloads, self.root)
        self.db.unlink()
        app._SHOP_CHARACTER_DB_CACHE.clear()
        source = copy.deepcopy(complete)
        source['system.json']['database']['main_db_path'] = str(self.db)
        repacked, actual = materialize_release_settings(source, self.root)
        self.assertEqual(actual, expected)
        self.assertEqual(repacked, complete)

    def prepare_export(self):
        (self.root / 'config').mkdir()
        for name, data in self.payloads.items():
            (self.root / 'config' / name).write_text(json.dumps(data), encoding='utf-8-sig')
        client = self.root / 'release'
        for name in ('adb/adb.exe', 'priwiki_character_names.json'):
            path = client / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (client / 'reward_icons').mkdir()
        for item in range(1, 7):
            (client / app.shop_character_icon_relpath(item)).touch()
        return client

    def test_export_writes_latest_page19_json_and_keeps_source_file_unmodified(self):
        client = self.prepare_export()
        original = (self.root / 'config/shop_character_products.json').read_bytes()
        report = export_release_config(self.root, client)
        self.assertEqual(report['shop_types'], 9)
        manifest = json.loads((client / 'release_config_manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(manifest['shop_catalog']['types']), 9)
        self.assertEqual(manifest['config_sha256']['shop_character_products.json'],
                         hashlib.sha256((client / 'config/shop_character_products.json').read_bytes()).hexdigest())
        self.assertEqual((self.root / 'config/shop_character_products.json').read_bytes(), original)
        shipped = json.loads((client / 'config/shop_character_products.json').read_text(encoding='utf-8'))
        self.assertEqual(next(r for r in shipped['shop_character_products'] if r['id'] == 4)['price'], 3600)

    def test_export_with_missing_db_preserves_json_and_does_not_copy_database_files(self):
        self.payloads, expected = materialize_release_settings(self.payloads, self.root)
        self.payloads['system.json']['database']['main_db_path'] = str(self.root / 'gone.db')
        client = self.prepare_export()
        originals = {file: file.read_bytes() for file in (self.root / 'config').glob('*.json')}
        report = export_release_config(self.root, client)
        self.assertEqual(report['shop_types'], len(expected['types']))
        self.assertEqual(report['character_products'], len(expected['characters']))
        data = combine({file.name: json.loads(file.read_text(encoding='utf-8'))
                        for file in (client / 'config').glob('*.json')})
        self.assertEqual(shop_configuration_signature(data), expected)
        self.assertEqual(data['database']['main_db_path'], '')
        self.assertTrue(self.db.is_file())
        self.assertFalse([file for file in client.rglob('*')
                          if file.suffix.lower() in {'.db', '.sqlite', '.sqlite3'}])
        for file, content in originals.items():
            self.assertEqual(file.read_bytes(), content)

    def test_database_only_product_without_thumbnail_is_kept_and_reported(self):
        client = self.prepare_export()
        icon = app.shop_character_icon_relpath(4)
        (client / icon).unlink()
        report = export_release_config(self.root, client)
        self.assertEqual(report['shop_types'], 9)
        self.assertEqual(report['missing_optional_catalog_icons'], [icon])
        rows = json.loads((client / 'config/shop_character_products.json').read_text(encoding='utf-8'))
        self.assertEqual(next(r for r in rows['shop_character_products'] if r['id'] == 4)['price'], 3600)

    def test_missing_configured_product_thumbnail_still_stops_export(self):
        client = self.prepare_export()
        (client / app.shop_character_icon_relpath(1)).unlink()
        with self.assertRaisesRegex(ValueError, 'missing release resource'):
            export_release_config(self.root, client)

    def test_opt_in_keeps_db_backed_product_without_standard_thumbnail_and_preserves_source(self):
        client = self.prepare_export()
        originals = {path: path.read_bytes() for path in (self.root / 'config').glob('*.json')}
        icon = app.shop_character_icon_relpath(1)
        (client / icon).unlink()
        report = export_release_config(self.root, client, allow_missing_catalog_thumbnails=True)
        self.assertIn(icon, report['missing_optional_catalog_icons'])
        rows = json.loads((client / 'config/shop_character_products.json').read_text(encoding='utf-8'))
        row = next(item for item in rows['shop_character_products'] if item['id'] == 1)
        self.assertTrue(row['icon_optional'])
        self.assertTrue(row['name'])
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)

    def test_opt_in_does_not_allow_missing_custom_product_thumbnail(self):
        client = self.prepare_export()
        source = self.root / 'config/shop_character_products.json'
        data = json.loads(source.read_text(encoding='utf-8-sig'))
        data['shop_character_products'][0]['icon'] = 'assets/custom_missing.png'
        source.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'missing release resource'):
            export_release_config(self.root, client, allow_missing_catalog_thumbnails=True)


if __name__ == '__main__':
    unittest.main()
