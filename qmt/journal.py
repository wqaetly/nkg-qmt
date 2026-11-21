"""本地判断日记和真实持仓研究档案；不读取券商、不产生模拟或真实交易。"""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

from .config import AppError, CN, ROOT, now_cn

DEFAULT_DB = ROOT / 'data/watchlist/journal.sqlite3'
DEFAULT_SNAPSHOT = ROOT / 'data/watchlist/current.json'
APPLICATION_ID = 0x514A4E4C  # QJNL: never mix tables with another SQLite application.
SCHEMA = (
    '''CREATE TABLE daily (
        date TEXT PRIMARY KEY, sentence TEXT NOT NULL, basis TEXT NOT NULL,
        expected TEXT NOT NULL, falsifier TEXT NOT NULL, due_at TEXT NOT NULL,
        recorded_at TEXT NOT NULL)''',
    '''CREATE TABLE reviews (
        date TEXT NOT NULL REFERENCES daily(date), observed_at TEXT NOT NULL,
        outcome TEXT NOT NULL, observation TEXT NOT NULL, source TEXT NOT NULL,
        source_sha256 TEXT, recorded_at TEXT NOT NULL, PRIMARY KEY(date, observed_at))''',
    '''CREATE TABLE reports (
        report_id TEXT PRIMARY KEY, snapshot_sha256 TEXT NOT NULL, binding TEXT NOT NULL, captured_at TEXT NOT NULL,
        generated_at TEXT NOT NULL, as_of TEXT NOT NULL, decision TEXT NOT NULL,
        recorded_at TEXT NOT NULL, UNIQUE(snapshot_sha256, generated_at))''',
    '''CREATE TABLE analyses (
        report_id TEXT NOT NULL REFERENCES reports(report_id), symbol TEXT NOT NULL,
        security TEXT NOT NULL, entries TEXT NOT NULL, PRIMARY KEY(symbol, report_id))''',
)
SECURITY_FIELDS = ('symbol', 'name', 'market', 'action', 'quote', 'change', 'evidence_status',
                   'judgment', 'facts', 'support', 'risk', 'condition', 'next_review', 'gap')
POSITION_FIELDS = ('quantity', 'available_quantity', 'cost_price', 'snapshot_price',
                   'market_value', 'reported_pnl', 'quote_at')


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise AppError('JSON 包含重复字段。')
        result[key] = value
    return result


def read_input(path):
    raw = path.read_bytes()
    value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise AppError('输入必须是一个 JSON 对象。')
    return value, hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AppError(f'缺少非空文本字段 {key}。')
    return value.strip()


