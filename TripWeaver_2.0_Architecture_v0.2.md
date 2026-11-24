# TripWeaver 2.0 系统架构设计方案

**版本：** v0.2（确定版）  
**日期：** 2026-10-15  
**架构模式：** Manager–Worker + Agent as Tool + 确定性业务控制  
**Agent 框架：** OpenAI Agents SDK（Python）  
**核心 Agent：** Manager、Research、Planning

---

## 1. 项目定位与范围

TripWeaver 2.0 是一个能够理解旅行需求、研究真实信息、生成可执行行程并支持多轮修改的旅行规划系统。系统既具备多 Agent 的自主研究与规划能力，也通过程序化规则保证结果可核实、约束可校验、状态可追踪。

**首版产品范围：** 中国大陆城市自由行；生成日程、景点、交通、餐饮及住宿建议；支持预算约束、用户追问、方案修改、版本对比。不提供酒店、票务、餐厅的真实预订及支付。默认币种为人民币，行程时间以目的地当地时区存储和显示。

本版本的核心目标：

1. 实现真正的专业 Agent 协作，而不是把查询 API 包装成 Agent。
2. Manager 自主决定研究、规划、补充研究与修订顺序。
3. 使用 OpenAI Agents SDK 管理 Agent Loop 与工具调用，不自研重复的推理调度引擎。
4. 用确定性程序强制落实权限、数据校验、执行预算、行程硬约束与结果交付门禁。
5. 用持久化的业务状态支撑多轮修改、局部重规划和任务恢复。

## 2. 核心架构

```mermaid
flowchart TD
    U[Web 前端] --> API[FastAPI API 层]
    API --> APP[Trip Application Service]
    APP --> DB[(PostgreSQL)]
    APP --> Q[(Redis / arq 任务队列)]
    Q --> EXEC[Trip Execution Controller]
    EXEC --> SDK[OpenAI Agents SDK Runner]
    SDK --> M[Manager Agent]
    M -->|research_trip · Agent as Tool| R[Research Agent]
    M -->|create_or_revise_plan · Agent as Tool| P[Planning Agent]
    R --> RT[POI / 天气 / 网页检索工具]
    P --> PT[读取研究数据 / 路线 / 费用工具]
    RT --> AD[外部服务适配器]
    PT --> DOMAIN[确定性 Domain Services]
    EXEC --> VAL[Validation Engine]
    VAL -->|未通过：结构化报告| EXEC
    VAL -->|通过| PUB[版本提交与结果发布]
    PUB --> DB
    DB --> API
```

整个系统采用**模块化单体**：同一代码库、共享领域模型与数据库；API 进程处理请求与进度订阅，arq Worker 进程执行较长的旅行规划任务。Redis 只承担队列与短期事件通道，PostgreSQL 保存权威业务数据。

### 2.1 职责边界

| 组件 | 唯一职责 | 明确不负责 |
|---|---|---|
| Manager Agent | 理解目标、分解工作、委派 Research/Planning、根据反馈重新决策 | 自己检索 POI、计算路线、直接批准行程 |
| Research Agent | 多步研究、交叉核实资料、发现数据缺口 | 生成最终日程 |
| Planning Agent | 设计日程、取舍景点、局部重规划 | 修改硬约束、批准最终交付 |
| SDK Runner | 模型调用、Agent Loop、工具执行、Agent as Tool 嵌套运行、Trace | 持久化业务权威状态、保证旅行硬约束 |
| Execution Controller | 管理任务生命周期、执行预算、失败恢复、强制验证和发布 | 替 Manager 选择旅行研究和规划策略 |
| Domain Services | 路线与费用计算、时间冲突检测、行程 Diff、约束判定 | 自主进行开放式推理 |
| PostgreSQL | TripState、研究产物、方案版本、校验报告、任务记录 | 替代 Agent 推理 |

**核心原则：Agent 决定怎么做，程序决定什么能做、什么结果能交付。**

## 3. Agent 设计

### 3.1 Manager Agent：唯一全局协调者

