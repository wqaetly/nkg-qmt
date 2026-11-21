import copy
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from qmt import journal


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / 'journal.db'
        self.clock = patch('qmt.journal.now_cn', return_value=journal.instant('2025-02-02T09:00:00+08:00')).start()
        self.addCleanup(patch.stopall)

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            journal.main(['--db', str(self.db), *map(str, args)])
        return json.loads(out.getvalue())

    def rejected(self, *args):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            self.run_cli(*args)
        self.assertNotEqual(caught.exception.code, 0)
        self.assertRegex(err.getvalue(), r'[\u4e00-\u9fff]')

    def save(self, name, obj):
        path = self.root / name
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
        return path

    def test_prediction_is_immutable_and_observations_are_dated(self):
        key = '2025-02-02'
        forecast = dict(date=key, sentence='测试指数收盘值将低于阈值。', basis='测试源前收 12', expected='收盘低于 10',
                        falsifier='收盘大于或等于 10', due_at='2025-02-03T15:00:00+08:00')
        added = self.run_cli('daily-add', '--input', self.save('daily.json', forecast))
        self.rejected('daily-add', '--input', self.save('other.json', dict(forecast, sentence='改写')))  # same DB, new connection
        self.rejected('daily-add', '--input', self.save('other.json', dict(forecast, date='2025-02-01')))
        self.assertFalse(self.run_cli('daily-due')['items'])
        evidence = dict(observed_at='2025-02-03T15:01:00+08:00', source='close.json',
                        observation='测试收盘记录待更正，不能比较。', outcome='inconclusive')
        review_file = self.save('review.json', evidence)
        note = self.save('close.json', {'status': 'awaiting_correction'})
        args = ('daily-review', '--date', key, '--input', review_file)
        self.rejected(*args)  # future data cannot resolve a forecast now
        self.clock.return_value = journal.instant('2025-02-03T16:00:00+08:00')
        self.assertEqual(len(self.run_cli('daily-due')['items']), 1)
        first = self.run_cli(*args)
        self.assertEqual(first['source_sha256'], hashlib.sha256(note.read_bytes()).hexdigest())
        self.assertEqual(len(self.run_cli('daily-due')['items']), 1)  # no evidence of either result yet
        self.rejected(*args)  # duplicate observation
        self.save('review.json', dict(evidence, observed_at='2025-02-03T15:10:00+08:00',
                                      outcome='refuted', observation='更正记录：收盘为 11，不低于 10。', source='revised.json'))
        self.rejected(*args)  # missing local source
        self.save('revised.json', {'close': 11})
        self.run_cli(*args)
        self.rejected(*args)  # completed reviews cannot be overwritten
        self.assertFalse(self.run_cli('daily-due')['items'])
        item, = self.run_cli('daily-list')['items']
        self.assertEqual([r['outcome'] for r in item.pop('reviews')], ['inconclusive', 'refuted'])
        self.assertEqual(item, added)

    def snapshot_and_report(self):
        holding = dict(kind='holding', account_id='别名甲', position={'quantity': '10'}, market='CN',
                       name='测试甲', symbol='000001.SZ', currency='CNY', asset_type='stock', identity_status='verified')
        watch = dict(kind='watch', market='US', name='测试乙', symbol='TEST', currency='USD',
                     asset_type='stock', identity_status='verified')
        snapshot = dict(schema_version=1, captured_at='2025-02-01T15:20:00+08:00',
                        accounts=[{'id': '别名甲'}, {'id': '别名乙'}], entries=[holding, dict(holding, account_id='别名乙'), watch])
        path = self.save('current.json', snapshot)
        info = self.run_cli('snapshot-id', '--snapshot', path)
        self.assertFalse(self.db.exists())
        items = []
        for entry in (holding, watch):
            item = dict.fromkeys(journal.SECURITY_FIELDS, '演练文本')
            item.update({k: entry[k] for k in ('symbol', 'name', 'market')})
            item.update(condition='毛利率连续两季下降', next_review='年度报告披露时', sources=[])
            items.append(item)
        report = dict(status='complete', expected_symbols=info['verified_symbols'], securities=items,
                      generated_at='2025-02-01T16:10:00+08:00', as_of='演练资料截止 2025-02-01', decision='维持观察',
                      snapshot_sha256=info['snapshot_sha256'])
        return path, snapshot, report

    def test_import_history_survives_changes_to_input_and_orders_by_report_time(self):
        path, snapshot, report = self.snapshot_and_report()
        later = copy.deepcopy(report)
        later.update(generated_at='2025-02-02T08:00:00+08:00')
        later['securities'][0]['action'] = '优先复核'
        args = ('report-import', '--snapshot', path, '--report', self.root / 'report.json')
        self.save('report.json', later)
        result = self.run_cli(*args)
        self.assertEqual((result['symbol_count'], result['holding_count'], result['watch_count']), (2, 2, 1))
        self.rejected(*args)
        self.save('report.json', dict(later, decision='修改原结论'))
        self.rejected(*args)  # conflicting version at same instant
        self.save('report.json', report)
        self.run_cli(*args)
        snapshot['entries'][0]['position']['quantity'] = '99'
        self.save('current.json', snapshot)
        history = self.run_cli('security-history', '--symbol', '000001.SZ')['items']
        self.assertEqual(len(history), 2)
        baseline, changed = history
        self.assertIsNone(baseline['conclusion_changed'])
        self.assertTrue(changed['conclusion_changed'])
        self.assertEqual(changed['previous_conclusion']['action'], baseline['security']['action'])
        self.assertEqual(changed['security']['condition'], '毛利率连续两季下降')
        self.assertEqual(changed['security']['next_review'], '年度报告披露时')
        self.assertEqual({e['account_id'] for e in changed['entries']}, {'别名甲', '别名乙'})
        self.assertEqual(changed['entries'][0]['position']['quantity'], '10')
        watch = self.run_cli('security-history', '--symbol', 'TEST')['items']
        self.assertEqual(watch[1]['entries'][0]['kind'], 'watch')
        self.assertNotIn('position', watch[1]['entries'][0])
        self.assertFalse(watch[1]['conclusion_changed'])

    def test_reject_wrong_snapshot_partial_duplicate_and_mismatched_reports_atomically(self):
        path, snapshot, report = self.snapshot_and_report()
        args = ('report-import', '--snapshot', path, '--report', self.root / 'report.json')
        for bad in [dict(report, status='partial'), dict(report, expected_symbols=['TEST', 'TEST']),
                    dict(report, securities=report['securities'][:1]),
                    dict(report, securities=[report['securities'][0], dict(report['securities'][1], name='另一家公司')]),
                    dict(report, securities=[report['securities'][0], dict(report['securities'][1], market='HK')])]:
            self.save('report.json', bad)
            self.rejected(*args)
            self.assertFalse(self.run_cli('security-history', '--symbol', '000001.SZ')['items'])
        self.save('report.json', report)
        snapshot['entries'][0]['position']['quantity'] = '11'
        self.save('current.json', snapshot)
        self.rejected(*args)  # same symbols, different private positions
        report.pop('snapshot_sha256')
        self.save('report.json', report)
        self.rejected(*args)  # legacy reports can't silently bind to today's snapshot
        self.rejected(*args, '--verified-snapshot-sha256', '0' * 64)
        snapshot['entries'][0]['position']['quantity'] = '10'
        self.save('current.json', snapshot)
        bound = self.run_cli(*args, '--verified-snapshot-sha256', hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(bound['binding'], 'manual_attestation')
        snapshot['entries'][-1].update(identity_status='unverified')
        self.save('current.json', snapshot)
        self.rejected(*args, '--verified-snapshot-sha256', hashlib.sha256(path.read_bytes()).hexdigest())

    def test_does_not_initialize_inside_unrelated_ledger(self):
        db = sqlite3.connect(self.db)
        try:
            db.execute('CREATE TABLE simulated_trades (id INTEGER PRIMARY KEY)')
            db.commit()
            self.rejected('daily-list')
            self.assertEqual(db.execute('SELECT name FROM sqlite_master').fetchall(), [('simulated_trades',)])
        finally:
            db.close()


if __name__ == '__main__':
    unittest.main()
