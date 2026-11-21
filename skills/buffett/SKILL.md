---
name: buffett
description: 本项目默认个股研究方法。对公开候选和已持有公司，以能力圈、护城河、治理、所有者收益和安全边际形成买入、等待、持有或退出复核条件。不是人物扮演，不直接下单。
---

# 巴菲特式企业研究

先回答「如果市场几年不开盘，我为什么要拥有这门生意？」而不是「今天哪只股票最便宜？」本方法决定论点、估值与退出条件；账户、行情和记账仍走[日课操作手册](../market-session-research/references/value-workflow.md)。如只问企业，不要打开私人账户。

1. **能力圈和耐久性。** 用一段话写清客户是谁、为何付款、企业如何留住利润、十年后竞争优势靠什么维持。列出最可能造成永久性损失的路径。无法解释的生意放弃；交易更活跃、规模更大或市盈率更低都不能弥补这一项。
2. **护城河不是筛选指标。** 从实际提价后的销量、客户留存、更换成本、相对成本曲线或网络效应中找可核验的证据。对照竞争者，判断优势在扩大、维持还是收窄。商品价格上涨导致全行业一起赚钱，不是企业独有优势。用多年财报和逆风年份核实，不把滚动一年外推十年。
3. **管理层和资本配置。** 将承诺与历年结果对照；检查关联交易、摊薄、回购价格、收购及留存利润带来的增量收益。可信的诚信反证否决新买入；只有疑点且证据不足就等待，不把缺口写成违规。
4. **可归属股东的现金。** 从正常化盈利、折旧摊销、维持产能支出与额外营运资金重算所有者收益；若从经营现金流出发，不要重复扣营运资金。区分维护和扩张、合并和归母、经常和一次性。用低景气情景检查债务、利息与再融资压力。银行、保险用资本约束下可分配收益，ETF用成分、成本、跟踪和折溢价，不硬套工业公司公式。派息是资本配置的结果，不设股息率准入线。
5. **先估值，后看价格。** 写出悲观/基准/乐观每股价值的现金收益、增长、折现或倍数假设与来源；不可靠则留空。按不确定性解释安全边际，不能通过调小折扣倒推出当日买价。`qmt.value` 只复核算术与证据项，不认证定性判断为真。
6. **让结论能改变。** 输出能力圈结论、关键假设、反证、买价上限或等待原因、下次复核事件。持有/退出复核分别检查：价格严重高估、护城河破坏、诚信问题、可核验的更优机会（含换仓成本）。仅高于买价或出现浮亏都不是机械卖出指令。

模拟盘新个股论点标记 `strategy: buffett`，经当日有效报价、买价和资金约束后才可记录意图。实盘只给条件建议。历史策略产物不补标签，不当作新论点。方法来源：[固定版本的上游研究框架](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/SKILL.md)；这里是本项目的操作口径，不代表巴菲特本人或伯克希尔。

深研时按上游固定版本对照[业务与护城河](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/references/03-business-moat.md)、[管理层](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/references/04-management-governance.md)、[所有者收益](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/references/05-financial-metrics.md)、[估值与资本配置](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/references/06-valuation-capital.md)；复核卖出条件则看[风险与行为](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/references/07-risk-behavior.md)。这些材料用来提出要查的问题；公司事实必须取自当期披露。
