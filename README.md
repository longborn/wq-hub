# WQ Hub

## RA 任务评分

研究源的 tools/config/project_policy.json 中设置 project_gates.RA.task_score_min 为 65，execution.signal_hygiene.ra_operator_penalty 的 5 至 8 项依次设为 3、13、20、30，更新后重启服务。评分使用样本内 Sharpe、Fitness、PC、稳定性、风险、主题与金字塔，满分依次为 25、25、20、15、10、5，再减一次算子扣分。至少需要三个各有 180 条记录的样本内年份，证据待补时显示待核。家族双达标是初筛统计，总分过线后还要核验任务要求及独立性。已完成任务分列历史验收数、现行总分过线数与当前达标数。MCP 的 alpha_search 支持按 ra_band=pass、below 或 pending 筛选，sort=raScore 按总分排序。

## Genius 算子计数

常规 Alpha 按单条表达式的不同算子计数，归并符号别名，排除 ts_backfill、group_backfill。Alpha 中心、筛选、研究推荐、任务反馈与验收共用研究源的规则。默认 5/6/7/8 种分别扣 3/13/20/30 分，超过 8 种拦截。RA（含 ATOM）任务按未舍入分数 ≥65 且通过原验收条件计数。低分保留在候选池，可按 RA 总分筛选、排序和人工审核。家族折算命中按每次双达标贡献 (100 − 扣分) / 100 计算。PPA 另核平台调用次数，SUPER 保留独立限制。

升级前同步兼容的研究源（tools/lib/simulation_guard.py 提供 genius_ops、operator_penalty；project_policy.json 配置 ra_operator_penalty），再构建前端并重启服务。首次同步重算历史计数，迁移期间列表按表达式只读计算，平台原始回执保留。


提交预览：RA 和两类 SA 的历史平台通过记录在本地指标达标后，与新筛选记录共用 30 天 PC 和当前池本地 SC（均须低于 0.7）。提交池变化后，下次打开提交预览时自动复算 SC，继续复用有效 PC；历史终验时间仅供参考。仍由本人确认提交。沿用现有依赖和配置，运行 `python -m unittest -q` 后重启 Hub，无需迁移。

## 本地使用统计与精简界面

打开「系统设置 → 本地使用统计」，查看近 1、7 或 30 天的主页面、分栏、弹窗访问和按钮使用情况。可搜索名称或所属页面，筛选「出现未点」「未出现」。同一列表按功能合并；出现按进入视口的可用控件估算。请求结果统计点击直接触发的 HTTP 响应，后台业务结果仍以任务与回执为准。时间按北京时间展示。

启动时自动创建本机 SQLite 表 ui_usage，保存时间、控件与页面编号、指标和次数。统计从升级后刷新网页开始，界面按当前构建清单汇总。开发时使用 npm run build（含 frontend/usage.config.ts），构建过程把固定控件清单写入 dist/usage.json。动态列表使用固定功能名，新增固定分组按钮可用 data-variant 并在构建配置注册枚举。沿用现有依赖，构建后重启服务并刷新页面。

Alpha 保留单条收藏和项目评级，收起手动归类，移除个人评级、状态、备注编辑及批量收藏入口。原有数据继续保存在本地。任务批量认领、完成、恢复镜像和历史续传见「更多操作」。自动查询、复核预算与存储维护见「高级设置」。

季度覆盖：以纽约时间划分季度，零提交时金字塔、字段、算子和数据集从零开始。金字塔矩阵支持回看前四个季度及自定义日期。北京时间每日 22:00 随推荐同步，或点击「刷新金字塔和覆盖库存」同步当前有效提交和 Genius 数据。Alpha 中心与验收使用当季数据。依赖和配置沿用原设置，运行 `python -m unittest -q` 和 `npm run build` 后重启 Hub，库存自动重建。

## RA 并发调度

「研究任务 → RA 并发调度」列出已认领、进行中的本地 RA 任务。选择保底批数或“仅借用”即授权自动执行该任务已绑定的合规队列。设置保存到 Hub 数据库，负责人变化后请重新核对。保底总和至多为 execution.max_inflight_batches 与 8 的较小值。空闲份额优先补足保底，再按已借数量轮转。仅借用为保底 0，退出调度停止新派发；在途批次继续收尾。每 5 秒刷新状态，改配在下一轮调度生效。复盘、截止时间、账户额度及限流继续生效。

