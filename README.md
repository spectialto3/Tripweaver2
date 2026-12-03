# 织途 · TripWeaver 2.0

可验证、可修改、可追溯的旅行规划系统。Manager 使用 OpenAI Agents SDK 调用 Research 和 Planning 专家，程序保留独立校验、已达标草案及行程版本。

前端：Vue 3 / TypeScript / Ant Design Vue。后端：Python 3.12 / FastAPI / SQLAlchemy / PostgreSQL / Redis / arq。

## 快速启动

1. 确认 Docker Desktop 已运行。
2. 复制根目录 .env.example 为 .env，填写模型服务、高德、数据库密码与 JWT 密钥。DeepSeek 等兼容服务使用 OPENAI_API_KEY / OPENAI_BASE_URL / AGENT_MODEL 配置。
3. 执行 docker compose up --build -d。
4. 打开 http://localhost:8080 注册或登录后规划旅行。

首次启动会先执行 Alembic 迁移，再启动 API 和 Worker。详细说明见 [运行与迁移文档](docs/refactoring-v2.md)。

默认关闭规划的墙钟时间上限，不再因总任务 180 秒或模型阶段计时结束而停止。以下配置单位为秒，`0` 表示关闭对应时限；需要时可设置为正数，例如 `RUN_TIMEOUT_SECONDS=900`：

```dotenv
RUN_TIMEOUT_SECONDS=0
RESEARCH_TIMEOUT_SECONDS=0
RESEARCH_ASSESSMENT_TIMEOUT_SECONDS=0
PLANNING_FINAL_TIMEOUT_SECONDS=0
```

修改配置后重新创建 API 和 Worker。Compose 已使用 `python -m app.workers.worker` 启动 Worker，配套关闭原 200 秒工作进程时限，并持续续租。token、工具次数和修订轮次预算、用户取消、单次网络请求超时仍生效。已经结束的任务不会自动继续；历史有限任务的截止时间在恢复时保持不变，新提交的规划按新配置执行。

模型累计预算由 `application/budget_policy.py` 统一计算：默认一日基础 180000 token，每增加一天加 60000，每条明确硬约束或显式预算要求加 3000，总量不超过 `MODEL_MAX_TOKEN_BUDGET=1000000`。普通两日为 240000。这些值是保护额度，不是预期消耗或质量承诺。所有 Agent 的实际输入和输出共同计账，推理已包含在输出中，缓存输入仍计 token 数。阶段预算默认是软目标，每增加一天增长 50%，每条明确约束增长 5%；允许借用未使用额度，但必须保留候选评估、初次编排、最终输出和 Manager 收尾所需空间。`MODEL_PHASE_BORROWING=false` 可恢复严格阶段限制。

Manager 最多 16 个模型回合，每次最多输出 12000 token。Planning 每次委派最多 5 回合，可自主比较路线再提交草案。输入、工具和输出 schema 在请求前保守估算；最终交付预留取配置与当前真实输入估算加输出空间的较大值。Manager 收尾另有独立预留；正常请求装不下时只向 Manager 暴露 `finish_trip` 和精简状态，由模型选择实际结果，不再消耗收尾空间重复检查。实际 token 仍以供应商返回的 usage 入库，预估不是账单。

Manager 保持 `high` 思考，工具选择使用 `auto`，由模型自主选择研究、编排、检查或收尾。接口允许返回文本，但程序只接受 `finish_trip` 工具实际返回并验证的 `ManagerOutcome`；普通文本或正文 JSON 不算交付。未调用收尾工具时，使用当前持久状态给出明确反馈，最多纠正两次，继续计入同一预算和 16 轮总上限，不自动重放专家委派。纠正仍失败时记录诊断并沿用既有草案保护。

Research 输出格式或候选契约错误会获得字段级反馈，并在原始任务和已保存候选上纠正，不重新搜索。每次交接最多自动纠正一次，整次任务最多两次。`MODEL_RESEARCH_CORRECTION_BUDGET=8000` 单独限制纠错开销，同时计入上述总额度并预留交付预算。纠正仍失败时优先恢复已保存的候选评估；没有有效评估时返回 `RESEARCH_OUTPUT_INVALID` 和准确的 `retry_allowed` 给 Manager，由它决定是否再次纠正或结束。不会吞掉取消、租约或基础设施错误。

