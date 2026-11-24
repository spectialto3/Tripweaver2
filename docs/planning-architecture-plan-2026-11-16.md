# TripWeaver 规划核心结构改造方案

当前目标是完成效果良好的个人旅行规划。产品范围收缩为账号认证、需求确认、研究、行程生成、独立验证、质量优化、地图展示和局部修订；社区、协同规划、社交主页、轨迹和旧结果页暂停。保留现有 v2 分层，在当前代码上修复职责边界和业务契约。

本文记录 2026-11-16 实施前的结构问题、实现位置与验收目标。11 月 14 日已复现的问题见 [总体审查](system-review-2026-11-14.md) 与 [实验记录](system-review-2026-11-14-results.json)。本方案现已进入实施完成状态，实际改动、验证结果与外部事实来源边界见 [实施说明](planning-implementation-2026-11-16.md)。

## 1 当前结构的问题归纳

当前代码已有 API、Application、Agent、Domain、Adapter、Persistence 等目录，但实际职责没有沿目录边界分开：

```text
TripWorkspace 把表单、请求重试、SSE、候选、地图和版本放在一起
    ↓
API 做一部分文字需求提取
    ↓
Controller 决定循环和发布
    ↓
SDKRuntime 中的 Manager 决定研究、规划和补充研究
    ↓
_bounded 和 ResearchExit 又决定截止后是否直接进入规划
    ↓
RunContext 同时重放历史、组装候选、保存检查点并生成模型上下文
    ↓
ValidationEngine 单个函数判断所有领域规则
    ↓
发布事务还必须生成旧 TripHistory 展示格式
```

需要解决的根本问题是：**需求没有统一的适用规则，执行没有唯一的控制入口，证据与规划质量没有完整的程序责任。** 把文件拆小只能帮助维护，不能单独修复这些问题。

## 2 停止非核心功能

第一步停止非核心业务入口和调用，移除 v2 对旧展示格式的写入依赖。旧数据库表和已执行的迁移先保留；删除代码只针对完成依赖检查后的无引用模块。

| 当前实现位置 | 当前问题 | 本轮实施方式 |
|---|---|---|
| `backend/app/api/main.py:16`、`:59` | 顶层导入社区、协同、轨迹等模块并无条件注册多组路由 | 使用集中路由注册表，规划部署只导入和挂载 auth、trips_v2；停止 community、collab、tracks、feedback、社交 user、旧 poi/map/kb 入口。仅保留必要的旧接口 410 提示 |
| `frontend/src/router/index.ts:21`、`:42`、`:51` | 社区、协同、旧结果、轨迹、社交 Profile 仍可进入；登录状态下默认跳社区 | 主路由保留登录、注册、规划工作区、旅行详情与简单账号页；已登录根路径和 publicOnly 跳转统一进入 `/planner`；退役链接重定向或显示退役页 |
| `frontend/src/views/Login.vue:96`、`frontend/src/App.vue:62` | 登录和品牌按钮仍跳社区 | 改为 `/planner`；导航保留“新建规划、我的旅行、账号、退出” |
| `frontend/src/views/Landing.vue:91` | 首页入口仍围绕社区/轨迹 | 首要操作改为开始规划 |
| `frontend/src/views/TripWorkspace.vue:192` | 读取 communityPlannerSeed | 去掉社区种子入口，需求只来自当前表单/旅行及明确的修订请求 |
| `backend/app/application/execution.py:30`，`publish()` 的 `:53` 起 | PlanVersion 发布事务同步执行 `project_plan()` 并写入 TripHistory | 移除此段旧投影。发布只提交 v2 版本、校验报告、Trip 指针、任务终态和事件；旧格式转换失败不再影响规划发布 |
| `backend/app/application/legacy.py:7` | 旧展示投影仍被主链路调用 | 解除 publish 引用后归档，不再为旧界面设计新方案契约 |
| `frontend/src/views/Profile.vue:328`，`loadProfileHome()` | 当前个人页是社区作者主页，依赖帖子、关注、粉丝接口 | 暂停社交 Profile；提取简单 Account 页，仅使用认证/账号接口 |
| `frontend/src/views/Result.vue`、`Tracks.vue` | 维护旧 TripPlan、旧评分和 TripHistory 展示 | 停止路由和主包导入；v2 工作区已经负责行程版本，“我的旅行”使用 v2 `GET /trips` |
| `backend/app/services/auth_service.py:72`、`:175` | 注册还创建旧 UserProfile，注销未清理 v2 数据 | 注册不再依赖旧画像；注销交给包含 v2 运行、资料、版本和 SDK 会话的数据生命周期服务。未修好时暂停该危险操作入口 |

