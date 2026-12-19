import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from qmt import sources
from qmt.config import AppError


SYMBOL = '600519.SH'
DAYS = ('20250102', '20250103')


def daily(day):
    return dict(ts_code=SYMBOL, trade_date=day, open='9.5', close='10', low='9', high='11', vol='75.5')


class TushareSourceTests(unittest.TestCase):
    @patch('qmt.sources.Tushare')
    def test_fund_history_only(self, adapter):
        for code in ('588170.SH', '159915.SZ'):
            client = adapter.return_value
            client.yearly.return_value = [dict(daily(DAYS[0]), ts_code=code)]
            result = sources.history('tushare', code, *DAYS)
            self.assertEqual(result['endpoint'], 'fund_daily')
            self.assertEqual(client.yearly.call_args.args[:4], ('fund_daily', code, *DAYS))
            client.reset_mock()
            with self.assertRaises(AppError):
                sources.history('tushare', code, *DAYS, adjustment='qfq')
            with self.assertRaises(AppError):
                sources.snapshot('tushare', code, DAYS[0])
            client.yearly.assert_not_called()

    @patch('qmt.sources.Tushare')
    def test_history_sorted_raw_contract_and_dated_close(self, adapter):
        client = adapter.return_value
        client.yearly.return_value = [daily(day) for day in reversed(DAYS)]
        data = sources.history('tushare', SYMBOL, *DAYS)
        self.assertEqual((data['source'], data['endpoint'], data['currency'], data['market'],
                          data['adjustment'], data['volume_unit']), ('tushare', 'daily', 'CNY', 'CN', 'none', 'lots'))
        self.assertEqual(data['bars'], [dict(symbol=SYMBOL, trade_date=d, open='9.5', close='10',
                                             low='9', high='11', volume='75.5') for d in DAYS])
        self.assertEqual(client.yearly.call_args.args[:4], ('daily', SYMBOL, *DAYS))
        client.yearly.return_value = [daily(DAYS[0])]
        quote = sources.snapshot('tushare', SYMBOL, DAYS[0])
        self.assertEqual((quote['trade_date'], quote['quote_at'], quote['price'], quote['quote_kind']),
                         (DAYS[0], None, '10', 'daily_close'))

    @patch('qmt.sources.Tushare')
    def test_adjustment_requires_observed_factors(self, adapter):
        rows = [daily(day) for day in DAYS]
        factors = [dict(trade_date=day, adj_factor=str(i)) for day, i in zip(DAYS, (2, 4))]
        for adj, expected in [('qfq', ['5.0', '10']), ('hfq', ['20', '40'])]:
            adapter.return_value.yearly.side_effect = [rows, factors]
            result = sources.history('tushare', SYMBOL, *DAYS, adjustment=adj)
            self.assertEqual([b['close'] for b in result['bars']], expected)
            self.assertEqual([b['volume'] for b in result['bars']], ['75.5', '75.5'])
            self.assertEqual(result['endpoint'], 'daily+adj_factor')
        adapter.return_value.yearly.side_effect = [rows, factors[:1]]
        with self.assertRaises(AppError):
            sources.history('tushare', SYMBOL, *DAYS, adjustment='qfq')

    @patch('qmt.sources.Tushare')
    def test_missing_or_invalid_bars_never_fill(self, adapter):
        row = daily(DAYS[0])
        for rows in ([], [row, row], [dict(row, high='9.4')], [dict(row, low=None)], [daily('20241231')]):
            with self.subTest(rows=rows):
                adapter.return_value.yearly.return_value = rows
                with self.assertRaises(AppError):
                    sources.history('tushare', SYMBOL, *DAYS)

    @patch('qmt.sources.Tushare')
    def test_snapshot_has_provider_time_no_fallback(self, adapter):
        row = dict(ts_code=SYMBOL, trade_time='2025-01-03 14:23:04', close='10.25', vol='80')
        client = adapter.return_value
        client.call.return_value = [row]
        quote = sources.snapshot('tushare', SYMBOL)
        self.assertEqual((quote['endpoint'], quote['quote_at'], quote['volume_unit'], quote['price']),
                         ('rt_k', '2025-01-03T14:23:04+08:00', 'shares', '10.25'))
        for bad in [dict(row, vol=0), dict(row, close='NaN'), dict(row, ts_code='000001.SZ'),
                    dict(row, trade_time='14:23:04')]:
            client.call.return_value = [bad]
            with self.assertRaises(AppError):
                sources.snapshot('tushare', SYMBOL)
        client.yearly.assert_not_called()

    def test_rejects_cross_market_or_unconfirmed_currency(self):
        for args in [('tushare', '900901.SH', 'CNY'), ('tushare', '510300.SH', 'CNY'),
                     ('futu', '00700.HK', None), ('futu', 'AAPL', None),
                     ('tushare', '6*.SH', 'CNY'), ('tushare', '000001.SZ', 'HKD')]:
            with self.subTest(args=args), self.assertRaises(AppError):
                sources.snapshot(args[0], args[1], currency=args[2])


