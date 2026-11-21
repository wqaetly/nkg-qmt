"""Buffett-style A-share discovery (research only) and generic company dossiers."""
import argparse
import json
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import AppError, atomic_json, date_key, load_env, now_cn
from .market import Tushare


SNAPSHOT = 'buffett-discovery-v1'
POOL_SIZE = 100
YEARS = 5
METRICS = ('profit_dedt', 'roic', 'ocfps')


def fetch_universe(client, day):
    today = now_cn().date()
    if day is None:
        days = client.calendar((today - timedelta(days=35)).strftime('%Y%m%d'),
                               (today - timedelta(days=1)).strftime('%Y%m%d'))
        if not days:
            raise AppError('最近 35 日没有已结束的 A 股交易日。')
        day = days[-1]
    elif date_key(day) >= today.strftime('%Y%m%d'):
        raise AppError('初筛只接受北京时间今天以前的完整交易日。')
    prices = client.prices(day)
    basics = client.basics()
    if not prices or not basics:
        raise AppError('股票名册或当日日行情为空，无法筛选；请确认数据已发布。')
    universe = {'schema': SNAPSHOT, 'date': day, 'fetched_at': now_cn().isoformat(),
                'source': 'Tushare stock_basic(L) + daily_basic', 'quality_source': 'Tushare fina_indicator',
                'basis': '名称、行业、上市名单为取数时口径；只用指定日行情。非历史成分，不作无幸存者偏差回测。',
                'rows': [{**info, **{k: prices.get(code, {}).get(k) for k in ('close', 'total_share')}}
                         for code, info in sorted(basics.items())], 'annual_quality': {}}
    pool, _ = _research_pool(universe)
    periods = _periods(day)
    for _, code, _ in pool:
        try:
            reports = client.call('fina_indicator', {'ts_code': code, 'start_date': periods[0],
                                  'end_date': periods[-1]}, ','.join(('ts_code', 'end_date', 'ann_date', *METRICS)))
            if any(r.get('ts_code') != code or not periods[0] <= date_key(r.get('end_date')) <= periods[-1]
                   for r in reports):
                raise AppError('财务指标返回其他证券或报告期超出请求范围。')
            universe['annual_quality'][code] = {'reports': [r for r in reports if r['end_date'] in periods]}
        except AppError as exc:
            universe['annual_quality'][code] = {'error': str(exc)}
    return universe


def number(raw):
    try:
        value = Decimal(str(raw))
        return value if value.is_finite() else None
    except InvalidOperation:
        return None


def _research_pool(universe):
    if not isinstance(universe, dict) or universe.get('schema') != SNAPSHOT:
        raise AppError(f'需要 {SNAPSHOT} 快照；旧策略快照不能重放。')
    if not all(isinstance(universe.get(k), str) and universe[k].strip()
               for k in ('date', 'fetched_at', 'source', 'quality_source', 'basis')):
        raise AppError('快照缺少日期、来源、取数时间或名册口径。')
    day = date_key(universe['date'])
    if day >= now_cn().strftime('%Y%m%d'):
        raise AppError('快照必须来自今天以前的完整交易日。')
    rows = universe.get('rows')
    if not isinstance(rows, list) or not rows:
        raise AppError('股票名册为空。')
    seen, excluded, eligible = set(), Counter(), []
    for row in rows:
        if not isinstance(row, dict):
            raise AppError('名册行须为对象。')
        code, name = row.get('ts_code'), row.get('name')
        if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ|BJ)', code) or code in seen:
            raise AppError('名册存在无效或重复的 A 股代码。')
        seen.add(code)
        price, shares = number(row.get('close')), number(row.get('total_share'))
        industry = row.get('industry')
        if not re.fullmatch(r'(?:60\d{4}|68[89]\d{3})\.SH|(?:00|30)\d{4}\.SZ|(?:43|82|83|87|88|92)\d{4}\.BJ', code):
            reason = '非支持的人民币 A 股代码'
        elif not isinstance(name, str) or not name.strip() or not row.get('list_date'):
            reason = '缺少身份或上市日'
        elif date_key(row['list_date']) > day:
            reason = '行情日尚未上市'
        elif name.upper().startswith(('ST', '*ST', 'SST', 'S*ST', '退市')) or name.endswith('退'):
            reason = '当前名称有风险或退市标识'
        elif not isinstance(industry, str) or industry.strip().upper() in ('', '未知', '未分类', 'N/A', 'UNKNOWN'):
            reason = '行业不明，不能确认财务口径'
        elif industry.strip() in ('银行', '保险', '证券', '多元金融', '非银金融'):
            reason = '金融行业需专项口径'
        elif price is None or price <= 0:
            reason = '无有效收盘价'
        elif shares is None or shares <= 0:
            reason = '无有效总股本'
        else:
            eligible.append((price * shares, code, row))
            continue
        excluded[reason] += 1

    eligible.sort(key=lambda item: (-item[0], item[1]))
    if len(eligible) > POOL_SIZE:
        excluded['总市值预选池外，未查年报'] = len(eligible) - POOL_SIZE
    return eligible[:POOL_SIZE], excluded


