# TripWeaver 2.0 实现与运行说明

架构依据：`TripWeaver_2.0_Architecture_v0.2.md`。重构分支：`refactor/tripweaver-v2`；原代码标签：`baseline/v1-before-v2`。

## 实现边界

默认规划入口已改为 `/api/v2/trips`，前端 `/planner` 和 `/trips/:tripId` 使用新架构。

- Manager、Research、Planning 使用 OpenAI Agents SDK 0.24.0，串行 Agent as Tool，结构化委派和输出。
- 执行控制层独立于 SDK Loop：生命周期、持久预算、强制校验、事务发布。
- PostgreSQL 保存业务状态、用户请求和 JSONB 产物。当前运行由这些持久化记录重建上下文，不使用 SQLAlchemySession 保存或重放 Manager 对话。当前协作实现见 README 的代码结构说明；下文日期记录保留当时的验证结果。
- Redis/arq 运行任务；CREATED 数据行作为可补投的持久任务箱，恢复扫描每 15 秒执行。
- Redis 租约加数据库执行租约防止旧 Worker 发布；基础版本用于乐观并发检查。
- 研究产物按委派参数生成幂等键；重启后可复用已保存产物，调用预算不清零。
- 版本不可变；修改生成新版本，支持 Diff 与以旧版本为基础重新生成和验证。
- SSE 使用持久事件 ID 补发，前端使用带 Authorization 的 fetch 流连接并自动重连。
- 取消后后续工具写入及发布会被数据库执行租约拒绝。
- 只有用户显式保存的偏好进入 user_preferences；新链路不自动写入旧画像和长期记忆。

## 与方案相比的实施细化

1. 新接口统一加 `/api/v2` 前缀，过渡期避免覆盖旧接口。
2. 最小持久化提前实现，使 Agent 引用从第一版起就指向真实产物。
3. 必要需求缺失先由应用返回具体补充问题，避免为已知缺失字段浪费模型调用。
4. 增加 `verify_public_fact` 工具：网页搜索的模型陈述不能自行成为 VERIFIED。工具只读取配置允许的 HTTPS 官方域名，匹配原文摘录和结构化值。未配置来源、摘录不匹配或无法表达日期有效性的事实保持 UNKNOWN。
5. PostgreSQL 生产环境必须使用 Alembic。SQLite 仅作为开发、旧数据兼容与快速测试后端。
6. 旧社区、账号、地图、轨迹、协同表仍保留。正式发布时原子生成旧 TripHistory 展示副本，并写入 v2_reference；该副本不是 v2 权威方案。
7. 旧规划和 RAG 调试链路默认关闭；显式设置 ENABLE_LEGACY_PLANNER=true 并安装旧依赖后可以用于对照。

## 容器启动

需要 Docker Desktop 已运行。

```powershell
Copy-Item .env.example .env
# 编辑 .env：数据库密码、JWT 密钥、OpenAI Key、高德 Key。
docker compose up --build -d
docker compose logs -f api worker
```

前端：http://localhost:8080；API 文档：http://localhost:8000/docs。
Compose 顺序：PostgreSQL/Redis 健康检查 → Alembic migration → API/Worker → Web。

`AGENT_MODEL` 不设置时采用 SDK 默认 OpenAI 模型；如显式指定模型，需要它支持结构化输出、工具与网页搜索。
`VERIFIED_SOURCE_DOMAINS` 为实际使用的官方来源域名列表，逗号分隔。留空仍可进行 POI、天气、路线研究，但网页价格或无障碍等关键事实可能无法核验，系统将保留为 PARTIAL。
不要为了提高完成率把未经证据支持的 UNKNOWN 改为 PASS。

## 本地开发

后端生产基准 Python 3.12；为避免 HelloAgents/RAG 旧依赖污染，应新建环境：

```powershell
python -m venv .venv-v2
.\.venv-v2\Scripts\python -m pip install -r backend/requirements-v2.txt
# 配置 DATABASE_URL=postgresql+psycopg://... 与 REDIS_URL=redis://...。
cd backend
..\.venv-v2\Scripts\python -m alembic upgrade head
..\.venv-v2\Scripts\python -m uvicorn app.api.main:app --reload
# 在另一终端从 backend 目录启动：
..\.venv-v2\Scripts\python -m app.workers.worker
```

前端：`npm ci`，`npm run dev`。开发时 VITE_API_BASE_URL 指向后端地址。

## 旧数据迁移

