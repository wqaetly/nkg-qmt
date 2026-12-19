import unittest
from decimal import Decimal as D
from unittest.mock import patch

from qmt.chan_bars import Bar
from qmt.chan_daily import holding
from qmt.chan_history import comparable, fetch
from qmt.chanlun import analyze, as_of
from qmt.config import AppError


def sample(day, price):
    return Bar(day, *([D(price)] * 4), day, D(200), D(3000))


class TestHistory(unittest.TestCase):
    def test_cash_and_bonus(self):
        data = dict(factors={'20240102': D(1), '20240103': D(10)/9, '20240104': D(20)/9},
                    actions={'20240103': (D(1), D(1)), '20240104': (D(2), D(0))})
        bars = [sample('20240102', 10), sample('20240103', 9), sample('20240104', '4.5')]
        adjusted, _, events = comparable(data, bars)
        self.assertEqual([round(b.close, 5) for b in adjusted], [D('4.5')] * 3)
        self.assertEqual([b.volume for b in adjusted], [400, 400, 200])
        self.assertEqual([b.amount for b in adjusted], [3000] * 3)
        self.assertEqual(len(events), 2)
        early, _, _ = comparable(data, bars[:2])
        self.assertEqual([b.volume for b in early], [200, 200])
        self.assertEqual(early[-1].close, 9)

    def test_unknown_action_and_mismatch(self):
        bars = [sample('20240102', 30), sample('20240103', 10)]
        for actions in [{}, {'20240103': (2, 0)}]:
            with self.assertRaises(AppError):
                comparable(dict(actions=actions, factors={'20240102': D(1), '20240103': D(3)}), bars)

    def test_split_cutoff_and_warmup(self):
        data = dict(symbol='510300.SH', source='tushare', currency='CNY', market='CN',
                    fetched_at='2024-01-04T15:00:00+08:00', adjustment='none',
                    volume_unit='shares', amount_unit='CNY', listed='20240102', name='样本',
                    suspended=[], actions={'20240103': (3, 0)},
                    factors={'20240102': D(1), '20240103': D(3)}, bars=[
                        dict(symbol='510300.SH', trade_date=day, open=p, high=p, low=p, close=p,
                             volume=100, amount=1000) for day, p in [('20240102', 30), ('20240103', 10)]])
        before = analyze(data, as_of('2024-01-03T14:59:00+08:00'))
        after = analyze(data, as_of('2024-01-03'))
        self.assertEqual(before['日线']['收盘'], 30)
        self.assertFalse(before['权益事件'])
        self.assertEqual(after['日线']['K线'][0]['v'], 300)
        self.assertFalse(after['开盘跳空超三成'])
        checks = after['日线']['预热核对']
        self.assertEqual({c['代码'] for c in checks}, {'B1','B2','B3','S1','S2','S3'})
        self.assertTrue(all(not c['笔数足够'] for c in checks))
        for di, expected in [(2, {6,8,13,16}), (1, {5,7,12,15})]:
            self.assertEqual({c['需要笔数'] for c in checks if c['di'] == di}, expected)

    @patch('qmt.chan_history.Tushare')
    @patch('qmt.sources.Tushare')
    def test_sorted_history_and_verified_halts(self, source, meta):
        sym = '600000.SH'
        api = meta.return_value
        api.call.side_effect = lambda k,*args: [dict(ts_code=sym, list_date='20231229', name='样本')] if k=='stock_basic' else []
        api.calendar.side_effect = lambda a,b: ['20231229'] if a=='20231229' else ['20240102','20240103']
        days = ['20240103', '20231229']
        prices = [dict(ts_code=sym, trade_date=d, open=10, high=10, low=10, close=10, vol=1) for d in days]
        source.return_value.yearly.return_value = prices
        factors = [dict(trade_date=d,adj_factor=1) for d in days]
        api.yearly.side_effect = lambda k,*a: [] if k=='suspend_d' else factors
        with self.assertRaisesRegex(AppError, '缺口'):
            fetch(sym, None, '20240103')
        api.yearly.side_effect = lambda k,*a: ([dict(trade_date='20240102', suspend_type='S', suspend_timing=None)]
                                              if k=='suspend_d' else factors)
        result = fetch(sym, None, '20240103')
        self.assertEqual(result['suspended'], ['20240102'])
        self.assertEqual(result['bars'][0]['trade_date'], '20231229')
        factors.pop()
        with self.assertRaisesRegex(AppError, '缺少复权'):
            fetch(sym, None, '20240103')
        factors.append(dict(trade_date='20231229', adj_factor=1))
        prices.append(prices[0])
        self.assertEqual(len(fetch(sym, None, '20240103')['bars']), 2)
        prices.append(dict(prices[0], vol=2))
        with self.assertRaisesRegex(AppError, '重复'):
            fetch(sym, None, '20240103')

    def test_holding_does_not_label_losses_as_profit(self):
        day = dict(预案=dict(建议='观察', 买入观察=None), 收盘=D('10'), 最近中枢定位=None,
                   笔端点=[dict(价格=D(p), 转折='20240102', 分型=kind)
                         for p,kind in [(8,'底'),(11,'底'),(12,'顶')]])
        plan = holding(day, D(13))
        self.assertIsNone(plan['止盈'])
        self.assertEqual(plan['补仓']['价格'], 11)
        self.assertEqual(plan['风险复核']['价格'], 8)
        self.assertEqual(holding(day, D(11))['止盈']['价格'], 12)