def _periods(day):
    # Use comparable, completed annual reports rather than annualizing quarters.
    year = int(day[:4]) - (1 if day[4:] > '0430' else 2)
    return tuple(f'{y}1231' for y in range(year - YEARS + 1, year + 1))


def _asof_reports(reports, code, periods, day):
    """Select the latest knowable edition per period, never an arbitrary duplicate."""
    latest, undated = {}, set()
    if not isinstance(reports, list):
        raise AppError('年度底稿缺少 reports 数组。')
    for row in reports:
        if not isinstance(row, dict) or row.get('ts_code') != code or row.get('end_date') not in periods:
            raise AppError('年度底稿证券或报告期不符。')
        period = row['end_date']
        try:
            announced = date_key(row.get('ann_date'))
        except AppError:
            undated.add(period)
            continue
        if announced <= period:
            undated.add(period)
            continue
        if announced > day:
            continue
        values = tuple(number(row.get(k)) for k in METRICS)
        if period not in latest or announced > latest[period][0]:
            latest[period] = (announced, values)
        elif announced == latest[period][0] and values != latest[period][1]:
            latest[period] = (announced, None)
    if undated or any(p not in latest or latest[p][1] is None for p in periods):
        return None
    return [(p, *latest[p]) for p in periods]


def shortlist(universe, limit):
    """Replay a buffett-discovery-v1 snapshot. `limit` caps output, never coverage."""
    if type(limit) is not int or not 1 <= limit <= POOL_SIZE:
        raise AppError('候选数量须为 1–100。')
    pool, excluded = _research_pool(universe)
    quality = universe.get('annual_quality')
    if not isinstance(quality, dict) or quality.keys() - {code for _, code, _ in pool}:
        raise AppError('快照缺少年度底稿或含预选池外的底稿。')
    day = universe['date']
    periods = _periods(day)
    ranked, errors = [], {}
    for cap, code, row in pool:
        if code not in quality:
            excluded['预选池内无取数记录'] += 1
            continue
        detail = quality[code]
        if not isinstance(detail, dict) or set(detail) not in ({'error'}, {'reports'}):
            raise AppError('年度底稿须记录 reports 或 error。')
        if 'error' in detail:
            errors[code] = detail['error']
            excluded['年报取数失败'] += 1
            continue
        history = _asof_reports(detail['reports'], code, periods, day)
        if history is None:
            excluded['缺少连续五年截止日可知且无歧义的年报'] += 1
            continue
        if any(None in values for _, _, values in history):
            excluded['扣非净利、投入资本回报或经营现金指标缺失'] += 1
            continue
        if any(min(values) <= 0 for _, _, values in history):
            excluded['扣非净利、ROIC 或经营现金未连续五年为正'] += 1
            continue
        floor = min(values[1] for _, _, values in history)
        evidence = [{'end_date': p, 'ann_date': a, **dict(zip(METRICS, map(str, values)))}
                    for p, a, values in history]
        ranked.append((-floor, code, {k: row[k] for k in ('ts_code', 'name', 'industry', 'close')} |
                       {'market_cap_wan_cny': str(cap), 'lowest_roic': str(floor), 'annual_reports': evidence,
                        'status': '待核验能力圈、护城河、管理层、所有者收益与价格，不是买入信号'}))
    picks = [item for _, _, item in sorted(ranked)[:limit]]
    return {k: universe[k] for k in ('date', 'fetched_at', 'source', 'basis', 'quality_source')} | {
        'strategy': 'buffett', 'required_periods': list(periods),
        'preselection': f'有效非金融 A 股按指定日总市值（收盘价 × 总股本）降序、代码升序取前 {POOL_SIZE}；偏向大公司。',
        'priority_reason': '五份年报扣非净利、投入资本回报率、每股经营现金流均为正，按五年最低 ROIC 降序、代码升序。',
        'limitations': '指标不能证明护城河；经营现金流不是所有者收益，未扣维持性资本开支。市值与排名不代表低估。'
                       '截至日按公告日（含当日，非盘中）判断；数据商若未保存或标定修订，仍须核对当时原始公告。',
        'coverage': {'universe': len(universe['rows']), 'preselected': len(pool), 'attempted': len(quality),
                     'fetched': len(quality) - len(errors), 'eligible': len(ranked), 'selected': len(picks),
                     'eligible_not_selected': len(ranked) - len(picks), 'excluded': dict(excluded)},
        'financial_errors': errors, 'units': {'close': 'CNY/股，未复权', 'total_share': '万股',
            'market_cap_wan_cny': '万元', 'profit_dedt': '元', 'roic': '%', 'lowest_roic': '%', 'ocfps': '元/股'},
        'candidates': picks}


