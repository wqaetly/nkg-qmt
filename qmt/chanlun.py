"""CZSC price levels from read-only qmt.sources history or an offline snapshot."""
import argparse
import base64
import gzip
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from importlib.metadata import version
from math import nan
from pathlib import Path

from . import chan_daily as native_daily, chan_history
from .config import AppError, CN, dec, load_env, now_cn
from .sources import _cn_fund, _instrument, history
from .market import Tushare
from .chan_bars import MINUTES, daily, periods, minutes, minute_history, combine


@dataclass(frozen=True)
class Point:
    index: int
    price: Decimal
    top: bool
    known: str


CZSC_VERSION = '1.0.3'


@lru_cache(maxsize=1)
def require_czsc():
    try:
        found = version('czsc')
        if found != CZSC_VERSION:
            raise ImportError(f'当前版本 {found}')
        from czsc import CZSC, Freq, RawBar, get_zs_seq
        return CZSC, Freq, RawBar, get_zs_seq
    except (ImportError, OSError) as exc:
        raise AppError(
            fr'需要 CZSC {CZSC_VERSION}（{exc}）。请从项目根目录使用 .\.venv\Scripts\python.exe。'
            r'缺少环境先运行 py -3.14 -m venv .venv，再运行 '
            r'.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-chanlun.txt'
        ) from None


def strokes(bars, symbol, period, extra=None, *, originals=None, bases=None):
    """Replay CZSC and require one additional BI before accepting an endpoint."""
    CZSC, Freq, RawBar, get_zs_seq = require_czsc()

    key = {'日线': 'D', '周线': 'W', '月线': 'M'}.get(period, 'F' + period.removesuffix('分钟'))
    freq = getattr(Freq, key)
    fmt = '%Y%m%d %H:%M' if key.startswith('F') else '%Y%m%d'
    indices = {b.day: i for i, b in enumerate(bars)}
    accepted = []
    points = []
    zones = {}
    model = None
    observed = {}
    collect = extra is not None and period == '日线'
    volume_ok = True
    confirmed, checks = [], []
    originals = originals or bars

    def raw(k, bar):
        return RawBar(symbol=symbol, id=k, dt=bar.date, freq=freq, open=float(bar.open),
                      high=float(bar.high), low=float(bar.low), close=float(bar.close),
                      vol=float(bar.volume) if bar.volume is not None else nan,
                      amount=float(bar.amount) if bar.amount is not None else nan)

    for i, b in enumerate(originals):
        # Rebuild only on ex-dates. Signals always see units known on the replay day.
        if not i or (bases and bases[i] != bases[i-1]):
            prefix = [raw(j, chan_history.rebase(originals[j], bases[j], bases[i])) for j in range(i)]
            model = CZSC(prefix + [raw(i, b)], max_bi_num=len(bars) + 1, min_bi_len=7)
        else:
            model.update(raw(i, b))

        def display(price):
            value = Decimal(str(price))
            return round(value * bases[i][0] / bases[-1][0], 12) if bases else value

        current = model.bi_list
        volume_ok = volume_ok and b.volume is not None
        if extra is not None:
            for f in model.fx_list:
                observed.setdefault((f.dt, round(display(f.fx), 8), str(f.mark)), b.known)
        # A provisional successor may disappear without changing its predecessor.
        if len(current) < len(accepted):
            raise AppError('CZSC 已确认笔被撤回，停止分析。')
        for j, bi in enumerate(current[:max(len(accepted), len(current) - 1)]):
            start = indices[bi.sdt.strftime(fmt)]
            end = indices[bi.edt.strftime(fmt)]
            top = bi.fx_b.fx > bi.fx_a.fx
            pair = (start, end, top, display(bi.fx_a.fx), display(bi.fx_b.fx))
            if j < len(accepted):
                old = accepted[j]
                # Re-basing native floats at an ex-date can change the final decimal.
                if old[:3] != pair[:3] or any(abs(old[k]-pair[k]) > (Decimal('1e-10') if bases else 0)
                                            for k in (3, 4)):
                    raise AppError('CZSC 已确认笔发生修订，停止分析。')
                continue
            accepted.append(pair)
            if collect and j == len(current) - 2:
                # Query this prefix only. di=2 excludes the newly appeared, retractable BI.
                hits, evidence = native_daily.signals(model, bi, b, 2, volume_ok)
                if bases:
                    for hit in hits:
                        hit.update(确认日原价=b.close, 转折日原价=originals[end].high if top else originals[end].low,
                                   价格=pair[4], 确认收盘=bars[i].close)
                confirmed.extend(hits)
                checks.append(dict(日期=b.day, 转折=bars[end].day, 原始输出=evidence))
            if j == 0:
                points.append(Point(start, pair[3], not top, b.known))
            points.append(Point(end, pair[4], top, b.known))
            # Never include the provisional successor in CZSC's zone input.
            sequence = get_zs_seq(current[:j + 1])
            if not sequence:
                continue
            zone = sequence[-1]
            count = len(zone.bis)
            if (count >= 3 and zone.is_valid() and zone.zd < zone.zg
                    and zone.edt.strftime(fmt) == bars[end].day):
                zones[end] = dict(起点=zone.sdt.strftime(fmt), 笔数=count,
                                  下沿=display(zone.zd), 上沿=display(zone.zg),
                                  中轴=display(round(zone.zz, 12)))
    if extra is not None and model is not None:
        extra['分型'] = [dict(时间=f.dt.strftime(fmt), 价格=f.fx, 类型=str(f.mark),
                           首次可见=observed[(f.dt, round(display(f.fx), 8), str(f.mark))])
                       for f in model.fx_list]
        if collect:
            extra['预热核对'] = native_daily.diagnose(model, volume_ok)
            extra['原生信号'] = confirmed
            extra['逐笔核对'] = checks
            extra['均线拦截'] = [dict(日期=c['日期'], 函数=row['函数'], 标签=row['标签'], 限制=row['限制'])
                             for c in checks for row in c['原始输出']
                             if row.get('限制') and row['标签'] in native_daily.CODES]
            extra['原生背景'] = native_daily.native(model, native_daily.CONTEXT, 1, volume_ok)
            extra['待确认'] = []
        if len(current) > len(accepted):
            tail = current[-1]
            if collect:
                extra['待确认'], extra['末笔核对'] = native_daily.signals(model, tail, bars[-1], 1, volume_ok)
            extra['末笔'] = dict(起点=tail.sdt.strftime(fmt), 起价=tail.fx_a.fx,
                               终点=tail.edt.strftime(fmt), 终价=tail.fx_b.fx, 状态='可撤回')
    return points, zones