Git 不包含 SQLite 数据库和 uploads。切换前停写并备份这两项。先升级旧 SQLite 表结构，再对目标空 PostgreSQL 执行 Alembic。

```powershell
# 在 backend 目录执行；source 指向备份副本。
python -m tools.migrate_legacy --source "sqlite:///D:/backup/trip_planner.db" --target "postgresql+psycopg://USER:PASSWORD@HOST/tripweaver"
```

脚本保留用户、轨迹、帖子、邀请和协同记录的原 ID；冲突记录会导致事务回滚，不覆盖新数据。上传文件需要复制到新环境的 uploads 存储。
旧数据不自动升级为 VERIFIED。旧协同行程仍是可编辑副本；需要继续在新 Agent 中规划时，应创建/进入对应 v2 旅行重新校验。

## 验证

```powershell
cd backend
..\.venv-v2\Scripts\python -m pytest
python -m app.tasks.evaluate_agent --limit 50
```

pytest 默认运行 tests/v2。测试包含确定性规则、数据库事务、API 所有权、事件重放、取消、预算恢复及真实 SDK Loop 搭配脚本模型的集成测试，不需要付费 API。
设置 TEST_POSTGRES_URL 和 TEST_REDIS_URL 后，会额外运行真实 PostgreSQL/Redis 的 Worker 发布与恢复检查；未设置时明确跳过。这些测试也已配置到 GitHub Actions 的 Python 3.12 作业中。
旧 tests/test_*.py 是保留用于比较的旧链路测试；需在安装旧 requirements 后显式指定文件运行。

`tests/evals/scenarios.json` 是 50 项真实 Agent 场景目录。上面的评测命令默认仅检查场景，不调用模型。
实际评测需要迁移好的 PostgreSQL、Redis、运行中的 Worker、专用已注册账号，以及 API 凭据：

```powershell
python -m app.tasks.evaluate_agent --execute --user-id EVALUATION_USER_ID --limit 50
```

这会产生模型和外部服务调用费用。结果包含独立断言、错误完成数、无依据 VERIFIED 数、指定日期保留率、调用预算和任务引用；正常完成率要求状态与质量断言同时通过。线上未注入故障的 tool_failure 场景标记 NOT_EVALUATED。执行前应核对场景中的固定日期和官方来源配置。不能把规则测试通过率当成真实行程成功率，方案中的 ≥85% 交付率与 ≥90% 修改保留率必须用真实模型和人工核验的评测补充确认。

## 回退

开发阶段用 Git 分支或标签回看旧代码。运行回退还需要数据库和上传文件备份。
当前数据库迁移新增 v2 表，不删除旧表；downgrade 保留旧业务表，但删除 v2 数据，执行前应备份。不要把 Alembic downgrade 当作数据备份。

## 验证记录与待办

剩余待验证：真实 DeepSeek 模型的工具协作、浏览器地图加载、官方来源覆盖率及完整 50 场景质量评测。Python 3.12 容器与 PostgreSQL/Redis 验证已在下方最新记录中完成。模拟模型测试不能代替真实行程质量评测。

### 本轮本地验证记录（2026-10-15）

- 用户明确授权沙箱外本地验证后，完整测试执行结果：85 项通过，2 项真实 PostgreSQL/Redis 测试跳过。
- 已通过的测试包括 API 鉴权、SSE 事件流、取消、预算恢复、事务发布、真实 Agents SDK 搭配脚本模型的三 Agent Loop，以及 SQLAlchemySession 的重建读取与跨旅行隔离。
- 最新前端 vue-tsc 类型检查和 Vite 生产构建均通过；构建保留了较大资源包的性能提示。
- SQLite Alembic upgrade → check → downgrade → upgrade 通过；check 未检测到模型差异。
- PostgreSQL 的 10 张新表及索引建表语句编译通过；这不等同于实际连接 PostgreSQL。
- Docker Compose 配置检查通过。尝试启动本机 Docker Desktop 后，其后台在初始化 dockerInference 本地套接字时崩溃，Linux Engine 管道未建立，因此没有执行 PostgreSQL/Redis 容器集成测试或应用容器构建。没有重置 Docker 或修改系统配置。
- 50 项场景目录 dry-run 通过，模型调用次数为 0。
- 本地测试 Python 为 3.13.5。Python 3.12 的容器和 CI 验证仍待实际运行；没有调用付费模型或执行真实 API 质量评测。

### 配置后启动检查（2026-11-12）

