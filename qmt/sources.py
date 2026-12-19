"""Single-security quotes for research. No brokerage account or order interface."""
import argparse
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import AppError, CN, ROOT, atomic_json, date_key, dec, load_env, now_cn
from .market import Tushare


_OHLC = ('open', 'high', 'low', 'close')


def _cn_fund(symbol):
    return bool(re.fullmatch(r'5[0-9]{5}\.SH|1[56][0-9]{4}\.SZ', symbol))


def _instrument(source, symbol, currency, *, for_history=False):
    if source not in ('tushare', 'futu') or not isinstance(symbol, str):
        raise AppError('请指定 tushare 或 futu 以及单个证券代码。')
    symbol = symbol.upper()
    # Preserve the watchlist convention; translate to vendor codes at the boundary.
    if m := re.fullmatch(r'(SH|SZ)\.([0-9]{6})', symbol):
        symbol = f'{m[2]}.{m[1]}'
    if m := re.fullmatch(r'HK\.([0-9]{5})', symbol):
        symbol = f'{m[1]}.HK'
    if symbol.startswith('US.'):
        symbol = symbol[3:]
        if not re.fullmatch(r'[A-Z]{1,8}(?:[.-][A-Z]{1,2})?', symbol):
            raise AppError('美股代码格式不符。')
    if m := re.fullmatch(r'([0-9]{6})\.(SH|SZ|BJ)', symbol):
        number, exchange = m.groups()
        equity = {'SH': ('60', '688', '689'), 'SZ': ('00', '30'),
                  'BJ': ('43', '82', '83', '87', '88', '92')}[exchange]
        fund = (source == 'futu' or for_history) and _cn_fund(symbol)
        if (source == 'futu' and exchange == 'BJ') or not (number.startswith(equity) or fund):
            raise AppError('该来源不支持此类内地证券；不以其他行情代替。')
        if currency not in (None, 'CNY'):
            raise AppError('内地 A 股/人民币基金币种应为 CNY。')
        return symbol, 'CN', 'CNY', f'{exchange}.{number}'
    if source != 'futu':
        raise AppError('本入口的 Tushare 仅支持带交易所后缀的 A 股股票。')
    if re.fullmatch(r'[0-9]{5}\.HK', symbol):
        market, code = 'HK', 'HK.' + symbol[:5]
    elif re.fullmatch(r'[A-Z]{1,8}(?:[.-][A-Z]{1,2})?', symbol):
        market, code = 'US', 'US.' + symbol
    else:
        raise AppError('不支持的证券代码；请按持仓格式或富途市场前缀提供单个代码。')
    if not isinstance(currency, str) or not re.fullmatch(r'[A-Z]{3}', currency):
        raise AppError('港美股必须用 --currency 提供已核实的交易币种；不按市场猜测。')
    return symbol, market, currency, code


def _metadata(source, symbol, market, currency, adjustment, endpoint, volume_unit):
    return dict(source=source, symbol=symbol, market=market, currency=currency,
                currency_basis='instrument_class' if market == 'CN' else 'caller_confirmed',
                adjustment=adjustment, endpoint=endpoint, volume_unit=volume_unit,
                fetched_at=now_cn().isoformat(timespec='seconds'))


def _bar(symbol, day, row, volume_key, multiplier=Decimal(1)):
    prices = {key: dec(row.get(key), positive=True) for key in _OHLC}
    if not prices['low'] <= min(prices['open'], prices['close']) <= max(prices['open'], prices['close']) <= prices['high']:
        raise AppError('日线 OHLC 高低价关系异常。')
    value = row.get('amount' if volume_key == 'vol' else 'turnover')
    return {'symbol': symbol, 'trade_date': date_key(day),
            **{k: str(v * multiplier) for k, v in prices.items()},
            'volume': str(dec(row[volume_key])) if row.get(volume_key) is not None else None,
            **({'amount': str(dec(value))} if value is not None else {})}


def _tushare_bars(symbol, start, end, adjustment):
    client = Tushare()
    endpoint = 'fund_daily' if _cn_fund(symbol) else 'daily'
    if endpoint == 'fund_daily' and adjustment != 'none':
        raise AppError('Tushare 场内基金日线仅支持未复权，不能套用股票复权因子。')
    rows = client.yearly(endpoint, symbol, start, end, 'ts_code,trade_date,open,high,low,close,vol,amount')
    factors = {}
    base = Decimal(1)
    if rows and adjustment != 'none':
        endpoint += '+adj_factor'
        for row in client.yearly('adj_factor', symbol, start, end, 'ts_code,trade_date,adj_factor'):
            day = row['trade_date']
            if day in factors:
                raise AppError('复权因子日期重复。')
            factors[day] = dec(row.get('adj_factor'), positive=True)
        if any(row['trade_date'] not in factors for row in rows):
            raise AppError('缺少交易日对应复权因子，不能计算复权行情。')
        if adjustment == 'qfq':
            base = factors[max(row['trade_date'] for row in rows)]
    return [_bar(symbol, row['trade_date'], row, 'vol',
                 factors[row['trade_date']] / base if factors else Decimal(1))
            for row in rows], endpoint


