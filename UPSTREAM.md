# 来源与数据口径

## 研究技能

方法和核验规则以本地技能为准。上游固定版本仅供追溯，不需要每次下载，不代表本人授权、业绩证明或交易指令。

- [巴菲特 · 本地默认方法](skills/buffett/SKILL.md)，依据[上游 aeeae92](https://github.com/agi-now/buffett-skills/blob/aeeae92c22c4770cd1277a35d37294c9c2435475/skills/buffett/SKILL.md)。采用能力圈、耐久性、护城河趋势、管理层诚信、所有者收益和安全边际，持仓另查退出条件。量化初筛仅是本项目有限覆盖的研究队列，不声称是巴菲特的选股公式。
- [李大霄 · 本地可选方法](skills/li-daxiao/SKILL.md)，依据[上游 00cabda](https://github.com/sherjy/li-daxiao-skill/blob/00cabda00f29df796978ec7d30cb233d7220d836/SKILL.md)。采用 A 股政策、股债收益率比较、情绪、杠杆与周期反证；按原方法适用范围只做方向性观察，不生成个股买卖点。不采用人物扮演、固定看多或不可证伪的市场底部命名。
- [红利研究](skills/dividend-stock-research/SKILL.md)：沿用 [wqaetly/dividend-stock-research 1cd5475](https://github.com/wqaetly/dividend-stock-research/tree/1cd5475314fefdcedb9fcf7bcc4c3fe4fd1f8e41) 的财务口径、算术校验和测试，原始方法参考 [dividend-yield-analysis b242d7a](https://github.com/a985987819/dividend-yield-analysis/tree/b242d7acace0808e4efa6c1645f9862f8b7698d0)。保留 [MIT 许可](skills/dividend-stock-research/LICENSE)。仅作专题研究，不恢复独立股息交易策略。

## 只读数据

- [Tushare HTTP 协议](https://tushare.pro/document/1?doc_id=130)：本库 `qmt.market` 通过 HTTPS 查询，拒绝重定向并隐藏上游错误原文，避免暴露凭据。
- [富途 OpenAPI 行情接口](https://openapi.futunn.com/futu-api-doc/quote/overview.html)：使用可选 `futu-api` 对接本机 OpenD，只调用行情上下文。富途与 Fuyao 是两个不同来源。
- [分红字段](https://tushare.pro/document/2?doc_id=103)：`cash_div_tax` 为税前元/股，`stk_div` 为每股送转；提案、实施、登记、除息和到账日期分别核验。
- [利润表](https://tushare.pro/document/2?doc_id=33)、[资产负债表](https://tushare.pro/document/2?doc_id=36)、[现金流](https://tushare.pro/document/2?doc_id=44)、[财务指标](https://tushare.pro/document/2?doc_id=79)：区分报告期、公告/修订日期、合并口径与累计期间。缺失不视为零。
- [Fuyao 官方文档](https://fuyao.aicubes.cn/llms.txt)：接口与单位差异、已知覆盖限制详见 [数据接入说明](skills/market-session-research/references/data-sources.md)。

行情的请求时间不等于行情时间，财报所属期不等于市场可知日期；当前抓到的修订数据不能自动视为当时公开版本。原始数据、参数、单位与取数时间保存在本地研究包中，去除密钥和签名链接。第三方数据库的再分发权不随代码许可转移。
