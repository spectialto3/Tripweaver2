# TripWeaver 规划核心实施说明

2026-11-16 已实施个人规划范围收缩与规划主流程修复，并更新本地 Docker 服务。当前可生成完整建议行程，支持保留无关安排的局部修订；关键事实未知时保持建议等级，只有独立校验全部 PASS 才发布正式版本。

改造基于当前工作区的既有重构继续完成，没有覆盖已有改动或自动提交 Git。数据库迁移前已备份到被 Git 忽略的 `.local/backups/tripweaver-before-20261116.dump`，保留原有业务卷和历史旅行。

## 非核心功能已停止

- 后端 `app/api/main.py` 只注册 auth、trips_v2；社区、协同、轨迹、旧评分、社交用户及旧地图/知识库接口停止挂载。旧 `/api/trip/plan` 返回 410。
- 前端登录、品牌按钮与已登录首页进入 `/planner`。社区、协同、轨迹、旧结果、社交主页不再进入路由主包；独立 Account 页提供账号资料与密码操作。
- `TripExecutionController.publish()` 不再调用旧 `project_plan()` 或写入 TripHistory。v2 发布事务只维护验证、正式版本、旅行指针、任务终态及事件。
- 旧 Result 源码归档到 `frontend/retired/Result.vue.txt`，移除该页面独占的 jspdf/html2canvas。旧数据库表、迁移及其他历史源码保留。
- 注册不再创建旧画像。注销委托统一数据库生命周期服务，覆盖 v2 数据、SDK 会话及历史业务记录；不在真实用户上执行注销实验。

## 核心实现位置

| 实现位置 | 结果 |
|---|---|
| `adapters/model_provider.py` | Provider Schema 兼容层覆盖输出和函数参数；移除当前服务不支持的日期 format，保留本地域类型验证。400 请求错误分类；输出字段诊断只保存合法字段路径与错误类型，不保存模型原文或任意未知键 |
| `contracts/agent_io.py`、`application/plan_assembler.py` | PlanningDecision 输出日程，程序填入权威需求、报告引用、基础版本和修改范围；检查地点允许列表、日期覆盖和局部目标身份；新活动由程序分配 ID，费用 covers 同步映射，已有活动/路线复用 ID |
| `application/planning_workflow.py` | 唯一专业任务编排，持久化 RevisionIntent、报告、待修复反馈与检查点；正常、研究截止和恢复使用相同意图。普通流程直接 Research→Planning，省去固定流程的 Manager 请求 |
| `application/execution.py` | 独立验证及事务发布；验证未知交定向补查或建议交付，冲突交修复；质量优化最多一次且修订后重新验证。交付区分 VERIFIED / SUGGESTED / BLOCKED |
| `domain/coverage_policy.py`、`application/requirements.py` | 共享每日时间、餐次、过夜、交通及预算适用策略。Research 保持动态数量；必需类别不能用 NOT_NEEDED 跳过；明确冲突先询问，不花模型调用尝试矛盾任务 |
| `domain/evidence_requirements.py`、`domain/claim_support.py` | 统一事实解析及日期适用范围，研究关键缺口不能被草案遗漏绕过。支持周营业规则、日期例外、全天开放与关闭；新证据可以解决相应缺口 |
| `domain/expense_ledger.py` | 逐活动/交通段/住宿夜数核对费用归属、数量、口径和重复；一日不住宿不要求虚构酒店费用；不完整报价保持 UNKNOWN |
| `domain/itinerary_quality.py` | 交通占比、活动负荷、重复景区、长交通、折返及偏好文本审查。质量分是解释性参考，不代表事实正确，也不能覆盖硬约束失败 |
| `application/research_projection.py`、`observation_service.py`、`tools/presenters.py` | 分离当前研究视图、原始结果保存、模型展示。历史读取在一次运行内缓存并在写入后失效；按目的地复用资料、稳定排序；工具记录保存增量，候选评估保存完整检查点 |
| `application/weather_context.py` | 用日期和真实工具结果判断天气范围；在有限时间内补取预报。清理模型对预报范围的错误说法，未知原因由程序表述 |
| `persistence/models.py`、`repository.py` | 新增 workflow_state、observation sequence；控制状态不再依赖前 200 条事件。到期任务认领前终结、心跳不抢占业务截止；记录输入/输出 token 并限制每次运行总量 |
| `workers/worker.py` | 恢复扫描先终结到期任务；保留 fencing；构造/心跳失败明确终结；注销后留下的队列引用直接退出 |
| `application/user_data_lifecycle.py` | 同一事务中锁定用户、撤销任务租约，清理 v2、SDK 与历史数据库记录，防止已认证的并发创建请求写出孤儿旅行 |
| `api/routes/trips_v2.py` | 暴露脱敏能力信息、质量和交付等级；当前研究显示使用权威报告引用，避免天气增量覆盖已完成候选评估 |
| `frontend/src/composables/useTripWorkspace.ts` | 持久幂等键、断网重试恢复、SSE、请求代次保护；当前方案和研究候选分层；真实来源与当前行程引用关联 |
| `RequirementsForm.vue`、`VersionDiff.vue`、`TripPlacesMap.vue` | 需求无损编辑，差异包含路线/费用/需求/缺口，地图按当前方案顺序标记；BLOCKED 显示明确警告 |