Manager 接收当前用户意图、精简的 TripState 摘要和任务执行结果，决定是否询问用户、研究、规划、修订或输出结论。Manager 始终拥有对话控制权，不使用 Handoff。

Manager 注册三个工具：

- `research_trip`：通过 `ResearchAgent.as_tool()` 执行研究任务。
- `create_or_revise_plan`：通过 `PlanningAgent.as_tool()` 创建或修改行程。
- `read_trip_snapshot`：读取精简、只读的当前需求、版本和研究索引。

Manager 不直接获取天气、地图、网页搜索、数据库写入及最终发布工具。Manager 的最终结构化结果为 `ManagerOutcome`，状态固定为 `ASK_USER`、`PLAN_READY`、`PARTIAL` 或 `UNABLE`，并附 `plan_id` 或待回答问题。`PLAN_READY` 只表示 Agent 已产出方案，不等于通过业务校验。

### 3.2 Research Agent：开放式旅行研究

Research 接收 `ResearchTask`，自主拆解查询、选择工具、比对资料并补齐信息缺口。其工具权限包括：

- `search_poi`、`get_poi_details`：地点、地址、坐标、类型与公开属性。
- `get_weather`：目标日期天气及天气数据有效期。
- `WebSearchTool`：官方公告、票价、营业规则、公共交通信息。
- `get_route`：验证候选地点之间的基础可达性。

Research 的 `output_type` 为 Pydantic `ResearchReport`，包含研究目标、候选实体、可追溯事实、来源与采集时间、缺失信息和推荐理由。所有外部事实均标注 `VERIFIED`、`ESTIMATED` 或 `UNKNOWN`；模型不得把推测写成已核实字段。

Research 不生成日程，不直接修改用户需求。

### 3.3 Planning Agent：行程方案与局部重规划

Planning 接收 `PlanningTask`，根据用户约束与现有研究产物生成结构化 `PlanDraft`。其工具权限包括：

- `load_research_report`：按 `report_id` 读取 Research 的持久化结果。
- `load_plan_version`：读取待修改的现有方案。
- `calculate_route`：获取交通方式、距离与耗时。
- `estimate_cost`：汇总具备来源的费用及区间。
- `check_schedule`：执行预检，查找明显时间冲突。

Planning 的 `output_type` 为 `PlanDraft`。输出必须逐日列出活动、地点 ID、时间段、交通段、费用、引用证据、未知事项及修改范围。Planning 可以主动调用预检工具，但预检不能替代系统级 Validation Engine。

Planning 不执行网页检索；缺少研究数据时，在产物中返回 `missing_facts`，由 Manager 委派 Research 补充。规划采用模型负责语义取舍、Domain Service 负责地理邻近分组与行程冲突预检的组合策略；不引入独立的运筹优化引擎。

### 3.4 Agent as Tool 协作协议

Research 与 Planning 通过 `Agent.as_tool()` 暴露给 Manager。`parameters` 分别绑定 `ResearchTask`、`PlanningTask`，使委派请求为结构化输入；子 Agent 结果通过 `custom_output_extractor` 完成模型校验、幂等落库，然后向 Manager 返回精简的 `ArtifactRef`：`artifact_id`、`status`、`summary`、`missing_facts`。

**大型研究数据不在 Agent 消息中反复搬运。** Manager 只引用 ID，Planning 从业务存储读取完整报告。子 Agent 的输入显式传入必要上下文，不假定自动继承 Manager 的完整对话历史。Research 和 Planning 不能相互调用，也不能直接调用 Manager。

## 4. 应用执行控制与业务门禁

### 4.1 控制层定位

`TripExecutionController` 不是自研 Agent Runtime，也没有第二套 Agent Loop。它负责：

1. 读取并锁定对应旅行任务的当前版本。
2. 为本次执行创建 `task_run_id`、预算计数器和 SDK Session。
3. 运行 `Runner.run(manager_agent, ..., session=..., context=...)`。
4. 对 Manager 提交的 `plan_id` **强制执行 Validation Engine**。
5. 验证失败则把结构化 `ValidationReport` 再交回 Manager，启动下一轮决策。
6. 验证通过才原子提交正式行程版本并发布。
7. 将询问、部分完成、失败、取消和恢复写入任务状态。

