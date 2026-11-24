# 研究报告引用交接修复（2026-11-14）

## 触发问题与证据边界

运行 `93a70692-3518-4231-8520-eebbc32efce5` 在北京时间 2026-11-14 00:50:23 启动，约 55.2 秒后以 PARTIAL / RESEARCH / UserError 结束。地点与天气查询均成功，Research 已两次保存候选评估，最后一个开始但未结束的工具是 load_research_report。

检查发现：set_research_candidates 保存了检查点，却没有向模型返回对应报告 ID；load_research_report 则要求准确的报告 ID，无效引用会抛 NotFound，经 SDK 包装为 UserError，终止整次研究。历史记录没有保存该失败调用的参数和异常链，无法恢复其具体输入。本轮修复这一可证的交接缺陷和无效引用崩溃路径，不将推测的历史输入当作已确认事实。

## 修改内容

### 真实引用随保存结果交付

- Repository.observe 仍兼容既有返回 observation_id 的调用；新增 return_reference 选项供工具取得检查点引用。
- 查询记录、检查点及其引用在同一事务中保存。缓存读取返回当次记录对应的报告 ID，不会误指向后来生成的报告。
- RunContext.save 和 set_research_candidates 返回如下字段：

| 字段 | 含义 |
| --- | --- |
| observation_id | 工具观察记录 ID，不能用于加载研究报告 |
| report_id / artifact_id | 同一个真实研究报告 ID，可传给 load_research_report |
| report_status | 检查点为 PARTIAL；保存候选不代表全部事实已核实 |

### 无效引用可恢复

- load_research_report 对不存在的 ID、误传 observation_id、错误产物类型或其他旅行 ID 返回 UNKNOWN / REPORT_NOT_FOUND，不让预期的引用错误中断整个 SDK 循环。
- 当前旅行内格式损坏的报告返回 UNKNOWN / REPORT_INVALID。
- 错误结果包含当前旅行的 available_reports 和候选评估状态；排除刚读取失败的报告。既不加载其他旅行资料，也不自动把错误引用替换成别的报告。
- Research 提示词说明两类 ID 的区别，并要求使用返回的真实引用恢复。
- 取消、失效租约等检查仍在可恢复错误处理之前执行，不能借恢复逻辑绕过。
- 既有评估及研究时间保护保持生效：后续模型响应超时后，可以恢复此前 Research 保存的完整有效评估，并通过原有 Planning 和独立验证流程交付。

### 诊断与页面

- 报告读取失败新增 tool_diagnostic 事件，保存工具名、错误码、异常类型和可恢复状态。UUID 引用可直接诊断；其他任意输入只记录分类及短哈希。
- 任务最终失败时保存脱敏异常链和源码位置，不保存异常消息、参数、局部变量、请求 URL 或密钥。后续再出现 UserError，可以定位底层异常和发生函数。
- SDK 中断时关闭 Research 尚未结束的遥测跨度，避免留下没有结果的工具/模型事件。
- 页面明确显示“报告引用无效，已返回可用报告供恢复”等状态。

## 验证与运行状态

新增 14 项报告交接回归，覆盖真实引用加载、缓存引用稳定、错误引用、跨旅行隔离、错误产物类型、损坏报告、任意敏感字符串脱敏、事务失败回滚、取消租约、异常链诊断，以及真实 Agents SDK 的模拟模型流程：

1. 保存候选，直接使用返回 report_id，读取并生成可校验计划。
2. 故意传入 observation_id，收到 UNKNOWN 和可用引用后改正，继续规划并通过独立校验发布。
3. 保存有效评估后读取失败，随后研究和最终评估模型响应都超时，仍能恢复真实评估并衔接 Planning。

容器 Python 3.12 全量 **184 passed，无跳过**，含独立 PostgreSQL/Redis 集成；Alembic upgrade/check 通过，无新迁移。前端 vue-tsc / Vite 构建通过，保留已有 chunk 体积提示。

已重建并更新本地 api、worker、web；localhost:8080、API health 和 docs 返回 200。未自动重跑历史任务，也未调用真实 DeepSeek 或高德；真实模型完成率仍需实测确认。
