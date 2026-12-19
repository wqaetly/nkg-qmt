"""Offline structure evidence on qmt.sources history JSON, never orders."""
import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import groupby
from bisect import bisect_right
from pathlib import Path

from .config import AppError, CN, date_key, dec, load_env, now_cn
from .sources import _instrument, history


@dataclass(frozen=True)
class Bar:
    day: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    known: str

    @property
    def date(self):
        return datetime.strptime(self.day, '%Y%m%d')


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
        bar = Bar(day, *(dec(row.get(k), positive=True) for k in ('open', 'high', 'low', 'close')), day)
        if bar.date.weekday() >= 5 or not all(bar.low <= p <= bar.high for p in (bar.open, bar.close)):
            raise AppError('周末日线或 OHLC 高低关系异常。')
        result.append(bar)
    return result


def weekly(bars):
    # A holiday-shortened week becomes observable on the next available session.
    groups = [list(g) for _, g in groupby(bars, key=lambda b: b.date.isocalendar()[:2])]
    for i, group in enumerate(groups):
        if i == 0 and group[0].date.weekday() != 0:
            continue
        last = group[-1]
        if last.date.weekday() == 4:
            known = last.day
        elif i + 1 < len(groups):
            known = groups[i + 1][0].day
        else:
            break
        yield Bar(last.day, group[0].open, max(b.high for b in group),
                  min(b.low for b in group), last.close, known)


@dataclass(frozen=True)
class Point:
    index: int
    price: Decimal
    top: bool
    known: str


def turns(bars):
    for i in range(1, len(bars) - 1):
        a, b, c = bars[i - 1:i + 2]
        if b.high > max(a.high, c.high) and b.low > max(a.low, c.low):
            yield Point(i, b.high, True, c.known)
        elif b.low < min(a.low, c.low) and b.high < min(a.high, c.high):
            yield Point(i, b.low, False, c.known)


def strokes(bars, symbol, period):
    """Replay CZSC and require one additional BI before accepting an endpoint."""
    from importlib.metadata import version
    if version('czsc') != '1.0.3':
        raise AppError('仅验证 czsc==1.0.3。')
    from czsc import CZSC, Freq, RawBar

    freq = Freq.D if period == '日线' else Freq.W
    indices = {b.day: i for i, b in enumerate(bars)}
    accepted = []
    model = None
    for i, b in enumerate(bars):
        raw = RawBar(symbol=symbol, id=i, dt=b.date, freq=freq, open=float(b.open),
                     high=float(b.high), low=float(b.low), close=float(b.close), vol=0, amount=0)
        if model is None:
            model = CZSC([raw], max_bi_num=len(bars) + 1, min_bi_len=7)
        else:
            model.update(raw)
        current = model.bi_list
        # A provisional successor may disappear without changing its predecessor.
        if len(current) < len(accepted):
            raise AppError('CZSC 已确认笔被撤回，停止分析。')
        for j, bi in enumerate(current[:max(len(accepted), len(current) - 1)]):
            start = indices[bi.sdt.strftime('%Y%m%d')]
            end = indices[bi.edt.strftime('%Y%m%d')]
            top = bi.fx_b.fx > bi.fx_a.fx
            pair = (start, end, top, Decimal(str(bi.fx_a.fx)), Decimal(str(bi.fx_b.fx)))
            if j < len(accepted):
                if accepted[j] != pair:
                    raise AppError('CZSC 已确认笔发生修订，停止分析。')
                continue
            accepted.append(pair)
            if j == 0:
                yield Point(start, pair[3], not top, b.known)
            yield Point(end, pair[4], top, b.known)


def center(points):
    ranges = [sorted((a.price, b.price)) for a, b in zip(points, points[1:])]
    lower = max(lo for lo, _ in ranges)
    upper = min(hi for _, hi in ranges)
    return (lower, upper) if lower < upper else None


def weaker(points):
    a, b, c, d = points
    prior, current = abs(b.price - a.price), abs(d.price - c.price)
    n, m = b.index - a.index, d.index - c.index
    new_extreme = d.price > b.price if d.top else d.price < b.price
    if new_extreme and current < prior and current * n < prior * m:
        return dict(前幅度=prior, 本幅度=current, 前耗时K=n, 本耗时K=m,
                    前极值=b.price, 新极值=d.price)


def events(bars, points):
    known = [b.known for b in bars]
    run = []
    for p in points:
        if run and (run[-1].top == p.top or
                    (p.price <= run[-1].price if p.top else p.price >= run[-1].price)):
            run.clear()
        run.append(p)
        if len(run) < 4:
            continue
        side = '卖' if p.top else '买'
        base = dict(发生=bars[p.index].day, 首次确认=p.known, 价格=p.price)
        zone = center(run[-4:])
        if zone:
            yield dict(base, 类型='中枢候选', 起点=bars[run[-4].index].day, 下沿=zone[0], 上沿=zone[1])
        evidence = weaker(run[-4:])
        if evidence:
            yield dict(base, 类型=('顶' if p.top else '底') + '背驰线索',
                       起点=bars[run[-4].index].day, **evidence)
        if len(run) < 6:
            continue
        # First reversal and retest after the fourth point, no skipped swings.
        six = run[-6:]
        anchor = six[3]
        context = dict(base, 起点=bars[six[0].index].day, 参照转折=bars[anchor.index].day,
                       参照确认=anchor.known)
        evidence = weaker(six[:4])
        zone = center(six[:4])
        for rank, level in [('二', anchor.price if evidence else None),
                            ('三', (zone[0] if p.top else zone[1]) if zone else None)]:
            if level is None:
                continue
            # Reject wick violations including the bars used to confirm the retest.
            end = bisect_right(known, p.known)
            segment = bars[anchor.index + 1:end]
            if rank == '三':
                breakout = run[-2]
                segment = bars[breakout.index + 1:end]
                if not (breakout.price < level if p.top else breakout.price > level):
                    continue
            breached = any((b.high >= level if p.top else b.low <= level)
                           for b in segment)
            if not breached:
                details = evidence if rank == '二' else dict(下沿=zone[0], 上沿=zone[1])
                yield dict(context, 类型=rank + side + '候选', 失效位=level,
                           失效条件='最高价≥失效位' if p.top else '最低价≤失效位', **details)