def _exchange_time(value, market):
    # Some OpenD snapshots carry milliseconds; neither a time without a date nor
    # date-only data establishes a snapshot timestamp.
    if not isinstance(value, str) or not re.fullmatch(
            r'(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?', value):
        raise AppError('报价缺少完整的交易所本地日期和时间。')
    if value[4] != '-':
        value = f'{value[:4]}-{value[4:6]}-{value[6:]}'
    try:
        stamp = datetime.fromisoformat(value)
        zone = ZoneInfo('America/New_York') if market == 'US' else CN
        return stamp.replace(tzinfo=zone)
    except ValueError:
        raise AppError('报价时间不合法。') from None
    except ZoneInfoNotFoundError:
        raise AppError('缺少美东时区数据；请安装系统时区数据库或 tzdata。') from None


def _opend_address():
    host = os.environ.get('FUTU_OPEND_HOST', '127.0.0.1')
    port = os.environ.get('FUTU_OPEND_PORT', '11111')
    if host not in ('127.0.0.1', 'localhost', '::1') or not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        raise AppError('仅允许连接本机 OpenD；请核对 FUTU_OPEND_HOST/PORT。')
    return host, int(port)


def _futu_query(sdk, req):
    code, symbol, market = req['code'], req['symbol'], req['market']
    ctx = sdk.OpenQuoteContext(host=req['host'], port=req['port'], is_async_connect=True)
    try:
        ctx.set_sync_query_connect_timeout(8)
        if req['op'] == 'snapshot':
            status, frame = ctx.get_market_snapshot([code])
            if status != sdk.RET_OK:
                raise AppError('富途取快照失败，请检查 OpenD、证券代码与行情权限。')
            rows = frame.to_dict('records')
            if len(rows) != 1 or rows[0].get('code') != code:
                raise AppError('富途未返回指定代码的唯一快照。')
            row = rows[0]
            if row.get('suspension') is not False:
                raise AppError('富途显示停牌或停牌状态未知，不采用该快照。')
            stamp = _exchange_time(row.get('update_time'), market)
            return dict(price=str(dec(row.get('last_price'), positive=True)),
                        volume=str(dec(row.get('volume'), positive=True)),
                        quote_at=stamp.isoformat(), trade_date=stamp.strftime('%Y%m%d'))
        bars, seen = [], set()
        key = None
        while True:
            status, frame, key = ctx.request_history_kline(
                code, start=datetime.strptime(req['start'], '%Y%m%d').date().isoformat(),
                end=datetime.strptime(req['end'], '%Y%m%d').date().isoformat(),
                ktype=sdk.KLType.K_DAY, autype=getattr(sdk.AuType, req['adjustment'].upper()),
                page_req_key=key, max_count=1000, extended_time=False)
            if status != sdk.RET_OK:
                raise AppError('富途取日线失败，请检查 OpenD、行情权限及历史额度。')
            rows = frame.to_dict('records')
            for row in rows:
                if row.get('code') != code:
                    raise AppError('富途返回了不匹配的证券代码。')
                day = _exchange_time(row.get('time_key'), market).strftime('%Y%m%d')
                bars.append(_bar(symbol, day, row, 'volume'))
            if key is None:
                return bars
            if not rows or not isinstance(key, bytes) or key in seen:
                raise AppError('富途日线分页异常，本次不采用不完整结果。')
            seen.add(key)
    finally:
        ctx.close()


def _futu_worker():
    # SDK may print, log to the user's profile, install signal handlers, or block
    # reconnecting. Isolate these effects from both the caller and its JSON stream.
    req = json.load(sys.stdin)
    private = ROOT / 'data' / 'futu-sdk'
    os.environ.update(HOME=str(private), APPDATA=str(private))
    try:
        with open(os.devnull, 'w') as sink, redirect_stdout(sink):
            try:
                import futu
            except (ImportError, SystemExit):
                raise AppError('请先安装可选官方 futu-api 及其依赖。') from None
            futu.logger.console_level = futu.logger.file_level = 100
            value = _futu_query(futu, req)
        reply = {'value': value}
    except AppError as exc:
        reply = {'error': str(exc)}
    except Exception:
        reply = {'error': '富途 SDK 连接或数据结构异常；请检查版本、OpenD 和权限。'}
    print(json.dumps(reply, ensure_ascii=True))


