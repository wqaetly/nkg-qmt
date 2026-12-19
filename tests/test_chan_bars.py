import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from qmt.chan_bars import combine, daily, minute_history, minutes, periods
from qmt.chanlun import analyze, as_of, require_czsc, strokes
from qmt.config import AppError, CN
from qmt.sources import _bar

FIXTURE = Path(__file__).parent / 'fixtures' / 'chanlun.json'
END = as_of('2025-06-16')


def sample():
    day = json.loads(FIXTURE.read_text(encoding='utf8'))
    day.update(volume_unit='lots', amount_unit='thousand_CNY')
    for b in day['bars']:
        b.update(volume='4.8', amount='6.72')
    rows = []
    for clock in [570] + list(range(575, 691, 5)) + list(range(785, 901, 5)):
        stamp = END.replace(hour=0) + timedelta(minutes=clock)
        rows.append(dict(symbol=day['symbol'], trade_time=stamp.strftime('%Y-%m-%d %H:%M:%S'),
                         open=14, high=15, low=13, close=14, volume=10, amount=140))
    rows[0].update(volume=3, amount=42)
    rows[1].update(volume=7, amount=98)
    intraday = dict(day, bars=rows, volume_unit='shares', amount_unit='CNY')
    return day, intraday


class TestChanBars(unittest.TestCase):
    def setUp(self):
        self.day, self.intra = sample()

    def test_units_auction_and_lunch(self):
        r = analyze(self.day, END, minute_data=self.intra)
        self.assertEqual(r['量额核对']['分钟量减日量'], 0)
        self.assertEqual(r['量额核对']['分钟额减日额'], 0)
        for n in [5, 15, 30, 60]:
            data = r[f'{n}分钟']['K线']
            self.assertEqual(len(data), 240 // n)
            self.assertEqual(sum(b['v'] for b in data), 480)
            self.assertEqual(sum(b['a'] for b in data), 6720)
        self.assertEqual([b['t'][-5:] for b in r['60分钟']['K线']], ['10:30', '11:30', '14:00', '15:00'])
        self.assertEqual(r['周线']['量价']['成交量'], 2400)
        self.assertEqual(r['日线']['量价']['成交均价'], 14)
        self.assertEqual(r['日线']['量价']['相对前五根均量'], 1)
        self.assertEqual(r['5分钟']['K线'][0]['macd'], 0)

    def test_real_zero_and_missing(self):
        rows = self.day['bars']
        rows[0].update(volume=0, amount=0)
        rows[1].update(volume=None, amount=None)
        bars = daily(self.day, '20250616')
        self.assertIsNone(combine(bars[:2]).amount)
        czsc, freq, raw, zones = require_czsc()
        seen = []

        def capture(**kwargs):
            seen.append(kwargs)
            return raw(**kwargs)

        with patch('qmt.chanlun.require_czsc', return_value=(czsc, freq, capture, zones)):
            strokes(bars, self.day['symbol'], '日线')
        self.assertEqual((seen[0]['vol'], seen[0]['amount']), (0, 0))
        self.assertTrue(math.isnan(seen[1]['vol']) and math.isnan(seen[1]['amount']))
        self.assertEqual((seen[2]['vol'], seen[2]['amount']), (480, 6720))

    def test_futu_turnover(self):
        row = dict(self.day['bars'][0], turnover='123.45', volume=100)
        converted = _bar(row['symbol'], row['trade_date'], row, 'volume')
        self.assertEqual(converted['amount'], '123.45')
        self.assertEqual(converted['volume'], '100')

    def test_partial_and_holes(self):
        self.intra['bars'][6]['complete'] = False
        data = minutes(self.intra, self.day, END.replace(hour=14, minute=59))
        self.assertEqual([b.day[-5:] for b in data[60]], ['11:30', '14:00'])
        self.assertEqual(data[5][-1].day, '20250616 14:55')
        self.assertEqual(len(minutes(self.intra, self.day, END.replace(hour=12))[5]), 23)
        self.intra['bars'][8]['trade_time'] = '2025-06-16 12:05:00'
        with self.assertRaises(AppError):
            minutes(self.intra, self.day, END)

    def test_replay_each_close(self):
        full = minutes(self.intra, self.day, END)
        for i, row in enumerate(self.intra['bars']):
            t = datetime.fromisoformat(row['trade_time']).replace(tzinfo=CN)
            prefix = dict(self.intra, bars=self.intra['bars'][:i + 1])
            result = minutes(prefix, self.day, t)
            self.assertEqual(result, minutes(self.intra, self.day, t))
            for n in full:
                self.assertEqual(result[n], [b for b in full[n] if b.date.replace(tzinfo=CN) <= t])

    def test_holiday_calendar_and_partial_month(self):
        bars = daily(self.day, '20250616')
        sessions = [b.day for b in bars]
        self.assertEqual(list(periods(bars[:-1], True, sessions)), [])
        self.assertFalse(list(periods(bars[:2] + bars[3:], True, sessions)))
        month, = periods(bars, True, sessions)
        self.assertEqual((month.day, month.volume, month.amount), ('20250616', 5280, 73920))
        early = list(periods(bars[:4], sessions=sessions[:4]))
        self.assertEqual(early[0].known, '20250605')
        with self.assertRaises(AppError):
            minutes(self.intra, self.day, END, sessions[:-1])

    def test_minute_failure_is_local(self):
        for bad in [dict(adjustment='qfq'), dict(symbol='600519.SH'), dict(time_label='start'),
                    dict(volume_unit='unknown'), dict(bars=[{}])]:
            result = analyze(self.day, END, minute_data=dict(self.intra, **bad))
            self.assertEqual(result['日线']['根数'], 11)
            self.assertFalse(result['5分钟']['K线'])
        self.assertIn('权限', analyze(self.day, END, minute_error='无权限')['15分钟']['状态'])

    @patch('qmt.chan_bars.Tushare')
    def test_minute_routes_and_units(self, mock):
        for code, endpoint in [('588170.SH', 'etf_mins'), ('600519.SH', 'stk_mins')]:
            mock.return_value.call.return_value = [
                dict(ts_code=code, trade_time='2025-06-16 09:35:00', open=10, high=11,
                     low=9, close=10, vol=200, amount=2000)]
            raw = minute_history('tushare', code, '20250616', END)
            api, params, fields = mock.return_value.call.call_args.args
            self.assertEqual((api, params['freq']), (endpoint, '5min'))
            self.assertIn('vol,amount', fields)
            rows = minutes(raw, raw, END)[5]
            self.assertEqual((rows[0].volume, rows[0].amount), (200, 2000))

    def test_unfinished_and_fetched_at(self):
        early = dict(self.intra, fetched_at='2025-06-16T02:29:59+00:00')
        groups = minutes(early, self.day, END)
        self.assertFalse(groups[60])
        self.assertEqual(groups[5][-1].day, '20250616 10:25')
        self.assertEqual(len(minutes(self.intra, self.day, END.replace(hour=10, minute=30))[60]), 1)

    def test_independent_day_failure(self):
        empty = dict(self.day, bars=[], daily_error='日线权限不足')
        result = analyze(empty, END, minute_data=self.intra)
        self.assertIn('权限', result['日线']['状态'])
        self.assertEqual(result['5分钟']['根数'], 48)

    def test_html_offline_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'test.html'
            minutes_path = Path(temp) / 'minutes.json'
            minutes_path.write_text(json.dumps(dict(self.intra, endpoint='SECRET')), encoding='utf8')
            output = subprocess.check_output([sys.executable, '-X', 'utf8', '-m', 'qmt.chanlun',
                str(FIXTURE), '--as-of', '2025-06-16', '--minute-file', str(minutes_path),
                '--html', str(path), '--cost', '13.25'])
            self.assertEqual(json.loads(output)['60分钟']['根数'], 4)
            html = path.read_text(encoding='utf8')
            self.assertIn('13.25', html)
            self.assertIn('connect-src', html)
            for banned in ['https://', 'SECRET', '__PAYLOAD__', 'TUSHARE_TOKEN']:
                self.assertNotIn(banned, html)
