import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
import hashlib
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

from qmt import paper
from qmt.config import AppError


D = Decimal
SYMBOL = '600519.SH'


class PaperTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.db = self.root / 'paper.sqlite3'
        self.parser = paper.arguments()
        self.cmd('init', '--date', '20250101', '--cash', '1000', '--fee-bps', '100', '--slippage-bps', '100')

    def cmd(self, *args):
        return paper.run(self.parser.parse_args(['--db', str(self.db), *args]))

    def inputs(self, key, day, limit, action='buy'):
        base = D(limit) * 2
        valuation = dict(low=limit, base=str(base), high=str(base + 1), margin='.5',
                         source='fixture/年报', disclosed=day, basis='所有者收益乘保守倍数',
                         assumptions='稳定需求，对周期性订单留五折安全边际')
        evidence = dict(business='客户复购，核心需求跨越周期', moat='稳定留存率支持定价权',
                        integrity='资本配置承诺与结果相符', owner_earnings='经营现金扣除维持支出后持续为正',
                        cash_debt='下行情景下现金仍覆盖到期债务')
        thesis = dict(strategy='buffett', symbol=SYMBOL, currency='CNY', as_of=day, holding=True,
                      thesis='扣除维持支出的盈利持续', falsifier='现金覆盖率下滑', next_review='年报',
                      checks={k: dict(status='pass', reason=v, source='fixture/年报', disclosed=day)
                              for k, v in evidence.items()}, valuation=valuation)
        quote = dict(symbol=SYMBOL, currency='CNY', trade_date=day, adjustment='none', source='fixture/收盘',
                     price=limit if action == 'buy' else str(base + 2), quote_kind='daily_close')
        files = [self.root / (key + suffix) for suffix in ('.thesis.json', '.quote.json')]
        for path, obj in zip(files, (thesis, quote)):
            path.write_text(json.dumps(obj), encoding='utf-8')
        return files

    def decide(self, key, day, action='buy', qty='10', limit='11', *extra):
        if action in ('buy', 'sell'):
            thesis, quote = self.inputs(key, day, limit, action)
            if action == 'buy':
                held = sum(p['quantity'] for p in self.cmd('value', '--as-of', day)['positions'] if p['symbol'] == SYMBOL)
                order = ['--budget', str(D(limit) * (held + int(qty) * D('1.01'))), '--lot-size', '1']
            else:
                order = ['--sell-floor', limit, '--sell-quantity', qty]
            return self.cmd('plan', '--id', key, '--thesis-file', str(thesis), '--quote-file', str(quote), *order, *extra)
        return self.cmd('decide', '--id', key, '--date', day, '--symbol', SYMBOL, '--action', action,
                        '--research', 'reports/' + key, '--thesis', '核验后判断', *extra)

    def test_only_evidenced_plans_create_orders_and_preserve_origin(self):
        for action in ('buy', 'sell'):
            with self.subTest(action=action), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                self.cmd('decide', '--id', 'manual', '--date', '20250101', '--symbol', SYMBOL, '--action', action,
                         '--research', '{"strategy":"buffett"}', '--thesis', 'free text')
        thesis, quote = self.inputs('input', '20250101', '11')
        base = json.loads(thesis.read_text(encoding='utf-8'))
        args = ('plan', '--id', 'tested', '--thesis-file', str(thesis), '--quote-file', str(quote),
                '--budget', '200', '--lot-size', '5')
        for strategy in (None, 'dividend', 'li-daxiao'):
            invalid = dict(base, strategy=strategy)
            if strategy is None:
                del invalid['strategy']
            thesis.write_text(json.dumps(invalid), encoding='utf-8')
            with self.subTest(strategy=strategy), self.assertRaisesRegex(AppError, 'buffett'):
                self.cmd(*args)
        thesis.write_text(json.dumps(base), encoding='utf-8')
        result = self.cmd(*args)
        self.assertFalse(result['filled'])
        self.assertFalse(result['assessment']['holding'])  # inputs declare a private holding; the ledger is flat.
        self.assertEqual((result['decision']['action'], result['decision']['quantity']), ('buy', 15))
        ref = json.loads(self.review('20250101', 'tested')['research'])
        self.assertEqual(ref['strategy'], 'buffett')
        for key, path in [('thesis', thesis), ('quote', quote)]:
            self.assertEqual(ref[key], {'file': str(path.resolve()), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})

    def test_legacy_pending_decision_can_be_reviewed_not_filled(self):
        with paper.ledger(self.db, 'rw') as (db, _):
            db.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?)',
                       ('legacy', '20250101', SYMBOL, 'buy', 10, '11', 'original-note', '20250101', '旧判断', None))
        pkg = self.market(('20250102', '10', '11', '5'))
        with self.assertRaisesRegex(AppError, '历史'):
            self.execute('legacy', '20250102', pkg)
        self.assertEqual(self.review('20250102', 'legacy')['research'], 'original-note')
        result = self.decide('new', '20250101', 'buy', '10', '11', '--review-of', 'legacy')
        self.assertEqual(result['decision']['review_of'], 'legacy')
        self.assertEqual(self.review('20250101', 'legacy')['status'], 'superseded')
        self.assertEqual(self.execute('new', '20250102', pkg)['status'], 'filled')

    def test_exit_veto_without_valuation_does_not_sell(self):
        self.decide('buy', '20250101')
        self.execute('buy', '20250102', self.market(('20250102', '10', '11', '5')))
        thesis, quote = self.inputs('exit', '20250102', '9', 'sell')
        doc = json.loads(thesis.read_text(encoding='utf-8'))
        doc['checks']['integrity'].update(status='fail', reason='披露了未批准的占款')
        doc['valuation'] = None
        thesis.write_text(json.dumps(doc), encoding='utf-8')
        args = ('plan', '--id', 'exit', '--thesis-file', str(thesis), '--quote-file', str(quote), '--sell-floor', '9')
        with self.assertRaisesRegex(AppError, '股数'):
            self.cmd(*args, '--sell-quantity', '11')
        result = self.cmd(*args)
        self.assertEqual((result['assessment']['action'], result['decision']['action']), ('exit_review', 'hold'))

    def market(self, *rows, **fields):
        pkg = dict(symbol=SYMBOL, source='tushare', market='CN', currency='CNY', endpoint='daily',
                   fetched_at='2025-02-01T16:00:00+08:00', start='20250101', end='20250131',
                   adjustment='none', volume_unit='lots')
        pkg.update(fields)
        pkg['bars'] = [dict(symbol=pkg['symbol'], trade_date=day, open=op, close=cl,
                            high=str(max(D(op), D(cl))), low=str(min(D(op), D(cl))), volume=vol)
                       for day, op, cl, vol in rows]
        path = self.root / 'daily.json'
        path.write_text(json.dumps(pkg), encoding='utf-8')
        return str(path)

    def execute(self, key, day, pkg):
        return self.cmd('execute', '--id', key, '--through', day, '--market-file', pkg)

    def mark(self, day, pkg):
        return self.cmd('mark', '--date', day, '--market-file', pkg)

    def review(self, day, key):
        return self.cmd('review', '--as-of', day, '--id', key)['decisions'][0]

    def test_cash_fifo_dividend_and_historical_attribution(self):
        pkg = self.market(('20250102', '10', '11', '100'), ('20250103', '12', '13', '1'),
                          ('20250106', '13', '13', '1'))
        self.decide('b', '20250101')
        trade = self.execute('b', '20250103', pkg)
        self.assertEqual((trade['day'], trade['modeled_price'], trade['fee']), ('20250102', D('10.1'), D('1.01')))
        self.assertEqual(trade['quote']['source'], 'tushare')
        self.assertEqual(len(trade['quote']['sha256']), 64)
        self.assertEqual(self.review('20250101', 'b')['status'], 'pending')
        self.decide('s', '20250102', 'sell', '4', '11')
        self.mark('20250102', pkg)
        self.assertEqual(self.execute('s', '20250103', pkg)['fee'], D('.4752'))
        missing = self.cmd('value', '--as-of', '20250103')
        self.assertEqual(missing['unpriced'], [SYMBOL])
        for k in ('equity', 'booked_pnl', 'booked_return', 'market_value', 'unrealized_pnl'):
            self.assertIsNone(missing[k])
        div = ['--symbol', SYMBOL, '--record-date', '20250102', '--pay-date', '20250106',
               '--net-per-share', '.5', '--source', 'research/dividend-payment']
        payment = self.cmd('dividend', '--id', 'payout', *div)
        self.assertEqual((payment['quantity'], payment['amount']), (10, D('5')))
        with self.assertRaises(sqlite3.IntegrityError):
            self.cmd('dividend', '--id', 'different-id', *div)
        self.mark('20250106', pkg)
        v = self.cmd('value', '--as-of', '20250106')
        self.assertEqual(v['positions'][0]['quantity'], 6)
        self.assertEqual(v['cash'], D('950.0348'))
        self.assertEqual(v['modeled_slippage_cost'], D('1.48'))
        self.assertEqual(v['fees_paid'], D('1.4852'))
        self.assertEqual(v['booked_pnl'], D('28.0348'))
        self.assertEqual(v['booked_return'], D('.0280348'))
        self.assertEqual(v['realized_trade_pnl'], D('6.2408'))
        self.assertEqual(v['unrealized_pnl'], D('16.794'))
        self.assertEqual(v['net_dividends_booked'], D('5'))
        before_pay = self.cmd('value', '--as-of', '20250103')
        self.assertEqual(before_pay['net_dividends_booked'], 0)
        self.assertIsNone(before_pay['equity'])  # neither earlier nor later close
        self.assertEqual(self.review('20250106', 's')['attribution']['realized_trade_pnl'], D('6.2408'))
        buy = self.review('20250106', 'b')['attribution']
        self.assertEqual((buy['remaining_quantity'], buy['realized_trade_pnl'], buy['net_dividends_booked']),
                         (6, D('6.2408'), D('5')))

    def test_fifo_multiple_lots_and_full_exit(self):
        pkg = self.market(('20250102', '10', '11', '2'), ('20250103', '6', '6', '2'),
                          ('20250106', '8', '8', '2'), ('20250107', '9', '9', '2'))
        self.decide('old', '20250101', 'buy', '2', '11')
        self.execute('old', '20250102', pkg)
        self.decide('new', '20250102', 'buy', '3', '9')
        self.execute('new', '20250103', pkg)
        self.decide('sale', '20250103', 'sell', '4', '7')
        self.execute('sale', '20250106', pkg)
        old, new = (self.review('20250106', key)['attribution'] for key in ('old', 'new'))
        self.assertEqual(old['remaining_quantity'], 0)
        self.assertEqual(old['unrealized_pnl'], 0)
        self.assertEqual(old['realized_trade_pnl'], (D('7.8408') - D('10.201')) * 2)
        self.assertEqual(new['remaining_quantity'], 1)
        self.assertIsNone(new['unrealized_pnl'])
        self.assertEqual(new['realized_trade_pnl'], (D('7.8408') - D('6.1206')) * 2)
        self.decide('final', '20250106', 'sell', '1', '8')
        self.execute('final', '20250107', pkg)
        flat = self.cmd('value', '--as-of', '20250107')
        self.assertEqual(flat['positions'], [])
        self.assertEqual(flat['booked_pnl'], flat['realized_trade_pnl'])

    def test_expiry_at_first_eligible_open_after_suspension(self):
        pkg = self.market(('20250102', '1', '1', '0'), ('20250103', '12', '9', '1'),
                          ('20250106', '8', '8', '100'))
        self.decide('b', '20250101')
        result = self.execute('b', '20250102', pkg)
        self.assertEqual(result['status'], 'pending_no_open')
        result = self.execute('b', '20250106', pkg)
        self.assertEqual((result['status'], result['day'], result['quantity_filled']), ('expired_limit', '20250103', 0))
        with self.assertRaises(AppError):
            self.execute('b', '20250106', pkg)
        self.assertEqual(self.cmd('value', '--as-of', '20250106')['cash'], 1000)

    def test_rollback_and_no_backfill(self):
        # Exercise matching's independent funds/inventory guards with deliberately inconsistent ledger rows.
        ref = self.decide('initial', '20250101')['decision']['research']
        self.decide('initial-cancel', '20250101', 'pass', None, None, '--review-of', 'initial')
        with paper.ledger(self.db, 'rw') as (db, account):
            for key, action, qty, limit in [('large', 'buy', 100, '20'), ('short', 'sell', 1, '1')]:
                paper._record_decision(db, account, SimpleNamespace(id=key, date='20250101', research_date=None,
                    symbol=SYMBOL, action=action, quantity=qty, limit_price=limit, research=ref,
                    thesis='故意构造的超额委托', review_of=None))
        pkg = self.market(('20250102', '10', '10', '1'))
        for key, reason in [('large', '现金不足'), ('short', '持仓不足')]:
            with self.assertRaisesRegex(AppError, reason):
                self.execute(key, '20250102', pkg)
            self.assertEqual(self.review('20250102', key)['status'], 'pending')
        for key in ('large', 'short'):
            self.decide(key + '-cancel', '20250101', 'pass', None, None, '--review-of', key)
        self.decide('ok', '20250101')  # failed transactions did not advance account day
        self.execute('ok', '20250102', pkg)
        self.mark('20250102', pkg)
        with self.assertRaises(AppError):
            self.execute('short', '20250102', pkg)
        with self.assertRaises(AppError):
            self.decide('retro', '20250101')
        with self.assertRaises(sqlite3.IntegrityError):
            self.mark('20250102', pkg)
        with self.assertRaises(AppError):
            self.mark('20250103', pkg)
        with self.assertRaises(AppError):
            self.cmd('init', '--date', '20250101', '--cash', '1')
        self.assertEqual(self.cmd('value', '--as-of', '20250102')['positions'][0]['quantity'], 10)

    def test_only_matching_raw_market_packet_with_coverage(self):
        self.decide('buy', '20250101')
        row = ('20250103', '9', '10', '1')
        for fields in ({'symbol': '000001.SZ'}, {'currency': 'USD'}, {'adjustment': 'qfq'},
                       {'market': 'HK'}, {'start': '20250103'}, {'end': '20250102'},
                       {'fetched_at': '2025-01-03T09:00:00+08:00'}, {'fetched_at': '3000-01-01T16:00:00Z'}):
            with self.subTest(fields=fields), self.assertRaises(AppError):
                self.execute('buy', '20250103', self.market(row, **fields))
        with self.assertRaises(AppError):
            self.execute('buy', '20250103', self.market(row, row))
        with self.assertRaises(AppError):
            self.execute('buy', '20250101', self.market(row))
        with self.assertRaises(AppError):
            self.mark('20990103', self.market(row))
        self.assertEqual(self.execute('buy', '20250102', self.market(row))['status'], 'pending_no_open')

    def test_append_only_review_and_non_orders(self):
        self.decide('b', '20250101')
        self.decide('h', '20250102', 'hold', None, None, '--review-of', 'b')
        self.decide('p', '20250103', 'pass', None, None, '--review-of', 'h')
        self.assertEqual(self.review('20250101', 'b')['status'], 'pending')
        self.assertEqual(self.review('20250102', 'b')['status'], 'superseded')
        for key in ('h', 'p'):
            decision = self.review('20250103', key)
            self.assertEqual(decision['status'], 'no_order')
            self.assertIsNone(decision['quote'])
            self.assertEqual(decision['research'], 'reports/' + key)
        for key in ('b', 'h', 'p'):
            with self.assertRaises(AppError):
                self.execute(key, '20250106', self.market(('20250106', '5', '6', '1')))
        with self.assertRaises(AppError):
            self.decide('leak', '20250103', 'hold', None, None, '--research-date', '20250106')
        with self.assertRaises(sqlite3.IntegrityError):
            self.decide('p', '20250103', 'pass')
        self.assertEqual(self.cmd('value', '--as-of', '20250106')['cash'], 1000)

    def test_non_cny_isolation_and_cli_json_errors(self):
        for currency, market, symbol in [('HKD', 'HK', '00700.HK'), ('USD', 'US', 'AAPL')]:
            with self.subTest(currency=currency):
                self.db = self.root / (currency + '.sqlite3')
                self.cmd('init', '--date', '20250101', '--cash', '123.45', '--currency', currency)
                with self.assertRaises(AppError):
                    self.decide('wrong', '20250101')
                pkg = self.market(('20250102', '9', '10', '1'), symbol=symbol, currency=currency, market=market,
                                  source='futu', endpoint='request_history_kline', volume_unit='shares')
                self.assertEqual(self.mark('20250102', pkg)['symbol'], symbol)
                out = StringIO()
                with redirect_stdout(out):
                    self.assertEqual(paper.main(['--db', str(self.db), 'value', '--as-of', '20250102']), 0)
                self.assertEqual(json.loads(out.getvalue())['cash'], '123.45')
        unknown = self.root / 'missing.sqlite3'
        errors = StringIO()
        with redirect_stderr(errors):
            self.assertNotEqual(paper.main(['--db', str(unknown), 'review', '--as-of', '20250102']), 0)
        self.assertIn('纸上账本错误', errors.getvalue())
        self.assertFalse(unknown.exists())