def _futu(op, code, symbol, market, **options):
    host, port = _opend_address()
    req = dict(op=op, code=code, symbol=symbol, market=market, host=host, port=port, **options)
    # The worker needs an interpreter and local SDK, not the parent's API keys.
    runtime = {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TMP', 'TEMP', 'TMPDIR',
               'USERPROFILE', 'LOCALAPPDATA', 'LANG', 'LC_ALL', 'LD_LIBRARY_PATH', 'TZDIR'}
    child_env = {k: v for k, v in os.environ.items() if k.upper() in runtime}
    try:
        child = subprocess.run([sys.executable, '-c', 'from qmt.sources import _futu_worker; _futu_worker()'],
                               cwd=ROOT, env=child_env, input=json.dumps(req), stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, encoding='ascii', timeout=90, check=True)
        reply = json.loads(child.stdout)
        if 'error' in reply:
            raise AppError(reply['error'])
        return reply['value']
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise AppError('富途 SDK 超时或未返回可用数据；请检查本机 OpenD。') from None


def history(source, symbol, start, end, adjustment='none', *, currency=None, deduplicate=False):
    """Return chronological daily OHLC. Missing sessions are not synthesized."""
    symbol, market, currency, code = _instrument(source, symbol, currency, for_history=True)
    if date_key(start) > date_key(end) or adjustment not in ('none', 'qfq', 'hfq'):
        raise AppError('请核对起止日期及复权方式（none/qfq/hfq）。')
    if source == 'tushare':
        bars, endpoint = _tushare_bars(symbol, start, end, adjustment)
        unit = 'lots'
    else:
        bars = _futu('history', code, symbol, market, start=start, end=end, adjustment=adjustment)
        endpoint, unit = 'request_history_kline', 'shares'
    bars.sort(key=lambda row: row['trade_date'])
    if not bars:
        raise AppError('指定证券在请求区间没有日线，不补价、不切换来源。')
    if deduplicate:
        # Identical rows can overlap across provider pages. Never choose between conflicts.
        bars = [row for i, row in enumerate(bars) if not i or row != bars[i-1]]
    days = [bar['trade_date'] for bar in bars]
    if days[0] < start or days[-1] > end or len(days) != len(set(days)):
        raise AppError('返回的日线日期超出请求区间或重复。')
    return {**_metadata(source, symbol, market, currency, adjustment, endpoint, unit),
            'amount_unit': 'thousand_CNY' if source == 'tushare' else currency,
            'start': start, 'end': end, 'bars': bars}


def snapshot(source, symbol, date=None, *, currency=None):
    """Timestamped snapshot, or (only when requested) the exact date's Tushare close."""
    symbol, market, currency, code = _instrument(source, symbol, currency)
    if date is not None:
        if source != 'tushare':
            raise AppError('富途快照仅支持当前行情；历史收盘请使用 history。')
        data = history(source, symbol, date, date, currency=currency)
        row, = data.pop('bars')
        del data['start'], data['end']
        dec(row['volume'], positive=True)
        return {**data, 'quote_kind': 'daily_close', 'quote_at': None, 'trade_date': date,
                'price': row['close'], 'volume': row['volume']}
    if source == 'tushare':
        rows = Tushare().call('rt_k', {'ts_code': symbol}, 'ts_code,close,vol,trade_time')
        if len(rows) != 1 or rows[0].get('ts_code') != symbol:
            raise AppError('Tushare 未返回指定代码的唯一实时行情。')
        row = rows[0]
        stamp = _exchange_time(row.get('trade_time'), market)
        quote = dict(price=str(dec(row.get('close'), positive=True)),
                     volume=str(dec(row.get('vol'), positive=True)),
                     trade_date=stamp.strftime('%Y%m%d'), quote_at=stamp.isoformat())
        endpoint = 'rt_k'
    else:
        quote = _futu('snapshot', code, symbol, market)
        endpoint = 'get_market_snapshot'
    return {**_metadata(source, symbol, market, currency, 'none', endpoint, 'shares'),
            'quote_kind': 'snapshot', **quote}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '参数不符，请使用 --help 查看所需参数。\n')


def main(argv=None):
    parser = _Parser(description='只读证券行情；不连接交易账户。')
    sub = parser.add_subparsers(dest='operation', required=True)
    for op in ('history', 'snapshot'):
        p = sub.add_parser(op)
        p.add_argument('--output', type=Path, help='可选 JSON 保存路径；默认仅输出到标准输出')
        p.add_argument('--source', choices=('tushare', 'futu'), required=True)
        p.add_argument('--symbol', required=True)
        p.add_argument('--currency', help='港美股必填，来自经核实的证券资料')
        if op == 'history':
            p.add_argument('--start', required=True)
            p.add_argument('--end', required=True)
            p.add_argument('--adjustment', choices=('none', 'qfq', 'hfq'), default='none')
        else:
            p.add_argument('--date', help='Tushare 指定交易日收盘，YYYYMMDD；不是盘中报价')
    args = parser.parse_args(argv)
    try:
        load_env()
        if args.operation == 'history':
            data = history(args.source, args.symbol, args.start, args.end, args.adjustment, currency=args.currency)
        else:
            data = snapshot(args.source, args.symbol, args.date, currency=args.currency)
        if args.output:
            atomic_json(args.output, data)
        print(json.dumps(data, ensure_ascii=False))
        return 0
    except AppError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, UnicodeError):
        print('无法读取配置或写入结果，请检查路径、编码及权限。', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
