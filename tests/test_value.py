import unittest
from unittest.mock import Mock

from qmt.config import AppError
from qmt.screen import fetch_universe, shortlist
from qmt.value import assess


class DiscoveryTests(unittest.TestCase):
    @staticmethod
    def snapshot(size):
        client = Mock()
        codes = [f'{600001 + i}.SH' for i in range(size)]
        client.basics.return_value = {code: dict(ts_code=code, name='示例', industry='家用电器', list_date='20000101')
                                     for code in codes}
        client.prices.return_value = {code: dict(close=10, total_share=i, pe_ttm=i, dv_ttm=100-i)
                                      for i, code in enumerate(codes, 1)}

        def call(api, params, fields):
            if api != 'fina_indicator' or (params['start_date'], params['end_date']) != ('20181231', '20221231'):
                raise AssertionError('unexpected financial request')
            return [dict(ts_code=params['ts_code'], end_date=f'{year}1231', ann_date=f'{year+1}0429',
                         profit_dedt=100, roic=12, ocfps=2) for year in range(2018, 2023)]

        client.call.side_effect = call
        return client, codes

    def test_pool_uses_size_not_price_multiples_or_yield(self):
        client, codes = self.snapshot(105)
        client.basics.return_value[codes[-1]]['industry'] = '银行'
        client.basics.return_value[codes[-2]]['industry'] = None
        client.prices.return_value[codes[-3]]['total_share'] = None
        client.prices.return_value[codes[-4]].update(pe_ttm=None, dv_ttm=None)
        universe = fetch_universe(client, '20240102')
        self.assertEqual(client.call.call_count, 100)
        self.assertEqual(set(universe['annual_quality']), set(codes[2:-3]))
        result = shortlist(universe, 1)
        self.assertEqual(result['strategy'], 'buffett')
        self.assertEqual([r['ts_code'] for r in result['candidates']], [codes[2]])
        coverage = result['coverage']
        self.assertEqual((coverage['universe'], coverage['preselected'], coverage['attempted'], coverage['fetched'],
                          coverage['eligible'], coverage['eligible_not_selected']), (105, 100, 100, 100, 100, 99))
        self.assertEqual(sum(coverage['excluded'].values()), 5)
        self.assertIn(codes[-4], [c['ts_code'] for c in shortlist(universe, 100)['candidates']])

    def test_five_year_floor_asof_revisions_and_unknowns(self):
        client, codes = self.snapshot(9)
        universe = fetch_universe(client, '20240102')
        quality = universe['annual_quality']
        histories = [quality[code]['reports'] for code in codes]
        histories[0][0]['roic'] = 3  # Worst year, not the latest or mean, determines research priority.
        histories[1].append(histories[1][0] | {'ann_date': '20240103', 'ocfps': -5})  # Future revision.
        histories[2][0]['ocfps'] = 0
        histories[3].append(histories[3][0] | {'ocfps': 3})  # Conflicting latest same-day editions.
        histories[4].append(histories[4][0] | {'ann_date': None})
        histories[5][0]['profit_dedt'] = None
        histories[6].pop(0)
        quality[codes[7]] = {'error': 'source unavailable'}
        del quality[codes[8]]
        result = shortlist(universe, 9)
        self.assertEqual([c['ts_code'] for c in result['candidates']], [codes[1], codes[0]])
        self.assertEqual([c['lowest_roic'] for c in result['candidates']], ['12', '3'])
        self.assertEqual(result['required_periods'], [f'{year}1231' for year in range(2018, 2023)])
        self.assertEqual(result['candidates'][0]['annual_reports'][0]['ann_date'], '20190429')
        self.assertEqual(result['financial_errors'], {codes[7]: 'source unavailable'})
        self.assertEqual((result['coverage']['attempted'], result['coverage']['fetched']), (8, 7))
        self.assertEqual(sum(result['coverage']['excluded'].values()), 7)
        # An unambiguous revision published on the cutoff supersedes the old positive cash flow.
        histories[1].append(histories[1][0] | {'ann_date': '20240102', 'ocfps': -2})
        self.assertEqual([c['ts_code'] for c in shortlist(universe, 9)['candidates']], [codes[0]])
        del universe['schema']
        with self.assertRaises(AppError):
            shortlist(universe, 9)