def events(bars, points, zones):
    for p in points:
        zone = zones.get(p.index)
        if zone:
            yield dict(发生=bars[p.index].day, 首次确认=p.known, 价格=p.price,
                       类型='中枢' if zone['笔数'] == 3 else '中枢延伸', 来源='CZSC.get_zs_seq', **zone)


def summarize(bars, points, zones):
    history = list(events(bars, points, zones))
    location = None
    latest_zone = next((e for e in reversed(history) if e['类型'] in ('中枢', '中枢延伸')), None)
    if latest_zone:
        close = bars[-1].close
        lo, hi = latest_zone['下沿'], latest_zone['上沿']
        first = next(e for e in history if e['类型'] in ('中枢', '中枢延伸')
                     and e['起点'] == latest_zone['起点'])
        location = dict(来源='CZSC.get_zs_seq', 起点=latest_zone['起点'], 成形确认=first['首次确认'],
                        末笔转折=latest_zone['发生'], 最近确认=latest_zone['首次确认'],
                        下沿=lo, 中轴=latest_zone['中轴'], 上沿=hi,
                        位置='上方' if close > hi else '下方' if close < lo else '区间内',
                        收盘减下沿=close - lo, 收盘减上沿=close - hi)
    return dict(行情截止=bars[-1].day if bars else None, 根数=len(bars), 转折数=len(points),
                收盘=bars[-1].close if bars else None, 最近中枢定位=location,
                已采用笔数=max(0, len(points) - 1),
                笔端点=[dict(转折=bars[p.index].day, 分型='顶' if p.top else '底',
                          价格=p.price, 首次采用=p.known) for p in points],
                状态='缺数据' if not bars else '有历史证据' if history else '结构不足或条件未满足',
                末端='未确认', 未确认=[] if location else ['中枢'], 事件=history)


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


