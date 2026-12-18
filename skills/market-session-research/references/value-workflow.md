# Agent 操作手册

这些命令由当前 Codex 在仓库根目录执行，不需要用户逐条照抄。以下 PowerShell 的 `$R` 指向本次新研究包，`$D` 为判断日（YYYYMMDD），`$E` 为后续实际已结束的交易日，`$S` 为候选代码。根据市场交易日历与数据可知时间填写；不要为了演示向默认账本补录历史策略。

## 公开研究与价格条件

```powershell
python -m qmt.screen select --limit 5 --save-universe "$R/universe.json" --output "$R/candidates.json"
python -m qmt.screen dossier --symbol $S --as-of $D --output "$R/financials.json"
python -m qmt.sources snapshot --source tushare --symbol $S --date $D --output "$R/quote.json"
python -m qmt.value --thesis "$R/thesis.json" --quote "$R/quote.json" --output "$R/assessment.json"
```

`select` 只用于[巴菲特企业研究](../../buffett/SKILL.md)的候选发现。普通非金融 A 股中，按当日收盘价×总股本选市值最大的至多100家，在五个连续完整年度中逐年核对扣非净利润、投入资本回报率（ROIC）与每股经营现金流。各年均正才入围，按五年最低 ROIC 降序、代码顺序安排深研；市值范围使结果偏向大企业，不能称作全市场最优。四月底披露季后选用上一年度，否则再往前一年。只使用截至估值日已公告、版本无冲突的资料。初筛无法验证护城河或安全边际；金融公司和 ETF 持仓另外复核，不因此否决。

`--save-universe FILE` 保存来源与本轮实际取得的年度资料；`--universe FILE` 离线重放，不扩大覆盖。历史短窗口快照不是五年证据，不能作为新策略底稿；需重新取数，不能据此补写历史业绩。`dossier` 仍是通用财报工具。用户指定[李大霄视角](../../li-daxiao/SKILL.md)时只取公开市场数据，不运行这个个股筛选器或计划器。

使用 Codex 自带的联网搜索找到公司/交易所原文，记录实际发布日期、报告期、单位和反证。只取得搜索摘要则写“未核实”。公司派过息不等于论点依赖派息：若核心是留存收益再投资，应查增量资本回报，不附股息目标价。若核心是持续现金收入，才核验普通派息、现金覆盖和再投资需要。宏观信息只有能改变该公司现金流、融资成本或风险假设时才进估值。

下例是**虚构的算术输入，不是投资意见或可用证据**。新个股论点必须写 `strategy: buffett`。每项写可证伪的 `reason`；标记 pass/fail 时提供 `source` 和事前可知的 `disclosed`。分别核查能力圈与耐久性、护城河趋势、诚信、所有者收益和逆风下偿债能力。维护支出无法可靠估算且无适当行业方法时等待。不要给旧论点补标签。

```json
{
  "strategy":"buffett",
  "symbol":"600001.SH", "currency":"CNY", "as_of":"20250102", "holding":false,
  "thesis":"普通经营收益能够变现", "falsifier":"改革收益被一次性项目解释", "next_review":"年报披露日",
  "checks":{
    "business":{"status":"pass","reason":"示例：核心产品有重复订单","disclosed":"20241031","source":"示例底稿A"},
    "moat":{"status":"pass","reason":"示例：提价后客户留存稳定","disclosed":"20241031","source":"示例底稿B"},
    "integrity":{"status":"pass","reason":"示例：审计和关联交易核验","disclosed":"20241031","source":"示例底稿C"},
    "owner_earnings":{"status":"pass","reason":"示例：扣除维持产能支出和新增营运资金后仍有可归属现金","disclosed":"20241031","source":"示例底稿D"},
    "cash_debt":{"status":"pass","reason":"示例：正常化现金流覆盖到期债务","disclosed":"20241031","source":"示例底稿D"}
  },
  "valuation":{"low":"9","base":"12","high":"15","basis":"示例：正常化每股所有者收益1元 × 9/12/15倍","assumptions":"示例：三个倍数反映客户续约率下滑/稳定/提高，基准另留30%估算误差折扣；实际须附推导","source":"示例底稿D及估值工作表","disclosed":"20241031","margin":"0.30"}
}
```

`valuation` 是有来源的估计；无法估值用 `null`。否决项优先，未知证据不支持新买入。研究买价上限为悲观值与基准值扣安全边际的较低者，向下取分；例中为8.40元。现金股息只按实际权利记账，不作为独立的股息率买价公式。超过买价不自动卖；前提被推翻或超过乐观估值才复核退出。报价不同于判断日时不开仓；盘中另核时区、披露和报价时刻及延迟。保留原始底稿，不覆盖旧文件。

## 一句话与真实持仓