class ResearchTests(unittest.TestCase):

    def setUp(self):
        reasons = {'business': '耗材复购贡献五年主要收入', 'moat': '逆风年提价后客户留存率未降',
                   'integrity': '留存利润投入与五年前的资本配置承诺相符',
                   'owner_earnings': '归母常态经营现金扣除维持支出后每股1元', 'cash_debt': '现金储备覆盖到期债务'}
        self.t = dict(strategy='buffett', symbol='600001.SH', currency='CNY', as_of='20240102', holding=False,
                      thesis='低估的经常性利润', falsifier='常态利润不能变现', next_review='年报',
                      checks={k: dict(status='pass', reason=v, disclosed='20231231', source='fixture/年报')
                              for k, v in reasons.items()},
                      valuation=dict(low='9', base='12', high='15', margin='0.3', basis='每股所有者收益 × 倍数',
                                     assumptions='按需求回落、稳定、恢复用9、12、15倍；30%折扣防止需求误判',
                                     disclosed='20231231', source='fixture/估值底稿'))
        self.q = dict(symbol='600001.SH', currency='CNY', adjustment='none', trade_date='20240102',
                      source='fixture', price='8.40', quote_kind='daily_close')

    def test_price_ceiling_not_a_sell_threshold(self):
        result = assess(self.t, self.q)
        self.assertEqual((result['strategy'], result['action'], result['limit_price']), ('buffett', 'consider_buy', '8.40'))
        self.t['holding'] = True
        self.assertEqual(assess(self.t, self.q | {'price': '9'})['action'], 'hold')
        self.assertEqual(assess(self.t, self.q | {'price': '16'})['action'], 'exit_review')

    def test_rejects_retired_theses_and_market_outlooks(self):
        del self.t['strategy']
        for item in (self.t, self.t | {'strategy': 'dividend'}, self.t | {'strategy': 'li-daxiao'}):
            with self.subTest(strategy=item.get('strategy')), self.assertRaisesRegex(AppError, 'buffett'):
                assess(item, self.q)
        self.t['valuation']['dividend_cap'] = '8'
        with self.assertRaisesRegex(AppError, '股息'):
            assess(self.t | {'strategy': 'buffett'}, self.q)

    def test_owner_earnings_and_valuation_evidence_required(self):
        for change in ({'source': ' '}, {'basis': None}, {'assumptions': None}, {'disclosed': '20240103'}):
            with self.subTest(change=change), self.assertRaises(AppError):
                assess(self.t | {'valuation': self.t['valuation'] | change}, self.q)
        self.assertEqual(assess(self.t | {'valuation': None}, self.q)['action'], 'wait')
        self.t['checks']['owner_earnings'] = {'status': 'unknown', 'reason': '无法区分维护与扩张支出'}
        self.assertEqual(assess(self.t, self.q)['action'], 'wait')
        del self.t['checks']['owner_earnings']
        with self.assertRaisesRegex(AppError, 'owner_earnings'):
            assess(self.t, self.q)

    def test_veto_missing_facts_and_stale_quotes(self):
        self.t['checks']['integrity']['status'] = 'fail'
        self.assertEqual(assess(self.t, self.q)['action'], 'pass')
        self.t['checks']['integrity']['status'] = 'unknown'
        self.assertEqual(assess(self.t, self.q)['action'], 'wait')
        self.t['checks']['integrity']['status'] = 'pass'
        self.assertEqual(assess(self.t, self.q | {'trade_date': '20231229'})['action'], 'wait')
        self.t['checks']['integrity']['disclosed'] = '20240103'
        with self.assertRaises(AppError):
            assess(self.t, self.q)
