"""读取指定账户的今日分析上下文；不下单，不更改账本或快照。"""

import argparse
import json
import sqlite3
import sys

from . import journal, paper
from .config import AppError, now_cn


ACCOUNTS = {"paper": "paper", "模拟盘": "paper", "real": "real", "实盘": "real"}


def paper_context(today):
    if not paper.DEFAULT_DB.is_file():
        raise AppError(f"找不到模拟盘账本 {paper.DEFAULT_DB}。请先用 python -m qmt.paper init 显式初始化。")
    args = argparse.Namespace(as_of=today, id=None)
    with paper.ledger(paper.DEFAULT_DB) as (db, account):
        valuation = paper.value(db, account, args)
        review = paper.review(db, account, args)
    decisions = review["decisions"]
    return {
        "account": "paper", "as_of": today, "scope": "模拟盘只读复盘；成交和估值均来自纸上账本。",
        "valuation": valuation, "review": review,
        "today_decision_ids": [d["id"] for d in decisions if d["day"] == today],
        "today_fill_ids": [d["id"] for d in decisions if d["trade_date"] == today and d["status"] == "filled"],
    }


def real_context(today):
    try:
        info, entries = journal.snapshot_info(journal.DEFAULT_SNAPSHOT)
    except FileNotFoundError:
        raise AppError(f"找不到实盘快照 {journal.DEFAULT_SNAPSHOT}。请先提供或更新本地持仓快照。") from None
    positions, unverified = [], []
    for entry in entries:
        identity = {k: entry[k] for k in ("kind", "market", "symbol", "name", "currency", "asset_type", "identity_status")}
        if entry["kind"] == "holding":
            identity["account_id"] = entry["account_id"]
            positions.append(dict(identity, position={k: entry["position"].get(k) for k in journal.POSITION_FIELDS}))
        if entry["identity_status"] == "unverified":
            unverified.append(identity)
    return {
        "account": "real", "review_date": today, "snapshot": info,
        "scope": "仅依据用户快照提供建议，不是实时账户或今日成交记录；不下单、不写入。",
        "reported_positions": positions, "unverified_identities": unverified,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", choices=ACCOUNTS, help="只读取所选账户，不回退到另一账户")
    parser.add_argument("--strategy", choices=("buffett", "li-daxiao"), default="buffett",
                        help="默认巴菲特企业研究；李大霄仅作 A 股市场观察")
    args = parser.parse_args(argv)
    mode = ACCOUNTS[args.account]
    today = now_cn().strftime("%Y%m%d")
    try:
        result = paper_context(today) if mode == "paper" else real_context(today)
        result["research_strategy"] = args.strategy
        result["research_skill"] = f"skills/{args.strategy}/SKILL.md"
        result["decision_scope"] = ("A股市场观察，不生成个股交易意图" if args.strategy == "li-daxiao"
                                    else "仅模拟盘可形成个股交易意图" if mode == "paper" else "实盘条件建议，不交易")
        print(json.dumps(result, ensure_ascii=False, indent=2, default=lambda value: format(value, "f")))
        return 0
    except (AppError, OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
        source = f"模拟盘账本 {paper.DEFAULT_DB}" if mode == "paper" else f"实盘快照 {journal.DEFAULT_SNAPSHOT}"
        print(f"无法读取{source}：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
