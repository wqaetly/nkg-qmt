"""Mainland cash-market OHLCV. Time labels denote closed bars, China time."""
from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import groupby

from .config import AppError, CN, date_key, dec, now_cn
from .market import Tushare, request_json
from .sources import _cn_fund, _instrument

MINUTES = (60, 30, 15, 5)


@dataclass(frozen=True)
class Bar:
    day: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    known: str
    volume: Decimal | None = None
    amount: Decimal | None = None

    @property
    def date(self):
        return datetime.strptime(self.day, '%Y%m%d %H:%M' if ' ' in self.day else '%Y%m%d')


def quantity(row, data, key):
    if row.get(key) is None:
        return None
    units = {'volume': {'lots': 100, 'shares': 1}, 'amount': {'thousand_CNY': 1000, 'CNY': 1}}
    unit = data.get(key + '_unit')
    if unit not in units[key]:
        raise AppError(f'需要明确 {key}_unit，不能猜测单位。')
    return dec(row[key]) * units[key][unit]


def read_bar(day, row, data):
    bar = Bar(day, *(dec(row.get(k), positive=True) for k in ('open', 'high', 'low', 'close')),
              day, quantity(row, data, 'volume'), quantity(row, data, 'amount'))
    if bar.date.weekday() >= 5 or not all(bar.low <= p <= bar.high for p in (bar.open, bar.close)):
        raise AppError('周末行情或 OHLC 高低关系异常。')
    return bar


def daily(data, cutoff):
    if not isinstance(data, dict) or not isinstance(data.get('bars'), list):
        raise AppError('缺少 history 日线 bars。')
    symbol, market, _, _ = _instrument(data.get('source'), data.get('symbol'), data.get('currency'), for_history=True)
    if market != 'CN' or data.get('market') != market or data.get('adjustment') not in ('none', 'qfq', 'hfq'):
        raise AppError('仅接收内地日线，需注明复权方式。')
    result = []
    for row in data['bars']:
        if not isinstance(row, dict):
            raise AppError('日线格式异常。')
        day = date_key(row.get('trade_date'))
        if day > cutoff:
            continue
        if row.get('symbol') != symbol or (result and day <= result[-1].day):
            raise AppError('证券不一致、日期重复或未升序。')
        if row.get('complete', True) is not True:
            if day == cutoff:
                continue
            raise AppError('历史中间有未完成日线，请核实数据。')
        result.append(read_bar(day, row, data))
    return result


def combine(group, known=None):
    def total(key):
        values = [getattr(b, key) for b in group]
        return None if None in values else sum(values)
    last = group[-1]
    return Bar(last.day, group[0].open, max(b.high for b in group), min(b.low for b in group),
               last.close, known or last.known, total('volume'), total('amount'))


def periods(bars, monthly=False, sessions=None):
    def key(d):
        return (d.year, d.month) if monthly else d.isocalendar()[:2]

    calendar = {}
    for day in sessions or []:
        calendar.setdefault(key(datetime.strptime(day, '%Y%m%d')), []).append(day)
    groups = [list(g) for _, g in groupby(bars, key=lambda b: key(b.date))]
    for i, group in enumerate(groups):
        first, last = group[0].date, group[-1]
        if calendar:
            if [b.day for b in group] == calendar.get(key(first)):
                yield combine(group)
            continue
        if i == 0 and (first.day != 1 if monthly else first.weekday() != 0):
            continue
        d = last.date
        if (d.day == monthrange(d.year, d.month)[1] if monthly else d.weekday() == 4):
            yield combine(group)
        elif i + 1 < len(groups):
            yield combine(group, groups[i + 1][0].day)


def minute_history(source, symbol, start, limit):
    """Return independent 5-minute bars. Never forward provider credentials to public feeds."""
    if source == 'tushare':
        endpoint = 'etf_mins' if _cn_fund(symbol) else 'stk_mins'
        begin = max(start, (limit - timedelta(days=30)).strftime('%Y%m%d'))
        params = dict(ts_code=symbol, freq='5min', start_date=datetime.strptime(begin, '%Y%m%d').strftime('%Y-%m-%d 09:30:00'),
                      end_date=limit.strftime('%Y-%m-%d %H:%M:%S'))
        raw = Tushare().call(endpoint, params, 'ts_code,trade_time,open,high,low,close,vol,amount')
        if any(r.get('ts_code') != symbol for r in raw):
            raise AppError('分钟行情代码不匹配。')
        rows = [dict(r, symbol=symbol, volume=r['vol']) for r in raw]
    elif source == 'sina' and symbol.endswith(('.SH', '.SZ')):
        endpoint = 'CN_MarketData.getKLineData'
        code = symbol[-2:].lower() + symbol[:6]
        raw = request_json('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                           f'{endpoint}?symbol={code}&scale=5&ma=no&datalen=800', timeout=10)
        if not isinstance(raw, list) or any(not isinstance(r, dict) or 'day' not in r for r in raw):
            raise AppError('新浪未返回有效五分钟数据。')
        rows = [dict(r, symbol=symbol, trade_time=r['day'], amount=None) for r in raw]
    else:
        raise AppError('该来源不支持此证券分钟线。')
    return dict(source=source, endpoint=endpoint, symbol=symbol, adjustment='none',
                volume_unit='shares', amount_unit='CNY', fetched_at=now_cn().isoformat(),
                bars=sorted(rows, key=lambda r: r['trade_time']))


def minutes(data, daily_data, limit, sessions=None):
    if (not isinstance(data, dict) or data.get('symbol') != daily_data['symbol']
            or data.get('adjustment') != daily_data['adjustment'] or not isinstance(data.get('bars'), list)):
        raise AppError('分钟文件需与日线同代码、同复权口径。')
    if data.get('frequency', '5min') != '5min' or data.get('time_label', 'end') != 'end':
        raise AppError('只接收按结束时刻标记的五分钟文件。')
    fetched = datetime.fromisoformat(data.get('fetched_at', ''))
    if fetched.tzinfo is None:
        raise AppError('分钟抓取时间缺时区。')
    limit = min(limit, fetched.astimezone(CN))
    by_day = {}
    previous = None
    for row in data['bars']:
        if not isinstance(row, dict):
            raise AppError('分钟行必须为对象。')
        dt = datetime.strptime(row['trade_time'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=CN)
        if dt > limit:
            continue
        if row.get('complete', True) is not True:
            continue
        day = dt.strftime('%Y%m%d')
        if day < daily_data.get('start', '00000000'):
            continue
        if row.get('symbol') != data['symbol'] or (previous and dt <= previous):
            raise AppError('分钟代码、顺序或重复时间异常。')
        if sessions is not None and day not in sessions:
            raise AppError('出现非交易日的分钟数据。')
        previous = dt
        clock = dt.hour * 60 + dt.minute
        if dt.second or clock % 5 or not (570 <= clock <= 690 or 780 < clock <= 900):
            raise AppError('分钟线需按上海交易时段的五分钟结束时间标记。')
        by_day.setdefault(day, {})[clock] = read_bar(dt.strftime('%Y%m%d %H:%M'), row, data)
    result = {n: [] for n in MINUTES}
    for slots in by_day.values():
        if 570 in slots:  # Opening auction, counted once, not a separate five-minute bar.
            auction = slots.pop(570)
            if 575 in slots:
                slots[575] = combine([auction, slots[575]])
        for n in MINUTES:
            for opening in (570, 780):
                for left in range(opening, opening + 120, n):
                    group = [slots.get(t) for t in range(left + 5, left + n + 1, 5)]
                    if None not in group:
                        result[n].append(combine(group))
    return result
