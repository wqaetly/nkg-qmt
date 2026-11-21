"""Check the evidence fields and price arithmetic of an analyst's Buffett-style thesis."""
import argparse
import json
import sys
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from .config import AppError, atomic_json, date_key, dec, now_cn


STOCK_STRATEGY = 'buffett'


def required(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AppError(f'缺少 {key}。')
    return value.strip()


def assess(thesis, quote):
    if not isinstance(thesis, dict) or not isinstance(quote, dict):
        raise AppError('论点与报价均须为 JSON 对象。')
    if thesis.get('strategy') != STOCK_STRATEGY:
        raise AppError('新个股论点必须明确标记 strategy: buffett；历史论点或大盘判断不能代替个股研究。')
    symbol, currency = required(thesis, 'symbol'), required(thesis, 'currency')
    as_of = date_key(required(thesis, 'as_of'))
    if (quote.get('symbol'), quote.get('currency'), quote.get('adjustment')) != (symbol, currency, 'none'):
        raise AppError('报价与论点的代码、币种不符，或不是未复权价格。')
    trade_date = date_key(required(quote, 'trade_date'))
    if trade_date > as_of or as_of > now_cn().strftime('%Y%m%d'):
        raise AppError('拒绝未来的信息截止日或截止日之后的报价。')
    if quote.get('quote_kind') not in ('snapshot', 'daily_close'):
        raise AppError('需要快照或收盘价，不接受搜索摘要或估算价格。')
    holding = thesis.get('holding')
    if type(holding) is not bool:
        raise AppError('holding 必须明确为 true/false，针对所分析的账户。')
    facts = thesis.get('checks')
    if not isinstance(facts, dict):
        raise AppError('缺少 checks。')
    failures, unknown = [], []
    for key in ('business', 'moat', 'integrity', 'owner_earnings', 'cash_debt'):
        item = facts.get(key)
        if not isinstance(item, dict) or item.get('status') not in ('pass', 'fail', 'unknown'):
            raise AppError(f'{key} 未提供明确评级。')
        required(item, 'reason')
        if item['status'] == 'unknown':
            unknown.append(key)
        else:
            required(item, 'source')
            if date_key(required(item, 'disclosed')) > as_of:
                raise AppError(f'{key} 的证据晚于信息截止日。')
            if item['status'] == 'fail':
                failures.append(key)
    price = dec(quote.get('price'), positive=True)
    result = {'strategy': STOCK_STRATEGY, 'symbol': symbol, 'currency': currency, 'as_of': as_of, 'trade_date': trade_date,
              'price': str(price), 'quote_source': required(quote, 'source'), 'holding': holding,
              'thesis': required(thesis, 'thesis'), 'falsifier': required(thesis, 'falsifier'),
              'next_review': required(thesis, 'next_review'), 'checks': facts,
              'limit_price': None, 'value_range': None}
    valuation = thesis.get('valuation')
    if valuation is not None:
        if not isinstance(valuation, dict):
            raise AppError('valuation 必须为对象或 null。')
        if 'dividend_cap' in valuation or 'dividend_basis' in valuation:
            raise AppError('个股估值不接受历史股息目标价；请按所有者收益重新研究。')
        for key in ('basis', 'assumptions', 'source'):
            required(valuation, key)
        if date_key(required(valuation, 'disclosed')) > as_of:
            raise AppError('估值依据晚于信息截止日。')
        margin = dec(valuation.get('margin'), positive=True)
        if margin >= 1:
            raise AppError('安全边际须在 0 与 1 之间。')
        low, base, high = [dec(valuation.get(k), positive=True) for k in ('low', 'base', 'high')]
        if not low <= base <= high:
            raise AppError('每股估值必须满足悲观 ≤ 基准 ≤ 乐观。')
        if not unknown:
            result['value_range'] = valuation
    else:
        unknown.append('无可复核估值')
    if failures:
        return result | {'action': 'exit_review' if holding else 'pass', 'reason': '价值前提未通过：' + ', '.join(failures)}
    if unknown:
        return result | {'action': 'wait', 'reason': '证据不足：' + ', '.join(unknown)}
    cap = min(low, base * (1 - margin))
    # Conservative reference threshold only; execution validates the actual opening price.
    cap = cap.quantize(Decimal('0.01'), rounding=ROUND_DOWN)
    result.update(limit_price=str(cap), margin_vs_base=str((base - price) / base))
    if trade_date != as_of:
        return result | {'action': 'wait', 'reason': '报价不在判断日，保留估值并等待更新，不作当日买入结论。'}
    if price <= cap:
        return result | {'action': 'consider_add' if holding else 'consider_buy',
                         'reason': '达到保守价格条件；模拟下单前还需核对现金、持仓与单股风险上限。'}
    if holding and price > high:
        return result | {'action': 'exit_review', 'reason': '报价高于乐观估值，复核退出；不因超过买价就机械卖出。'}
    return result | {'action': 'hold' if holding else 'wait', 'reason': '高于研究买价上限；未达到买点不等于已触发卖点。'}


def main():
    parser = argparse.ArgumentParser(description='核验同一标的论点与报价，计算价值区间、安全边际和条件化操作')
    parser.add_argument('--thesis', type=Path, required=True)
    parser.add_argument('--quote', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        if args.output and args.output.resolve() in {args.quote.resolve(), args.thesis.resolve()}:
            raise AppError('输出不能覆盖原始论点或行情。')
        result = assess(*(json.loads(p.read_text(encoding='utf-8-sig')) for p in (args.thesis, args.quote)))
        if args.output:
            atomic_json(args.output, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (AppError, OSError, ValueError, ArithmeticError) as exc:
        sys.exit(f'估值失败：{exc}')


if __name__ == '__main__':
    main()
