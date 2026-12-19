# 用 CZSC 定位日线价格

直接问「用 $market-session-research 看 588170.SH 截至 2025-12-31 收盘的缠论价格位置。收盘在中枢哪一侧，离上下沿各多远？是否有背驰线索和一二三类原生买卖点，何时确认，哪里失效？」

只给代码和截止日时，替换下面第一条命令里的标的和日期。若只给标的并明确问缠论，使用当前北京时间。第二条回看指定时刻。用户提供行情文件时用第三条，样本只有 11 根合成日线，应报告结构不足。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun --symbol 588170.SH --as-of 2025-12-31
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun --symbol 588170.SH --start 20250408 --as-of 2025-12-10T14:59:00+08:00
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun tests/fixtures/chanlun.json --as-of 2025-06-16
```

始终从项目根目录调用项目解释器。代码模式在内存里调用 [qmt.sources.history](data-sources.md)，默认由 stock_basic 或 fund_basic 核实上市日，逐年取全历史日线和因子，对照 trade_cal 与 suspend_d。全天停牌不补价，相同记录去重，同日冲突、越界、未知缺口或缺因子停止。Tushare 股票走 daily，沪深场内基金走 [fund_daily](https://tushare.pro/document/2?doc_id=127)。仅在项目环境已装富途 SDK 且用户指定时加 `--source futu`。缺权限、行情或运行环境就报告具体缺口。不要自行换源、改用系统 Python、读账户或发出订单。

## 生成本地交互图

可以说「用 $market-session-research 画 588170.SH 日线缠论图，截至 2026-12-18 收盘，用上市以来日线计算，先看半年。按我给的成本讲补仓、止盈、原仓风险，列各自价差和收盘条件。分开列当日确认、末笔和历史。」

在项目根目录执行，替换代码、日期和输出位置。仅在用户给出同口径成本时附加 `--cost` 和数值。成本仅在 HTML 中显示和筛除低于成本的止盈参考，不影响原生信号。不读账户，不发布。返回本地绝对路径。标准输出仍为 JSON。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun --symbol 588170.SH --as-of 2026-12-18 --html reports/588170.html | Out-Null
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun --symbol 603533.SH --as-of 2026-12-18 --html reports/603533.html | Out-Null
```

仅看北京时间 15 点已收日线，取请求、获取与当前时刻的最早者。图表用内嵌 Canvas，滚轮或双指缩放，拖动平移，左右键逐根查看。灰三角为分型，实线为已采用笔，虚线末笔可撤回。中枢从起点回画，点击时间线看首次采用日。红色 ▲ B1/B2/B3 与绿色 ▼ S1/S2/S3 标在确认日，历史或失效变灰。确认收盘后最早下一交易日复核，不假定按转折价或当日收盘成交。

## 原生信号与条件预案

只问画图或结构时到技术结论为止。用户要据此调整仓位时，按[长期投资复核](long-term-review.md)先判断持有逻辑、安全边际和风险预算。图中条件价只用来安排复核，未确认末笔不参与组合。图上的前五日量比不能代替组合要求的前二十日均量。