Planning 不再通过工具反复复制整份 PlanDraft 进行预检，费用计算和全量校验由应用完成。遇到模型结构或组装错误时，最多进行一次携带脱敏字段诊断的纠错，不对凭据、租约、截止或配置错误进行盲目重试。

对于明确的纯时间修订，复用已有报告并保留未修改活动。此前失败仅留下研究资料时，用户明确请求“继续生成／使用已保存”也可复用同需求且仍有效的候选评估。

## 自动验证

最终在容器内使用独立 PostgreSQL 数据库 `tripweaver_verify_20261112` 和 Redis DB 1 执行：

- **253 项后端测试通过，0 跳过**。覆盖原有规则、SDK 回放、API、PostgreSQL/Redis 集成，以及新覆盖策略、来源核验、组装引用、恢复、注销和模型 Schema 边界。
- `alembic upgrade head` 成功，`alembic check` 输出 `No new upgrade operations detected`。
- 新迁移 `20261116_02` 已用于本地业务库，新增字段与稳定观察序号，不删除旧表数据。
- 前端 `npm test` **4 项通过**，覆盖响应丢失重试、账号隔离、意图身份和迟到响应、预算口径。
- `vue-tsc` 和 Vite 构建通过；Docker API、Worker、Web 更新成功。
- Vue/Vite/Axios 及兼容依赖已定向更新；`npm audit --omit=dev` 为 **0**。开发依赖链仍有 **3 项 moderate**，需要跨主版本升级的 vue-tsc 工具链后续处理；构建仍有包体较大的提示。
- 真实 HTTP 确认社区、协同、轨迹接口返回 404，旧规划返回 410，v2 认证与服务正常。
- 浏览器页面验收未完成：本聊天无法访问本地浏览器，原生 Chrome 绑定也未取得页面状态。未执行浏览器登录、点击或截图；不将构建和行为测试算作浏览器端到端通过。

CI 已明确将评估命令标为零模型调用的场景检查，并加入前端行为测试。真实付费评估仍由显式 `evaluate_agent --execute` 触发，不将 dry-run 或脚本模型结果算作真实成功率。

## 真实账号的小型验收

共执行 3 次受控任务，均经带认证的真实 HTTP 规划接口提交到现有账号，使用本地服务签发的会话令牌。使用一个新旅行，未修改其他已有旅行。详细记录见 [验证数据](planning-implementation-2026-11-16-results.json)。

旅行 ID：`d0c667d9-8881-417f-aa80-b5b3823e75ec`。

| 测试 | 实际结果 | 耗时 | 记录的输入和输出 token 合计 |
|---|---|---:|---:|
| 首次一日游研究与规划 | Research 完成，Planning 通过接口并调用路线；最终模型输出结构失败，无草案。由此移除模型全量预检工具，补严格字段诊断与受限纠错 | 104.9 秒 | 66,014 |
| 复用已保存研究生成行程 | 成功保存完整 SUGGESTED 草案，包含太子湾公园、解香楼午餐、真实步行路线；独立校验为 UNKNOWN，无硬 FAIL | 56.9 秒 | 14,469 |
| 只改午餐时间 | 成功保存新 SUGGESTED 草案，12:05→12:15，结束时间13:15→13:25；游览对象完全不变，午餐 ID 和路线 ID 保持；天气说明正确 | 37.5 秒 | 13,850 |

第二、三次没有重新搜索地点。复用任务的 token 与首次完整研究并非相同工作量，不能据此宣称新建旅行普遍降低了相同比例的开销。

第二次执行 `c0f82d3d-81ff-4b6c-8403-263546073db0` 保存草案 `6ff0bf8d-c223-4d11-86c4-c294012da8bc`。第三次执行 `aecff7d4-9815-41bd-a3a5-547b40f748e2` 保存修订草案 `a838d7e4-1dcd-4d51-af27-a753f7328b21`。

这些任务的运行状态为 PARTIAL，交付等级为 SUGGESTED，错误字段为空。含义是已经生成可阅读完整行程，但关键营业时间/价格尚未取得官方证据；没有发布为 VERIFIED 正式版本。不能把这两条样本扩展为所有城市和复杂行程的稳定成功率。

## 当前配置和使用边界

- DeepSeek、高德服务端 Key、高德 JS Key/安全码沿用本地配置，没有输出或改写密钥。
- `MODEL_TOKEN_BUDGET` 默认 100000，是单次运行输入与输出 token 的总限额；调用次数、HTTP 尝试、运行截止也分别受限。
- 本地 `VERIFIED_SOURCE_DOMAINS` 为空。网页核验保持 UNKNOWN，规划页面会显示能力提示；不是再提供一个模型 Key 就能获得官方事实覆盖。需要维护合适来源及事实适配能力，不能用白名单替代事实验证。
- 通用网页核验不把模型自报的套餐应用 ID 升级为证据；供应商套餐跨多个对象需要专用适配器。当前保守交付 UNKNOWN。
- 账户生命周期服务清理数据库数据，不删除历史上传媒体文件；本次未触发真实账户注销或清理历史文件。
- 地图展示当前行程的地点顺序，交通耗时来自实际路线查询参考；没有将直线连接冒充道路导航，也不保证未来实际班次。

现在可在 `http://localhost:8080` 登录并查看上述旅行与最新修订草案。后续验证应继续使用固定场景、明确交付等级和可追溯失败记录，先离线复现，再有限调用真实模型。