def chart_rows(bars):
    """Unrounded OHLCV plus causal EMA(12,26), DEA(9) and 2*(DIF-DEA)."""
    rows = []
    fast = slow = dea = 0.0
    for i, b in enumerate(bars):
        c = float(b.close)
        if not i:
            fast = slow = c
        fast += 2 / 13 * (c - fast)
        slow += 2 / 27 * (c - slow)
        dif = fast - slow
        dea += 0.2 * (dif - dea)
        rows.append(dict(t=b.day, known=b.known, o=b.open, h=b.high, l=b.low, c=b.close,
                         v=b.volume, a=b.amount, dif=round(dif, 8), dea=round(dea, 8),
                         macd=round(2 * (dif - dea), 8)))
    return rows


def activity(bars):
    if not bars:
        return None
    last = bars[-1]
    previous = [b.volume for b in bars[-6:-1]]
    mean = sum(previous) / 5 if len(previous) == 5 and None not in previous else None
    return dict(成交量=last.volume, 成交额=last.amount, 前五根均量=mean,
                相对前五根均量=round(last.volume / mean, 4) if mean and last.volume is not None else None,
                成交均价=round(last.amount / last.volume, 6) if last.volume and last.amount is not None else None)


def compare_day(bars, intraday):
    by_day = {}
    for b in intraday:
        by_day.setdefault(b.day[:8], []).append(b)
    for b in reversed(bars):
        group = by_day.get(b.day, [])
        if len(group) == 48:
            total = combine(group)
            def delta(key):
                a, d = getattr(total, key), getattr(b, key)
                return a - d if a is not None and d is not None else None
            return dict(日期=b.day, 五分钟根数=48, 收盘差=delta('close'),
                        分钟量减日量=delta('volume'), 分钟额减日额=delta('amount'))
    return None


def save_chart(report, path, cost):
    if path.suffix.lower() != '.html':
        raise AppError('图表文件必须以 .html 结尾。')
    template = Path(__file__).with_name('chan_chart.html').read_text(encoding='utf8')
    # Do not embed arbitrary provider URLs or file metadata in a shareable chart.
    public = dict(report, 成本=cost)
    for key, group in report.items():
        if isinstance(group, dict) and 'K线' in group:
            if key != '日线':
                del public[key]
                continue
            public[key] = dict(group)
            # Keep the detailed historical SMA samples in JSON. The chart audits the current two BI.
            for field in ('信号记录', '当日确认', '待确认'):
                public[key][field] = [dict(item, 证据=[{k: v for k, v in e.items() if k != '均线核对'}
                                                   for e in item['证据']])
                                      for item in group.get(field, [])]
            for field in ('逐笔核对', '原生信号', '末笔核对'):
                public[key].pop(field, None)
            if group['来源'] not in ('tushare', 'sina', 'futu', None):
                public[key]['来源'] = '本地文件'
            if group['接口'] not in ('daily', 'daily+adj_factor', 'fund_daily', 'fund_daily+fund_adj', 'stk_mins', 'etf_mins',
                                    'request_history_kline', 'CN_MarketData.getKLineData', None):
                public[key]['接口'] = 'OHLCV'
            public[key].pop('获取时间', None)
    if cost is not None:
        public['日线']['持仓'] = native_daily.holding(report['日线'], cost)
    public.pop('接口', None)
    payload = json.dumps(public, default=str, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    if len(payload.encode()) > 420000:
        payload = json.dumps({'gzip': base64.b64encode(gzip.compress(payload.encode(), mtime=0)).decode()})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template.replace('__PAYLOAD__', payload.replace('<', r'\u003c')), encoding='utf8')