**必须保留的依赖：** `db/models.py` 中 User、`services/security_service.py` 的 get_current_user、账号服务、PostgreSQL、Redis、迁移服务、API、Worker、Web。v2 仍使用这些组件，不能删除整个旧 `db` 或 `services` 目录。

当前 `TripPlacesMap.vue` 直接使用高德 JS SDK，不需要旧后端 `/map`、`/poi` 接口；高德服务端 Key 仍供 v2 工具使用。旧向量库、embedding/reranker、旧记忆和 RAG 页面不进入本轮规划依赖。现有 Compose 没有独立社区服务可供直接删除。

**停用验收：** 登录默认进入规划；浏览器不再请求 community/collab/tracks/旧评分；规划发布不写 TripHistory；旧同步 Planner 不可触发；账号与 v2 地图仍可用。停止非核心模块不要求迁移或删除其历史数据。

## 3 领域模型与模型接口需要分开

**实现位置：** `backend/app/agents/v2/runtime.py:98` 的 Agent 构建、`:112` 的 `output_type=PlanDraft`；`backend/app/contracts/trips.py:195` 的 PlanningTask、`:248` 的 PlanDraft；`backend/app/workers/worker.py:44` 的模型客户端初始化。

PlanDraft 同时承担领域模型、模型输出和持久化格式。领域日期格式直接进入模型 Schema，已导致 DeepSeek 拒绝 `format: date`。Planning 还需要原样输出整个权威 requirements，扩大上下文并增加意外改写需求的机会。

**修改方案：**

1. 新增 `adapters/model_provider.py`，集中定义模型能力、请求 Schema 转换、响应解析和错误分类。适配所有 Agent 输出以及工具参数 Schema，包括嵌套 PlanDraft 的预检工具。
2. 新增 `contracts/agent_io.py` 的 PlanningDecision，仅让模型输出安排、理由、候选/事实引用和缺口；不让模型重新生成权威需求。
3. 新增 `application/plan_assembler.py`，把当前需求快照、受控报告引用、基础版本、修订意图与 PlanningDecision 组装成 PlanDraft。requirements、base_plan_id、report_ids、changed_dates 均从持久化任务上下文取得；模型只提出范围内的安排。引用必须检查任务归属及允许列表，活动 ID 由程序分配或复用，模型使用可校验的局部引用。
4. 仅在发出的 Schema 中转换供应商不支持的声明。返回结果继续经过原始领域类型的日期、时区、引用和业务校验。
5. 在昂贵研究前检查模型配置与 Schema 能力；400 Schema 错误终止并给出明确诊断，429/临时服务错误采用有限重试。

**验收：** 原始 Schema 的失败有契约用例；适配后所有输出/工具 Schema 都可用；错误日期仍被本地拒绝；真实小任务能完成 Planning 工具调用和草案保存。接口探针被接受不等价于完整规划成功。

## 4 用统一需求策略约束三个智能体

**实现位置：** `contracts/trips.py:72` TripRequirements；`application/requirements.py:11` normalize；`domain/research.py:96` apply_selection；`agents/v2/runtime.py:79` PLANNING 提示词；`persistence/repository.py:83` message；`frontend/src/views/TripWorkspace.vue:129` requirements。

当前“无需住宿”“只需午餐”“轻松一点”等信息主要留在自然语言里。Research 可以声明 NOT_NEEDED，Planning 提示词又要求三餐住宿，预算校验还默认需要 hotel。它们没有共同依据。前端重新构造 budget 又丢失 includes。