Manager 无法跳过第 4–6 步。前端也只展示已发布版本或明确标注的未验证草案。Manager 的 `ModelSettings.parallel_tool_calls=False`，本版每次只串行委派一个子 Agent；禁止同一任务内并行 Research/Planning，确保产物版本和预算计数一致。

### 4.2 执行限制（首版默认值）

- 一次 `Runner.run` 的 Manager `max_turns=12`；Research 和 Planning 嵌套运行各 `max_turns=8`。
- 单个旅行任务最多 4 次 Research 委派、3 次 Planning 委派，其中最多 2 次修订。
- 最多 3 轮 Manager 执行（首次执行 + 最多 2 次校验反馈）。
- 单次外部 HTTP 工具超时 12 秒；可重试的限流、连接失败及 5xx 错误最多重试 2 次，使用指数退避。
- 单旅行任务运行墙钟预算 180 秒；达到上限即停止继续委派，保存产物并归入 `PARTIAL` 或 `FAILED`。
- 每个 `trip_id` 同时只允许一个活动执行任务；Redis 分布式锁和 PostgreSQL 乐观版本号共同防止并发覆盖。

业务预算计数在工具执行入口统一检查，不把限制只写在 Prompt 中。SDK 的 `max_turns` 控制模型循环次数，应用层的委派次数与总耗时限制控制整体任务规模，两者并用。

### 4.3 失败与恢复

请求、工具、Agent 输出及数据写入产生的错误，统一保存为类型化执行事件。重试只针对可恢复的外部请求；输入模式错误和硬约束冲突不进行盲目重试。Worker 崩溃后，由任务恢复扫描器定期识别超时心跳并重新入队，以 PostgreSQL 最近一次已提交的业务阶段和 Artifact ID 为恢复点重新启动 Manager；已落库的研究报告与方案草案根据幂等键复用，避免重复写入。

等待用户时任务转换为 `WAITING_USER`，不保留运行中的模型调用。仅在缺少必要日期/目的地、硬约束相互冲突、或需用户授权放宽明确约束时向用户提问；非关键偏好不反复追问。用户回复后载入原 `trip_id`，建立新的 `task_run` 接续执行。

## 5. 核心业务流程

### 5.1 首次规划

1. `POST /trips` 创建旅行与用户消息，生成任务并投递队列。
2. Application Service 解析并归一化用户约束。目的地、起止日期或天数、同行人数为必要字段；缺失时由 Manager 提问并进入 `WAITING_USER`。预算、偏好为可选字段，不擅自增加硬约束。
3. Manager 自主委派 Research，可分主题连续研究；Research 将报告持久化并返回 `report_id`。
4. Manager 委派 Planning；Planning 读取 ResearchReport，生成并保存 `PlanDraft`。
5. Manager 返回 `PLAN_READY(plan_id)`。
6. Execution Controller 读取 `PlanDraft`，强制执行 Validation Engine。
7. 全部关键硬约束验证通过，发布 `PlanVersion v1`；否则将 `ValidationReport` 交给 Manager。
8. Manager 自主选择补充 Research、要求 Planning 修订、向用户确认冲突或返回部分结果。所有流程受预算限制。

### 5.2 多轮修改与局部重规划

用户提出“第二天少两个景点”时：

1. 根据 `trip_id` 读取当前已发布版本、历史要求与研究产物。
2. Manager 提取修改目标和影响范围，不修改未被用户触及的硬约束。
3. Planning 基于既有 `PlanVersion` 对受影响的日期和交通段进行局部修订；数据过期或不足时由 Manager 补充委派 Research。
4. Validation Engine 检查修订日期，同时验证它与未修改日期的跨日衔接及整趟旅行的预算等全局约束。
5. 通过后保存新版本 `vN+1` 与 `PlanDiff`；原版本不可变，前端可比较或恢复。

## 6. 状态与数据模型

### 6.1 四类状态严格分离

