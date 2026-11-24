# 角色职责修正与一次真实验收

本轮按 Research 提供候选、Planning 取舍编排、Manager 检查派回的职责修改了主流程。真实账号只提交一次普通一日规划，结果为 PARTIAL。最后一次 Manager 审查被本轮新增的阶段额度拦截，尚未完成交付。该问题和过程中发现的近距离路线问题已修复，通过针对性本地回归并加载到本机服务。最终修复后没有再次发起真实规划，完整成功仍待实际验收。

## 代码阅读顺序

1. 从 `backend/app/application/execution.py` 的 `run_workflow()` 开始。这里依次取得草案、保存程序校验、调用 Manager 审查、执行交付或传递返工任务。正常路径可以在一个方法内顺读。
2. `backend/app/application/planning_workflow.py` 的 `advance()` 执行研究、规划和 Manager 的派单。REVISE_PLAN 直接将具体指令、质量结果和真实路线交给 Planning。RESEARCH 将明确的任务类型交给 Research。
3. `backend/app/agents/v2/runtime.py` 定义角色提示词和模型调用。`review_plan()` 是 Manager 的真实审查入口。Research 报告中的地点是候选池，Planning 可以选择其中一部分或换用已有备选。
4. `backend/app/contracts/agent_io.py` 的 `ManagerReview` 定义审查结果。action 为 DELIVER、REVISE_PLAN 或 RESEARCH，另有 summary、instructions、research_purpose。`ResearchTask.purpose` 明确 discover 或 verify。
5. `backend/app/application/manager_review.py` 保留程序交付保护。模型无法覆盖明确 FAIL、路线缺失、地点身份或用户硬约束未确认等问题。

```text
Research 交付候选及备选
    ↓
Planning 从候选取舍编排
    ↓
程序补齐真实路线，保存校验及质量信息
    ↓
Manager 审查草案
    ├─ DELIVER        → 交付
    ├─ REVISE_PLAN    → Planning 按具体问题重排
    └─ RESEARCH       → Research 定向补候选或核事实
```

Manager 最多派回一次，再审后交付或保留明确问题。审查结果绑定具体草案，恢复时复用对应结果。模型原始决定与程序保护后的决定分别保存，界面的执行记录显示审查摘要。

Research 首次提供候选，保留具体游览点及附近餐厅备选。`purpose=verify` 才开展定向网页核实。Planning 使用真实路线反馈换选已有候选。默认行程编排推理配置改为 low，Manager 使用 none 和 1500 输出上限。四项运行时间上限仍为 0。

完整建议行程可以通过现有 COMPLETED / SUGGESTED 通路显示，营业或预约未知项继续逐项展示 UNKNOWN。全部关键规则 PASS 才写入已验证 PlanVersion。交付前仍会再次校验，并检查执行租约和旅行版本。

## 唯一一次真实运行

使用现有用户账号，通过正常鉴权接口提交杭州普通一日游，2026-11-19、09:00–18:00、一人、公交、含午餐，无特殊要求。

- Trip ID 为 `1283b843-6212-475e-8bb3-3056b7234a5d`。
- Run ID 为 `9b42182f-0d14-4872-93c2-78da28eecce1`。
- 结果为 PARTIAL / SUGGESTED，草案已保存，鉴权接口可读取。
- 实际耗时 80.7 秒，输入 25,807、输出 8,036，合计 **33,843 token**。推理和缓存命中已包含在供应商 usage 中，没有重复加总。
- 调用了两次 Planning 和一次实际 Manager 模型审查，第二次 Manager 请求在发送前被本地额度检查拒绝。

[查看本次旅行](http://localhost:8080/trips/1283b843-6212-475e-8bb3-3056b7234a5d) · [结构化结果](planning-role-fix-2026-11-18-results.json)

Research 提供四个候选，分别是灵隐寺、清河坊历史文化特色街区、源兴面馆惠民店、苏小蟹杭州河坊店。Planning 从中采用两个游览点和一家餐厅，未重复安排同一个宽泛景区。

保存的最后草案为灵隐寺 09:00–10:45、源兴面馆午餐 12:15–13:15、清河坊 13:45–17:00。公交转场约 64.33 分钟，餐厅到清河坊的真实步行约 97 米、1.3 分钟，各段有 15 分钟缓冲。最新独立校验没有 FAIL，只剩五项营业或预约 UNKNOWN。仍有一次超过一小时的转场警告，Manager 未完成最终质量审查，不能把此草案计为成功验收。

## 本次暴露的问题及随后修复

第一次路线补齐时，高德返回餐厅到街区的公交方案数为 0，供应商距离为 96 米。程序保留了缺口，审查环节将其派回 Planning。修订后查询到了真实步行路线。现在 `route_acquisition.py` 对明确成功、无公交方案、近距离且策略允许步行的响应，会直接查询或复用真实步行证据。供应商距离只决定是否查询，入库耗时和距离必须来自步行 API。API 错误、远距离、无效公交结果或步行失败都不会伪造路线。

第二次 Manager 审查失败是本轮新增的额度设置不合适。初审已使用 4,029 token，复审保守估算输入 5,522 token，原来复用的 10,000 阶段额度已容不下请求。当时整次任务仍剩 66,157 token。现在 Manager 共享整次任务剩余额度，并由至多两次审查及每次输出上限控制。同时去除了审查输入中重复的需求和多余候选字段。

两处修复已完成本地验证和部署。本次真实运行及其未完成状态保留原样。

## 必要验证

本轮检查集中在角色派单、交付保护、SDK 正常入口、已有草案保存及恢复，相关 53 个回归用例通过。真实运行后新增了 Manager 额度回归 1 个、近距离路线分支 6 个，全部通过。最后再次通过一个已有 SDK 正常入口回放。共覆盖 60 个不同的相关用例，没有运行全量后端套件。

前端类型检查及生产构建通过。真实请求只有本节记录的一次，后续回归使用脚本模型和本地适配器数据，没有新增付费模型或地图调用。项目密钥没有写入报告。