```powershell
python -m qmt.journal daily-due
python -m qmt.journal daily-list
python -m qmt.journal daily-add --input "$R/daily.json"
python -m qmt.journal daily-review --date $PriorDayISO --input "$R/review.json"
python -m qmt.journal snapshot-id --snapshot "$Snapshot"
python -m qmt.journal report-import --report "$R/report.json" --snapshot "$Snapshot"
python -m qmt.journal security-history --symbol $S
```

本节仅用于全量实盘或综合日课。`$Snapshot` 是本次留档快照路径，开始和归档时用同一文件。默认日记库为 `data/watchlist/journal.sqlite3`。综合日课只处理一次，不向模拟盘提供个人日记。

先查 `daily-due` 和 `daily-list`。北京当天已有一句就引用原文，不改写。仅在有依据时写一条 `daily.json`：`date`（北京今天 YYYY-MM-DD）、`sentence`（一行）、`basis`（事实、日期和来源）、`expected`、`falsifier` 和 `due_at`（未来带时区时刻）。句式可以是“在 X 证据到来前，维持 Y；若 Z 出现则修正”。

到期后按原标准查新事实。`review.json` 含 `outcome`（`confirmed/refuted/mixed/inconclusive`）、`observation`、`observed_at`（到期后实际观察时刻）和 `source`（已核实 HTTPS 原文或相对本输入的证据文件）。未发布就保留待办，证据不足以定论可追加 `inconclusive`，之后只凭更新证据再复核。个人复核按 [watchlist-review](../../watchlist-review/SKILL.md) 先把指纹写进报告，未确认身份或只覆盖部分标的时不归档。`--db` 是模块级参数，位于子命令**之前**，用于隔离演练数据。

## 纸上账户：收盘作决定，后续开盘才可能成交

首次由用户指定**模拟**本金、币种和资金约束；一种币种一个账本（默认 `data/paper/account.sqlite3`），真实账户不用此入口。风险预算与市场交易单位需经确认；不套用真实仓位或默认固定比例。所有 `.sqlite3` 都是本地文件。

```powershell
python -m qmt.paper init --date $D --currency CNY --cash $SimCash --fee-bps $FeeBps --slippage-bps $SlipBps
python -m qmt.paper plan --id $DecisionID --thesis-file "$R/thesis.json" --quote-file "$R/quote.json" --budget $MaxSymbolValue --lot-size $LotSize
```

`plan` 是产生新模拟买卖意图的入口。它读取模拟现金与已有股数，预留其他待买意图的资金，独立于真实 `holding`。买价、预算、现金或交易单位不满足时记 hold/pass，不开空仓或借钱。退出须有估值依据、同日报价、明确的 `--sell-floor`；默认复核全部持股，部分退出加 `--sell-quantity`，不得超过模拟持仓。用 `--review-of 原ID` 替代原意图。`decide` 只记录有依据的 hold/pass，不能下单。旧方法的未成交意图不能按新策略继续撮合；旧决策及其既有成交仍按原样复盘，不追溯改写。每次决策使用唯一 ID。

后续另一次日课，**先处理之前的模拟意图，再做当日收盘决策**。`$Start` 至少覆盖决策后第一个自然日，不能故意把开始日期推到某个好价格。完整日线不等于盘中实时快照。

```powershell
python -m qmt.sources history --source tushare --symbol $S --start $Start --end $E --adjustment none --output "$R/bars.json"
python -m qmt.paper execute --id $DecisionID --through $E --market-file "$R/bars.json"
python -m qmt.paper mark --date $E --market-file "$R/bars.json"
python -m qmt.paper value --as-of $E
python -m qmt.paper review --as-of $E --id $DecisionID
```

先处理**全部当日开盘**，才按持仓各自行情包逐一 `mark`；不同证券不复用同一包。取数失败、停牌无量不虚构开盘；价格越过限价记未成交而非任择之后一天。撮合是日线模型，不模拟排队、涨跌停封单、拆并股、盘中流动性或交易所全部费用。明显无法成交或公司行动待处理时暂停撮合、披露限制；不等同券商仿真或实盘。

已核实净额时，在**实际发放日**用 `python -m qmt.paper dividend --id 事件ID --symbol $S --record-date 登记日 --pay-date 到账日 --net-per-share 税后每股金额 --source 实施公告或现金凭证`。登记日持有、到账前卖掉的份额仍有权；未核实税费或公司行动不报完整总回报。`booked_return = (当日现金 + 全部持仓当日收盘市值 − 初始资金) / 初始资金`，为小数；已扣费用、含已录净现金股息，滑点已体现在成交价，不能再扣第二次。缺任一持仓当日收盘价时组合市值/收益为 `null`。报告分开写：原判断对不对、实际上是否成交、盈亏来自企业变化、价格、费用还是现金分配。不用事后盈利倒推当初依据可靠。