def day(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    raise AppError('日期必须是 YYYY-MM-DD。')


def instant(value):
    try:
        if value.endswith('Z'):
            value = value[:-1] + '+00:00'
        value = datetime.fromisoformat(value)
        if value.tzinfo is not None:
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    raise AppError('时间必须为含时区的 ISO 8601 日期时间。')


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


def https(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise AppError('公开来源必须是不含凭据的 HTTPS 地址。')
    return url


@contextmanager
def database(path, *, writing):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        if writing or db.execute('PRAGMA application_id').fetchone()[0] == 0:
            db.execute('BEGIN IMMEDIATE')
        else:
            db.execute('BEGIN')
        owner = db.execute('PRAGMA application_id').fetchone()[0]
        if owner == 0 and not db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
            for sql in SCHEMA:
                db.execute(sql)
            db.execute(f'PRAGMA application_id = {APPLICATION_ID}')
        elif owner != APPLICATION_ID:
            raise AppError('此文件不是个人研究日记，不能与模拟账本或其他数据库共用。')
        yield db


def add_daily(db, obj, now):
    key = day(text(obj, 'date'))
    if key != now.astimezone(CN).date().isoformat():
        raise AppError('只能事前记录北京当天的判断，不补写历史预测。')
    sentence = text(obj, 'sentence')
    if len(sentence.splitlines()) != 1:
        raise AppError('每日判断必须是一行话。')
    due = instant(text(obj, 'due_at'))
    if due <= now:
        raise AppError('到期时间必须晚于落库时间。')
    row = dict(date=key, sentence=sentence, basis=text(obj, 'basis'), expected=text(obj, 'expected'),
               falsifier=text(obj, 'falsifier'), due_at=stamp(due), recorded_at=stamp(now))
    try:
        db.execute('INSERT INTO daily VALUES (:date,:sentence,:basis,:expected,:falsifier,:due_at,:recorded_at)', row)
    except sqlite3.IntegrityError:
        raise AppError('当天已有一句话，不可覆盖。') from None
    return row


def evidence(source, relative_to):
    if '://' in source:
        return https(source), None
    path = (relative_to / source).resolve()
    if not path.is_file() or path.stat().st_size == 0:
        raise AppError('本地后验证据文件不存在或为空。')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(65536), b''):
            digest.update(chunk)
    return str(path), digest.hexdigest()


def review_daily(db, key, obj, relative_to, now):
    row = db.execute('SELECT due_at FROM daily WHERE date=?', (day(key),)).fetchone()
    if row is None:
        raise AppError('没有该日的事前判断。')
    observed = instant(text(obj, 'observed_at'))
    if not instant(row['due_at']) <= observed <= now:
        raise AppError('只接受到期后、截至当前已实际观察到的证据。')
    last = db.execute('SELECT outcome,observed_at FROM reviews WHERE date=? ORDER BY observed_at DESC LIMIT 1',
                      (key,)).fetchone()
    if last and (last['outcome'] != 'inconclusive' or stamp(observed) <= last['observed_at']):
        raise AppError('已有定论或证据时间未前进，不覆盖既有回顾。')
    outcome = text(obj, 'outcome')
    if outcome not in ('confirmed', 'refuted', 'mixed', 'inconclusive'):
        raise AppError('回顾结果须为 confirmed、refuted、mixed 或 inconclusive。')
    source, digest = evidence(text(obj, 'source'), relative_to)
    result = dict(date=key, observed_at=stamp(observed), outcome=outcome, observation=text(obj, 'observation'),
                  source=source, source_sha256=digest, recorded_at=stamp(now))
    db.execute('INSERT INTO reviews VALUES (:date,:observed_at,:outcome,:observation,:source,:source_sha256,:recorded_at)', result)
    return result


def daily_rows(db, cutoff=None):
    if cutoff is None:
        rows = db.execute('SELECT * FROM daily ORDER BY date')
        reviews = db.execute('SELECT * FROM reviews ORDER BY date,observed_at')
    else:
        rows = db.execute('SELECT * FROM daily WHERE due_at<=? ORDER BY date', (cutoff,))
        reviews = db.execute('SELECT * FROM reviews WHERE recorded_at<=? ORDER BY date,observed_at', (cutoff,))
    records = {r['date']: dict(r, reviews=[]) for r in rows}
    for review in reviews:
        if review['date'] in records:
            records[review['date']]['reviews'].append(dict(review))
    return {'items': [r for r in records.values() if cutoff is None or not r['reviews']
                      or r['reviews'][-1]['outcome'] == 'inconclusive']}


def snapshot_info(path):
    snapshot, digest = read_input(path)
    # Use the existing snapshot validator, including per-account and currency checks.
    prepare = import_module('skills.watchlist-review.scripts.prepare_watchlist').prepare
    public, checks = prepare(snapshot)
    summary = dict(snapshot_sha256=digest, captured_at=snapshot['captured_at'],
                   holding_count=checks['holding_count'], watch_count=checks['watch_count'],
                   verified_symbols=[s['symbol'] for s in public['securities']],
                   unverified_count=sum(e['identity_status'] != 'verified' for e in snapshot['entries']))
    return summary, snapshot['entries']


def private_entries(entries):
    by_symbol = {}
    for entry in entries:
        context = {k: entry[k] for k in ('kind', 'currency', 'asset_type', 'name', 'market')}
        for k in ('thesis', 'review_triggers'):
            if k in entry:
                context[k] = entry[k]
        if entry['kind'] == 'holding':
            context.update(account_id=entry['account_id'], position={
                k: entry['position'][k] for k in POSITION_FIELDS if k in entry['position']})
        by_symbol.setdefault(entry['symbol'], []).append(context)
    return by_symbol


def import_report(db, report, info, entries, attestation, now):
    digest = info['snapshot_sha256']
    bound = report.get('snapshot_sha256', attestation)
    if bound != digest or attestation not in (None, digest):
        raise AppError('报告未绑定此快照；请核对原始快照的 SHA-256，不按同名证券猜配。')
    if report.get('status') != 'complete' or info['unverified_count']:
        raise AppError('只归档已完成且全部身份已核实的报告；保留部分完成的底稿。')
    prepared = private_entries(entries)
    expected = report.get('expected_symbols')
    securities = report.get('securities')
    if (not isinstance(expected, list) or not isinstance(securities, list) or not prepared
            or len(expected) != len(prepared) or set(expected) != set(prepared)
            or len(securities) != len(expected) or {s['symbol'] for s in securities} != set(expected)):
        raise AppError('报告明细和 expected_symbols 均须与快照全部标的一一对应。')
    generated = instant(text(report, 'generated_at'))
    if not instant(info['captured_at']) <= generated <= now:
        raise AppError('报告生成时间不能早于快照或晚于当前。')
    report_id = hashlib.sha256(encode(report).encode('utf-8')).hexdigest()
    record = dict(report_id=report_id, snapshot_sha256=digest, captured_at=info['captured_at'],
                  binding='report' if 'snapshot_sha256' in report else 'manual_attestation',
                  generated_at=stamp(generated), as_of=text(report, 'as_of'), decision=text(report, 'decision'),
                  recorded_at=stamp(now))
    try:
        db.execute('''INSERT INTO reports VALUES (:report_id,:snapshot_sha256,:binding,:captured_at,
                      :generated_at,:as_of,:decision,:recorded_at)''', record)
    except sqlite3.IntegrityError:
        raise AppError('报告已归档或同一快照在该生成时间已有版本；不重复写入或覆盖。') from None
    for entry in securities:
        item = {k: text(entry, k) for k in SECURITY_FIELDS}
        symbol = item['symbol']
        linked = prepared[symbol]
        if (any(item[k] != linked[0][k] for k in ('name', 'market'))
                or any(k in entry and entry[k] != linked[0][k] for k in ('currency', 'asset_type'))
                or ('kind' in entry and {e['kind'] for e in linked} != {entry['kind']})):
            raise AppError('报告证券身份或持有/关注类型与快照不符。')
        if not isinstance(entry.get('sources'), list):
            raise AppError('报告每项均须包含 sources 数组。')
        item['sources'] = [{'title': text(s, 'title'), 'url': https(text(s, 'url'))} for s in entry['sources']]
        if 'review_group' in entry:
            if entry['review_group'] not in ('priority', 'wait', 'hold'):
                raise AppError('报告含未知研究分组。')
            item['review_group'] = entry['review_group']
        db.execute('INSERT INTO analyses VALUES (?,?,?,?)', (report_id, symbol, encode(item), encode(linked)))
    return dict(record, symbol_count=len(prepared), holding_count=info['holding_count'], watch_count=info['watch_count'])


def security_history(db, symbol):
    items, previous = [], None
    for row in db.execute('''SELECT r.*, a.security, a.entries FROM analyses a JOIN reports r USING(report_id)
                             WHERE a.symbol=? ORDER BY r.generated_at,r.recorded_at,r.report_id''', (symbol,)):
        item = dict(row)
        item['entries'] = json.loads(item['entries'])
        item['security'] = security = json.loads(item['security'])
        conclusion = {k: security[k] for k in ('action', 'judgment')}
        item['previous_conclusion'] = previous
        item['conclusion_changed'] = None if previous is None else previous != conclusion
        previous = conclusion
        items.append(item)
    return {'symbol': symbol, 'items': items}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB, help='仅本地的个人研究 SQLite 文件')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('daily-add', help='事前登记北京当天的一句话').add_argument('--input', type=Path, required=True)
    sub.add_parser('daily-list', help='列出原始判断及历次回顾')
    sub.add_parser('daily-due', help='列出到期且尚无定论的判断').add_argument('--as-of', help='截止时刻（默认现在）')
    review = sub.add_parser('daily-review', help='用到期后观察和真实来源追加回顾')
    review.add_argument('--date', required=True)
    review.add_argument('--input', type=Path, required=True)
    for op in ('snapshot-id', 'report-import'):
        cmd = sub.add_parser(op, help='提取快照指纹' if op == 'snapshot-id' else '归档绑定快照的完整研究报告')
        cmd.add_argument('--snapshot', type=Path, default=DEFAULT_SNAPSHOT)
        if op == 'report-import':
            cmd.add_argument('--report', type=Path, required=True)
            cmd.add_argument('--verified-snapshot-sha256', help='旧报告经人工独立核实的原始快照哈希')
    sub.add_parser('security-history', help='按完整代码检索个人研究历史').add_argument('--symbol', required=True)
    args = parser.parse_args(argv)
    try:
        op = args.command
        if op in ('snapshot-id', 'report-import'):
            info, entries = snapshot_info(args.snapshot)
        if op == 'snapshot-id':
            result = info
        else:
            obj = read_input(args.input)[0] if op in ('daily-add', 'daily-review') else None
            if op == 'report-import':
                report = read_input(args.report)[0]
            with database(args.db, writing=op in ('daily-add', 'daily-review', 'report-import')) as db:
                now = now_cn()
                if op == 'daily-add':
                    result = add_daily(db, obj, now)
                elif op == 'daily-review':
                    result = review_daily(db, args.date, obj, args.input.parent, now)
                elif op == 'daily-due':
                    result = daily_rows(db, stamp(instant(args.as_of) if args.as_of is not None else now))
                elif op == 'daily-list':
                    result = daily_rows(db)
                elif op == 'report-import':
                    result = import_report(db, report, info, entries, args.verified_snapshot_sha256, now)
                else:
                    result = security_history(db, args.symbol)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except AppError as exc:
        parser.exit(1, f'{exc}\n')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, sqlite3.Error):
        parser.exit(1, '输入格式或本地文件/数据库无效；未归档，请核对格式与路径。\n')


if __name__ == '__main__':
    main()
