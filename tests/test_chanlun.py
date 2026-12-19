import io
import json
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path

from qmt.chanlun import analyze, main
from qmt.config import AppError, CN

FIXTURE = Path(__file__).parent / 'fixtures' / 'chanlun.json'
END = datetime(2025, 6, 16, 16, tzinfo=CN)


class TestChanlun(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())
        self.rows = self.data['bars']

    @patch('qmt.chanlun.load_env')
    @patch('qmt.sources.Tushare')
    def test_symbol_only_uses_fund_history(self, client, load):
        client.return_value.yearly.return_value = [
            dict(row, ts_code=row['symbol'], vol='100') for row in reversed(self.rows)]
        skill = FIXTURE.parents[2] / 'skills' / 'market-session-research' / 'SKILL.md'
        command = re.search(r'`python -X utf8 -m (qmt\.chanlun --symbol [^`]+)`',
                            skill.read_text(encoding='utf8')).group(1)
        cmd = command.replace('588170.SH', '510300.SH').replace('2025-12-31', '2025-06-16').split()
        with patch.object(sys, 'argv', cmd), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(), 0)
        load.assert_called_once()
        self.assertEqual(client.return_value.yearly.call_args.args[:4],
                         ('fund_daily', '510300.SH', '20230617', '20250616'))
        report = json.loads(out.getvalue())
        self.assertEqual(report['接口'], 'fund_daily')
        self.assertEqual(report['复权'], 'none')
        self.assertEqual(report['日线']['各类最近候选']['三买候选']['失效确认'], '20250616')

    @patch('qmt.chanlun.load_env')
    @patch('qmt.chanlun.history')
    def test_intraday_request_stops_at_prior_date(self, fetch, load):
        fetch.return_value = self.data
        cmd = ['qmt.chanlun', '--symbol', 'SH.510300', '--source', 'futu',
               '--start', '20250602', '--as-of', '2025-06-13T14:59:00+08:00']
        with patch.object(sys, 'argv', cmd), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(), 0)
        fetch.assert_called_once_with('futu', '510300.SH', '20250602', '20250612', adjustment='none')
        report = json.loads(out.getvalue())
        self.assertEqual(report['周线']['行情截止'], '20250606')
        self.assertIn('三买候选', report['日线']['未确认'])

    def test_skill_command(self):
        out = subprocess.check_output([sys.executable, '-X', 'utf8', '-m', 'qmt.chanlun',
                                       str(FIXTURE), '--as-of', END.isoformat()])
        report = json.loads(out)
        self.assertEqual(report['周线']['行情截止'], '20250613')
        day = report['日线']
        events = {item['类型']: item for item in day['事件']}
        self.assertEqual(events['二买候选']['失效位'], '7.9')
        third = events['三买候选']
        self.assertEqual((third['发生'], third['首次确认'], third['失效位']),
                         ('20250612', '20250613', '14.1'))
        self.assertEqual(day['各类最近候选']['三买候选']['失效确认'], '20250616')

    def replay(self, engine='simple'):
        full = analyze(self.data, END, engine)
        for i, row in enumerate(self.rows):
            day = row['trade_date']
            end = datetime.strptime(day, '%Y%m%d').replace(hour=15, tzinfo=CN)
            prefix = analyze(dict(self.data, bars=self.rows[:i + 1]), end, engine)
            self.assertEqual(prefix, analyze(self.data, end, engine))
            for period in ('日线', '周线'):
                self.assertEqual(prefix[period]['事件'],
                                 [e for e in full[period]['事件'] if e['首次确认'] <= day])
        return full

    def test_prefix_and_sell(self):
        self.replay()
        for row in self.rows:
            v = 30 - row['open']
            row.update(open=v, close=v, low=v - .1, high=v + .1)
        self.assertEqual(set(self.replay()['日线']['各类最近候选']), {'二卖候选', '三卖候选'})

    def test_weekly_prefix(self):
        daily = self.rows[:]
        self.rows.clear()
        for i, row in enumerate(daily):
            for j in range(5):
                d = END - timedelta(weeks=len(daily) - i) + timedelta(days=j)
                self.rows.append(dict(row, trade_date=d.strftime('%Y%m%d')))
        self.assertIn('三买候选', self.replay()['周线']['各类最近候选'])

    def test_incomplete(self):
        end = END.replace(day=13, hour=14)
        for report in [analyze(self.data, end), analyze(dict(self.data, fetched_at=end.isoformat()), END)]:
            self.assertEqual(report['日线']['行情截止'], '20250612')
            self.assertEqual(report['周线']['行情截止'], '20250606')
            self.assertNotIn('三买候选', report['日线']['各类最近候选'])
        self.rows[-1]['complete'] = False
        self.assertEqual(analyze(self.data, END)['日线']['行情截止'], '20250613')

    def test_missing_invalid_and_gap(self):
        self.assertEqual(analyze(dict(self.data, bars=[]), END)['日线']['状态'], '缺数据')
        del self.rows[2]
        self.assertTrue(analyze(self.data, END)['工作日空档'])
        for bad in [dict(symbol='000001.SZ'), dict(high=None), dict(trade_date='20250602')]:
            with self.assertRaises(AppError):
                analyze(dict(self.data, bars=[self.rows[0], dict(self.rows[1], **bad)]), END)

    def test_czsc_prefix(self):
        from importlib.util import find_spec
        if find_spec('czsc') is None:
            self.skipTest('需要可选 czsc==1.0.3')
        values = [row['open'] for row in self.rows] + [22, 12, 20, 10]
        self.rows.clear()
        start = END - timedelta(weeks=24)
        for a, b in zip(values, values[1:]):
            for i in range(8):
                d = start + timedelta(days=len(self.rows) // 5 * 7 + len(self.rows) % 5)
                v = a + (b - a) * i / 8
                self.rows.append(dict(symbol='600519.SH', trade_date=d.strftime('%Y%m%d'),
                                      open=v, close=v, low=v - .1, high=v + .1))
        self.data.update(symbol='600519.SH', source='tushare')
        report = self.replay('czsc')
        third = next(e for e in report['日线']['事件'] if e['类型'] == '三买候选')
        self.assertEqual((third['发生'], third['首次确认']), ('20250328', '20250410'))
        self.assertEqual(report['日线']['各类最近候选']['三买候选']['失效确认'], '20250421')


    def test_holiday_week_needs_next_session(self):
        del self.rows[4]
        before = analyze(self.data, END.replace(day=8))
        after = analyze(self.data, END.replace(day=9))
        self.assertEqual(before['周线']['根数'], 0)
        self.assertEqual(after['周线']['行情截止'], '20250605')

    def test_reentry_touch_rejects_third(self):
        self.rows[8]['low'] = 14.1
        self.assertIn('三买候选', analyze(self.data, END)['日线']['未确认'])

    def test_metadata(self):
        with self.assertRaises(AppError):
            analyze(self.data, END.replace(tzinfo=None))
        for missing in ('fetched_at', 'adjustment', 'symbol', 'bars'):
            with self.assertRaises(AppError):
                analyze({k: v for k, v in self.data.items() if k != missing}, END)

