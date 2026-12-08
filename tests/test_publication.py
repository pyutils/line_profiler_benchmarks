from pathlib import Path
import tempfile
import unittest

from lpbench.publication import replace_section, choose_overview


class PublicationTests(unittest.TestCase):
    def test_marked_section_preserves_manual_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'README.md'
            path.write_text('# Title\n\n## Quick start\nManual text\n')
            replace_section(path, 'overview', 'First', before='## Quick start')
            replace_section(path, 'overview', 'Second')
            text = path.read_text()
            self.assertTrue(text.startswith('# Title\n'))
            self.assertTrue(text.endswith('## Quick start\nManual text\n'))
            self.assertNotIn('First', text)
            self.assertEqual(text.count('Second'), 1)
            replace_section(path, 'overview', 'Second')
            self.assertEqual(path.read_text(), text)

    def test_overview_selects_one_campaign(self):
        def example(cid, n):
            rows = [{'case': 'tight_loop', 'status': 'ok', 'added_ns_per_unit': 10,
                     'requested_backend': 'auto', 'wrap': 'off', 'tsc': 'auto',
                     'python_index': i, 'target_index': 0} for i in range(n)]
            return {'campaign_id': cid, 'cases': rows, 'rows': rows}, Path(cid)
        a, b = example('a', 2), example('b', 3)
        self.assertEqual(choose_overview([a,b])[0]['campaign_id'], 'b')
        self.assertEqual(choose_overview([a,b], 'a')[0]['campaign_id'], 'a')


if __name__ == '__main__':
    unittest.main()