| 数据域 | 存储内容 | 存放位置 |
|---|---|---|
| TripState（业务状态） | 旅行需求、研究引用、当前版本、未解决问题 | PostgreSQL |
| TaskRun（执行状态） | 当前阶段、调用预算、异常、任务生命周期、运行事件 | PostgreSQL |
| SDK Session（模型上下文） | 用户与 Manager 的多轮对话记录 | PostgreSQL `SQLAlchemySession` |
| Trace（执行轨迹） | 模型调用、委派、工具执行及耗时 | Agents SDK Tracing，关键事件同步入 TaskRun |

会话消息不是业务事实库。Pydantic 领域模型和数据库记录是唯一可信的行程状态来源。Agent 使用的本地 `RunContext` 只传 `trip_id`、`task_run_id`、授权信息及服务引用；该上下文本身不自动成为模型输入。跨旅行偏好单独保存于 `user_preferences` 表，只记录用户明确设置或确认的偏好；不从对话中自动提炼长期记忆。

### 6.2 主要数据契约

- `TripRequirements`：目的地、日期、同行人数、出发地、硬约束、软偏好、预算与默认值。
- `ResearchTask`：`trip_id`、研究目标、问题范围、已有 `report_id`、待核实事实。
- `ResearchReport`：候选 POI、信息事实、`source_url`、`observed_at`、`expires_at`、核实状态、`missing_facts`。
- `PlanningTask`：`trip_id`、`report_ids`、`base_plan_id`、修改目标、不可变约束。
- `PlanDraft`：按天安排的活动/交通/餐饮/住宿、时间、费用、证据引用、未解决问题。
- `ValidationReport`：`PASS` / `FAIL` / `UNKNOWN`、违规约束、受影响活动、依据和可修复性。
- `ManagerOutcome`：`ASK_USER` / `PLAN_READY` / `PARTIAL` / `UNABLE`、`plan_id` 或问题列表。
- `PlanVersion` 与 `PlanDiff`：已发布版本及前后差异。

PostgreSQL 使用关系表保存 `trips`、`task_runs`、`agent_artifacts`、`plan_versions`、`validation_reports`、`task_events`；结构化产物字段采用 JSONB，关键主键、状态、版本及时间建立常规索引。使用 SQLAlchemy 2.x + Alembic 维护迁移。

### 6.3 任务生命周期

主状态只定义：`CREATED`、`RUNNING`、`WAITING_USER`、`COMPLETED`、`PARTIAL`、`FAILED`、`CANCELLED`。

执行阶段作为独立字段：`REQUIREMENTS`、`RESEARCH`、`PLANNING`、`VALIDATION`、`REVISION`、`PUBLISH`。状态由应用层管理，Agent 不可直接修改。`COMPLETED` 仅用于强制校验通过的正式版本；`PARTIAL` 用于完成了有价值产物、但仍存在未通过或待验证事项的情形。

## 7. Tool 与外部数据服务

首版工具统一使用 Python `@function_tool` 封装内部接口；**不部署 MCP Server**。外部服务通过 Adapter 隔离，Agent 只能看到声明过的工具。

| 数据/能力 | 明确选型 | 使用方式 |
|---|---|---|
| POI、地理编码、路线 | 高德地图 Web 服务 API | `GaodeAdapter`，城市、坐标、路线、可达性 |
| 天气 | Open-Meteo API | `WeatherAdapter`，按目的地坐标与日期查询 |
| 网页资料与官方公告 | OpenAI SDK `WebSearchTool` | Research 查阅网页并保留可追溯的来源引用 |
| 景点/酒店/餐饮候选 | 高德 POI + 官网公开信息 | 实体匹配与事实交叉核实，不将未确认的价格当作实时价格 |
| 路线计算 | `RouteService` | 整理 API 的路线段并计算总耗时 |
| 费用计算 | `CostService` | 使用可溯源金额或上下界区间汇总 |
| 时间排程 | `ScheduleService` | 时间冲突与换乘缓冲判断 |
| 版本差异 | `PlanDiffService` | 比较前后活动 ID 与时间段 |

