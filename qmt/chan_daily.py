"""Daily-only adapter to the signal registry shipped in CZSC 1.0.3."""
from decimal import Decimal
from math import fsum, isfinite

POINTS = ('cxt_first_buy_V221126', 'cxt_first_sell_V221126',
          'cxt_second_bs_V230320', 'cxt_second_bs_V240524',
          'cxt_third_bs_V230318', 'cxt_third_bs_V230319', 'cxt_third_buy_V230228')
PATTERNS = ('cxt_five_bi_V230619', 'cxt_seven_bi_V230620',
            'cxt_nine_bi_V230621', 'cxt_eleven_bi_V230622')
CONTEXT = ('cxt_fx_power_V221107', 'cxt_bi_status_V230101',
           'tas_macd_bc_V221201', 'vol_ti_suo_V221216')
CODES = {'一买': 'B1', '二买': 'B2', '三买': 'B3', '一卖': 'S1', '二卖': 'S2', '三卖': 'S3'}


MA_PERIOD = {POINTS[2]: 21, POINTS[4]: 34, POINTS[5]: 34}


def ma_samples(model, di):
    """Audit CZSC 1.0.3 inputs without changing the registry's signal logic."""
    bis = model.bi_list
    if len(bis) < di + 6:
        return {}
    raw = model.bars_raw
    # CZSC trims the front of bars_raw, retaining original RawBar.id values.
    positions = {bar.id: i for i, bar in enumerate(raw)}
    dates = {bar.dt: i for i, bar in enumerate(raw)}

    def rolling(end, size):
        if end is None or end + 1 < size:
            return None
        window = raw[end+1-size:end+1]
        if len(window) != size or any(not isfinite(b.close) or b.close <= 0 for b in window):
            return None
        return fsum(b.close for b in window) / size

    def sample(fx, size, role):
        offset = 2 if size == 21 else 1
        elements = fx.raw_bars
        ref = elements[-offset] if len(elements) >= offset else None
        k = positions.get(ref.id) if ref else None
        value = rolling(k, size)
        if (len(positions) != len(raw) or len(dates) != len(raw) or k is None or
                raw[k].dt != ref.dt or raw[k].close != ref.close):
            value = None
        return dict(位置=role, 转折日=fx.dt.strftime('%Y%m%d'),
                    取样日=ref.dt.strftime('%Y%m%d') if ref else None,
                    编号=ref.id if ref else None, 索引=k, 均线=value,
                    转折日均线=rolling(dates.get(fx.dt), size),
                    转折日SMA21=rolling(dates.get(fx.dt), 21),
                    转折日SMA34=rolling(dates.get(fx.dt), 34))

    first, third, last = bis[-di-4], bis[-di-2], bis[-di]
    rows = {}
    for size in (21, 34):
        group = [sample(first.fx_b, size, '第一笔末'), sample(third.fx_b, size, '第三笔末')]
        if size == 21:
            group.append(sample(last.fx_a, size, '第五笔起'))
        group.append(sample(last.fx_b, size, '第五笔末'))
        rows[size] = group
    return rows


def native(model, names, di, volume_ok=True):
    from czsc._native.signals import call_signal

    samples = ma_samples(model, di) if any(k in MA_PERIOD for k in names) else {}
    records = []
    for name in names:
        if not volume_ok and name.startswith(('vol_', 'cxt_first_')):
            continue
        for s in call_signal(name, model, {'di': di}):
            row = dict(函数=name, di=di, 键=s.key, 值=s.value, 标签=s.v1)
            group = samples.get(MA_PERIOD.get(name))
            if group:
                row['均线核对'] = group
                if any(item['均线'] is None for item in group):
                    row['限制'] = f'SMA{MA_PERIOD[name]} 未预热或端点数据异常，不采纳'
            records.append(row)
    return records


def signals(model, bi, bar, di, volume_ok):
    """Only explicitly named native labels may generate a B/S marker."""
    outputs = native(model, POINTS + PATTERNS, di, volume_ok)
    by_code = {}
    for row in outputs:
        kind = row['标签']
        if row.get('限制') or row['函数'] not in POINTS or kind not in CODES:
            continue
        code = CODES[kind]
        point = by_code.setdefault(code, dict(
            类型=kind, 代码=code, 发生=bi.edt.strftime('%Y%m%d'), 价格=Decimal(str(bi.fx_b.fx)),
            首次确认=bar.day if di == 2 else None, 确认收盘=bar.close if di == 2 else None,
            来源='CZSC 原生辅助', 证据=[]))
        point['证据'].append(row)
    return list(by_code.values()), outputs