- DeepSeek `/models` 返回 HTTP 200，Key 可认证。返回的模型 ID 为 `deepseek-flash`、`deepseek-v4-pro`；将未列出的展示名称改为 `AGENT_MODEL=deepseek-v4-pro`，以匹配当前网页搜索方案。没有生成付费模型文本。
- 高德地理编码返回 HTTP 200、status=1、infocode=10000。前端 JS Key 和配套安全密钥均已配置；尚未在实际浏览器中验证地图加载。
- 本地数据库密码与 JWT 示例密钥已替换为随机值；均仅保存在被 Git 忽略的 `.env` 中。
- 使用临时 SQLite 数据库实际执行 FastAPI 启动/关闭生命周期，根页面、health、docs 返回 200，未登录访问旅行接口返回 401；探针完成后已关闭。该检查不代表 PostgreSQL/Redis 已启动。
- 修复 API 关闭时未释放数据库连接的问题；第三方模型默认禁用 OpenAI 远程 Trace 导出，业务事件仍保存在本地 TaskRun。
- 回归测试：88 项通过，2 项真实 PostgreSQL/Redis 测试因基础设施不可用而跳过。
- 已尝试启动 Docker Desktop 及 `docker compose up --build -d`。本次 Docker 后台仍在初始化 dockerInference Unix socket 时崩溃，未建立 dockerDesktopLinuxEngine 管道，故完整项目尚未启动。没有修改 Docker 系统配置或重置数据。

可重复使用的检查命令（项目根目录执行）：

```powershell
.\.venv-v2\Scripts\python backend/tools/check_connections.py
.\.venv-v2\Scripts\python backend/tools/start_local.py
```

第一个命令只检查模型列表、高德地理编码与配置完整性；第二个启动 Compose 并遮蔽日志中匹配本地配置的密钥。实际生成行程仍需要单独验证模型输出与工具协作。

### Docker 网络修复与容器验收（2026-11-12，后续）

- Docker Engine 已恢复，Server 版本为 29.9.3，原先 dockerInference 启动问题已不再阻挡本次运行。
- 新故障发生在 BuildKit 获取 Docker Hub 认证令牌时：直连 auth.docker.io 超时，通过已配置的本机 HTTP 代理成功取得令牌。此时 Docker 的 System Proxy 模式不足以保证所有客户端认证请求使用相同代理路径。
- 在构建命令进程中显式传入 HTTP_PROXY、HTTPS_PROXY 后，Python、Node、Nginx 镜像认证和下载成功，整套 Compose 构建与迁移完成。没有修改系统 DNS、hosts 或 Docker 全局代理。
- start_local.py 现在优先保留终端明确设置的代理，否则从系统代理补齐 Docker CLI 的环境变量；同时修复 GBK 环境输出 Unicode 构建日志时的异常。
- 前端 http://localhost:8080 返回 200，API http://localhost:8000/health 和 /docs 返回 200，前端代理的未认证旅行接口返回 401。
- PostgreSQL、Redis 健康检查通过；API、Worker、Web 持续运行，Alembic 迁移成功退出。
- 在独立 tripweaver_verify_20261112 数据库与 Redis DB1 中，Python 3.12 容器的完整测试结果为 93 项通过，无跳过；包含真实数据库/队列的发布、重复投递及陈旧执行恢复检查。Alembic check 未检测到模型差异。
- 未执行付费模型生成或真实行程质量评测。

Windows 后续启动推荐在项目根目录运行：

```powershell
.\.venv-v2\Scripts\python backend/tools/start_local.py
```

如直接使用 Compose，可在当前 PowerShell 窗口显式设置本机代理后执行（端口以实际代理软件配置为准）：

```powershell
$env:HTTP_PROXY = 'http://127.0.0.1:7890'
$env:HTTPS_PROXY = 'http://127.0.0.1:7890'
docker compose up --build -d
```

排查相同认证问题可以运行 `backend/tools/check_registry_network.py`，它只输出脱敏代理端点、DNS 结果、HTTP 状态和是否获得令牌，不打印实际认证令牌。

### 审查整改验收（2026-11-13）