升级：在研究执行器空闲时运行 `python scripts/install_ra_scheduler.py "$env:WQ_SOURCE"`，向兼容的 tools/lib/runner.py 添加可选选批与分目录回执接口（原件备份为 runner.py.pre_hub，布局不匹配时停止安装）。沿用现有依赖，运行 `python -m unittest -q` 和 `npm run build` 后重启 Hub。无需迁移数据。

研究端按任务准备独立 JSON 批次，顶层填写 route（RA）、hub_task_id、hub_actor 和 simulations。在 Hub 根目录执行 `python -m backend.tasks.ra_enqueue batch1.json batch2.json`，由共享执行器消费队列，回执写入各任务的 runs/<任务编号>/results_resume。手动 workflow run 和外部执行器使用各自的执行流程；加入调度后统一走入队命令，避免单独启动的 REGULAR 执行器占用共享锁。


Hub 将 RA 和两类 SA 的 ProdCorr 缓存复用期设为 30 天。SA 独立查询命中缓存时仅补查 SC，研究评分复用 PC，RA 和两类 SA 经本地指标筛选、当前池 SC 和有效 PC 达标后即可人工确认，历史 /check 仅供参考，平台提交结果以真实回执为准。篮子分别列出缓存时间、待补资料和提交阻断。更新后运行 npm run build 并重启服务。官方终验返回明确 PC 时同步更新缓存，提交池变化仍按原规则复核终验。RA 和两类 SA 的 PC ≥ 0.7 进入废弃区，后续较低读数保留原超限裁决。PPA 沿用 PPC 规则。

提交回读为 ACTIVE 且有提交时间后，Hub 用本机近四年日 PnL 比较该条与篮子内同地区 RA、Own SA 和 Not Own SA。至少 30 个共同区间、互相关 ≥ 0.7 时，冲突项移至废弃区，批次自动跳过；数据不足时保留。可在废弃区查看关联项和系数。沿用现有依赖和数据库，重启 Hub 生效。


在「Alpha 中心 → 候选池」点击「一键重验全部候选」，直接覆盖所有分组和分页，忽略搜索与筛选条件，同步移除篮子中的超限项。候选详情显示本地 SC 估算和覆盖情况，进度见任务队列。沿用现有依赖和配置，更新后运行 `npm run build` 并重启 Hub。

提交篮子点「一键全部重验」或「重验所选」。RA 和两类 SA 先用本机缓存的近四年日 PnL，对比同地区 ACTIVE 已提交池（至少 30 个共同区间），显示相关系数最大值、关联项、日期及覆盖数。本地 SC ≥ 0.7 时，篮子和候选池重验直接移入废弃区并停止终验和 PC 排队。候选池和篮子重验、后台 PC 查询会自动补取目标及同地区 ACTIVE 池缺少的 PnL，按 Alpha 合并重复任务。补齐后自动重算，全部可比且最高本地 SC < 0.7 才按需查询 PC；同地区为空时只检查目标数据。补取失败或样本不足时暂停，查看任务队列并在数据可用后重验。PPA 仍按 PPC 流程处理。RA 在终验通过相关检查后按需补查 ProdCorr，复用有效缓存；SA 在官方终验中读取 SC 和 PC，PPA 沿用 PPC。估算只供排查，平台结论以最终 /check 为准。操作只读，进度见任务队列。沿用当前配置和依赖，更新后运行 `npm run build` 并重启服务。

RA 和两类 SA 提交时，若平台明确拒绝且自相关 SC ≥ 0.7，Hub 会自动从候选池和提交篮子移除该条。打开「废弃区」的 Alpha 详情可查看回执时间、实际值和平台返回的关联 Alpha。PC 单独保留。更新后重启服务并刷新页面即可，无需新增依赖或配置。

任务队列：在状态筛选旁选择排序，默认按状态，也可按时间（最早或最新）、请求次数、类型、批次名或 Alpha ID 排序。时间以列表显示的下次查询或记录时间为准，缺失值排在末尾。排序应用于全部筛选结果，浏览器保存选择，仅改变显示顺序。沿用现有依赖，更新后运行 `npm run build` 并刷新页面。

面向 WorldQuant BRAIN 研究者的本地工作台。把回测结果、Alpha 筛选、相关性分析、研究任务和提交回执放在同一个界面里，方便追踪一条信号从回测到平台接收的全过程。

