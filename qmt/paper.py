"""Isolated, single-currency, long-only daily-open paper ledger (no broker I/O)."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import deque
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import AppError, ROOT, date_key, dec, now_cn
from .value import STOCK_STRATEGY


DEFAULT_DB = ROOT / "data" / "paper" / "account.sqlite3"
MARKETS = {"CNY": "CN", "HKD": "HK", "USD": "US"}
BPS = Decimal(10000)
ZERO = Decimal(0)
SCHEMA = (
    """CREATE TABLE account(id INTEGER PRIMARY KEY CHECK(id=1), currency TEXT NOT NULL,
       inception TEXT NOT NULL, initial TEXT NOT NULL, fee_bps TEXT NOT NULL,
       slippage_bps TEXT NOT NULL, last_day TEXT NOT NULL, phase INTEGER NOT NULL)""",
    """CREATE TABLE decisions(id TEXT PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL,
       action TEXT NOT NULL, quantity INTEGER, limit_price TEXT, research TEXT NOT NULL,
       research_date TEXT NOT NULL, thesis TEXT NOT NULL,
       review_of TEXT UNIQUE REFERENCES decisions(id))""",
    """CREATE TABLE executions(decision_id TEXT PRIMARY KEY REFERENCES decisions(id),
       day TEXT NOT NULL, status TEXT NOT NULL, price TEXT NOT NULL, fee TEXT NOT NULL,
       quote TEXT NOT NULL)""",
    """CREATE TABLE marks(symbol TEXT NOT NULL, day TEXT NOT NULL, price TEXT NOT NULL,
       quote TEXT NOT NULL, PRIMARY KEY(symbol,day))""",
    """CREATE TABLE dividends(id TEXT PRIMARY KEY, symbol TEXT NOT NULL, record_date TEXT NOT NULL,
       pay_date TEXT NOT NULL, net_per_share TEXT NOT NULL, quantity INTEGER NOT NULL,
       amount TEXT NOT NULL, source TEXT NOT NULL, allocation TEXT NOT NULL,
       UNIQUE(symbol,record_date))""",
)


def number(value, *, positive=False):
    n = dec(value, positive=positive)
    # Finite input bounds keep fee, slippage, lot and payout arithmetic exact with
    # the transaction's Decimal precision. No conversion to SQLite REAL or float.
    if n and (n.adjusted() >= 16 or n.as_tuple().exponent < -12):
        raise AppError("数值最多支持 16 位整数、12 位小数。")
    return n if n else ZERO


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise AppError(f"{label}不能为空。")
    return value.strip()


def past_day(value):
    day = date_key(value)
    if day > now_cn().strftime("%Y%m%d"):
        raise AppError("不得使用未来日期。")
    return day


def symbol_for(value, currency):
    pattern = {"CNY": r"\d{6}\.(SH|SZ|BJ)", "HKD": r"\d{5}\.HK",
               "USD": r"[A-Z]{1,8}(?:[.\-][A-Z]{1,2})?"}[currency]
    if not isinstance(value, str) or not re.fullmatch(pattern, value, re.ASCII):
        raise AppError("证券代码与账户市场或币种不符。")
    return value


def init(db, a):
    if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        raise AppError("文件中已有数据库，不能重新初始化。")
    day, cash = past_day(a.date), number(a.cash, positive=True)
    fee, slip = number(a.fee_bps), number(a.slippage_bps)
    if max(fee, slip) >= BPS:
        raise AppError("费用和滑点基点必须小于 10000。")
    for ddl in SCHEMA:
        db.execute(ddl)
    db.execute("INSERT INTO account VALUES (1,?,?,?,?,?,?,0)",
               (a.currency, day, str(cash), str(fee), str(slip), day))
    return {"mode": "paper", "inception": day, "currency": a.currency, "initial_cash": cash,
            "fee_bps": fee, "slippage_bps": slip, "cost_basis": "FIFO"}


def check_day(account, value):
    day = past_day(value)
    if day < account["inception"]:
        raise AppError("日期早于纸上账户成立日。")
    return day


def advance(db, account, day, phase):
    # On one trading day: open fills (0) before close decisions, marks, payouts (1).
    if (day, phase) < (account["last_day"], account["phase"]):
        raise AppError("不能在已入账的后续日期或收盘事件之前补写。")
    db.execute("UPDATE account SET last_day=?,phase=? WHERE id=1", (day, phase))


def _is_buffett_plan(research):
    try:
        ref = json.loads(research)
    except ValueError:
        return False  # Older ledger entries may cite a plain path rather than JSON.
    if not isinstance(ref, dict) or ref.get('strategy') != STOCK_STRATEGY:
        return False
    # A bare strategy label in an old manual note is not a plan with linked research inputs.
    for key in ('thesis', 'quote'):
        doc = ref.get(key)
        if not isinstance(doc, dict) or not isinstance(doc.get('file'), str) or not doc['file'].strip():
            return False
        if not isinstance(doc.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', doc['sha256']):
            return False
    return True


def decide(db, account, a):
    if a.action not in ('hold', 'pass'):
        raise AppError('decide 仅记录 hold/pass；买卖必须通过 plan 核验个股研究。')
    return _record_decision(db, account, a)


def _record_decision(db, account, a):
    day = check_day(account, a.date)
    research_day = past_day(a.research_date or day)
    if research_day > day:
        raise AppError("研究信息日期不能晚于决策日期。")
    symbol = symbol_for(a.symbol, account["currency"])
    quantity, limit = a.quantity, None
    if a.action in ("buy", "sell"):
        if quantity is None or not 0 < quantity <= 10**12 or a.limit_price is None:
            raise AppError("买卖决策须有正整数股数（不超过万亿）与条件价格。")
        limit = str(number(a.limit_price, positive=True))
    elif quantity is not None or a.limit_price is not None:
        raise AppError("持有或放弃不是委托，不接受股数或条件价格。")
    review_of = text(a.review_of, "原决策编号") if a.review_of is not None else None
    if review_of:
        prior = db.execute("SELECT * FROM decisions WHERE id=?", (review_of,)).fetchone()
        if not prior or prior["symbol"] != symbol or prior["day"] > day:
            raise AppError("复查必须关联同一证券的已有决策。")
    row = {"id": text(a.id, "决策编号"), "day": day, "symbol": symbol, "action": a.action,
           "quantity": quantity, "limit_price": limit, "research": text(a.research, "研究来源"),
           "research_date": research_day, "thesis": text(a.thesis, "判断依据"), "review_of": review_of}
    advance(db, account, day, 1)
    db.execute("INSERT INTO decisions VALUES (:id,:day,:symbol,:action,:quantity,:limit_price,"
               ":research,:research_date,:thesis,:review_of)", row)
    return row


def packet(path, account, symbol, first, through):
    try:
        raw = path.read_bytes()
        p = json.loads(raw, parse_float=Decimal)
        if not isinstance(p, dict) or not isinstance(p.get("bars"), list):
            raise AppError("行情包必须含 bars 数组。")
        if symbol is None:
            symbol = symbol_for(p["symbol"], account["currency"])
        if (p["symbol"], p["market"], p["currency"], p["adjustment"]) != (
                symbol, MARKETS[account["currency"]], account["currency"], "none"):
            raise AppError("行情包必须是该证券、同市场同币种、未复权日线。")
        start, end = date_key(p["start"]), date_key(p["end"])
        if start > first or end < through:
            raise AppError("行情包未覆盖完整所需区间，不能跳过决策后可能的开盘。")
        provenance = {k: text(p[k], k) for k in ("source", "endpoint", "fetched_at", "volume_unit")}
        provenance.update(symbol=symbol, market=p["market"], currency=p["currency"],
                          adjustment="none", start=start, end=end, sha256=hashlib.sha256(raw).hexdigest())
        last, selected = None, None
        for row in p["bars"]:
            day = date_key(row["trade_date"])
            if row["symbol"] != symbol or not start <= day <= end or (last and last >= day):
                raise AppError("行情行代码、顺序、重复日期或区间异常。")
            last = day
            if selected is not None or not first <= day <= through:
                continue
            prices = {k: number(row[k], positive=True) for k in ("open", "high", "low", "close")}
            if not prices["low"] <= min(prices["open"], prices["close"]) <= max(prices["open"], prices["close"]) <= prices["high"]:
                raise AppError("行情 OHLC 关系异常。")
            volume = number(row["volume"])
            if volume:
                selected = dict(provenance, trade_date=day, volume=str(volume),
                                **{k: str(v) for k, v in prices.items()})
        # Volume and close come from completed daily bars, not intraday snapshots.
        if selected:
            tz = timezone(timedelta(hours=8))
            if p["market"] == "US":
                try:
                    tz = ZoneInfo("America/New_York")
                except ZoneInfoNotFoundError:
                    # Conservative close on hosts without a daylight-saving database.
                    tz = timezone(timedelta(hours=-5))
            close = datetime.strptime(selected["trade_date"], "%Y%m%d").replace(
                hour=15 if p["market"] == "CN" else 16, tzinfo=tz)
            fetched = datetime.fromisoformat(provenance["fetched_at"].replace("Z", "+00:00"))
            if fetched.tzinfo is None or not close <= fetched <= datetime.now(timezone.utc):
                raise AppError("行情采集时间须含时区、在收盘之后且不晚于当前时间。")
        return selected
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise AppError("行情包缺少字段或不是有效的日线 JSON。") from exc


def portfolio(db, account, day):
    """Replay posted fills in open order. Each open lot retains its buy decision ID."""
    cash = Decimal(account["initial"])
    lots, buy_realized, sell_realized, paid = {}, {}, {}, {}
    fees, slippage = ZERO, ZERO
    fills = db.execute("""SELECT d.id,d.symbol,d.action,d.quantity,e.price,e.fee,e.quote FROM executions e
                          JOIN decisions d ON e.decision_id=d.id WHERE e.day<=? AND e.status='filled'
                          ORDER BY e.day,e.rowid""", (day,))
    for f in fills:
        key, qty, px, fee = f["id"], f["quantity"], Decimal(f["price"]), Decimal(f["fee"])
        fees += fee
        slippage += abs(px - Decimal(json.loads(f["quote"])["open"])) * qty
        book = lots.setdefault(f["symbol"], deque())
        if f["action"] == "buy":
            cash -= px * qty + fee
            book.append([key, qty, px + fee / qty])
        else:
            cash += px * qty - fee
            net_px = px - fee / qty
            remaining, sell_realized[key] = qty, ZERO
            while remaining:
                buy, available, basis = book[0]
                take = min(available, remaining)
                gain = (net_px - basis) * take
                buy_realized[buy] = buy_realized.get(buy, ZERO) + gain
                sell_realized[key] += gain
                book[0][1] -= take
                remaining -= take
                if not book[0][1]:
                    book.popleft()
    dividends = ZERO
    for d in db.execute("SELECT amount,allocation FROM dividends WHERE pay_date<=?", (day,)):
        amount = Decimal(d["amount"])
        cash += amount
        dividends += amount
        for buy, entry in json.loads(d["allocation"]).items():
            paid[buy] = paid.get(buy, ZERO) + Decimal(entry["amount"])
    return {"cash": cash, "lots": lots, "buy_realized": buy_realized, "sell_realized": sell_realized,
            "paid": paid, "dividends": dividends, "fees": fees, "slippage": slippage}


def execute(db, account, a):
    day = check_day(account, a.through)
    d = db.execute("SELECT * FROM decisions WHERE id=?", (a.id,)).fetchone()
    if not d or d["action"] not in ("buy", "sell"):
        raise AppError("只有已记录的买卖决策可以模拟成交。")
    if db.execute("SELECT 1 FROM executions WHERE decision_id=?", (a.id,)).fetchone():
        raise AppError("该决策已有开盘处理记录，不能重复执行。")
    if not _is_buffett_plan(d['research']):
        raise AppError('历史意图保留供复盘，不再撮合；请用新个股论点 plan --review-of 复核。')
    first = (datetime.strptime(d["day"], "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
    if day < first:
        raise AppError("成交必须使用晚于决策日的下一可用开盘。")
    if db.execute("SELECT 1 FROM decisions WHERE review_of=?", (a.id,)).fetchone():
        raise AppError("该决策已被复查替代，不能补成交。")
    quote = packet(a.market_file, account, d["symbol"], first, day)
    if not quote:
        return {"decision_id": a.id, "through": day, "status": "pending_no_open", "booked": False}
    trade_day = quote["trade_date"]
    advance(db, account, trade_day, 0)
    buying = d["action"] == "buy"
    slip = Decimal(account["slippage_bps"]) / BPS
    px = Decimal(quote["open"]) * (1 + slip if buying else 1 - slip)
    limit, qty = Decimal(d["limit_price"]), d["quantity"]
    matched = px <= limit if buying else px >= limit
    status = "filled" if matched else "expired_limit"
    fee = ZERO
    if matched:
        state = portfolio(db, account, trade_day)
        fee = px * qty * Decimal(account["fee_bps"]) / BPS
        if buying and px * qty + fee > state["cash"]:
            raise AppError("含费模拟成交所需现金不足，未入账。")
        if not buying and qty > sum(lot[1] for lot in state["lots"].get(d["symbol"], ())):
            raise AppError("纸上持仓不足，不允许卖空。")
    db.execute("INSERT INTO executions VALUES (?,?,?,?,?,?)",
               (a.id, trade_day, status, str(px), str(fee), json.dumps(quote, ensure_ascii=False)))
    return {"decision_id": a.id, "status": status, "day": trade_day, "symbol": d["symbol"],
            "quantity_filled": qty if matched else 0, "modeled_price": px, "fee": fee,
            "research": d["research"], "quote": quote}


def mark(db, account, a):
    day = check_day(account, a.date)
    quote = packet(a.market_file, account, None, day, day)
    if not quote:
        raise AppError("估值日没有有效收盘行情，不使用其他日期回填。")
    symbol = quote["symbol"]
    advance(db, account, day, 1)
    db.execute("INSERT INTO marks VALUES (?,?,?,?)", (symbol, day, quote["close"], json.dumps(quote, ensure_ascii=False)))
    return {"symbol": symbol, "day": day, "price": quote["close"], "quote": quote}


def dividend(db, account, a):
    record, pay = check_day(account, a.record_date), check_day(account, a.pay_date)
    if pay < record:
        raise AppError("股息到账日不能早于登记日。")
    symbol = symbol_for(a.symbol, account["currency"])
    rate = number(a.net_per_share, positive=True)
    advance(db, account, pay, 1)
    entitled = portfolio(db, account, record)["lots"].get(symbol, ())
    quantity = sum(lot[1] for lot in entitled)
    if not quantity:
        raise AppError("登记日收盘没有合资格持仓，不能入账现金股息。")
    allocation = {buy: {"quantity": qty, "amount": str(rate * qty)} for buy, qty, _ in entitled}
    event, source = text(a.id, "股息事件编号"), text(a.source, "到账依据")
    db.execute("INSERT INTO dividends VALUES (?,?,?,?,?,?,?,?,?)",
               (event, symbol, record, pay, str(rate), quantity, str(rate * quantity), source, json.dumps(allocation)))
    return {"id": event, "symbol": symbol, "record_date": record, "pay_date": pay,
            "net_per_share": rate, "quantity": quantity, "amount": rate * quantity,
            "source": source, "allocation": allocation}


def closing_marks(db, day):
    return {r["symbol"]: json.loads(r["quote"]) for r in db.execute("SELECT symbol,quote FROM marks WHERE day=?", (day,))}


def value(db, account, a):
    day = check_day(account, a.as_of)
    state, marks = portfolio(db, account, day), closing_marks(db, day)
    positions, unpriced, market_value, unrealized = [], [], ZERO, ZERO
    for symbol, book in sorted(state["lots"].items()):
        if not book:
            continue
        qty, basis = sum(lot[1] for lot in book), sum(lot[1] * lot[2] for lot in book)
        quote = marks.get(symbol)
        mv = Decimal(quote["close"]) * qty if quote else None
        if mv is None:
            unpriced.append(symbol)
        else:
            market_value += mv
            unrealized += mv - basis
        positions.append({"symbol": symbol, "quantity": qty, "cost_basis": basis, "quote": quote,
                          "market_value": mv, "unrealized_pnl": mv - basis if mv is not None else None})
    equity = None if unpriced else state["cash"] + market_value
    initial = Decimal(account["initial"])
    gain = None if equity is None else equity - initial
    return {"as_of": day, "currency": account["currency"], "initial_cash": initial, "cash": state["cash"],
            "positions": positions, "unpriced": unpriced, "market_value": None if unpriced else market_value,
            "realized_trade_pnl": sum(state["sell_realized"].values(), ZERO),
            "unrealized_pnl": None if unpriced else unrealized, "net_dividends_booked": state["dividends"],
            "fees_paid": state["fees"], "modeled_slippage_cost": state["slippage"], "equity": equity,
            "booked_pnl": gain, "booked_return": None if gain is None else gain / initial,
            "return_scope": "净交易损益及已录到账现金股息；未核全公司行动，不代表总回报。"}


def review(db, account, a):
    day = check_day(account, a.as_of)
    state, marks = portfolio(db, account, day), closing_marks(db, day)
    active = {buy: (qty, basis) for book in state["lots"].values() for buy, qty, basis in book}
    sql = """SELECT d.*,e.day AS trade_date,e.status,e.price,e.fee,e.quote,n.id AS revised_by
             FROM decisions d LEFT JOIN executions e ON e.decision_id=d.id AND e.day<=?
             LEFT JOIN decisions n ON n.review_of=d.id AND n.day<=? WHERE d.day<=?"""
    params = [day, day, day]
    if a.id is not None:
        sql += " AND d.id=?"
        params.append(a.id)
    rows = []
    for r in db.execute(sql + " ORDER BY d.day,d.rowid", params):
        row = dict(r)
        key, action = r["id"], r["action"]
        row["quote"] = json.loads(r["quote"]) if r["quote"] else None
        row["status"] = r["status"] or ("no_order" if action in ("hold", "pass") else
                                        "superseded" if r["revised_by"] else "pending")
        row["quantity_filled"] = r["quantity"] if r["status"] == "filled" else 0
        row["as_of_quote"] = marks.get(r["symbol"])
        row["attribution"] = None
        if r["status"] == "filled" and action == "buy":
            qty, unit_basis = active.get(key, (0, ZERO))
            quote = row["as_of_quote"]
            realized = state["buy_realized"].get(key, ZERO)
            paid = state["paid"].get(key, ZERO)
            unrealized = ZERO if not qty else (Decimal(quote["close"]) - unit_basis) * qty if quote else None
            cost = Decimal(r["price"]) * r["quantity"] + Decimal(r["fee"])
            gain = None if unrealized is None else realized + paid + unrealized
            row["attribution"] = {"kind": "buy_lot", "remaining_quantity": qty, "initial_cost": cost,
                                  "realized_trade_pnl": realized, "net_dividends_booked": paid,
                                  "unrealized_pnl": unrealized, "booked_pnl": gain,
                                  "booked_return": None if gain is None else gain / cost}
        elif r["status"] == "filled":
            row["attribution"] = {"kind": "sale_of_fifo_lots", "realized_trade_pnl": state["sell_realized"][key]}
        rows.append(row)
    if a.id is not None and not rows:
        raise AppError("指定截止日期没有该决策。")
    payments = []
    for r in db.execute("SELECT * FROM dividends WHERE pay_date<=? ORDER BY pay_date,rowid", (day,)):
        payment = dict(r)
        payment["allocation"] = json.loads(payment["allocation"])
        if a.id is None or a.id in payment["allocation"]:
            payments.append(payment)
    return {"as_of": day, "currency": account["currency"], "decisions": rows, "dividends": payments,
            "attribution_scope": "买入批次与卖出决策是同一已实现损益的两种视图，不可相加。"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"参数错误：{message}\n")


def arguments():
    p = Parser(description=__doc__)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("init")
    s.add_argument("--date", required=True)
    s.add_argument("--cash", required=True)
    s.add_argument("--currency", choices=MARKETS, default="CNY")
    s.add_argument("--fee-bps", default="5")
    s.add_argument("--slippage-bps", default="5")
    s = sub.add_parser("decide")
    for k in ("id", "date", "symbol", "research", "thesis"):
        s.add_argument("--" + k, required=True)
    s.add_argument("--action", required=True, choices=("hold", "pass"))
    s.set_defaults(quantity=None, limit_price=None)
    s.add_argument("--research-date")
    s.add_argument("--review-of")
    s = sub.add_parser("plan")
    s.add_argument("--id", required=True)
    s.add_argument("--thesis-file", type=Path, required=True)
    s.add_argument("--quote-file", type=Path, required=True)
    s.add_argument("--budget")
    s.add_argument("--lot-size", type=int)
    s.add_argument("--sell-floor")
    s.add_argument("--sell-quantity", type=int, help="退出复核下的减持股数，默认全部模拟持仓")
    s.add_argument("--review-of")
    s = sub.add_parser("execute")
    s.add_argument("--id", required=True)
    s.add_argument("--through", required=True)
    s.add_argument("--market-file", type=Path, required=True)
    s = sub.add_parser("mark")
    s.add_argument("--date", required=True)
    s.add_argument("--market-file", type=Path, required=True)
    s = sub.add_parser("dividend")
    for k in ("id", "symbol", "record-date", "pay-date", "net-per-share", "source"):
        s.add_argument("--" + k, required=True)
    for name in ("review", "value"):
        s = sub.add_parser(name)
        s.add_argument("--as-of", required=True)
        if name == "review":
            s.add_argument("--id")
    return p


@contextmanager
def ledger(path, mode="ro"):
    """Open one consistent ledger transaction; only explicit initialization may create it."""
    if mode == "rwc":
        path.parent.mkdir(parents=True, exist_ok=True)
    uri = path.resolve().as_uri() + "?mode=" + mode
    with localcontext() as ctx, closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        ctx.prec = 100
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN" if mode == "ro" else "BEGIN IMMEDIATE")
        account = None
        if mode != "rwc":
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            if account is None:
                raise AppError("请先初始化纸上账户。")
        yield db, account
        db.commit()


def run(a):
    mode = "rwc" if a.command == "init" else "ro" if a.command in ("value", "review") else "rw"
    with ledger(a.db, mode) as (db, account):
        if a.command == "init":
            return init(db, a)
        if a.command == "plan":
            from .plan import plan as operation
        else:
            operation = {"decide": decide, "execute": execute, "mark": mark, "dividend": dividend,
                         "value": value, "review": review}[a.command]
        return operation(db, account, a)


def main(argv=None):
    a = arguments().parse_args(argv)
    try:
        print(json.dumps(run(a), ensure_ascii=False, default=lambda x: format(x, "f")))
        return 0
    except sqlite3.IntegrityError:
        print("入账失败：编号、复查关系、同日估值或股息登记事件重复。", file=sys.stderr)
    except (AppError, OSError, sqlite3.Error) as exc:
        print(f"纸上账本错误：{exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