所有外部工具统一采用 `{status, data, source, observed_at, expires_at, error}` 的结果协议。日期超出天气预报有效范围时标记 `UNKNOWN`，不将历史平均天气冒充预报。动态价格、开门时间和交通班次没有可靠来源时不得标为已核实。

数据缓存策略：POI 基础资料最长 24 小时；天气最长 2 小时；路线耗时最长 1 小时；公开价格最长 6 小时。已过期记录仍可用于历史解释，不能用于当前硬约束通过判定。

## 8. Validation Engine 与不可违反的业务规则

Validation Engine 是独立的确定性服务，不实现为 LLM Agent。它负责以下**强制硬约束**：

1. 行程日期、总天数及每日活动落在合法时间范围内。
2. 相邻活动包含必要交通耗时及缓冲，不允许时间重叠。
3. 活动满足用户明确的保留、排除、无障碍与其他硬性要求。
4. 有可信营业时间的地点必须处于可进入时间段。
5. 对预算上限，按可溯源的预计费用上界比较；关键费用缺失时判为 `UNKNOWN`，不得通过。
6. 地点与路线必须能对应有效的 POI 或明确识别的交通节点。
7. 未经用户明确同意，任何 Agent 不得修改硬约束。

每条约束产生 `PASS`、`FAIL` 或 `UNKNOWN`，其中 `UNKNOWN` 不等于通过。只有全部关键约束为 `PASS`，才能发布标记为 `COMPLETED` 的正式方案。

对于 `FAIL`：Manager 接收错误位置、证据和修复建议，决定重研究或修订；对于 `UNKNOWN`：优先补充证据，无法核实则以 `PARTIAL` 交付明确标注的草案，或向用户提出具体确认请求。达到执行预算上限后停止闭环，不自动放宽硬约束。

**结果发布是数据库事务：验证通过记录、方案版本创建及当前版本指针更新必须原子完成。**

## 9. 接口、异步任务与交互

- `POST /trips`：创建旅行与首次规划任务。
- `GET /trips/{trip_id}`：查看旅行当前状态与已发布版本。
- `POST /trips/{trip_id}/messages`：补充信息、回应问题或提出修改。
- `GET /trips/{trip_id}/plans/{version}`：获取指定方案版本。
- `GET /trips/{trip_id}/diff?from=1&to=2`：返回结构化改动。
- `GET /task-runs/{run_id}`：查看任务阶段、错误及结果引用。
- `GET /task-runs/{run_id}/events`：SSE 推送阶段变化、研究完成、规划完成、校验结果和最终状态。
- `POST /task-runs/{run_id}/cancel`：取消任务。

任务创建接口立即返回 ID；耗时执行由 arq Worker 从 Redis 消费。Worker 将关键进度与产物持久化到 PostgreSQL，SSE 只用于实时推送，断线重连时从持久化事件序列补齐进度。

## 10. 技术栈与代码组织

**技术栈确定为：** Python 3.12、FastAPI、OpenAI Agents SDK、Pydantic v2、SQLAlchemy 2.x、Alembic、PostgreSQL、Redis、arq、httpx、pytest、Docker Compose。模型统一使用 OpenAI Agents SDK 配置的默认 OpenAI 模型，不做多模型路由。API 接入使用 JWT 鉴权，全部 Trip 查询与写入校验用户资源所有权。前端与当前 TripWeaver 项目对接；后端保持模块化单体，不拆微服务。

```text
tripweaver/
├── app/
│   ├── api/                  # FastAPI 路由、鉴权、SSE
│   ├── application/          # TripService、ExecutionController
│   ├── agents/               # manager.py、research.py、planning.py、prompts/
│   ├── contracts/            # Pydantic 任务、产物、状态协议
│   ├── domain/               # validator、route、cost、schedule、plan_diff
│   ├── tools/                # SDK Function Tools 与访问控制
│   ├── adapters/             # gaode、open_meteo、web
│   ├── persistence/          # ORM、Repository、Session、迁移
│   ├── workers/              # arq 任务入口与恢复
│   └── observability/        # trace 关联、事件与指标
├── tests/
│   ├── unit/
│   ├── integration/
│   └── evals/
├── migrations/
└── docker-compose.yml
```