def analyze(data, asof, *, sessions=None, minute_data=None, minute_error=None, multi=False):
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
    originals = bars
    bases, changes = None, []
    if 'factors' in data:
        bars, bases, changes = chan_history.comparable(data, bars)
    results = {}
    minute_groups = {}
    if minute_data is not None:
        try:
            minute_groups = minutes(minute_data, data, limit, sessions)
        except (AppError, KeyError, TypeError, ValueError) as exc:
            minute_error = str(exc) if isinstance(exc, AppError) else '分钟文件格式错误'
    groups = {'日线': bars}
    multi = multi or minute_data is not None or minute_error is not None
    if multi:
        groups['周线'] = list(periods(bars, sessions=sessions))
        groups['月线'] = list(periods(bars, monthly=True, sessions=sessions))
        for n in MINUTES:
            groups[f'{n}分钟'] = minute_groups.get(n, [])
    for name, series in groups.items():
        meta = minute_data if name.endswith('分钟') else data
        if not isinstance(meta, dict):
            meta = {}
        extra = dict(分型=[], 末笔=None, 量额单位=['份' if _cn_fund(data['symbol']) else '股', '元'],
                     来源=meta.get('source'), 接口=meta.get('endpoint'), 获取时间=meta.get('fetched_at'))
        try:
            points, zones = strokes(series, data['symbol'], name, extra,
                                    originals=originals if name == '日线' else None,
                                    bases=bases if name == '日线' else None)
        except AppError as exc:
            points, zones = [], {}
            extra['结构错误'] = str(exc)
        result = summarize(series, points, zones)
        result.update(extra)
        result['K线'] = chart_rows(series)
        if not series and not name.endswith('分钟') and data.get('daily_error'):
            result['状态'] = data['daily_error']
        result['缺量根数'] = sum(b.volume is None for b in series)
        result['缺额根数'] = sum(b.amount is None for b in series)
        result['关键位依据'] = '最近已确认中枢下沿、上沿，仅为位置参考' if result['最近中枢定位'] else None
        result['量价'] = activity(series)
        if not series and name.endswith('分钟'):
            result['状态'] = minute_error or ('缺少截至该时点的完整分钟线' if meta else '未提供分钟行情')
        if '结构错误' in extra:
            result['状态'] = extra['结构错误']
        results[name] = result
    jumps = [b.day for a, b in zip(bars, bars[1:]) if abs(b.open / a.close - 1) > Decimal('0.3')]
    day = results['日线']
    signals = [native_daily.status(signal, bars) for signal in day.get('原生信号', [])]
    stale = bool(bars and bars[-1].day < closed_day(min(asof, now_cn()).astimezone(CN)))
    if stale or jumps:
        for signal in signals:
            if signal['状态'] == '当日确认':
                signal['状态'] = '历史'
        day['待确认'] = []
    day['信号记录'] = signals
    day['当日确认'] = [s for s in signals if s['状态'] == '当日确认']
    day.setdefault('待确认', [])
    day['预案'] = native_daily.plan(day, bars, signals, stale=stale, split=bool(jumps))
    report = dict(证券=data['symbol'], 来源=data['source'], 接口=data.get('endpoint'), 合成样本=data.get('synthetic', False),
                  行情起点=bars[0].day if bars else None, 复权=data['adjustment'],
                  复权提示='固定快照，历史价格可能重算' if data['adjustment'] != 'none' else '留意除权跳空',
                  数据获取=data['fetched_at'], 截止=limit.isoformat(), 引擎='CZSC', 版本=CZSC_VERSION,
                  开盘跳空超三成=jumps, 边界='日线原生辅助信号，价格预案由项目映射，不构成成交或保证',
                  工作日空档=[(a.day, b.day) for a, b in zip(bars, bars[1:])
                         if (b.date - a.date).days > (3 if a.date.weekday() == 4 else 1)],
                  **results)
    if not day.get('预热核对'):
        day['预热核对'] = [dict(代码=code, 原因=day.get('结构错误') or '缺日线，无法判断')
                          for code in native_daily.CODES.values()]
    for row in day['预热核对']:
        code = row['代码']
        latest = next((x for x in reversed(signals) if x['代码'] == code), None)
        pending = any(x['代码'] == code for x in day['待确认'])
        row['最近确认'] = latest['首次确认'] if latest else None
        row['最近失效'] = latest['失效日'] if latest else None
        row['状态'] = ('待确认' if pending else latest['状态'] if latest else
                     '数据不足' if not row.get('笔数足够') else '未命中或证据不足')
    if bases:
        report.update(名称=data['name'], 上市日=data['listed'], 复权='qfq', 权益事件=changes,
                      全天停牌=[d for d in data['suspended'] if d <= cutoff],
                      复权提示='按行情截止日前复权，历史信号按确认日可知因子计算。送转拆分换算量，现金分红不改量，成交额为原值')
        report.pop('工作日空档')
    if multi:
        report.update(交易日历='SSE trade_cal' if sessions is not None else '未核实，按自然周期保守截断',
                      量额核对=compare_day(bars, minute_groups.get(5, [])))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('history', nargs='?', type=Path)
    mode.add_argument('--symbol', help='沪深北股票或沪深 ETF，如 588170.SH')
    parser.add_argument('--source', choices=('tushare', 'futu'))
    parser.add_argument('--start', help='YYYYMMDD，默认从上市日起算，显式指定会改变预热')
    parser.add_argument('--as-of', required=True, type=as_of, help='YYYY-MM-DD 收盘或含时区的 ISO 时间')
    parser.add_argument('--html', type=Path, help='另存本地单文件交互图')
    parser.add_argument('--cost', help='同复权口径的成本线，仅用于本地图表')
    parser.add_argument('--multi', action='store_true', help='显式另算其他周期，仅日线产生预案')
    minute_mode = parser.add_mutually_exclusive_group()
    minute_mode.add_argument('--minutes', choices=('tushare', 'sina', 'none'))
    minute_mode.add_argument('--minute-file', type=Path)
    args = parser.parse_args()
    try:
        require_czsc()
        if args.symbol is not None:
            source = args.source or 'tushare'
            symbol, market, _, _ = _instrument(source, args.symbol, None, for_history=True)
            if market != 'CN':
                raise AppError('仅支持内地行情。')
            end = closed_day(min(args.as_of, now_cn()))
            start = args.start or '19900101'
            load_env()
            try:
                if source == 'tushare':
                    data = chan_history.fetch(symbol, args.start, end)
                    start = data['start']
                else:
                    data = history(source, symbol, start, end, adjustment='none')
            except AppError as exc:
                if not (args.minute_file or args.minutes in ('sina', 'tushare')
                        or (args.multi and args.minutes is None and source == 'tushare')):
                    raise
                data = dict(source=source, symbol=symbol, start=start, market='CN', currency='CNY',
                            adjustment='none', bars=[], fetched_at=now_cn().isoformat(), daily_error=str(exc))
        else:
            if args.source or args.start:
                parser.error('--source 和 --start 只用于 --symbol')
            data = json.loads(args.history.read_text(encoding='utf-8-sig'))
        sessions = minute_data = minute_error = None
        if args.cost is not None and not args.html:
            parser.error('--cost 只用于 --html')
        mode = args.minutes
        if args.history and mode not in (None, 'none'):
            parser.error('离线文件模式不能联网，分钟行情请用 --minute-file')
        limit = min(args.as_of, now_cn()).astimezone(CN)
        if args.symbol and source == 'tushare' and (args.multi or mode or args.minute_file):
            try:
                # Cover both boundary months, even when the requested window ends midweek.
                left = datetime.strptime(start, '%Y%m%d').replace(day=1) - timedelta(days=7)
                right = (limit.replace(day=1) + timedelta(days=38))
                sessions = Tushare().calendar(left.strftime('%Y%m%d'), right.strftime('%Y%m%d'))
            except AppError:
                sessions = None
        if args.symbol and args.multi and source == 'tushare' and mode is None:
            mode = 'tushare'
        try:
            if args.minute_file:
                minute_data = json.loads(args.minute_file.read_text(encoding='utf-8-sig'))
            elif mode and mode != 'none':
                minute_data = minute_history(mode, symbol, start, limit)
        except (OSError, ValueError, AppError) as exc:
            minute_error = str(exc) if isinstance(exc, AppError) else '分钟文件读取失败'
        report = analyze(data, args.as_of, sessions=sessions, minute_data=minute_data, minute_error=minute_error,
                         multi=bool(args.multi or mode or args.minute_file))
        if args.symbol and not report['日线']['根数'] and not report.get('5分钟', {}).get('根数'):
            raise AppError(report['日线']['状态'] + ' ' + report.get('5分钟', {}).get('状态', ''))
        if args.html:
            save_chart(report, args.html, dec(args.cost, positive=True) if args.cost else None)
        print(json.dumps(report, ensure_ascii=False, default=str, allow_nan=False))
    except (AppError, OSError, ValueError, ImportError, ArithmeticError) as exc:
        print(f'无法分析：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