**修改方案：**

- 在需求中明确行程范围/每日时间窗口、应覆盖餐次、过夜需求与夜数、交通策略、预算包含项；日期/人数/范围缺失时只问会影响规划的必要问题。
- 保留 `normalize()` 处理明确规则；可使用受限的模型提取把复杂表达转换为待确认的需求差异。模型提取不直接覆盖已确认需求，冲突由表单或明确确认解决。
- 新增 `domain/coverage_policy.py`，从当前权威需求生成 CoveragePolicy。Research、Planning、Validator 使用同一策略：哪些类别必须覆盖、哪些确实不适用、允许何种交通方式。
- Research 仍动态决定候选数量、备选数量和选择理由；程序只验证类别适用性、真实实体、必去/排除和覆盖，不恢复固定数量配额。
- 前端完整保留预算 includes 等字段；Repository 对交通策略等已确认字段也使用一致的变更确认规则。

**验收：** 一日无住宿不搜索/强塞酒店；明确需要午餐不能省略；公交允许必要步行接驳但不擅自改驾车；全空 NOT_NEEDED 不能满足有游览需求的请求；只改日期不会改变预算口径。

## 5 执行流程只由应用层控制

**实现位置：** `application/execution.py:70` execute；`agents/v2/runtime.py:186` _bounded、`:257` run、`:273` ResearchExit 路径；`workers/worker.py:60` execute_trip、`:116` recover；`persistence/repository.py:110` claim、`:124` guard、`:244` events。

Controller、Manager、预算包装器都能决定下一步。Research 截止后直接创建通用 PlanningTask，并设 changed_dates=[]，丢失原修订意图。RESEARCH_CLOSED 从前 200 条展示事件推断，超过分页范围就可能看不到。已过期任务仍可重新认领，随后的心跳因同一截止时间失败。

**修改方案：**

新增 `application/planning_workflow.py` 作为唯一编排入口，复用现有 Controller 的验证/发布能力。TaskRun 持久化 phase、需求 revision、RevisionIntent、checkpoint 引用和资源预算。事件只用于审计与 UI，不再承担权威控制状态。

Research/Planning 返回阶段结果：交付、需补事实、需用户确认、预算不足或失败。Workflow 按规则决定下一个阶段：事实 UNKNOWN 转定向 Research；时间、路线或费用计算问题交给 Planning 修复；需求矛盾或不可行进入 WAITING_USER 或明确不可行。每次恢复都受剩余资源预算限制。ResearchExit 可保留为 SDK 内部中断手段，但不能在捕获位置另造业务任务。Manager 可以保留意图分析和定向子任务生成，不再拥有发布、终结、租约和无限重派权。普通请求可直接进入 Research→Planning，避免为固定顺序重复调用 Manager。

正常、截止和恢复路径都读取同一份 RevisionIntent。恢复认领前在事务里判断是否到期；到期任务按是否有可用交付物终结，不重新开启不可执行的阶段。心跳、用户取消、租约丢失与 Worker 停机使用不同的原因码。

**验收：** “只改第二天午餐”在正常、研究截止和进程恢复下保持同一修改范围；超过 200 条事件也不影响业务状态；重复恢复不重复发布；预算不被自动延长，旧 Worker 不能晚写结果。

## 6 研究上下文从全量历史改为当前投影

**实现位置：** `tools/travel.py:38` RunContext、`:81` evidence、`:91` candidate_pool、`:97` research_state、`:119` present、`:146` save、`:168` cached；`persistence/repository.py:193` observe、`:215` observations。

RunContext 同时处理身份检查、预算、缓存、全部历史重放、候选筛选、报告构造、模型展示和持久化。每次工具调用都会多次读历史，保存一个完整报告检查点。11 月 14 日的“一景点一午餐”实验累计输入 59,787 token，是应优化的实际基线。

候选池还读取同一旅行的全部历史观察；历史事实复用需要验证适用性，不能仅因为同属 trip 就自动进入当前需求的候选。改目的地或区域时尤其需要区分历史资料与当前选择。