实现约定：

- 各 Agent 的 Prompt 负责策略和角色，不承担唯一的安全/业务约束执行。
- `RunContext` 保存权限和服务依赖，Function Tool 在执行入口再次验证资源所属权。
- Agent 的 `output_type` 和工具输入都由 Pydantic 验证；持久化产物以模型版本和来源信息标记。
- 统一使用 SDK 原生 Tracing，并把 `trip_id`、`task_run_id` 与 trace 关联；日志中不保存 API 密钥和不必要的个人信息。
- API、Worker、领域服务共享业务逻辑；应用层只暴露明确的写入接口，不允许 Agent 自行更新数据库状态。

## 11. 评测与验收标准

构建不少于 50 个覆盖正常规划、信息缺失、预算不足、营业时间冲突、路线不可达、多轮修改及工具失败的固定案例。主要指标与验收门槛如下：

| 指标 | 验收门槛 |
|---|---|
| 硬约束错误方案被标记 `COMPLETED` | 0 次 |
| 关键事实无来源却标记 `VERIFIED` | 0 次 |
| 有效基础需求下产生可交付方案 | ≥ 85% 案例 |
| 用户修改后未涉及活动保持不变 | ≥ 90% |
| 未解决关键数据被静默视为通过 | 0 次 |
| 单任务调用预算超限继续委派 | 0 次 |
| 失败/等待用户状态可恢复 | 全部指定恢复测试通过 |

评测记录同时分析 Agent 委派次数、重复研究率、外部 API 请求次数、总耗时、Token 使用量和任务失败类型。执行 Trace 用于定位质量问题，而不是代替结构化业务指标。

## 12. 实施顺序

**阶段一：可运行的多 Agent 核心。** 完成 Pydantic 契约、Manager/Research/Planning、`Agent.as_tool()`、高德与天气适配、SDK Trace。验收：能完成单城市三日游研究与规划。

**阶段二：确定性验证闭环。** 实现 `PlanDraft`、路线/预算/时间校验、`ValidationReport`、失败反馈和重规划。验收：违反硬约束的方案不能标记完成。

**阶段三：持久化与多轮修改。** 接入 PostgreSQL、SDK `SQLAlchemySession`、Redis/arq、行程版本、局部重规划和等待用户恢复。验收：跨请求、跨进程恢复；保留未修改活动。

**阶段四：完整 API、前端集成及评测。** 实现任务事件流、可视化版本对比、固定评测集、监控与容器化部署。验收：完整用户体验和验收指标通过。

## 13. 最终架构结论

TripWeaver 2.0 v0.2 采用 **Manager Agent + Research Agent + Planning Agent + OpenAI Agents SDK + 轻量 Execution Controller + Domain Services + 持久化 TripState**。

- **Agent 决策层**负责动态研究与规划，采用 `Agent as Tool`，不使用 Handoff。
- **SDK 执行层**负责原生 Agent Loop、工具调用、嵌套执行、会话与 Trace，不自研通用 Runtime。
- **应用控制层**负责生命周期、授权、预算、恢复与强制校验。
- **领域服务层**负责可确定性求解的约束、费用、时间及行程版本差异。
- **数据层**用 PostgreSQL 维护可信业务状态，用 Redis/arq 执行长任务。
- **交付原则**是先验证、后发布；未经验证的产物只能作为明确标注的草案或部分结果。

本方案不引入第四个 Agent，不引入 LangGraph，不自研 MCP Server，不开放 Agent 之间的任意直连。三 Agent 协作、程序化业务门禁与结构化状态共同构成完整的旅行规划闭环。

---

**实现依据：** [OpenAI Agents SDK — Agents as tools](https://openai.github.io/openai-agents-python/tools/) · [Running agents](https://openai.github.io/openai-agents-python/running_agents/) · [SQLAlchemy sessions](https://openai.github.io/openai-agents-python/sessions/sqlalchemy_session/) · [Tracing](https://openai.github.io/openai-agents-python/tracing/)
