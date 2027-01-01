from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import battle_analysis_app as app
from battle_analysis_presets import build_flexible_presets
from test_battle_analysis_presets import MemoryStore


class HeadlessAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.db = self.root / 'analysis.sqlite3'
        self.presets = self.root / 'presets'

    def run_app(self, extra=()):
        output = io.StringIO()
        with redirect_stdout(output):
            code = app.main(['--headless', '--db', str(self.db), '--export-presets', str(self.presets), *extra])
        return code, [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]

    def test_empty_database_exports_stats_without_creating_empty_formation_files(self):
        stats = self.root / 'stats'
        code, messages = self.run_app(['--export', str(stats)])
        self.assertEqual(code, 0)
        self.assertTrue(any(message.get('status') == 'empty' and message['preset_count'] == 0 for message in messages))
        self.assertFalse(self.presets.exists())
        self.assertTrue(list(stats.glob('*.csv')))

    def test_empty_result_keeps_existing_export_and_does_not_call_writer(self):
        self.presets.mkdir()
        existing = self.presets / 'team_presets.json'
        existing.write_bytes(b'existing user export')
        with patch.object(app, 'write_export_bundle') as writer:
            code, _ = self.run_app()
        self.assertEqual(code, 0)
        writer.assert_not_called()
        self.assertEqual(existing.read_bytes(), b'existing user export')

    def test_valid_nonempty_formation_export_still_writes_the_bundle(self):
        records = MemoryStore()
        records.add(game=12)
        records.add((6, 2, 3, 4, 5), game=14)
        result = build_flexible_presets(records)
        with patch.object(app, 'build_flexible_presets', return_value=result):
            code, messages = self.run_app()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.presets / 'team_presets.json').read_text(encoding='utf-8'))['preset_teams'], result['payload']['preset_teams'])
        self.assertTrue((self.presets / 'formation_manifest.json').is_file())
        self.assertTrue(any(message.get('preset_count') == 1 for message in messages))

    def test_expected_export_error_returns_error_status_and_releases_database(self):
        with patch.object(app, 'build_flexible_presets', side_effect=ValueError('invalid export options')):
            code, messages = self.run_app()
        self.assertEqual(code, 2)
        self.assertEqual(messages[-1], {'status': 'error', 'message': 'invalid export options'})
        self.db.rename(self.root / 'closed.sqlite3')


if __name__ == '__main__':
    unittest.main()