def status(signal, bars):
    """A marker is actionable for review only at its first confirmed close."""
    buy = signal['代码'].startswith('B')
    level = signal['价格']
    hit = next((b.day for b in bars if b.day > signal['首次确认']
                and (b.close < level if buy else b.close > level)), None)
    return dict(signal, 状态='已失效' if hit else '当日确认' if signal['首次确认'] == bars[-1].day else '历史',
                失效日=hit, 失效位=level, 失效条件='后续收盘跌破转折低点' if buy else '后续收盘突破转折高点')


def reference(price, close, source):
    return dict(价格=price, 依据=source, 价差=price-close, 百分比=round((price / close - 1) * 100, 2))


def plan(day, bars, signals, *, stale=False, split=False):
    """Project presentation policy, not an additional market signal."""
    today = [s['代码'] for s in signals if s['状态'] == '当日确认']
    result = dict(建议='观察', 当日信号=today, 买入观察=None, 减仓观察=None,
                  依据='当日无新确认的原生买卖点。', 执行='收盘后确认，最早下一交易日复核，不假定成交。')
    if not bars or day.get('结构错误') or stale or split:
        result['建议'] = '暂停判断'
        result['依据'] = ('窗口有大幅跳空，先核对拆分或复权。' if split else
                        '行情截止滞后，先核对交易日和停牌。' if stale else
                        day.get('结构错误') or '缺少已收盘行情。')
        return result
    close = bars[-1].close
    if today:
        side = {code[0] for code in today}
        result['建议'] = {'B': '有条件关注买入', 'S': '有仓可复核减仓'}.get(
            next(iter(side)) if len(side) == 1 else '', '信号冲突，观察')
        result['依据'] = '当日首次确认 ' + '、'.join(today) + '，只在后续收盘满足条件时复核。'
    levels = {}
    for point in day['笔端点'][-2:]:
        levels[point['价格']] = point['转折'] + ' 已确认笔' + point['分型']
    zone = day['最近中枢定位']
    if zone:
        for key in ('下沿', '上沿'):
            levels[zone[key]] = '最近中枢' + key
    below = [p for p in levels if p <= close]
    above = [p for p in levels if p > close]
    if below:
        p = max(below)
        result['买入观察'] = dict(reference(p, close, levels[p]),
                               触发='后续日线回踩该位且收盘重新站上', 失效='收盘跌破该位，撤销低吸预案')
    if above:
        p = min(above)
        result['减仓观察'] = dict(reference(p, close, levels[p]),
                               触发='有仓时，后续日线触及该位但收盘回落至其下', 失效='收盘突破该位，撤销遇阻减仓预案')
    if not levels:
        result['依据'] += ' 尚无可采用的笔或中枢。'
    return result



# Minimum total BI count for di=1. Source: czsc-signals/src/cxt.rs (1.0.3).
# These annotations explain registry results, never create a signal.
RULES = (('B1', 5, '5至21奇数笔，首尾极值、价差收窄且量或长度衰减'),
         ('S1', 5, '5至21奇数笔，首尾极值、价差收窄且量或长度衰减'),
         ('B2 S2', 7, '五笔，第1、3笔端与SMA21及末笔均线方向'),
         ('B2 S2', 15, '九笔，端分型重叠至少2次，末笔长度≥7，未完K≤7'),
         ('B3 S3', 7, '五笔，离开第1、3笔重叠区且SMA34同向'),
         ('B3 S3', 7, '五笔，离开第1、3笔重叠区，SMA34分类'),
         ('B3', 12, '6至14偶数笔，关键笔突破与回落幅度'))