def main():
    parser = argparse.ArgumentParser(description='巴菲特式 A 股企业研究初筛与通用公司财报底稿（非交易信号）')
    commands = parser.add_subparsers(dest='command', required=True)
    select = commands.add_parser('select', help='巴菲特式企业研究初筛', description=
        '按日总市值查前 100 家合格非金融 A 股，用五年已披露扣非净利、ROIC 和经营现金筛研究对象，不判断买点。')
    group = select.add_mutually_exclusive_group()
    group.add_argument('--date', help='交易日 YYYYMMDD；默认北京时间昨天或更早的最近开市日')
    group.add_argument('--universe', type=Path, help=f'离线重放 --save-universe 保存的 {SNAPSHOT} 快照')
    select.add_argument('--limit', type=int, default=5, help='最多展示 1–100 家，默认 5；不改变财务覆盖范围')
    select.add_argument('--save-universe', type=Path, help='保存名册、收盘价/总股本、各年报版本及接口错误')
    dossier = commands.add_parser('dossier', help='取指定公司财务、分红、审计原始底稿（含缺口）')
    dossier.add_argument('--symbol', required=True)
    dossier.add_argument('--as-of', required=True)
    dossier.add_argument('--start-year', type=int)
    for command in (select, dossier):
        command.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        load_env()
        client = Tushare()
        if args.command == 'select':
            paths = [p.resolve() for p in (args.output, args.universe, args.save_universe) if p]
            if len(paths) != len(set(paths)):
                raise AppError('原始快照与候选结果须使用不同路径。')
            if not 1 <= args.limit <= 100:
                raise AppError('候选数量须为 1–100。')
            universe = json.loads(args.universe.read_text(encoding='utf-8-sig')) if args.universe else fetch_universe(client, args.date)
            result = shortlist(universe, args.limit)
            if args.save_universe:
                atomic_json(args.save_universe, universe)
        else:
            if not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ|BJ)', args.symbol) or date_key(args.as_of) > now_cn().strftime('%Y%m%d'):
                raise AppError('需要有效的 A 股代码和非未来信息截止日。')
            result = client.dossier(args.symbol, args.as_of, args.start_year)
            result['fetched_at'] = now_cn().isoformat()
            result['source'] = 'Tushare；原始披露，可能含后续修订或尚未实施的分红，未经时点核验'
        if args.output:
            atomic_json(args.output, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (AppError, OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
