"""Tushare daily history. Keep raw rows until the replay cutoff is known."""
from dataclasses import replace
from decimal import Decimal

from .config import AppError, date_key, dec
from .market import Tushare, year_ranges
from .sources import _cn_fund, history

# Independent share evidence is required. Never infer a split from a price change.
# https://www.kysec.cn/html/2026/dongtai_0701/5475.html
# https://fundf10.eastmoney.com/fhsp_588170.html
SPLITS = {'588170.SH': {'20260706': 3}}


def fetch(symbol, start, end):
    api = Tushare()
    fund = _cn_fund(symbol)
    params = dict(ts_code=symbol)
    basic = api.call('fund_basic' if fund else 'stock_basic',
                     dict(params, market='E') if fund else params, 'ts_code,name,list_date')
    matches = [x for x in basic if x['ts_code'] == symbol and x.get('list_date')]
    if len(matches) != 1:
        raise AppError('无法唯一核实上市日，停止拉取。')
    listed = date_key(matches[0]['list_date'])
    start = max(listed, date_key(start) if start else listed)
    data = history('tushare', symbol, start, end, deduplicate=True)
    days = {x['trade_date'] for x in data['bars']}
    calendar = {day for a, b in year_ranges(start, end) for day in api.calendar(a, b)}
    if days - calendar:
        raise AppError('日线中有非交易日。')
    missing = calendar - days
    if missing:
        suspended = {x['trade_date'] for x in api.yearly(
            'suspend_d', symbol, start, end, 'ts_code,trade_date,suspend_type,suspend_timing')
            if x['suspend_type'] == 'S' and not x['suspend_timing']}
        if missing - suspended:
            raise AppError('未核实为全天停牌的行情缺口，停止计算：' + ','.join(sorted(missing - suspended)[:10]))
    endpoint = 'fund_adj' if fund else 'adj_factor'
    factors = {}
    for x in api.yearly(endpoint, symbol, start, end, 'ts_code,trade_date,adj_factor'):
        day = x['trade_date']
        value = dec(x['adj_factor'], positive=True)
        if day in factors and factors[day] != value:
            raise AppError('同日复权因子冲突。')
        factors[day] = value
    if days - factors.keys():
        raise AppError('缺少复权因子，禁止拼接原价。')
    actions = {day: (Decimal(ratio), Decimal(0)) for day, ratio in SPLITS.get(symbol, {}).items()
               if start < day <= end}
    for row in api.call('fund_div' if fund else 'dividend', params,
                        'ts_code,ex_date,div_cash' if fund else 'ts_code,ex_date,div_proc,stk_div,cash_div_tax'):
        if row['ts_code'] != symbol or (not fund and row['div_proc'] != '实施') or not row.get('ex_date'):
            continue
        day = date_key(row['ex_date'])
        if not start < day <= end:
            continue
        cash = dec(row['div_cash' if fund else 'cash_div_tax'] or 0)
        bonus = dec(row.get('stk_div') or 0)
        if not cash and not bonus:
            continue
        if day in actions or cash < 0 or bonus < 0:
            raise AppError('权益信息重复或异常。')
        actions[day] = (1 + bonus, cash)
    return dict(data, name=matches[0]['name'], listed=listed, suspended=sorted(missing),
                factors=factors, actions=actions, endpoint=data['endpoint'] + '+' + endpoint)


def comparable(data, bars):
    """Return cutoff-basis display bars and per-session price/share bases."""
    factors = data['factors']
    shares = Decimal(1)
    bases, changes = [], []
    days = {b.day for b in bars}
    if bars and any(bars[0].day < d <= bars[-1].day and d not in days for d in data['actions']):
        raise AppError('除权日缺少日线，无法对齐权益。')
    for i, bar in enumerate(bars):
        factor = factors[bar.day]
        if i:
            prev = bars[i-1]
            ratio = factor / factors[prev.day]
            units, cash = data['actions'].get(bar.day, (Decimal(1), Decimal(0)))
            if ratio != 1 or units != 1 or cash:
                if (units == 1 and not cash) or cash >= prev.close:
                    raise AppError(f'{bar.day} 因子变动缺少可核实权益依据，停止分析。')
                expected = units * prev.close / (prev.close - cash)
                if abs(ratio / expected - 1) > Decimal('0.001'):
                    raise AppError(f'{bar.day} 复权因子与分红送转或拆分不符。')
                shares *= units
                changes.append(dict(日期=bar.day, 价格因子=factor, 份额倍数=units, 每份现金=cash))
        bases.append((factor, shares))
    return [rebase(b, base, bases[-1]) for b, base in zip(bars, bases)], bases, changes


def rebase(bar, source, target):
    if source == target:
        return bar
    prices = {k: getattr(bar, k) * source[0] / target[0] for k in ('open', 'high', 'low', 'close')}
    volume = None if bar.volume is None else bar.volume * target[1] / source[1]
    return replace(bar, volume=volume, **prices)