发现阶段的单日软目标为 25000 token，目标余量与可借用空间分别展示。Research 使用专用发现视图，完整保留候选 ID、名称、类别、坐标和已选理由；未选索引通过 `columns` + `rows` 省去重复字段名，原始资料与分页工具继续保留。工具回执对快照中已展示的地点只引用 ID，错误与新地点照常展示。发现阶段只挂 `search_pois`（单条查询也用单元素批次）、候选分页与候选保存；模型提交精简 `DiscoveryDecision`，程序补回原始任务目标并组装标准研究报告。供应商 schema 去掉重复 `title` 注解，字段、类型、必填和领域校验保留。额度拒绝事件记录各部分独立估算，预算切换标记为 STOPPED。

Manager、Research 发现、Planning 探索/最终交付/返工默认使用 `high` 思考。Research 最终评估只整理已存候选，默认使用 `low`；官方正文获取、窄范围字段提取、JSON 纠错和预算收尾也使用 `low`。输出额度分别为 Manager 12000、Research 查询 8000、评估 12000、Planning 探索 32000、最终交付和返工 24000；每项均可独立配置，避免思考占满旧的 1500/5000 输出空间。Planning 的路线比较仍由模型自主决定。上下文快照保留最近一组工具调用所属的原始 reasoning 和成对工具结果，不带上全部早期历史。供应商返回截断结果时，先记录原请求的 `INCOMPLETE` 终态、耗时和实际用量，再返回错误供纠正；重试有独立日志，用量不会重复记账。

草案和独立校验先入库。Manager 可在现有 Research 4 次、Planning 3 次委派上限及 token 预算内多次返工。程序拒绝相同状态下重复同一要求，或同一批资料连续两次没有改善；新候选或新证据可重新打开改进空间。一般营业或预约事实缺失时保留建议和缺口。实际路线由程序并发补齐。`TAVILY_EXTRACT_RESERVE=2` 为正文读取保留 HTTP 尝试额度。

事实核验的阶段额度内，`MODEL_VERIFICATION_RESERVE=16000` 预留给正文取得后的字段提交。该步骤只使用已读原文并调用核验工具，默认 `MODEL_FACT_REVIEW_REASONING_EFFORT=low`。模型服务返回 402 时显示余额不足并保留已有行程，不将其误报为 token 用尽。

最后的字段核验使用类型化的 `submit_research_fields` 工具，分别提交营业时间、预约规则和无法核实的字段。工具选择为 `auto`，程序只承认实际工具提交，纯文本不算核验；参数错误或未提交最多定向纠正一次。官方正文获取不再重写候选报告，也不重复传入正文；字段提交只接收目标地点和原文片段。同一次运行不重读失败 URL，新任务可以重试。可选核验遇到请求格式错误时保存安全诊断并返回 Manager，保留已有报告，不终止整个任务。`MODEL_REPAIR_REASONING_EFFORT=high` 用于已有方案的定向修订，输出额度独立于首次探索和最终交付。用户明确要求复用研究、只调整时段时，不会因仍存在资料缺口而重新开启网页研究。

Windows 如遇 Docker Hub 认证超时，可在项目根目录运行 `.\.venv-v2\Scripts\python backend/tools/start_local.py`。该脚本会把系统 HTTP/HTTPS 代理传给构建进程，并遮蔽日志中的本地密钥。

## 网页研究与官方来源配置