def diagnose(model, volume_ok):
    result = []
    bis = model.bi_list
    n = len(bis)
    for di in (2, 1):
        outputs = {r['函数']: r for r in native(model, POINTS, di, volume_ok)}
        target = bis[-di] if n >= di else None
        for name, (codes, minimum, rule) in zip(POINTS, RULES):
            need = minimum + di - 1
            for code in codes.split():
                buy = code[0] == 'B'
                evidence = outputs.get(name, {})
                label = evidence.get('标签')
                samples = evidence.get('均线核对', [])
                if n < need:
                    reason = '预热不足'
                elif label is None:
                    reason = '缺量，不能判断'
                elif evidence.get('限制'):
                    reason = evidence['限制']
                elif CODES.get(label) == code:
                    reason = '原生命中，按首次确认日归档' if di == 2 else '末笔命中，仍可撤回'
                elif (target.fx_b.fx < target.fx_a.fx) != buy:
                    reason = '方向不符，需' + ('下笔' if buy else '上笔')
                elif code.endswith('1'):
                    windows = [bis[n-di+1-length:n-di+1] for length in range(5, 22, 2)
                               if length <= n-di+1]
                    extreme = (any(target.low == min(b.low for b in seq) for seq in windows) if buy else
                               any(target.high == max(b.high for b in seq) for seq in windows))
                    if not extreme:
                        reason = '末端未达任一可用奇数笔窗口极值'
                    else:
                        reason = f'末笔力度 {target.power_price:.3f}，首尾极值与背驰组合未齐'
                elif name == POINTS[2]:
                    start, end = (item['均线'] for item in samples[-2:])
                    if start is None or end is None:
                        reason = 'SMA21 取样不足，不能定位原因'
                    elif (end <= start if buy else end >= start):
                        reason = f'SMA21 {start:.3f}→{end:.3f}，方向不符'
                    else:
                        reason = '末笔均线方向符合，第1、3笔与均线关系或快照未满足'
                elif name == POINTS[3]:
                    reason = f'未完K {len(model.bars_ubi)} 根，' + (
                        '超过7根' if len(model.bars_ubi) > 7 else '长度或重叠条件未齐')
                elif code.endswith('3') and name != POINTS[-1]:
                    a, c = bis[-di-4], bis[-di-2]
                    lo, hi = max(a.low, c.low), min(a.high, c.high)
                    if lo > hi:
                        reason = '第1、3笔无重叠'
                    elif buy and target.low <= hi:
                        reason = f'低点 {target.low:.3f} 未高于 {hi:.3f}'
                    elif not buy and target.high >= lo:
                        reason = f'高点 {target.high:.3f} 未低于 {lo:.3f}'
                    else:
                        reason = '均线条件未满足或快照不足'
                else:
                    reason = '关键笔突破、重叠和回落幅度组合未齐'
                result.append(dict(代码=code, 函数=name, di=di, 实际笔数=n, 需要笔数=need,
                                   笔数足够=n >= need, 规则=rule, 原生标签=label, 原因=reason,
                                   均线核对=samples, 限制=evidence.get('限制'),
                                   转折=target.edt.strftime('%Y%m%d') if target else None))
    return result

def holding(day, cost):
    """Presentation policy for existing positions. Cost only filters profit levels."""
    plan = day['预案']
    result = dict(建议='持有观察', 补仓=None, 止盈=None, 风险复核=None)
    if plan['建议'] == '暂停判断':
        result['建议'] = '暂停判断'
        return result
    close = day['收盘']
    pivots = day['笔端点']
    support = plan['买入观察']
    if support:
        result['补仓'] = dict(support, 触发='回踩后日收盘重新站上再复核补仓', 失效='收盘跌破仅取消补仓')
    elif pivots:
        floor = next((p for p in reversed(pivots) if p['分型'] == '底'), None)
        if floor and floor['价格'] > close:
            result['建议'] = '前低已破，暂停补仓'
            result['补仓'] = dict(reference(floor['价格'], close, floor['转折'] + ' 已确认笔底'),
                                触发='先收复，再回踩且收盘守住才复核', 失效='未收复或再收破均不补')
    levels = {p['价格']: p['转折'] + ' 已确认笔顶' for p in pivots[-2:] if p['分型'] == '顶'}
    zone = day['最近中枢定位']
    if zone:
        for key in ('下沿', '上沿'):
            levels[zone[key]] = '最近中枢' + key
    profits = [p for p in levels if p > max(close, cost)]
    if profits:
        p = min(profits)
        result['止盈'] = dict(reference(p, close, levels[p]), 触发='触及后收回其下且扣费仍盈利才复核',
                            失效='收盘突破或无利润则取消')
    # A distinct earlier structural low, never the add-order cancellation threshold.
    ceiling = support['价格'] if support else close
    for p in reversed(pivots):
        if p['分型'] == '底' and p['价格'] < ceiling:
            result['风险复核'] = dict(reference(p['价格'], close, p['转折'] + ' 已确认笔底'),
                                  触发='日收盘跌破，复核原仓是否止损', 失效='守住或收复则撤销破位判断')
            break
    return result
