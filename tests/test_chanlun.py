import io
import json
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from types import SimpleNamespace
from datetime import datetime, timedelta
from pathlib import Path
from decimal import Decimal

from qmt.chanlun import analyze, main
from qmt.config import AppError, CN

FIXTURE = Path(__file__).parent / 'fixtures' / 'chanlun.json'
END = datetime(2025, 6, 16, 16, tzinfo=CN)


class TestChanlun(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())
        self.rows = self.data['bars']

    @patch('qmt.chanlun.load_env')
    @patch('qmt.chan_history.Tushare')
    @patch('qmt.sources.Tushare')
    def test_symbol_only_uses_fund_history(self, client, meta, load):
        api = meta.return_value
        api.call.side_effect = [[dict(ts_code='510300.SH', name='测试', list_date='20250602')], []]
        api.calendar.return_value = [r['trade_date'] for r in self.rows]
        api.yearly.return_value = [dict(trade_date=r['trade_date'], adj_factor=1) for r in self.rows]
        client.return_value.yearly.return_value = [
            dict(row, ts_code=row['symbol'], vol='100') for row in reversed(self.rows)]
        skill = FIXTURE.parents[2] / 'skills' / 'market-session-research' / 'SKILL.md'
        command = re.search(r'`\.\\\.venv\\Scripts\\python\.exe -X utf8 -m (qmt\.chanlun --symbol [^`]+)`',
                            skill.read_text(encoding='utf8')).group(1)
        cmd = command.replace('588170.SH', '510300.SH').replace('2025-12-31', '2025-06-16').split()
        with patch.object(sys, 'argv', cmd), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(), 0)
        load.assert_called_once()
        self.assertEqual(client.return_value.yearly.call_args.args[:4],
                         ('fund_daily', '510300.SH', '20250602', '20250616'))
        report = json.loads(out.getvalue())
        self.assertEqual(report['接口'], 'fund_daily+fund_adj')
        self.assertEqual(report['复权'], 'qfq')
        self.assertEqual(report['引擎'], 'CZSC')
        self.assertIsNone(report['日线']['最近中枢定位'])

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
        self.assertNotIn('周线', report)
        self.assertFalse(report['日线']['当日确认'])

    def test_skill_command(self):
        out = subprocess.check_output([sys.executable, '-X', 'utf8', '-m', 'qmt.chanlun',
                                       str(FIXTURE), '--as-of', END.isoformat()])
        report = json.loads(out)
        self.assertNotIn('周线', report)
        self.assertNotIn('5分钟', report)
        day = report['日线']
        self.assertEqual(report['版本'], '1.0.3')
        self.assertEqual(day['事件'], [])
        self.assertIsNone(day['最近中枢定位'])

    def test_missing_dependency_stops_before_quotes(self):
        proc = subprocess.run([sys.executable, '-S', '-X', 'utf8', '-m', 'qmt.chanlun',
                               '--symbol', '588170.SH', '--as-of', '2025-12-31'],
                              capture_output=True, encoding='utf8')
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, '')
        self.assertIn('需要 CZSC 1.0.3', proc.stderr)
        self.assertIn('pip install --only-binary=:all: -r requirements-chanlun.txt', proc.stderr)

    def replay(self):
        full = analyze(self.data, END)
        for i, row in enumerate(self.rows):
            day = row['trade_date']
            end = datetime.strptime(day, '%Y%m%d').replace(hour=15, tzinfo=CN)
            prefix = analyze(dict(self.data, bars=self.rows[:i + 1]), end)
            self.assertEqual(prefix, analyze(self.data, end))
            for period in ('日线',):
                self.assertEqual(prefix[period]['原生信号'],
                                 [e for e in full[period]['原生信号'] if e['首次确认'] <= day])
                self.assertEqual(prefix[period]['笔端点'],
                                 [e for e in full[period]['笔端点'] if e['首次采用'] <= day])
                self.assertEqual(prefix[period]['事件'],
                                 [e for e in full[period]['事件'] if e['首次确认'] <= day])
        return full

    def test_prefix_and_sell(self):
        self.expand()
        for row in self.rows:
            v = 30 - row['open']
            row.update(open=v, close=v, low=v - .1, high=v + .1)
        day = self.replay()['日线']
        self.assertEqual({e['代码'] for e in day['原生信号']}, {'S2'})
        self.assertEqual(day['均线拦截'][0]['标签'], '三卖')

    def test_weekly_prefix(self):
        self.expand()
        # One Monday and Friday per synthetic week, no unfinished last week.
        daily = self.rows[:]
        self.rows.clear()
        for i, row in enumerate(daily):
            d = END - timedelta(weeks=len(daily) - i)
            for offset in (0, 4):
                self.rows.append(dict(row, trade_date=(d + timedelta(days=offset)).strftime('%Y%m%d')))
        report = analyze(self.data, END, multi=True)['周线']
        self.assertNotIn('预案', report)
        signal = report['笔端点'][-1]['首次采用']
        before = datetime.strptime(signal, '%Y%m%d').replace(tzinfo=CN, hour=14)
        self.assertLess(analyze(self.data, before, multi=True)['周线']['已采用笔数'], report['已采用笔数'])
        self.assertEqual(analyze(self.data, before.replace(hour=15), multi=True)['周线']['已采用笔数'],
                         report['已采用笔数'])

    def test_incomplete(self):
        end = END.replace(day=13, hour=14)
        for report in [analyze(self.data, end), analyze(dict(self.data, fetched_at=end.isoformat()), END)]:
            self.assertEqual(report['日线']['行情截止'], '20250612')
            self.assertNotIn('周线', report)
            self.assertFalse(report['日线']['当日确认'])
        self.rows[-1]['complete'] = False
        self.assertEqual(analyze(self.data, END)['日线']['行情截止'], '20250613')

    def test_missing_invalid_and_gap(self):
        self.assertEqual(analyze(dict(self.data, bars=[]), END)['日线']['状态'], '缺数据')
        del self.rows[2]
        self.assertTrue(analyze(self.data, END)['工作日空档'])
        for bad in [dict(symbol='000001.SZ'), dict(high=None), dict(trade_date='20250602')]:
            with self.assertRaises(AppError):
                analyze(dict(self.data, bars=[self.rows[0], dict(self.rows[1], **bad)]), END)

    def expand(self):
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

    def test_czsc_prefix(self):
        self.expand()
        report = self.replay()
        day = report['日线']
        self.assertEqual({e['代码'] for e in day['原生信号']}, {'B2'})
        # V230319 can emit a shape label with NaN SMA34. Keep it only in the raw audit.
        blocked = day['均线拦截'][0]
        self.assertEqual((blocked['标签'], blocked['日期']), ('三买', '20250410'))
        self.assertIn('SMA34', blocked['限制'])
        rows = next(r['原始输出'] for r in day['逐笔核对'] if r['日期'] == blocked['日期'])
        raw = next(r for r in rows if r['函数'] == blocked['函数'])
        self.assertIsNone(raw['均线核对'][0]['均线'])
        self.assertEqual(raw['标签'], '三买')
        loc = day['最近中枢定位']
        self.assertEqual((loc['来源'], loc['位置']), ('CZSC.get_zs_seq', '下方'))
        self.assertEqual((loc['下沿'], loc['上沿']), (Decimal('16.9'), Decimal('19.1')))
        self.assertEqual(loc['成形确认'], '20250502')
        second = next(e for e in day['信号记录'] if e['代码'] == 'B2')
        self.assertEqual((second['发生'], second['首次确认']), ('20250328', '20250410'))
        self.assertEqual(second['价格'], Decimal('16.9'))
        self.assertEqual(second['状态'], '已失效')
        self.assertEqual(second['证据'][0]['di'], 2)
        self.assertNotEqual(second['价格'], second['确认收盘'])
        self.assertFalse(day['当日确认'])

    def test_holiday_week_needs_next_session(self):
        del self.rows[4]
        before = analyze(self.data, END.replace(day=8), multi=True)
        after = analyze(self.data, END.replace(day=9), multi=True)
        self.assertEqual(before['周线']['根数'], 0)
        self.assertEqual(after['周线']['行情截止'], '20250605')

    def test_confirmation_expires_at_next_close(self):
        self.expand()
        t = datetime(2025, 4, 10, 15, tzinfo=CN)
        before, today, after = [analyze(self.data, dt)['日线'] for dt in
                                [t - timedelta(minutes=1), t, t + timedelta(days=1)]]
        self.assertFalse(before['当日确认'])
        self.assertEqual(today['预案']['当日信号'], ['B2'])
        self.assertFalse(after['当日确认'])
        self.assertEqual(after['预案']['建议'], '观察')
        self.assertTrue(all(e['状态'] == '历史' for e in after['信号记录']))

    def test_stale_signal_not_reused(self):
        self.expand()
        self.data['bars'] = [b for b in self.rows if b['trade_date'] <= '20250410']
        day = analyze(self.data, END)['日线']
        self.assertTrue(day['信号记录'])
        self.assertFalse(day['当日确认'])
        self.assertEqual(day['预案']['建议'], '暂停判断')
        self.assertFalse(day['预案']['当日信号'])

    def test_analogy_and_provisional_bi_are_not_confirmations(self):
        from qmt.chan_daily import signals
        outputs = [dict(函数='cxt_first_buy_V221126', 标签='类一买'),
                   dict(函数='cxt_five_bi_V230619', 标签='三买'),
                   dict(函数='cxt_first_sell_V221126', 标签='一卖')]
        bi = SimpleNamespace(edt=END, fx_b=SimpleNamespace(fx=10))
        with patch('qmt.chan_daily.native', return_value=outputs):
            pending, raw = signals(None, bi, None, 1, True)
        self.assertEqual(raw, outputs)
        self.assertEqual([p['代码'] for p in pending], ['S1'])
        self.assertIsNone(pending[0]['首次确认'])
        self.assertIsNone(pending[0]['确认收盘'])

    def test_long_series_retained_id_offset(self):
        from czsc import CZSC, Freq, RawBar
        from czsc._native.signals import call_signal
        from qmt.chan_daily import MA_PERIOD, native
        rows = []
        for i in range(2240):
            price = 45 - abs(i % 32 - 16) + (i % 19) / 100
            rows.append(RawBar(id=i, symbol='600000.SH', dt=datetime(2015, 1, 1) + timedelta(days=i),
                               freq=Freq.D, open=price, close=price, high=price+.1, low=price-.1,
                               vol=100, amount=100*price))
        model = CZSC(rows, max_bi_num=18, min_bi_len=7)
        self.assertGreater(model.bars_raw[0].id, 1000)
        for di in [1, 2]:
            for result in native(model, MA_PERIOD, di):
                name = result['函数']
                self.assertEqual(result['值'], call_signal(name, model, {'di':di})[0].value)
                size = MA_PERIOD[name]
                for sample in result['均线核对']:
                    end = sample['编号'] + 1
                    self.assertEqual(sample['索引'], end - 1 - model.bars_raw[0].id)
                    self.assertEqual(sample['取样日'], rows[end-1].dt.strftime('%Y%m%d'))
                    self.assertAlmostEqual(sample['均线'], sum(b.close for b in rows[end-size:end])/size)
                    self.assertGreater(sample['均线'], 0)
                    pivot = (datetime.strptime(sample['转折日'], '%Y%m%d') - rows[0].dt).days + 1
                    self.assertAlmostEqual(sample['转折日均线'], sum(b.close for b in rows[pivot-size:pivot])/size)

    def test_invalid_sma_price_or_id_is_never_zero_filled(self):
        from qmt.chan_daily import ma_samples
        rows = [SimpleNamespace(id=90+i, dt=END+timedelta(days=i), close=10.) for i in range(42)]
        fx = SimpleNamespace(dt=rows[-2].dt, raw_bars=rows[-3:])
        bi = SimpleNamespace(fx_a=fx, fx_b=fx)
        model = SimpleNamespace(bars_raw=rows, bi_list=[bi]*8)
        self.assertEqual(ma_samples(model, 1)[21][-1]['均线'], 10.)
        for invalid in [0, float('nan'), float('inf')]:
            rows[-6].close = invalid
            for size in (21, 34):
                self.assertIsNone(ma_samples(model, 1)[size][-1]['均线'])
        rows[-6].close = 10.
        fx.raw_bars[-2] = SimpleNamespace(id=900, dt=fx.dt, close=10.)
        self.assertIsNone(ma_samples(model, 2)[21][-1]['均线'])

    def test_native_exact_match(self):
        from czsc import CZSC, Freq, RawBar
        from czsc._native.signals import call_signal
        from qmt.chanlun import daily
        self.expand()
        self.data['volume_unit'] = 'shares'
        for row in self.rows:
            row['volume'] = 100
        report = analyze(self.data, END)['日线']
        checks = {x['日期']: x['原始输出'] for x in report['逐笔核对']}
        self.assertTrue(checks)
        for i, b in enumerate(daily(self.data, '20250616')):
            raw = RawBar(symbol='600519.SH', id=i, dt=b.date, freq=Freq.D, open=float(b.open),
                         high=float(b.high), low=float(b.low), close=float(b.close), vol=100, amount=0)
            if i == 0:
                model = CZSC([raw], max_bi_num=999, min_bi_len=7)
            else:
                model.update(raw)
            for row in checks.get(b.day, []):
                signal = call_signal(row['函数'], model, {'di': 2})[0]
                self.assertEqual((signal.key, signal.value), (row['键'], row['值']))

    def test_html_never_fetches_other_periods(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'chart.html'
            args = ['qmt.chanlun', '--symbol', '510300.SH', '--as-of', '2025-06-16',
                    '--html', str(output), '--cost', '10']
            with patch.object(sys, 'argv', args), patch('qmt.chan_history.fetch', return_value=dict(self.data, start='20250602')), \
                    patch('qmt.chanlun.load_env'), patch('qmt.chanlun.periods') as groups, \
                    patch('qmt.chanlun.minute_history') as minutes, patch('qmt.chanlun.Tushare') as api, \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(), 0)
            groups.assert_not_called()
            minutes.assert_not_called()
            api.assert_not_called()
            r = json.loads(out.getvalue())
            self.assertNotIn('周线', r)
            self.assertEqual(r['日线']['预案']['建议'], '暂停判断')
            self.assertIn('跳空', r['日线']['预案']['依据'])
            self.assertIsNone(r['日线']['预案']['买入观察'])
            self.assertNotIn('成本', r)

    def test_withdrawal_guard(self):
        import czsc
        from qmt.chanlun import daily, strokes
        bars = daily(self.data, '20250616')[:3]

        def bi(a, b, x, y):
            return SimpleNamespace(sdt=bars[a].date, edt=bars[b].date,
                                   fx_a=SimpleNamespace(fx=x), fx_b=SimpleNamespace(fx=y))

        first, tail = bi(0, 1, 16, 20), bi(1, 2, 20, 10)

        def replay(last):
            model = SimpleNamespace(bi_list=[])
            updates = iter(([first, tail], last))
            model.update = lambda raw: setattr(model, 'bi_list', next(updates))
            api = (lambda *a, **kw: model, czsc.Freq, czsc.RawBar, lambda bis: [])
            with patch('qmt.chanlun.require_czsc', return_value=api):
                return strokes(bars, '510300.SH', '日线')

        points, zones = replay([first])
        self.assertEqual([p.price for p in points], [16, 20])
        self.assertFalse(zones)
        with self.assertRaisesRegex(AppError, '撤回'):
            replay([])
        with self.assertRaisesRegex(AppError, '修订'):
            replay([bi(0, 1, 16, 21)])

    def test_native_zone_filter(self):
        import czsc
        self.expand()
        # The BI sequence alone must never create a project-calculated zone.
        with patch('qmt.chanlun.require_czsc',
                   return_value=(czsc.CZSC, czsc.Freq, czsc.RawBar, lambda bis: [])):
            day = analyze(self.data, END)['日线']
        self.assertIsNone(day['最近中枢定位'])
        self.assertIn('中枢', day['未确认'])
        self.assertNotIn('各类最近候选', day)

    def test_metadata(self):
        with self.assertRaises(AppError):
            analyze(self.data, END.replace(tzinfo=None))
        for missing in ('fetched_at', 'adjustment', 'symbol', 'bars'):
            with self.assertRaises(AppError):
                analyze({k: v for k, v in self.data.items() if k != missing}, END)