网页研究使用 Tavily Search 发现页面，再按需要用 Extract 读取指定页面正文。在项目根目录本地 `.env` 中填写 `TAVILY_API_KEY`；仓库的 `.env.example` 保持空值，不应提交真实密钥。新环境可在 [Tavily 控制台](https://app.tavily.com/) 注册并填写本地配置，配置修改后重新创建 API 和 Worker 容器以加载新值。

```dotenv
TAVILY_API_KEY=
TAVILY_SEARCH_DEPTH=basic
TAVILY_CALL_BUDGET=8
AUTO_TRUST_GOVERNMENT_SOURCES=true
VERIFIED_SOURCE_DOMAINS=
```

默认使用 `basic` 搜索，每次规划最多 8 次 Tavily HTTP 尝试，重试也占用这个额度；该上限不是“每次搜索返回 8 个结果”。查询批次、结果数、读取页面数和正文大小还有独立限制，见 `.env.example`。401 等认证错误及账户额度耗尽不会原样反复重试，限流和临时网络错误只作有限重试。Tavily 的计费额度和本地 HTTP 调用预算是两个不同限制。

`AUTO_TRUST_GOVERNMENT_SOURCES=true` 允许公开 HTTPS 的 `.gov.cn` 政府来源进入事实核验。它仅决定来源是否符合程序策略，不代表页面上的所有内容自动可信。程序仍检查原文摘录、地点身份、适用日期与证据有效期。

博物馆、景区、餐厅或酒店的非政府官网，需在人工确认后把域名加入 `VERIFIED_SOURCE_DOMAINS`，多个域名用逗号分隔，仅写域名，不写协议或路径。配置同时匹配该域名本身及其子域，例如 `museum.example.com` 会匹配 `tickets.museum.example.com`；这些是格式示例，必须替换为实际确认的官网。应选择具体机构域名，避免把公共后缀或大型内容平台整体列为官方来源。关闭政府自动策略后，仅采用明确配置的域名。

搜索结果摘要、排序分数和第三方攻略只用于发现线索，不能直接认证为 `VERIFIED`。读取正文也只是取得资料；只有通过来源和具体事实核验后，程序才提升对应事实的证据状态。没有搜到合格原文时保留未知项，不把重复搜索当作已经核实。[Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) 与 [Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract) 的协议详见 Tavily 官方文档。

## 预约与证据缺口说明

预约规则、实时名额和本人预约成功是三个独立事实。官网“需要提前预约”或“无需预约”的说明，只能证明该规则及其适用范围；它不能证明指定日期还有库存，也不能证明已为用户预约。实时名额需要相应日期和时段的库存证据，本人预约成功需要用户对应的确认凭证。当前网页研究工具不代办预约，方案会明确提示待办和缺口，不能由通用规则推断“有票”或“预约成功”。

研究缺口按字段、地点、日期、类别和是否关键保存。后续补查取得证据后，程序记录解决该缺口的事实 ID。工作区分别显示“已解决”“关键待核实”“参考信息待补充”，可展开查看适用范围和来源。未采用地点的缺口或不适用于当前安排的规则，不应继续阻断本次方案。

没有设置预算硬上限时，参考人均消费等价格未知项作为提示，不因其缺失单独阻断规划；这不代表消费为零或价格已核实。设置预算上限后，相关费用是否完整、数量口径和可信证据会影响预算校验。其他已确认的硬要求也继续独立验证。

能够取得官网资料不保证所有行程最终 `PASS`。关键证据未知时可能交付标明缺口的 `SUGGESTED` 建议方案；存在硬冲突时显示 `BLOCKED`；只有全部关键规则通过后才作为 `VERIFIED` 正式版本发布。界面的参考未知数量不会自动转换为硬冲突。

## 主要能力

- Manager 根据工具结果委派 Research 和 Planning，程序保存用户需求、修订范围、预算及恢复信息。
- 地点、天气、路线查询保存来源、采集时间与有效期。
- 独立验证日期、交通衔接、预算上界、用户硬约束及未修改日期。
- UNKNOWN 不视为通过；只有全部关键规则 PASS 才发布正式版本。
- 长任务、实时事件、取消、失败恢复、补充信息与局部重规划。
- 不可变方案版本、差异比较与以历史版本为基础重新生成。
- 保留账号、规划地图和我的旅行；社区、协同、轨迹、社交主页和旧结果入口已暂停，历史数据库数据保留。
- 无法核实关键事实时交付明确标注的建议草案；存在硬冲突时显示 BLOCKED，不能冒充已验证方案。

## 目录

从 `backend/app/agents/v2/runtime.py` 的 `run_manager()` 开始阅读。Manager 自主调用 `research_trip`、`create_or_revise_plan`，用 `inspect_trip` 看摘要、`inspect_plan` 分页看完整草案、`read_user_requests` 读历史请求，最后用 `finish_trip` 交付。Python 负责边界检查和持久化，不决定专家调用顺序。

Research 的 `discover` 提交完整当前候选快照。`planning_materials.py` 区分当前候选与历史溯源，已淘汰地点不会因旧报告重新进入规划；`region_anchor` 只能作区域背景，不能编排成停靠点。`verify` 使用明确的地点和字段目标，收集、正文优先级、提交工具与结束条件共享这些目标。

普通规划的准入信息由 `application/visit_conditions.py` 统一投影，Manager、Planning 和页面使用同一规则。Research 为游览候选选择 `entry_kind`：管控入场、普通开放空间或尚未判断；这是研究分类，不是已核实免费/免预约的证据。Manager 即使没有收到“请核实”字样，也能看到具体的营业、门票、预约缺口并自主委派 `verify`，优先拟采用的主要地点；每个字段记录本轮尝试，缺证据不自动重复搜索。用户明确限制复用资料、工具额度和时间/版本边界仍有效。

可信且适用的规则显示在对应活动旁，带来源；预约规则、实时名额与本人预约确认分开。已知需要预约但缺少本人当日确认，标为“需你完成预约”，可交付有条件的建议，不冒充全通过。只有适用日期、当前用户和确认状态都匹配的凭据才能消除此操作前提。Planning 可用 `alternative_place_id` 引用另一个当前游览候选，并写 `alternative_reason`；备选是建议，不计入正式日程，也不宣称备选路线已经核验。若切换，由用户/Manager 再确认或修订。无需新增地点搜索工具。

普通开放空间不机械生成缺少入园预约/开放时间证明的逐项提示，但已有闭馆、预约或时间冲突证据仍参加独立校验；免费不能推断免预约。历史草案/版本读取时仅附加最新证据投影，不修改已保存安排或重新发布旧稿。结果页把已知规则、需用户操作和真正未查清的信息分开，保留原始校验详情。

Planning 在当前候选内选点和编排，通过 `compare_routes` 自主批量比较完整衔接和备选，最多一次 8 条方向路线、3 条查询并发。支持多日、餐饮、住宿和局部修改；真实证据复用，未知耗时不会当作零。最终草案所需路段仍由 `route_acquisition.py` 补齐。

活动时段只由 Planning 决定。路线补查不再顺延活动或把午餐推到窗口之外；新证据揭示的时间冲突由独立校验反馈，Manager 决定是否委派 Planning 修订。城内转场通过 `routes` 表示，复用相邻停靠点的重复 `transport` 活动会得到明确纠错；独立交通站点仍可保留。非默认交通方式必须引用匹配日期、方向和方式的真实路线证据，首稿同样可以沿用比较结果。

`agents/v2/context_views.py` 每轮重建任务快照，保留最近完整工具调用、原始 reasoning 及回执，不重放整段历史。历史用户请求、Research 查询记录、当前候选、路线证据、草案和返工结果由数据库恢复。`manager_context.py` 提供带列定义的紧凑行程、全部重要失败与普通未知计数；已读页面持久保存，同一草案和检查版本重复读取返回 `UNCHANGED`，证据或草案变化后重新展开。最新稿与最佳稿相同时使用引用。Research 最终评估保留原委派和全部候选索引。SDK Session 不作为对话记忆来源。

`backend/app/application/execution.py` 负责权限、预算、校验及交付，`refinement.py` 记录实际返工结果。`plan_delivery.py` 分开保存最新尝试和最佳可交付草案。两稿都满足硬要求时先比较行程质量和实查交通，再比较常规未知项；新稿变差或失败时保留原稿。保底草案不等于体验达标，Manager 仍负责审查，最终理由会保存并显示。普通事实未知可交付建议行程，校验仍为 UNKNOWN；全部关键规则 PASS 后才写入已验证版本。

- backend/app/contracts：结构化需求、任务、证据和产物。
- backend/app/agents/v2：Manager、Research、Planning 与 SDK 集成。
- backend/app/application：持久化规划流程、权威草案组装、研究投影、执行发布与数据生命周期。
- backend/app/domain：确定性验证、费用与差异计算。
- backend/app/tools、adapters：权限检查、外部服务和来源核验。
- backend/app/persistence：业务存储；backend/migrations：Alembic 迁移。
- backend/app/workers：arq 执行与恢复扫描。
- backend/tests/v2：规则、事务、API 与 SDK 集成测试。
- backend/tests/evals：50 个真实 Agent 评测场景定义。
- frontend/src/views/TripWorkspace.vue：规划、多轮修改与版本工作台。

## 文档

- [2.0 架构方案](TripWeaver_2.0_Architecture_v0.2.md)
- [实施说明、启动、数据迁移、评测与回退](docs/refactoring-v2.md)
- [架构审查七项整改说明](docs/review-fixes-2026-11-13.md)
- [规划核心结构改造方案](docs/planning-architecture-plan-2026-11-16.md)
- [本轮实施说明与真实验证结果](docs/planning-implementation-2026-11-16.md)
- [Tavily、预约事实与缺口消解实施结果](docs/official-facts-implementation-2026-11-17.md)
- [四组修复与普通一日验收结果](docs/planning-four-group-fix-2026-11-17.md)
- [充值后字段核验修复、实际用量与验收结果](docs/planning-field-review-recharge-2026-11-17.md)
- [角色职责修正与一次真实验收](docs/planning-role-fix-2026-11-18.md)
- [1.0 历史说明](docs/legacy-v1-readme.md)

默认后端依赖入口已切换至 requirements-v2.txt；旧 HelloAgents/RAG 依赖保存在 requirements-legacy.txt。旧同步规划接口默认停用。

自动测试使用模拟外部数据和脚本模型，不代表真实模型的成功率。真实 API、官方来源覆盖及完整场景质量需要在配置凭据与基础设施后单独评测。
