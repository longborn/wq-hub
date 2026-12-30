# WQ Hub

用于 WorldQuant BRAIN 研究的本地工作台，提供 Alpha 筛选、相关性分析、任务调度、推荐和人工提交回执。服务默认绑定 127.0.0.1:8765。

## 安装与启动

本仓库包含 Hub 应用。运行还需要自行提供兼容的研究项目：根目录应包含 tools/workflow.py、tools/lib、tools/config 及 tracking/state。认证、研究策略和数据保存在本机。配置示例（PowerShell，Python 3.11+ 和 Node.js 22+）：

~~~powershell
$env:WQ_SOURCE = (Resolve-Path ../research).Path
$env:WQ_ACCOUNT = 'YOUR_ACCOUNT_ID'
python -m pip install -r requirements.txt
npm ci
npm run build
python -X utf8 serve.py
~~~

请先安装研究项目所需的依赖并配置个人账户。打开 [工作台](http://127.0.0.1:8765)。Windows 也可在配置好环境变量后运行 WQ Hub.cmd。测试使用临时数据库：通过 python -X utf8 -m unittest -q 运行。

## 本机配置

- WQ_DATA：默认使用项目下的 data 目录。WQ_BA_DB：可选字段目录数据库。
- 可选的 data/campaign-rules.json 可按家族或 ID 设置本地聚类和排除规则，修改后重启生效。示例：{"families":{"demo":{"group":"example"}},"ids":{"DEMO_B":{"exclude":"local_rule"}}}。
- 可选描述服务读取 data/description-ai.json 的 url、model 与环境变量 WQ_DESCRIPTION_KEY。算子补充目录可放在 data/official_operators.json。
- 仅上传应用源码。运行数据、访问密钥、研究批次与备份应保留在本机。

## 今日推荐

Hub 运行期间每天北京时间 22:00 核对候选池和篮子中的 BRAIN 提交状态，移出已提交项，再只读刷新提交池、当天提交、Genius 和覆盖，复用已有额度（≈ 表示规划估算，不能授权提交），错过后当日启动补算；离线模式不触发。工作台摘要或侧栏「今日推荐」可查看、手动刷新、跳过及恢复。跳过和额度按平台日计算。提交预览复用本地记录，额度仅供规划参考。入篮只更改本地列表，不自动提交。

常规与 SA 分配各自额度，给已有篮子预留位置，非自有 SA 另扣季度额度。常规根据组合绩效、季度进度及覆盖缺口调整权重；倍率项取 Alpha 中心的总倍率（金字塔和主题加成只计一次），不看点亮状态或剩余缺口。1× 至 3× 线性加分，3× 封顶，倍率待核不加分。纯 PPA 默认最后，月余额需本人核对。各池前 50 条参与组合搜索；没有可比 PnL 或绝对互相关 ≥0.70 的候选不同时推荐。评分和 40 分主推荐参考线均不改变人工审核资格。

## 日常操作

1. 工作台显示本机统计和平台快照。顶栏刷新本地索引，设置 → 同步平台资产 只读更新 ACTIVE 池、个人赛事和公告；可选 15–120 分钟周期同步。页面可见时后台约每 10 秒读取当日提交和模拟，闲置降频，异常退避。账户与额度 → 刷新用量 不发起 /check。日限额复用最近终验上限，季度本地统计不代表官方余额。Alpha 中心可对 RA 单独或批量“只查 PC”（/correlations/prod）；常规终验复用有效证据，补资料后选择重验。提交池变化后可手动复核；仅缺有效额度时由提交预览单条补查。首次平台同步前先核实账户。点击“公告与赛事”查看详情。平台日按原项目口径显示。
2. Alpha 中心 → 全库筛选 / 候选池 / 粗筛 / 待终验。对全部回测按路线重筛，候选文件补充原始评级、状态和核验记录。粗筛要求 FULL、对应路线数值和原生测试达标，且尚待首次相关性查询（RA、SA 查 PC，PPA 查 PPC）。RA 按 ATOM 的 2Y 或普通 RA 的阶梯测试核验，另查 maxTrade、Margin 和回撤。晋级代表按路线、地区、Delay、中性化和研究机制分组（USA 主题沿用历史审查分组和风险排除，SA 按组件集合或 Selection），优先 Sharpe，再看 Fitness。Hub 只读补取代表的年度记录和 PnL。RA 核验十年逐年持仓、真实日收益和近两年表现，PPA 使用项目年度画像，SA 使用有效交易日、跨度和早期持仓。按同地区固定账本差分日收益比较已选代表与未提交篮子，至少 252 个共同区间、缺失率 ≤5%，绝对相关性须低于 0.7（涉及 PPA 时低于 0.5）。缺证或相关性无法判定的代表计入待核。已提交、停放和淘汰分别归档。PC ≥ 0.7 自动进入废弃区并保留回执，PC < 0.7 且筛选通过的记录加入提交候选。RA 按项目 S/A/B 规则结合 PC、VF 和绩效更新评级。候选中的待终验记录可单独筛选。本账户同一路线的候选官方终验曾经通过，候选池即保留可提交状态和通过时间，跨时间和提交池变化复用。最近终验失败时仍展示通过记录，在人工提交时提示核对。输入表达式或 ID，点击行查看来源和历史证据。选中行批量核查、获取 PnL、加入篮子或比较；导出默认当前页或勾选项。自动查 PC 默认开启，可在设置暂停。空闲时按 Sharpe、Fitness 依次查询粗筛代表，RA 查 ProdCorr，SA 分别读取 /correlations/prod 和 /correlations/self，描述在提交时核对，PPA 通过 /correlations/power-pool 独立查 PPC，描述仅在提交前核对。人工任务优先，限流后自动等待。每日 S/A 自动复核另设预算，默认 0。平台返回有延迟，检查队列后重开详情查看。
3. 本地筛查通过且 PC < 0.7 即标为可提交，PPA 使用对应的 PPC 门槛。额度、历史终验、项目质量、稳健性及评级供人工参考。提交篮子按顺序复核并选择“准备提交”，在网页预览中核对账户、Alpha、额度和提醒，再点“确认提交”正式提交这一条。取消或关闭预览不会提交，超过 2 分钟需重新准备。已提交的 PPA 详情支持增删 PowerPoolSelected，标签变更仍需 Windows 本机确认。可随时改用官方页面手工处理。回执不明时到设置 → 人工操作记录 → 只读核对，先核实平台实际状态。实际提交以平台回执为准。
4. 研究任务 → 新建 → 认领 → 更新进度 → 交接。交接需要十项信息并由负责人确认执行器停止、锁释放。现有项目任务为只读镜像，续接创建独立 Hub 任务。接手后仍需按来源项目检查权限、runner 与未知请求。

## 提交资料

PPA 在 BRAIN 填写至少 100 字符的策略说明，按 Idea、Rationale for data used、Rationale for operators used 解释信号、字段及算子。SA 填名称和两段各至少 100 字符的描述：Selection 说明组件池与筛选依据，Combo 说明权重及组合逻辑。单条或整篮确认提交后，Hub 复用匹配的合格草稿或自动生成缺项，写入 BRAIN 并回读一致后发送正式提交。生成、写入或回读异常时停止并在任务队列说明原因。

## 数据接入

首次接入由 WQ_SOURCE 指定的目录。设置中增加属于同一账户的可信项目根目录；读 tracking/state/candidates.json、tasks、runs 结果、粗筛与账本指向的 runs 内 JSON。其他工具可在已登记根目录的 inbox 放入 UTF-8 JSON 列表或 CSV。字段：alpha_id、route、expression、settings、metrics；CSV 结构字段为 JSON 字符串。相同 ID 保留多来源。扫描每轮结束约五分钟后再执行，扫描进度是本轮文件数。候选旧材料和历史未分类结果以原始证据为准。

## 连接本机 Agent

服务运行时在支持 MCP 的客户端登记 stdio（示例配置）：

~~~json
{"mcpServers":{"wq-hub":{"command":"python","args":["-X","utf8","/path/to/wq-hub/bridge.py"]}}}
~~~

提供 alpha_search、alpha_read、simulation_lookup、account_summary、result_report、check_enqueue、tasks_list、task_read、task_create、task_update。桥接端从本机 data/agent.key 读取密钥，勿共享该目录。只为可信本机 Agent 配置。接口为首版 /api/*；服务路由见 hub.py 和 actions.py，桥接参数见 bridge.py。研究任务的 actor 是自报的会话标识。

## 维护与边界

- 服务入口 serve.py；运行日志位于 logs 目录。
- SQLite 在 data 下，原始结果压缩到 data/objects；个人标记、队列、交接和证据均在本地。每天创建一次 SQLite 一致性快照，也可从设置手动触发。备份目录 data/backups；数据迁移应同时保留 objects。增量备份将数据库按块去重，原始文件按内容保存。请一起保存 manifests（*.manifest）与 chunks。使用 python snapshots.py <清单绝对路径> <全新恢复目录> 隔离恢复；核对校验结果后再切换数据目录。
- 单元测试：python -m unittest -v（隔离数据库）；页面检查：服务运行时 python smoke.py 和 python check_ui.py（本机 Chromium）。工作台截图存入 data/dashboard.png。
- 设置 → 平台历史补全可按时间断点继续/暂停；未开启时只读本地历史。覆盖采用季度 ACTIVE 池、字段目录与项目门槛；推断项和缺少的数据单列。组合比较只计算有效日收益对，点击补取会按最多 50 条一批排队。Own SA 和 Not Own SA 均可研究和人工提交。真实平台写入仅在本人明确确认后执行，测试使用隔离模拟回执。


### 任务队列
任务队列按北京时间零点换日。挖掘、PC 核查、筛选、终验和数据补全只展示当天更新的记录，跨天仍在执行的任务和 Hub 正在排队或重试的查询继续显示。首页查询列表与自动 PC 完成、待核计数沿用同一口径。Alpha 的历史回执与筛选结果独立保存。工作台摘要每 10 秒更新，队列页每 5 秒读取本地状态。挖掘按来源批次计，15 分钟未更新的运行记录转为待确认（不修改源库）；PC、终验和资料查询按实际请求区分，支持按 Alpha ID、区域和批次过滤。筛选跟踪 Hub 推荐计算（最近 20 次，重启清空）及当前来源 workflow.py 的 screen、diversify 等进程。短于刷新间隔的外部进程可能不会显示。仅查看队列不会发起平台查询。

### Hub 自动验收任务

在研究任务 → 新建任务中选择「达标候选」「点亮金字塔」或「Genius 新增覆盖」。自动验收使用结构化条件；研究方向用来告知 Agent 挖掘方法。示例：当季 EUR/D1/ANALYST 已有 1 条有效提交，设目标 4 条 A 及以上、PC 小于 0.7 的 RA，预算 2500 条，留出备选。门槛以创建时保存的规则为准。

Agent 接入流程：

1. 通过 tasks_list、task_read 读取任务，task_update(action="claim") 认领，使用 task_requirements 核对条件。认领身份与上报身份保持一致。
2. 本机 workflow.py 的 REGULAR 批次文件使用带 simulations 的对象，在顶层填写任务详情「Agent 批次绑定」中的 hub_task_id、hub_actor。SA 计划将这两项填入每个 requests[].metadata。使用新批次、独立任务范围，runner 在派发时读取绑定，自动申请额度并上报完整结果。使用本地 data/agent.key，可通过 WQ_HUB_KEY_FILE 指向同一 Hub 的密钥文件。
3. 其他执行器通过 task_next_batch(task_id, actor, batch, n) 逐批申请。每批使用唯一编号（3–80 个英文字母、数字、下划线或连字符），仅 allowed=true 时派发本批。许可一次生效，按申请的回测条数预留预算，重复申请会拒绝。result_report 的 session 填认领人，batch 填同一编号。已获许可的最后一批允许回传，即使预算已满。请求异常时暂停派发，核查原回执，避免重复回测。
4. 限时 RA：接手读取 task_progress.feedback。每 200 条新增结果复盘，缓冲 200 条后暂停新增派单，继续接收在途回执。负责人用 task_update 的 progress 动作提交 body.mining_review，字段 reported（已读反馈的整数样本数）、family（实际家族）、evidence（实测依据）、change（方向调整）、next（下一轮验证）。重新读取 stop 后续跑。家族建议只用于选择研究方向。任务按不同表达式与设置、历史、PC 和终验逐条计数；今日推荐才进行同族择优和互相关检查。
5. task_progress / task_validate 返回 stop、state、met、shortfall、remaining 和 reasons。stop=true 时停止新增回测；对在途批次继续收取结果。task_candidates 按 ID 给出原因，pyramid_status 查询当季点亮进度。Hub 每 15 秒巡检，批次许可、回传和手动刷新时即时核验。预算用完后仍接收已登记回执与官方终验。
6. 限时 RA 达标后完成，到期不足按缺口收尾。其他托管任务达标后进入「待人工提交」，由本人逐条审核。任务验收使用本任务关联的未提交 Alpha。本地粗筛通过且对应路线相关性达标后按任务条件验收，官方终验可由本人按需发起。相同表达式与设置合并计数。覆盖按有效当季清单做集合差。金字塔任务以当季有效点亮状态完成；其他任务以已验收候选中同步到的有效提交数达到目标完成。任务保留停挖状态，即使后续证据需要重新核验。普通任务继续手动完成。