**修改方案：**

| 职责 | 目标位置 | 实施内容 |
|---|---|---|
| 身份和运行依赖 | 精简后的 RunContext | 保留 trip/run/user/lease、依赖与预算访问，不在属性中重复重建全量历史 |
| 工具观察保存 | `application/observation_service.py` | 原始响应落库一次，原子保存事实增量、候选增量及引用 |
| 当前研究视图 | `application/research_projection.py` | 按需求 revision/区域/事实新鲜度生成可复用索引，稳定版本与排序 |
| 模型可见数据 | `tools/presenters.py` | 批量结果状态只返回一次；返回精简索引/变化摘要，细节按需分页 |
| 阶段检查点 | Workflow/Research 服务 | 候选评估完成、事实核验完成、阶段截止等节点保存，而非每次原子查询复制整份报告 |

保留批量搜索、账户限流和候选关联分组。重复实体按 POI/父景区身份合并，优先区域连贯与用户偏好；相关子区域可以作为内部活动说明，不能无理由当作多个独立景区。

**验收：** 固定回放场景记录输入 token、模型轮次、数据库查询次数和响应字节；与现有小任务基线比较，先以输入量减少一半为优化目标；需求变更不混入异地旧候选；资料压缩不丢失来源和实体关系。

## 7 证据和校验必须由程序闭合

**实现位置：** `contracts/trips.py:104` Fact、`:173` ResearchReport、`:248` PlanDraft；`tools/travel.py:345` verify_public_fact；`domain/services.py:33` ValidationEngine.validate；`application/execution.py:21` validate、`:30` publish。

已复现：研究报告提出可能关闭/待预约，草案清空 missing_facts 后仍 PASS；完全没有营业时间事实也不阻断。Fact.value 是字符串，费用、路线、营业时间分别临时解析，缺少统一适用日期、单位和缺口解决关系。

**修改方案：**

1. 新增 `domain/evidence_requirements.py`，根据实际采用的地点、日期、需求策略和费用对象计算“必须有何种证据”。不依赖模型自报 missing_facts。
2. 逐步引入具备类型和 schema_version 的事实 payload，明确实体、适用日期/时段、来源、观察时间、失效时间、置信状态。旧字符串事实经集中 codec 读取，避免每个规则自行解析。
3. 缺口使用对象表达：规则、实体、日期、字段、严重级别、解决它的证据。不能清空字符串即消除问题，也不能将所有历史未采用候选的缺口机械加到新方案。
4. 将 validate 拆为 coverage、evidence、schedule、transport、budget、revision 规则，统一输入 ValidationContext；保留一个总验证入口汇总 PASS/FAIL/UNKNOWN。
5. 核实来源按票价、营业规则、餐饮估价、酒店报价、天气分别处理；白名单只是来源入口条件。酒店报价必须绑定日期/人数/房间数，营业时间可表达周规则与例外，天气范围由程序判断。

产品交付还需要区分“建议方案”和“关键约束已验证方案”。餐饮等无法取得实时确定价格时，可以交付清楚标注区间与未知项的完整建议行程；不能宣称严格预算已经验证。硬约束 FAIL 或关键证据 UNKNOWN 时必须逐项标明未满足/未确认，不能称已满足全部需求。提出替代或说明不可行，任何放宽已确认需求都需用户重新确认。执行终态、交付等级和证据完整度使用不同字段，避免把“任务跑完”与“事实全部确定”混为一谈；新增字段需兼容现有状态语义。

**验收：** 清空模型缺口、删除关键事实、过期证据均不能错误 PASS；补齐证据后可通过；公开公园等不适用情况有明确规则；无关历史缺口不阻断当前方案；来源能力不足时输出具体未知项和可用替代，不重新穷举整座城市。

## 8 费用与路线成为可核对的对象

**实现位置：** `contracts/trips.py:203` CostItem、`:219` Activity.costs、`:231` RouteLeg；`domain/services.py:26` CostService、`:196` 起预算分支；`tools/travel.py:422` route_impl。

