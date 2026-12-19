# NKG 价值投资日课

问「截至 2025-12-31，按缠论看 588170.SH 日线中枢、背驰线索和一二三类买卖点」时，走[日线复核](skills/market-session-research/references/chanlun.md)。项目 CZSC 1.0.3 仅用已收盘日线形成条件预案，支持代码查询和离线文件。无需激活环境，在项目根目录执行下列命令。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m qmt.chanlun --symbol 588170.SH --as-of 2025-12-31
```

想看图可以问「截至 2026-12-18 收盘，用上市以来日线计算，先显示半年，画 588170.SH 日线缠论图，列出当天确认、末笔待确认和历史信号，按提供的成本分别说明补仓、止盈和原仓风险条件。」[本地图表与数据口径](skills/market-session-research/references/chanlun.md#生成本地交互图)列出命令和条件价来源。

新工作区按[缠论环境重建步骤](skills/market-session-research/references/chanlun.md#重建项目环境)安装 [Windows 依赖](requirements-chanlun.txt)。其他研究入口可继续使用原 Python。

直接问「这条新闻和这家公司有关系吗？」会先核对消息、业务往来和利润来源。追问「那买什么？」只比较这个主题里最相关的几家，说明为什么选它们，或者为什么先留现金。问「这只股票现在贵吗？」才深入算企业价值，反推现价要求的利润。普通问题直接在对话里回答，不读账户，不自动生成报告。

问分红时用[红利研究](skills/dividend-stock-research/SKILL.md)，股息门槛与企业估值分开。问 [ETF](skills/market-session-research/references/data-sources.md#etf) 时看指数、重叠、费用、跟踪和折溢价。要保留结果可以直接说「保存为 Markdown」或「生成网页」，不会顺带启动日课。

要同时复核两盘，明确说「用 `$market-session-research` 做今天的价值投资日课」。首次没有模拟资金预算时只做研究，不把真实持仓或账户余额当作模拟本金。

Agent 读公告、判断企业价值、找反证。Python 负责批量取数和初筛、估值算术、模拟撮合与记账、跨天归档。实盘或综合日课每天最多保留一句可证伪的判断，列到期时间；下次凭新证据回顾，不因午盘价格改变而改写晨间原句。

## 按盘分析

| 你说 | Agent 先读取 | 本次操作边界 |
| --- | --- | --- |
| **分析一下模拟盘今日操作** | `python -X utf8 -m qmt.accounts paper`：独立模拟账户 | 用模拟现金、模拟持仓和选定策略研究；先复核已有意图和成交，再判断是否新增。列模拟净值、收益及费用，不读实盘持仓。 |
| **分析一下实盘今日操作** | `python -X utf8 -m qmt.accounts real`：最近确认的本地快照 | 只复核截图里的真实持仓和自选，说明依据、风险与行动条件。不下单，不运行模拟策略，不把建议当成交。 |

两个入口只读，中文参数 `模拟盘` / `实盘` 也可用。普通“做今天的价值投资日课”仍可分别报告两盘；不合并资金、持仓或收益。新策略默认只试在模拟盘。只有用户给出新的真实快照或确认成交，才更新本地实盘记录。

**默认用[巴菲特方法](skills/buffett/SKILL.md)判断个股。** 说「分析一下模拟盘今日操作」即可；不需要每次指定策略。说「用李大霄视角看今天的 A 股」则只做[市场环境分析](skills/li-daxiao/SKILL.md)，不生成个股订单。若明确指定盘，可用 `python -m qmt.accounts paper --strategy li-daxiao` 或 `real --strategy li-daxiao` 读取相应上下文。策略选项只影响本次，不改账本或默认值。

## 一次配置

- Python 3.10+。在项目根目录运行。将 `.env.example` 复制为 `.env`（已有则**不要覆盖**），只在 `.env` 填 `TUSHARE_TOKEN=你的密钥`；也可使用同名环境变量。Tushare 官方地址不用另配。不要发密钥给 Agent。
- **联网核验用 Codex 自带的搜索**，不用另配搜索密钥。直接查公司、交易所或监管机构的披露原文，复算关键数字，查不到就记缺口。
- **富途**是可选行情源：本机启动已登录且有相应行情权限的 OpenD，Python 环境安装官方 `futu-api`。默认 `127.0.0.1:11111`；配置与接口限制见[取数指引](skills/market-session-research/references/data-sources.md)。只接行情，不接交易、持仓或解锁接口。Fuyao 是另一可选来源，不是富途。
- 以仓库内的[研究入口](skills/market-session-research/SKILL.md)为准。在项目根目录运行命令。需要在宿主中安装时，用目录链接指向仓库 `skills/` 下各技能，不维护第二份副本。只链接自己信任的仓库，更新后重新加载技能。日课支持手动或由宿主定时触发，本库不自行创建定时任务。

Windows 上，在仓库根目录用 PowerShell 连接到 OMP 的个人技能目录。先把同名旧副本备份到技能目录之外；下例遇到已有目录会停下，不会覆盖。

```powershell
$dest = Join-Path $HOME '.omp/agent/skills'
New-Item -ItemType Directory -Force -Path $dest | Out-Null
foreach ($skill in Get-ChildItem ./skills -Directory) {
    if (!(Test-Path (Join-Path $skill.FullName 'SKILL.md'))) { continue }
    $link = Join-Path $dest $skill.Name
    if (Test-Path $link) { throw "目录已存在：$link" }
    New-Item -ItemType Junction -Path $link -Target $skill.FullName | Out-Null
}
```

## 日课做什么

| 环节 | 可检查的产物 |
| --- | --- |
| 候选发现 | 用多年财务表现选择需要深研的企业；不再按最低 PE 或最高股息率分配名额。初筛不判断护城河、更不等于通过买入。 |
| 个股判断 | 先看是否懂这门生意、竞争优势是否持久、管理层是否可信，再估正常化所有者收益与安全边际。证据不足就等待。股息仍作为资本配置和实际收益的一部分，不再单独决定买价。 |
| 每天一句话 | 原句、事前依据与预期、证伪条件、到期时间。事后追加实际结果、证据与判断；按日期查询，不覆盖原话。 |
| 真实持股 | [快照格式](skills/watchlist-review/references/snapshot-format.md)区分持有/关注、账户与币种。[持仓复核](skills/watchlist-review/SKILL.md)输出私有网页报告，绑定快照并按标的追踪历次建议。只有用户确认才改真实数量。 |
| 模拟与收益 | 独立账户保留 buy/sell/hold/pass 决策；用之后第一个有量交易日的未复权开盘按条件撮合。按 FIFO 算已实现/未实现损益、费用、模拟滑点与已录净股息。按日期和决策 ID 复盘，不把建议当成交。 |

[Agent 操作手册：命令、数据格式、执行顺序与收益口径](skills/market-session-research/references/value-workflow.md) · [研究报告规范](skills/market-session-research/references/report-format.md) · [参考来源与方法取舍](UPSTREAM.md)

## 私有数据边界

`data/watchlist/` 保存真实快照和研究日志，`data/paper/` 只存模拟账本，`data/agent-research/` 存有时间戳的研究包；全部被 Git 忽略。模拟不会改真实快照，也不自动读取旧实验账本。研究可以只给等待，不保证有候选、能成交或有收益。备份私有目录时关闭写入进程；不要把账户、持仓数量或成本送进搜索词或外部研究服务。

## 离线验证

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
Push-Location skills/dividend-stock-research
try { python -X utf8 -m unittest discover -s tests -v } finally { Pop-Location }
```

测试覆盖数据边界、研究归档和模拟账务，不代表行情授权、成交可实现性或历史收益已验证。