- 已完成七项问题的代码整改，逐项行为与边界见 [修改说明](review-fixes-2026-11-13.md)。新增 38 项回归用例；原“只有其他日期营业时间则 FAIL”的断言改为 UNKNOWN。
- 本地首轮全量回归为 128 项通过、2 项基础设施测试跳过；补充旧原始事实压缩兼容用例后，在 Python 3.12 容器中完成最终全量回归：131 项通过，无跳过。
- 最终容器测试使用独立 `tripweaver_verify_20261112` 数据库和 Redis DB1，包含真实 Worker 发布、重复投递及陈旧租约恢复。Alembic upgrade/check 通过，无新增模型差异，本轮不需要数据库结构迁移。
- 前端 vue-tsc 和 Vite 生产构建通过，Compose 已重建并启动最新代码。PostgreSQL、Redis 健康；API、Worker、Web 正常运行；migrate 退出码 0。
- http://localhost:8080、http://localhost:8000/health、http://localhost:8000/docs 返回 200；前端代理匿名访问旅行接口返回预期的 401。
- 仍有原有前端资源包偏大提示和 3 条旧地图接口 Query.example 弃用提示，不影响本轮验证通过。
- 未执行真实付费规划、完整线上质量评测或自动重试用户原失败任务。新时间预算与保守事实核验需要在后续真实 DeepSeek 行程中观察；131 项自动测试不能代表真实行程成功率。

### Research 候选与效率跟进（2026-11-13）

- 已将“最后发现的 12 个 POI”改为分类、父级关系和设施过滤后的候选池，并增加批量查询、并发上限、去重及持久化搜索预算。详细规则见 [Research 专项整改](review-fixes-2026-11-13.md#research-专项整改内部设施混入与持续扩搜)。
- 用户已保存请求的只读离线回放得到游览 4 个、餐饮 2 个、住宿 1 个候选；界面将原 134 条记录显示为业务进度与技术明细，原始任务和报告未改写。
- 最新完整容器回归为 **147 项通过，无跳过**，包括真实 PostgreSQL/Redis 集成检查；Alembic check 无模型差异。最新前端 vue-tsc / Vite 构建通过，项目已重建运行，前端及健康检查返回 200。
- 没有重新执行真实付费规划；该次 Planning UserError 的具体原因仍待单独定位，真实模型的收敛速度与最终交付率尚未验证。

### Research 动态候选数量（2026-11-13，后续）

- 已用 Research 的结构化选择和充足性评估替代固定类别配额；同景区、同品牌数量限制改为关联提示。候选数量由智能体结合实际需求决定。
- Research 需提交逐候选理由、各类别 SUFFICIENT / NEEDS_MORE / NOT_NEEDED 及整体理由。只有显式评估后才停止扩搜，可以修订评估后继续搜索。真实地点、硬约束、证据及资源预算仍由程序检查。
- 工具分页控制模型上下文大小，不限制最终候选数量；最终报告必须与明确选择的候选名单一致，旧报告保持可读且不会伪造评估。
- 最新全量容器验证 **158 项通过，无跳过**；独立 PostgreSQL/Redis 集成、Alembic check、前端类型检查和生产构建均通过，最新服务已运行。
- 详细说明见 [Research 动态候选评估](review-fixes-2026-11-13.md#research-动态候选评估)。本轮未调用真实付费模型，Planning UserError 未在本轮处理。

### Research 实测超时修复（2026-11-13，最新）

- 已修复批量返回旧景点遮挡新酒店；增加区域/锚点周边查询和行政区资料。
- 增加高德业务错误诊断、有限重试、Redis 共享限速及独立 HTTP 尝试预算。
- 收集阶段预留独立评估时间，输出精简选择，由服务端组装报告；禁止无新恢复条件的重复研究，覆盖足够时可直接衔接 Planning。
- 最新容器全量 **170 项通过，无跳过**；迁移检查、前端类型检查/构建及本地服务健康检查通过。
- 配置项与实现、验证边界见 [实测诊断与修复说明](research-run-diagnosis-2026-11-13.md#已实施修复与验证)。未调用真实付费模型，也未自动重跑历史请求。

### 研究报告引用交接修复（2026-11-14）

- 候选评估和查询检查点现在返回真实 report_id / artifact_id，缓存保存同一引用。
- 无效报告引用返回可恢复错误及当前旅行内的可用报告；新增脱敏工具诊断、异常链和页面状态，避免只留下泛化 UserError。
- 新增 14 项回归，包括误用 observation_id 后恢复并完成 SDK 规划、验证与发布，以及有效评估在后续读取失败/响应超时后的恢复。
- 最新容器全量 **184 项通过，无跳过**；前端构建、迁移和健康检查通过，本地服务已更新。详见[修改与验证说明](research-report-reference-fix-2026-11-14.md)。