当前费用只挂在活动上，预算检查退化为“类别出现过”。两段交通一笔费用仍 PASS，酒店数量也没有明确夜数语义。路线缓存键只有起点、终点和 mode，不能将其解释为任意旅行日期的精确班次承诺。

**修改方案：** 新增 `domain/expense_ledger.py`，每笔费用绑定 activity、route_leg、stay_night 或明确覆盖的对象集合；计算人数、房间、夜数与数量口径，检查漏项和重复。住宿使用可表达入住/离店的对象，既用于过夜覆盖，也用于费用计算。交通证据记录查询时刻及出发日期/时段适用范围；工具不能提供未来班次时明确标注参考值。

**验收：** 漏交通费、酒店漏夜数、套餐重复计费、人数错误都有反例；不住宿时 hotel 不适用；费用上界按本次范围汇总；路线估计不伪装成指定日期已确认班次。

## 9 增加规划质量评价

**实现位置：** `domain/services.py:33`、`domain/evaluation.py:15` audit_result、`tasks/evaluate_agent.py:20` evaluate、`.github/workflows/ci.yml:34`。现有独立评估主要检查真实性和约束，文件头也明确不代表完整的行程质量评价。CI 调用默认 dry-run，只检查场景配置。

**修改方案：** 新增 `domain/itinerary_quality.py` 的 QualityReport，与硬约束验证分开：

| 质量维度 | 可计算或审查的依据 | 用途 |
|---|---|---|
| 地理连贯 | 实际交通耗时、距离、跨区域切换、明显折返 | 提示重新排序或替换远点，不能仅凭直线距离证明可达 |
| 节奏 | 每日活动时长、交通占比、缓冲、连续活动负荷 | 按“轻松/紧凑”等偏好比较，不统一固定景点数量 |
| 实体多样性 | 父子景区关系、重复 POI、相似活动类型 | 避免一个景区内部区域充满全部候选 |
| 偏好覆盖 | 用户偏好与活动选择理由、未满足偏好 | 呈现可解释取舍，不把模型自评分当事实 |
| 用餐和住宿位置 | 餐次时间、是否顺路、过夜衔接 | 发现餐厅太远、午餐过晚或住宿造成多余折返 |
| 可执行性 | 地点/时间/交通/费用说明完整，关键提醒有来源 | 用户能据此行动，而不只看到一份地点列表 |

先对草案做硬约束检查，并分流补证据、修复安排或澄清需求。在硬门槛满足或明确标注的建议草案模式下，再针对可解释的质量问题进行一次限额优化；所有修改重新经过硬校验。软评分不能抵消硬约束失败。来源无法证明的“值得去”“特别适合”等属于建议理由，不升级为 VERIFIED。

固定验收集从少量场景开始：一日无住宿、两日轻松游、预算约束、亲子/老人偏好、只改第二天、一个关键地点不可用。确定性回放进入 CI；真实模型验收单独限额触发；人工量表与自动指标同时记录。普通正常案例必须得到行程草案才能计为完成，PARTIAL 研究报告不能计入完整规划成功。

## 10 前端围绕最终行程组织

**实现位置：** `frontend/src/views/TripWorkspace.vue:129` requirements、`:139` create、`:141` sendContent、`:153` refresh、`:184` openTrip；`backend/app/api/routes/trips_v2.py:167` evidence；`frontend/src/components/TripPlacesMap.vue:10` render；`domain/services.py:15` compare。

工作区同时承担所有交互，且地图的数据来自整个旅行的全部候选资料。未采用候选、历史候选与当前正式行程没有清晰的数据边界。当前地图只显示标记，不显示按日行程顺序。版本差异只比较活动，路线单独改变会被漏掉。

**修改方案：** 先提取 useTripWorkspace 管理请求、幂等键、SSE 和请求代次；随后拆 RequirementsForm、RunProgress、ItineraryView、EvidencePanel、VersionDiff。每个用户意图复用 request_id 重试；成功或主动改变内容后才生成新键；所有迟到响应都检查当前旅行/请求代次。

