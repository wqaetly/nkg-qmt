"""Record a value thesis as an executable paper intent, inside the ledger transaction."""
import hashlib
import json
from types import SimpleNamespace
from decimal import Decimal

from .config import AppError
from .value import assess


def document(path):
    data = path.read_bytes()
    try:
        doc = json.loads(data, parse_float=Decimal)
    except (ValueError, UnicodeError) as exc:
        raise AppError(f'{path.name} 不是有效 JSON。') from exc
    return doc, {'file': str(path.resolve()), 'sha256': hashlib.sha256(data).hexdigest()}


def plan(db, account, args):
    from . import paper

    thesis, thesis_ref = document(args.thesis_file)
    quote, quote_ref = document(args.quote_file)
    if not isinstance(thesis, dict) or thesis.get('currency') != account['currency']:
        raise AppError('论点币种与模拟账户不符。')
    state = paper.value(db, account, SimpleNamespace(as_of=thesis.get('as_of')))
    symbol = paper.symbol_for(thesis.get('symbol'), account['currency'])
    qty = next((p['quantity'] for p in state['positions'] if p['symbol'] == symbol), 0)
    # Private portfolio flags never determine the simulated account's holdings.
    signal = assess(thesis | {'holding': bool(qty)}, quote)
    if args.sell_floor is not None or args.sell_quantity is not None:
        if signal['action'] != 'exit_review' or not qty:
            raise AppError('卖价和股数仅用于已有模拟持仓的退出复核。')
        if args.sell_quantity is not None and (args.sell_floor is None or not 0 < args.sell_quantity <= qty):
            raise AppError('部分退出必须给出底价，卖出股数须为正且不超过持仓。')
    action, size, limit = ('hold' if qty else 'pass'), None, None
    reason = signal['reason']
    pending = db.execute('''SELECT d.id,d.symbol,d.action,d.quantity,d.limit_price,d.research FROM decisions d
        WHERE d.action IN ('buy','sell') AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.decision_id=d.id)
        AND NOT EXISTS (SELECT 1 FROM decisions n WHERE n.review_of=d.id)''')
    reserve = Decimal(0)
    fee_multiplier = 1 + Decimal(account['fee_bps']) / paper.BPS
    for previous in pending:
        if previous['id'] == args.review_of:
            continue
        if previous['symbol'] == symbol:
            raise AppError('该股已有待处理决策；先撮合或用 --review-of 明确替代。')
        if previous['action'] == 'buy' and paper._is_buffett_plan(previous['research']):
            reserve += previous['quantity'] * Decimal(previous['limit_price']) * fee_multiplier
    if args.sell_floor is not None and (signal['trade_date'] != signal['as_of'] or not signal['value_range']):
        reason += ' 缺同日报价或完整估值，仅记录复核，不生成卖单。'
    elif signal['action'] in ('consider_buy', 'consider_add'):
        if args.budget is None or args.lot_size is None:
            reason = '价格符合，但缺模拟单股预算或交易单位，不记录买单。'
        else:
            if args.lot_size <= 0:
                raise AppError('交易单位须为正整数股。')
            cap = Decimal(signal['limit_price'])
            unit = cap * fee_multiplier
            remaining = min(state['cash'] - reserve, paper.number(args.budget) - qty * cap)
            size = max(0, int(remaining // (unit * args.lot_size))) * args.lot_size
            if size:
                action, limit = 'buy', cap
            else:
                size, reason = None, '现金扣除待成交占用或单股预算后，不足一个交易单位。'
    elif qty and signal['action'] == 'exit_review':
        if args.sell_floor is not None:
            action, size, limit = 'sell', args.sell_quantity or qty, paper.number(args.sell_floor, positive=True)
        else:
            reason += ' 未给经研究的退出底价，仅记录复核，不生成卖单。'
    ref = json.dumps({'strategy': signal['strategy'], 'thesis': thesis_ref, 'quote': quote_ref}, ensure_ascii=False)
    note = f"{signal['thesis']} | {reason} | 反证：{signal['falsifier']} | 下次复核：{signal['next_review']}"
    intent = paper._record_decision(db, account, SimpleNamespace(
        id=args.id, date=signal['as_of'], research_date=signal['as_of'], symbol=symbol, action=action,
        quantity=size, limit_price=limit, research=ref, thesis=note, review_of=args.review_of))
    return {'assessment': signal, 'decision': intent, 'filled': False}