以 [CZSC 1.0.3 发行包及源码](https://pypi.org/project/czsc/1.0.3/#files)和[上游变更说明](https://github.com/waditu/czsc/blob/master/CHANGELOG.md)为准。用 `czsc._native.list_signal_names()` 查目录，`czsc._native.signals.call_signal` 调用。接口依赖锁定版本。以下是原生辅助信号，不能证明严格递归缠论或多级别共振。

| 函数 | 用法和边界 |
| --- | --- |
| `cxt_first_buy_V221126`、`cxt_first_sell_V221126` | 5 至 21 奇数笔首尾极值、价格力度衰减及量或长度衰减。样本缺量时停用一类和量柱信号。 |
| `cxt_second_bs_V230320`、`cxt_second_bs_V240524` | 五笔与 SMA21 的关系，或 W9 窗口中前八笔长度≥7的端分型与最后分型重叠达 T2，末笔长度≥7、未完成K≤7。 |
| `cxt_third_bs_V230318`、`cxt_third_bs_V230319`、`cxt_third_buy_V230228` | 五笔离开重叠区并结合 SMA34 方向或均线分类。最后一个只识别 6 至 14 偶数笔突破型三买。 |
| `cxt_five_bi_V230619`、`cxt_seven_bi_V230620`、`cxt_nine_bi_V230621`、`cxt_eleven_bi_V230622` | 笔模式及背驰旁证，“类一买”等不映射 B/S。 |
| `cxt_fx_power_V221107`、`cxt_bi_status_V230101`、`tas_macd_bc_V221201`、`vol_ti_suo_V221216` | 当前分型强弱、笔状态、MACD 背驰辅助和连续三根量价背景，仅供核对。 |

- `CZSC(min_bi_len=7)` 逐日更新，原生分型和笔取自 fx_list 和 bi_list。只有新笔出现，才采用前一笔并在当时前缀查询 di=2。只接受前三行函数原生 v1 明确命名的一二三买卖。逐笔核对保留原始键值。di=1 的末笔仅待确认。已采用笔被修订则暂停。中枢用 get_zs_seq 已采用笔中至少三笔、有效且上下沿不相等的区间。
- 当日无新确认就观察，次日转历史，后续收盘跌破买点转折低点或突破卖点转折高点记失效。信号状态、预案和价格映射是项目展示规则。只从最近两个已确认端点和最近中枢上下沿选最近的下方或等价位、上方位。回踩后收回才复核买入，跌破撤销。有仓触及上方后收回至其下才复核减仓，突破撤销。缺侧不报价。行情落后（含休市日保守处理）或开盘跳空超三成暂停判断。未复权跳空检查无法识别全部公司行为。
### 计算与显示边界

- 只指定显示时长时保留全历史计算。半年、一年和全览切换最近 120、245 和全部日 K，密集旧标记缩成方点，可从时间线定位。显式 `--start` 才改变计算起点。较大文件内嵌 gzip，以新版 Chrome 或 Edge 离线打开。JSON 保留逐笔原始核对，图中保留全历史走势、指标和信号，精简重复核对字段。
- Tushare 股票用 adj_factor 和 dividend 已实施事件，ETF 用 fund_adj、fund_div 和已核实拆分记录。价格乘当日因子再除以截止日最后可用因子。送转和拆分日前的量乘份额倍数，现金分红不改量，成交额保留。每个除权日按当时口径重建截至该日的 CZSC 前缀，不以未来拆分调整历史信号。确认原价与展示复权价可不同。未知因子变化、配股等未覆盖情形停止核实。富途和本地快照没有上述自动核验，需独立检查来源及口径，不将跨拆分原价用于研判。
- JSON 的日线预热核对与图中六类明细分列前笔和末笔。总笔数包含可撤回末笔。按 di=2 / di=1，一类至少 6 / 5 笔，V230320、V230318、V230319 至少 8 / 7，V240524 至少 16 / 15，V230228 仅三买且至少 13 / 12。笔数够仍要核对形态，方向和均线提示只解释原生输出，不能触发信号。前笔查询不能替代历史首次确认日。
- 均线核对按当前 CZSC 保留的 bars_raw 逐个映射原始编号和日期，不能拿全局编号直接切片。V230320 取第 1、3 笔末及第 5 笔起末分型的倒数第二根原始日 K，V230318 和 V230319 取第 1、3、5 笔末分型的最后一根。展开图内 SMA 栏查看实际取样与转折日对照。历史逐笔 JSON 的均线为当时可知前复权口径。若窗口不满 21 或 34 根、编号错配或价格异常，保留原生记录并注明限制，相关买卖标签不进入确认、待确认或建议。即便 V230319 返回形态标签，也不能据未预热均线判定。
- 有成本时，补仓看最近确认结构回踩收回，若已跌破最近笔底则先收复再回踩。止盈只选高于收盘和成本的最近两笔笔顶或中枢边界，需扣费仍盈利。原仓风险看低于补仓观察位和收盘的最近已确认笔底。跌破补仓位只取消补仓，原仓风险另行复核。距离过远不代表必须等到该价，缺独立依据留空。未设持仓期限或固定止损比例。
- 588170.SH 按[拆分公告](https://www.kysec.cn/html/2026/dongtai_0701/5475.html)及[拆分记录](https://fundf10.eastmoney.com/fhsp_588170.html)核对 2026-07-03 登记、07-06 一拆三。至 12-18 上市起 415 根，除权日起六个确认日八个标记，当日仅末笔 S2 待确认。603533.SH 自 2017-09-21 起 2240 根，2017-10-30 和 31 全天停牌，八次现金分红，成交量不换算。

- `K线` 中 t 是日期或分钟结束时刻，known 是首次可用日期或时刻，o/h/l/c 为开高低收，v 为股或份，a 为元。JSON 缺值为 null，传入原生 RawBar 用 NaN 标未知，真实零保留。柱图使用实际成交量。DIF 为收盘 EMA12 减 EMA26，DEA 为 DIF 的 EMA9，MACD 柱为两者差值的两倍。首根收盘作初值，窗口短时指标尚未稳定。`量价` 提供本根成交额除以量、相对前五根均量倍数。复权行情的成交均价仍按原始交易量额计算。

### 只读本地文件

日线使用 `qmt.sources history` 导出 JSON。可附加一个独立的五分钟 JSON，文件头提供 `symbol`、`source`、`endpoint`、`adjustment`、带时区的 `fetched_at`、`frequency: "5min"`、`time_label: "end"`、`volume_unit`（shares 或 lots）、`amount_unit`（CNY 或 thousand_CNY）。`bars` 每行带相同 symbol、上海时间 trade_time（YYYY-MM-DD HH:MM:SS）、open、high、low、close、volume、amount。按升序排列，未完成行用布尔值 `complete: false`。两份文件代码和复权必须相同。日线 OHLCV 省略 amount 也能分析。不可向文件内写入服务凭据。

### 可选历史兼容接口

默认 JSON 和 HTML 都只查日线。显式 `--multi --minutes none` 可在 JSON 增补周月结构，`--multi` 在 Tushare 代码查询时还请求分钟；`--minutes tushare`、经同意的 `--minutes sina` 或 `--minute-file five.json` 也启用扩展。权限不足说明缺口，不从日线推分钟。扩展不参与建议，HTML 保持纯日线。详见[各源单位](data-sources.md#缠论图的量额单位)。

## 重建项目环境

当前 Windows x64 工作区已部署。新工作区使用 CPython 3.14 x64 和 [固定版本清单](../../../requirements-chanlun.txt)。只在项目根目录创建环境，已有环境可直接从第二行恢复。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-chanlun.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
```

## 选型记录

2026-12-19 核对仓库默认分支及 PyPI 元数据。前两套 Skill 都带脚本，单独复制提示词无法得到计算结果。项目没复制这两套代码。

| 项目 | 取舍 |
| --- | --- |
| [nsz8126/chanlun-skill](https://github.com/nsz8126/chanlun-skill/tree/07ed06d378fcf790fc5a18481472691c5c554b4f) | 10 月 9 日更新，有 CSV 样本、测试目录和 Rust 计算适配。根目录未见明确授权。[chanlun 2606.73](https://pypi.org/project/chanlun/2606.73/) 分类写 MIT，Windows x64 只有 CPython 3.12 包，还依赖 [backtrader 1.9.78.123](https://pypi.org/project/backtrader/1.9.78.123/)（GPLv3+）。未接入。 |
| [zhangsensen/chanlun-trend-mechanism-skills](https://github.com/zhangsensen/chanlun-trend-mechanism-skills/tree/d4a71dbfcf320db81694c05f583c776aa3ef8ec0) | 0.1.0，5 月 15 日单次提交，MIT，有 pytest，Python 3.11+。pandas 和 pyarrow 有 Windows 包。侧重 parquet、结构线位和 MACD，与项目 JSON 和信号时序要求有差距。两套上游测试均未执行，无法确认末端是否重绘。 |
| [CZSC](https://github.com/waditu/czsc/tree/643b52e960e46b06613311dd2ff9dcc2fc41e53e) | 12 月 18 日仍在更新，有独立测试目录。选用 [1.0.3](https://pypi.org/project/czsc/1.0.3/) 的公开接口，Apache-2.0，Windows x64 提供 cp310-abi3 包。项目只用这一套缠论引擎。 |

本机 Python 3.14 解析的依赖包括 [wbt 0.9.3](https://pypi.org/project/wbt/0.9.3/)（MIT）、pandas 和 statsmodels（BSD-3-Clause）、pyarrow（Apache-2.0）、polars-runtime-32（MIT）、certifi（MPL-2.0）、tqdm（MPL-2.0 AND MIT）。NumPy 标有多种许可，SciPy 等二进制包还含第三方声明。以上按发行包元数据核对，未审计全部 Rust 和原生库。本库不打包依赖，若要再分发需另查对应版本和通知义务。