def summarize(bars, points):
    points = list(points)
    history = list(events(bars, points))
    state = {}
    latest = {e['类型']: e for e in history if '失效位' in e}
    for item in latest.values():
        level = item['失效位']
        hit = next((b for b in bars if b.known > item['首次确认'] and
                    (b.high >= level if '卖' in item['类型'] else b.low <= level)), None)
        state[item['类型']] = dict(首次确认=item['首次确认'], 失效位=level, 失效确认=hit.known if hit else None)
    kinds = ('中枢候选', '底背驰线索', '顶背驰线索', '二买候选', '二卖候选', '三买候选', '三卖候选')
    seen = {e['类型'] for e in history}
    return dict(行情截止=bars[-1].day if bars else None, 根数=len(bars), 转折数=len(points),
                状态='缺数据' if not bars else '有历史证据' if history else '结构不足或条件未满足',
                末端='未确认', 未确认=[k for k in kinds if k not in seen],
                事件=history, 各类最近候选=state)


def closed_day(limit):
    local = limit.astimezone(CN)
    if local.hour < 15:
        local -= timedelta(days=1)
    return local.strftime('%Y%m%d')


def as_of(value):
    if len(value) == 10:
        return datetime.strptime(value, '%Y-%m-%d').replace(hour=15, tzinfo=CN)
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('时间需带时区。')
    return result


def analyze(data, asof, engine='simple'):
    if engine not in ('simple', 'czsc'):
        raise AppError('未知引擎。')
    if asof.tzinfo is None:
        raise AppError('截止时间需带时区。')
    if not isinstance(data, dict) or not isinstance(data.get('fetched_at'), str):
        raise AppError('缺少 history 日线或 fetched_at。')
    fetched = datetime.fromisoformat(data['fetched_at'])
    if fetched.tzinfo is None:
        raise AppError('缺少带时区的 fetched_at。')
    limit = min(asof, fetched, now_cn()).astimezone(CN)
    cutoff = closed_day(limit)
    bars = daily(data, cutoff)
    results = {}
    for name, series in [('日线', bars), ('周线', list(weekly(bars)))]:
        points = turns(series) if engine == 'simple' else strokes(series, data['symbol'], name)
        results[name] = summarize(series, points)
    return dict(证券=data['symbol'], 来源=data['source'], 接口=data.get('endpoint'), 合成样本=data.get('synthetic', False),
                行情起点=bars[0].day if bars else None, 复权=data['adjustment'], 复权提示='固定快照，历史价格可能重算' if data['adjustment'] != 'none' else '留意除权跳空',
                数据获取=data['fetched_at'], 截止=limit.isoformat(), 引擎=engine,
                边界='简化结构研究，未核交易日历，不补缺口，不构成交易指令',
                工作日空档=[(a.day, b.day) for a, b in zip(bars, bars[1:])
                       if (b.date - a.date).days > (3 if a.date.weekday() == 4 else 1)],
                **results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('history', nargs='?', type=Path)
    mode.add_argument('--symbol', help='沪深北股票或沪深 ETF，如 588170.SH')
    parser.add_argument('--source', choices=('tushare', 'futu'))
    parser.add_argument('--start', help='YYYYMMDD，默认回看 730 天')
    parser.add_argument('--as-of', required=True, type=as_of, help='YYYY-MM-DD 收盘或含时区的 ISO 时间')
    parser.add_argument('--engine', choices=('simple', 'czsc'), default='simple')
    args = parser.parse_args()
    try:
        if args.symbol is not None:
            source = args.source or 'tushare'
            symbol, market, _, _ = _instrument(source, args.symbol, None, for_history=True)
            if market != 'CN':
                raise AppError('仅支持内地行情。')
            end = closed_day(min(args.as_of, now_cn()))
            start = args.start or (datetime.strptime(end, '%Y%m%d') - timedelta(days=730)).strftime('%Y%m%d')
            load_env()
            data = history(source, symbol, start, end, adjustment='none')
        else:
            if args.source or args.start:
                parser.error('--source 和 --start 只用于 --symbol')
            data = json.loads(args.history.read_text(encoding='utf-8-sig'))
        print(json.dumps(analyze(data, args.as_of, args.engine), ensure_ascii=False, default=str))
    except (AppError, OSError, ValueError, ImportError) as exc:
        print(f'无法分析：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