**技术栈**：Python · FastAPI · SQLite · React · TypeScript · Vite

[运行条件](#运行条件) · [快速开始](#快速开始) · [使用流程](#使用流程) · [接入本机-agent](#接入本机-agent) · [常见问题](#常见问题)

> **安装前请确认**：这个仓库提供 Hub 应用层。运行后端还需要一份兼容的研究项目，提供 `tools/lib`、研究规则、平台认证和回测执行器。克隆本仓库即可构建前端；启动完整工作台前，请先准备好下方列出的外部依赖。

## 能用它做什么

| 页面 | 主要用途 |
| --- | --- |
| 今日工作台 | 查看账户额度、待办事项、队列进度和推荐摘要 |
| 金字塔与运营 | 按地区、Delay 和数据类别查看金字塔缺口，跟踪 Genius 指标与覆盖情况 |
| Alpha 中心 | 筛选 RA、PPA 和两类 SA，查看原始指标、年度表现、检查证据和淘汰原因 |
| 研究任务 | 创建任务、认领、回传结果、复盘和交接，按预设条件自动验收 |
| 任务队列 | 查看挖掘、PC 核查、筛选、官方终验、数据补全及提交回执 |
| 今日推荐 | 根据候选质量、覆盖增量、相关性和可用额度生成主推荐与备选 |
| 提交篮子 | 核对目标、资料和风险提示，预览并确认提交 |
| 已提交 | 查询平台资产、提交记录和 Power Pool 标签 |

## 运行条件

推荐使用 Windows、Python 3.11 至 3.13、Node.js 22 和 npm。以下命令使用 PowerShell。

研究项目与 Hub 可以放在同一个父目录下。下图展示的是目录关系，`research` 可换成自己的目录名。

~~~text
workspace/
├── wq-hub/                   # 本仓库
│   ├── serve.py
│   ├── bridge.py
│   └── package.json
└── research/                 # 自行提供的兼容研究项目
    ├── tools/
    │   ├── workflow.py       # 回测与研究流程
    │   ├── lib/              # common、api、gates、runner、coverage 等模块
    │   └── config/           # 研究策略与规则
    ├── tracking/state/       # 本地研究状态和任务队列
    └── runs/                 # 回测批次与结果
~~~

Hub 直接导入研究项目的 Python 模块。可从 [storehub.py](backend/storage/storehub.py)、[verification.py](backend/platform/verification.py) 和 [screening.py](backend/research/screening.py) 查看所需接口。请先按研究项目自己的说明安装依赖并配置 BRAIN 登录方式。

## 快速开始

### 1. 克隆并安装

在上述 `workspace` 目录中执行：

~~~powershell
git clone https://github.com/OWNER/wq-hub.git  # 将 OWNER 替换为仓库所有者
cd wq-hub
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
npm ci
npm run build
~~~

研究项目的依赖也需要安装在这个 Python 环境中。`npm run build` 生成 `dist/`，由 FastAPI 直接提供页面。

### 2. 配置账户和研究目录

~~~powershell
$env:WQ_SOURCE = (Resolve-Path ..\research).Path
$env:WQ_ACCOUNT = 'YOUR_ACCOUNT_ID'
python -X utf8 -c "from backend.api import actions; print('Hub imports OK')"
~~~

将 `YOUR_ACCOUNT_ID` 换成与研究项目登录账户一致的 BRAIN 用户 ID。它用于选择本地数据库和核对账户身份。以上环境变量只在当前终端及其子进程中有效。

### 3. 启动服务

~~~powershell
python -X utf8 serve.py
~~~

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**。首次启动后，在系统设置中核对研究目录，刷新本地索引，再同步平台资产。

前台运行时按 `Ctrl+C` 停止。Windows 用户也可以在配置好环境的终端中运行 `.\start.ps1`，后台启动并打开页面。使用 `WQ Hub.cmd` 双击启动时，请确保该进程也能读取环境变量并找到已安装依赖的 Python。

## 使用流程

### 从回测结果到推荐

1. **导入结果**：Hub 扫描已登记来源的回测结果和研究记录。其他工具可把 UTF-8 JSON 列表或 CSV 放入来源项目的 `inbox/`，常用字段为 `alpha_id`、`route`、`expression`、`settings`、`metrics`。CSV 中的结构化字段使用 JSON 字符串。
2. **核对筛选结果**：在 Alpha 中心按路线、地区和评级过滤。查看 Sharpe、Fitness、换手率、回撤、历史表现与原始检查项，定位候选在哪一步被排除。
3. **比较候选**：RA 核查 ProdCorr，PPA 使用官方 PPC 和本地篮子互相关。比较多条候选时，使用共同交易日的 PnL 日差分计算相关性。
4. **查看今日推荐**：服务在线时，默认在北京时间 22:00 刷新每日推荐。候选池、提交池、策略或额度等关键输入发生变化时，重新计算组合。可将候选加入篮子，或仅在当天跳过。

### 研究任务与验收

在「研究任务」新建任务，选择路线、地区、目标数量和验收方式。**任务状态表示是否允许派单，执行器心跳表示是否正在回测。** 两者可以在任务详情和队列中交叉核对。

| 目标 | 验收口径 |
| --- | --- |
| 达标候选 | 按任务保存的指标和数量验收；限时 RA 还要核对官方终验，达到目标或到期后停派 |
| 点亮金字塔 | 候选先按近四年 PnL 做互相关筛选。RA 要求两两绝对相关系数小于 0.70，PPA 小于 0.50；实际点亮以当季有效提交为准 |
| Genius 新增覆盖 | 对照当季库存，按候选使用的字段和算子并集计算增量 |

例如，三条 RA 都通过单条检查，但两两相关系数都超过 0.70。金字塔任务只能把它们计为 **1 条独立候选**。在验收详情中可以查看冲突对象和相关系数。

限时 RA 任务会按回传数量提醒复盘。出现「等待 Agent 复盘」时，负责人应记录本轮依据、研究调整和下一步验证计划，再确认任务是否恢复派单。

### 提交与回执

将候选加入篮子后，先核对账户、目标 Alpha、额度与检查结果，再确认单条或预览中的提交清单。批次按顺序执行，前一条未核实成功时会停止后续发送。

- **PPA**：准备至少 100 字符的描述，说明构思、数据和算子选择理由。
- **SA**：准备名称，以及各至少 100 字符的 Selection 和 Combo 描述。
- **回执**：在「任务队列 → 提交」查看平台接收、拒绝、待确认或未发送的原因。回执不明时，先在人工操作记录中执行只读核对。

本地推荐用于挑选候选，平台接收状态以回执和账户回读为准。

## 接入本机 Agent

[bridge.py](bridge.py) 提供 MCP stdio 服务。先启动 Hub，再把以下示例加入 MCP 客户端配置，替换两处绝对路径：

~~~json
{
  "mcpServers": {
    "wq-hub": {
      "command": "/path/to/wq-hub/.venv/Scripts/python.exe",
      "args": ["-X", "utf8", "/path/to/wq-hub/bridge.py"]
    }
  }
}
~~~

桥接默认连接本机 8765 端口，从仓库下的 `data/agent.key` 读取凭据。自定义数据目录或服务端口时，请同步调整桥接配置。只向可信的本机客户端提供访问权限。

| 操作 | 工具 |
| --- | --- |
| 查询账户、Alpha 和历史回测 | `account_summary`、`alpha_search`、`alpha_read`、`simulation_lookup` |
| 读取任务和验收规则 | `tasks_list`、`task_read`、`task_requirements`、`task_progress` |
| 创建、更新和预留批次 | `task_create`、`task_update`、`task_next_batch` |
| 回传、复核与验收 | `result_report`、`check_enqueue`、`task_validate`、`task_candidates` |

执行器应绑定 `hub_task_id` 和 `hub_actor`，每批先申请预留，收到 `allowed=true` 后再派发。已有平台 Location 的批次优先取回结果；发送状态不明确的批次先核对回执，避免重复回测。

## 配置与数据

| 环境变量 | 用途 |
| --- | --- |
| `WQ_SOURCE` | 必填。兼容研究项目的根目录 |
| `WQ_ACCOUNT` | 必填。BRAIN 账户 ID |
| `WQ_DATA` | 本地数据目录，默认是仓库下的 `data/` |
| `WQ_PORT` | 服务端口，默认 `8765` |
| `WQ_BA_DB` | 可选。BrainAuto 字段目录数据库路径 |
| `WQ_DESCRIPTION_KEY` | 可选。描述生成服务的密钥，服务地址与模型在 `data/description-ai.json` 中配置 |

本地数据目录保存账户数据库、原始结果、备份和桥接密钥。日志位于 `logs/`。请将这些目录、个人研究规则和认证信息留在本机。

可选的 `data/campaign-rules.json` 支持按家族分组、按 Alpha ID 设置排除原因。下面使用虚构样例，修改后重启服务：

~~~json
{
  "families": { "demo": { "group": "example" } },
  "ids": { "DEMO_B": { "exclude": "local_rule" } }
}
~~~

### 备份与恢复

可在设置中触发备份，也可以在配置好环境的终端中执行：

~~~powershell
python -m backend.storage.snapshots
~~~

保存备份时请同时保留清单与数据块。恢复时指定清单文件和一个全新目录，核对结果后再切换 `WQ_DATA`：

~~~powershell
python -m backend.storage.snapshots "路径/备份.manifest" "路径/新恢复目录"
~~~

## 常见问题

| 现象 | 排查方法 |
| --- | --- |
| 启动提示找不到 `lib` 或 `common.py` | 检查 `WQ_SOURCE` 是否指向包含 `tools/` 的上级目录，并确认当前虚拟环境已安装研究项目依赖 |
| 启动时找不到 `dist/` | 在仓库根目录执行 `npm ci` 和 `npm run build` |
| 任务显示 ACTIVE，但回传数没变化 | 查看执行器心跳、排队与在途批次，再核对额度、复盘要求和停派时间。已启用续接的限时 RA 任务可恢复符合条件的已有批次；队列为空时需要生成新计划 |
| PC 长时间等待 | 查看下一次查询时间、限流信息和平台回执。平台计算中可能返回 HTTP 200 和空结果 |
| 推荐为空 | 检查提交池同步时间、候选证据、可用额度和篮子占用，再查看推荐页的阻断原因 |

## 项目结构

~~~text
backend/
├── api/          # FastAPI 路由、启动与后台调度
├── platform/     # 账户同步、平台终验、描述和人工操作
├── research/     # 粗筛、相关性、覆盖、倍率与推荐
├── storage/      # SQLite、字段目录与增量备份
└── tasks/        # 任务验收、复盘、执行器心跳与队列
frontend/src/
├── main.tsx      # React 入口
├── components/   # 共享面板
├── features/     # 任务、推荐和队列，功能样式放在相应目录
└── styles/       # 全局样式
tests/            # 后端隔离测试
scripts/          # 维护、页面检查与发布检查
~~~

### 从平铺目录升级

保留根目录的 `serve.py`、`bridge.py` 和 Windows 启动入口，原有 `data/` 与 `logs/` 路径继续使用。更新后在根目录运行 `npm run build` 并重启服务。外部 Python 脚本应使用包导入，例如 `from backend.storage import storehub`。维护命令也从仓库根目录运行：

| 操作 | 命令 |
| --- | --- |
| 备份 | `python -m backend.storage.snapshots` |
| 补全字段目录 | `python -m scripts.load_catalog` |
| 检查运行中的页面 | `python -m scripts.smoke` 或 `python -m scripts.check_ui`，需 Playwright 和 Chromium |
| 运行隔离测试 | `python -m unittest -q` |
| 检查公开快照 | `python scripts/check_public.py --private-data "<本机数据目录>"` |

### 代码更新与公开发布

每次代码变更都应同步 README。发布时在独立公开目录中审阅变更，并在本地核对 Git 暂存区、私有标识、提交元数据和历史范围；通过检查后同步 GitHub。扫描程序只读取本机文件和 Git 对象。完整流程见 [AGENTS.md](AGENTS.md)。

## 开发与验证

~~~powershell
python -X utf8 -m unittest -q
npm run build
~~~

后端入口为 [serve.py](serve.py)，API 路由见 [hub.py](backend/api/hub.py) 和 [actions.py](backend/api/actions.py)。任务验收位于 [task_acceptance.py](backend/tasks/task_acceptance.py)，执行器监控位于 [mining_watch.py](backend/tasks/mining_watch.py)，推荐逻辑位于 [recommendations.py](backend/research/recommendations.py)。前端从 [main.tsx](frontend/src/main.tsx) 进入。