默认地图只显示当前查看版本/草案采用的地点，按日与顺序标记；Research 候选作为独立可切换图层。增加按计划引用过滤的证据视图，全部原始资料仅在审查面板按需读取。地图真实路线需由工具提供几何数据，直线仅可作为明确标注的连接示意。

版本差异覆盖需求、活动、路线、费用、缺口和验证结果；展示顺序、交通变化和预算变化。页面重点显示完整日程、总费用区间、交通与关键未知项，执行记录收进详情。

**验收：** POST 响应丢失后重试只创建一个任务；切换旅行不被旧响应覆盖；只改路线也有版本差异；地图不会默认用所有历史候选冒充当前行程；预算口径无损往返。

## 11 最小目标结构

以下是职责落点，可逐步提取现有实现，不要求一次性建立全部空文件或整体重命名。

```text
backend/app/
  api/                         认证与 v2 接口
  contracts/
    trips.py                   领域与 API 契约的兼容入口
    agent_io.py                精简的模型输入输出
  application/
    planning_workflow.py       唯一阶段控制、修订意图、预算和恢复
    requirements.py            需求归一化及确认
    plan_assembler.py          权威需求和模型决策组装
    observation_service.py     原始工具观察与增量保存
    research_projection.py     当前候选与事实索引
    execution.py               校验、事务发布和终结，后续按需再拆
  agents/v2/                   Research、Planning、可选 Manager 执行封装
  adapters/
    model_provider.py          Provider 能力与 Schema 兼容
    travel.py                  高德、天气等外部接口
  domain/
    coverage_policy.py         本次旅行必须覆盖什么
    evidence_requirements.py   所选对象必须有哪些证据
    expense_ledger.py          费用归属与计算
    itinerary_quality.py      软质量评价
    research.py                候选身份与选择一致性
    services.py                统一校验/差异入口，规则逐步提取
  tools/                       薄工具绑定与精简展示 DTO
  persistence/                 原始观察、当前投影、版本、权威执行状态
  workers/                     排队、租约、心跳和进程恢复
```

主流程为：需求确认 → Research 动态选择与必要事实核实 → Planning 组装草案 → 独立硬校验 → 有限质量优化 → 再校验并交付。任何补查都携带具体缺口、原始修订意图和剩余额度，不重新开始整座城市的研究。

## 12 实施任务与完成条件

| 顺序 | 任务 | 依赖与交付条件 |
|---|---|---|
| 1 | 停止非核心入口，取消旧 TripHistory 投影 | 可独立提交；登录、认证、v2 发布正常，旧业务不再被主流程调用 |
| 2 | Provider Schema 适配、错误分类与精简 PlanningDecision | 先离线契约测试，再一条真实小任务提交草案；不降低领域校验 |
| 3 | 统一 CoveragePolicy、结构化缺口、费用台账 | 一日无住宿正常；已有误通过反例全部被阻止；预算编辑不变口径 |
| 4 | 唯一 Workflow 与持久化 RevisionIntent | 正常/超时/恢复使用同一意图；事件数量不影响状态；不重复发布 |
| 5 | 当前研究投影、增量保存和精简上下文 | 记录并降低 token/数据库开销；保留来源和可复用事实 |
| 6 | 质量评价、定向优化及前端行程审查 | 路线、节奏、偏好均有可解释指标；地图/差异准确对应当前版本 |
| 7 | 小规模真实验收与回归基线 | 固定案例、明确分母与终态，失败先形成可回放用例再修复 |

每项任务形成一个可审查的实现提交和针对性验收记录。数据库改动先添加兼容字段/适配读取，新流程稳定后才清理旧结构。当前未提交的既有改动应先保存为清晰基线，避免后续无法区分架构重构与问题修复。

完成标准是：用户能得到真实地点组成、路线连贯、节奏符合偏好、预算口径清楚、未知信息可见且能局部修改的完整行程。服务能启动、测试条数增加、Research 产生候选或状态显示 COMPLETED，都不能单独代表这个目标已经实现。