class FutuSourceTests(unittest.TestCase):
    def setUp(self):
        self.sdk = SimpleNamespace(RET_OK=0, OpenQuoteContext=MagicMock(),
                                   KLType=SimpleNamespace(K_DAY='daily'),
                                   AuType=SimpleNamespace(NONE='None', QFQ='qfq', HFQ='hfq'))
        self.ctx = self.sdk.OpenQuoteContext.return_value
        self.bridge = patch('qmt.sources._futu', side_effect=self.query)
        self.bridge.start()
        self.addCleanup(self.bridge.stop)

    def query(self, op, code, symbol, market, **options):
        return sources._futu_query(self.sdk, dict(op=op, code=code, symbol=symbol, market=market,
                                                  host='127.0.0.1', port=11111, **options))

    @staticmethod
    def frame(*rows):
        return SimpleNamespace(to_dict=lambda orient: list(rows))

    def test_snapshot_preserves_verified_currency_and_observed_time(self):
        row = dict(code='HK.80700', suspension=False, update_time='2025-01-03 15:12:13.123',
                   last_price=9.6, volume=104)
        self.ctx.get_market_snapshot.return_value = (0, self.frame(row))
        quote = sources.snapshot('futu', 'HK.80700', currency='CNY')
        self.ctx.get_market_snapshot.assert_called_once_with(['HK.80700'])
        self.assertEqual((quote['symbol'], quote['market'], quote['currency'], quote['currency_basis']),
                         ('80700.HK', 'HK', 'CNY', 'caller_confirmed'))
        self.assertEqual((quote['price'], quote['quote_at']), ('9.6', '2025-01-03T15:12:13.123000+08:00'))
        self.ctx.close.assert_called_once()

    def test_snapshot_rejects_suspension_or_missing_quote(self):
        for flag in (True, None):
            self.ctx.get_market_snapshot.return_value = (0, self.frame(dict(code='HK.00700', suspension=flag)))
            with self.assertRaisesRegex(AppError, '停牌'):
                sources.snapshot('futu', '00700.HK', currency='HKD')
        self.ctx.get_market_snapshot.return_value = (1, 'SENSITIVE-REMOTE-ERROR')
        with self.assertRaisesRegex(AppError, '快照') as cm:
            sources.snapshot('futu', '00700.HK', currency='HKD')
        self.assertNotIn('SENSITIVE', str(cm.exception))
        self.assertEqual(self.ctx.close.call_count, 3)

    def test_pages_all_consumed_and_none_explicit(self):
        row = dict(code='SH.600519', time_key='2025-01-03 00:00:00',
                   open=9, high=11, low=8, close=10, volume=100)
        self.ctx.request_history_kline.side_effect = [
            (0, self.frame(row), b'2'), (0, self.frame(dict(row, time_key='2025-01-02 00:00:00')), None)]
        result = sources.history('futu', 'SH.600519', *DAYS)
        calls = self.ctx.request_history_kline.call_args_list
        self.assertEqual([c.kwargs['page_req_key'] for c in calls], [None, b'2'])
        self.assertEqual(calls[0].args, ('SH.600519',))
        self.assertEqual((calls[0].kwargs['start'], calls[0].kwargs['end'], calls[0].kwargs['autype']),
                         ('2025-01-02', '2025-01-03', 'None'))
        self.assertEqual([b['trade_date'] for b in result['bars']], list(DAYS))
        self.assertEqual(result['volume_unit'], 'shares')
        self.ctx.close.assert_called_once()

    def test_wrong_symbol_or_repeated_page_is_not_partial_success(self):
        row = dict(code='HK.00700', time_key='2025-01-03 00:00:00',
                   open=9, high=11, low=8, close=10, volume=100)
        for pages in [[(0, self.frame(dict(row, code='US.AAPL')), None)],
                      [(0, self.frame(row), b'x'), (0, self.frame(row), b'x')],
                      [(0, self.frame(row), b'x'), (1, 'private upstream detail', None)]]:
            self.ctx.request_history_kline.side_effect = pages
            with self.assertRaises(AppError):
                sources.history('futu', '00700.HK', *DAYS, currency='HKD')
        self.assertEqual(self.ctx.close.call_count, 3)


class CommandTests(unittest.TestCase):
    @patch('qmt.sources.load_env')
    @patch('qmt.sources.Tushare')
    def test_exact_date_json_output_and_failure_preserves_file(self, adapter, _):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'quotes' / 'quote.json'
            args = ['snapshot', '--source', 'tushare', '--symbol', SYMBOL, '--date', DAYS[0],
                    '--output', str(output)]
            adapter.return_value.yearly.return_value = [daily(DAYS[0])]
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(sources.main(args), 0)
            self.assertEqual(json.loads(stdout.getvalue()), json.loads(output.read_text(encoding='utf-8')))
            saved = output.read_bytes()
            adapter.return_value.yearly.return_value = []
            with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
                self.assertNotEqual(sources.main(args), 0)
            self.assertFalse(stdout.getvalue())
            self.assertIn('没有日线', stderr.getvalue())
            self.assertEqual(output.read_bytes(), saved)

    def test_remote_gateway_rejected_before_starting_sdk(self):
        with patch.dict(os.environ, {'FUTU_OPEND_HOST': 'example.com'}), patch('subprocess.run') as spawn:
            with self.assertRaisesRegex(AppError, '本机'):
                sources.snapshot('futu', 'US.AAPL', currency='USD')
            spawn.assert_not_called()

    def test_sdk_worker_receives_no_parent_api_credentials(self):
        with patch.dict(os.environ, {'TUSHARE_TOKEN': 'private-example', 'FUYAO_API_KEY': 'other-example',
                                     'FUTU_OPEND_HOST': '127.0.0.1', 'FUTU_OPEND_PORT': '11111'}), \
             patch('subprocess.run', return_value=SimpleNamespace(stdout='{"error":"行情权限不足"}')) as launch:
            with self.assertRaisesRegex(AppError, '权限'):
                sources.snapshot('futu', '00700.HK', currency='HKD')
        kwargs = launch.call_args.kwargs
        self.assertNotIn('TUSHARE_TOKEN', kwargs['env'])
        self.assertNotIn('FUYAO_API_KEY', kwargs['env'])
        self.assertNotIn('private-example', kwargs['input'])
