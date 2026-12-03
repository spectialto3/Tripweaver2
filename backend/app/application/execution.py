from __future__ import annotations

import asyncio
import logging
import re

from sqlalchemy import select

from ..config import get_settings
from ..contracts.trips import ManagerOutcome, PlanDraft, ResearchReport, RunStatus, TripRequirements, Verdict, utcnow
from ..domain.services import PlanDiffService, ValidationEngine
from ..persistence.models import Artifact, PlanVersion, Trip, ValidationRecord
from ..persistence.repository import BudgetExceeded, Conflict, NotFound, aware
from .diagnostics import exception_diagnostics
from .budget_policy import effective_token_budget
from .model_budget import (
    IncompleteModelOutput, ModelRequestBudgetExceeded, admit_request, phase_remaining, remaining_tokens, token_estimate,
)
from .plan_delivery import PlanDelivery
from .planning_workflow import prepare_run_context
from .planning_materials import current_report_ids
from .manager_context import compact_day, draft_revision, draft_view, report_view, state_revision
from . import refinement

logger = logging.getLogger(__name__)


def needs_web_verification(requirements: TripRequirements, user_message: str, checked_draft: dict | None) -> bool:
    """Web research serves the user's explicit request or a concrete blocker."""
    verification_words = r"查(?:一下|一查|证|清|看)?|核实|核验|确认"
    fact_words = r"门票|票价|价格|费用|营业|开放|开门|预约|预订|闭馆|无障碍|轮椅|过敏|忌口|官方"
    clauses = re.split(r"[，。；;\n]", user_message)
    for clause in clauses:
        if re.search(rf"(?:不必|不用|不需要|无需|不要|不再)(?:重新)?(?:{verification_words})", clause):
            continue
        if re.search(rf"(?:{verification_words}).{{0,24}}(?:{fact_words})", clause):
            return True

    web_constraints = {item.id for item in requirements.hard_constraints
                       if item.kind in {"accessibility", "dietary", "other"}}
    if checked_draft is None:
        return bool(requirements.budget or web_constraints)
    for issue in checked_draft.get("blockers", []):
        rule = issue["rule"]
        if rule in web_constraints or (requirements.budget and rule == "budget" and issue["verdict"] == "UNKNOWN"):
            return True
        if rule in {"opening_hours", "reservation"} and issue["verdict"] == "UNKNOWN" and len(issue.get("evidence_ids", [])) > 1:
            return True
    return False


class TripExecutionController:
    def __init__(self, context, runtime):
        self.context, self.runtime = context, runtime
        self.delivery = PlanDelivery(self)

    def validate(self, artifact):
        c = self.context
        plan = PlanDraft.model_validate(artifact["payload"])
        reports = [ResearchReport.model_validate(c.repository.artifact(key, c.trip_id, "research")["payload"]) for key in plan.report_ids]
        trip = c.repository.trip(c.trip_id, c.user_id)
        base = PlanDraft.model_validate(c.repository.artifact(trip["current_plan_id"], c.trip_id, "plan")["payload"]) if trip["current_plan_id"] else None
        run = c.repository.run(c.task_run_id)
        report = ValidationEngine().validate(plan, c.requirements, reports, c.evidence(), base,
                                             planning_reference_at=aware(run["started_at"]) if run["started_at"] else None,
                                             user_id=c.user_id)
        return plan, report

    def register_draft(self, artifact_id, *, discard_best=False):
        """Validate and retain this candidate before the tool returns to Manager."""
        from ..domain.gaps import resolve_plan_gaps
        from ..domain.itinerary_quality import assess_quality

        c = self.context
        artifact = c.repository.artifact(artifact_id, c.trip_id, "plan")
        if artifact["run_id"] != c.task_run_id:
            raise Conflict("只能登记本次执行生成的草案")
        c.repository.stage(c.task_run_id, c.lease, "VALIDATION")
        plan, validation = self.validate(artifact)
        reports = [ResearchReport.model_validate(c.repository.artifact(key, c.trip_id, "research")["payload"])
                   for key in plan.report_ids]
        facts = c.evidence()
        quality = assess_quality(plan, reports, facts)
        gaps = resolve_plan_gaps(plan, reports, facts)
        gap_data = {key: [gap.model_dump(mode="json") for gap in getattr(gaps, key)]
                    for key in ("all_gaps", "resolved", "unresolved", "irrelevant")}
        return self.delivery.record(artifact, plan, validation, quality,
                                    gap_resolution=gap_data, discard_best=discard_best)

    def manager_state(self):
        c = self.context
        state = c.repository.workflow_state(c.task_run_id)
        reports = [report_view(c.repository.artifact(key, c.trip_id, "research")) for key in current_report_ids(c)]
        inspections = state.get("manager_inspections", {})
        from .visit_conditions import context_conditions, verification_pending
        latest_id = (state.get("latest_plan") or {}).get("artifact_id")
        latest_plan = PlanDraft.model_validate(c.repository.artifact(latest_id, c.trip_id, "plan")["payload"]) if latest_id else None
        access = [row for key in current_report_ids(c)
                  for row in context_conditions(c, c.repository.artifact(key, c.trip_id, "research")["payload"], plan=latest_plan)]
        pending_access = verification_pending(c, access)
        drafts = {}
        for key in ("latest_plan", "best_deliverable"):
            saved = state.get(key)
            if saved is None:
                drafts[key] = None
            elif key == "best_deliverable" and (drafts.get("latest_plan") or {}).get("artifact_id") == saved["artifact_id"]:
                drafts[key] = {"artifact_id": saved["artifact_id"], "revision": drafts["latest_plan"]["revision"],
                               "same_as": "latest_plan"}
            else:
                plan = c.repository.artifact(saved["artifact_id"], c.trip_id, "plan")["payload"]
                drafts[key] = draft_view(saved, plan, inspections.get(saved["artifact_id"]))
        view = {"reports": reports, "report_history_ids": state.get("report_ids", []), "budgets": c.budget_state(),
                "visit_conditions": access, "visit_verification_targets": pending_access,
                **drafts, "refinement": state.get("refinement", {}),
                "research_recovery": state.get("research_recovery"),
                "needs_web_verification": needs_web_verification(
                    c.requirements, c.repository.run(c.task_run_id)["input"], state.get("latest_plan")) or bool(pending_access),
                "research_allowed": not state.get("reuse_reports_only", False)}
        view["revision"] = state_revision(view)
        reviewed = state.get("manager_trip_inspection", {})
        view["inspection_progress"] = {
            "current_revision_reviewed": reviewed.get("revision") == view["revision"],
            "unchanged_trip_reads": reviewed.get("unchanged_reads", 0) if reviewed.get("revision") == view["revision"] else 0,
        }
        return view

    def inspect_trip(self):
        """A refreshed snapshot already contains the state; return its reference."""
        c = self.context
        view = self.manager_state()
        prior = c.repository.workflow_state(c.task_run_id).get("manager_trip_inspection", {})
        unchanged = prior.get("revision") == view["revision"]
        c.repository.update_workflow(c.task_run_id, c.lease, manager_trip_inspection={
            "revision": view["revision"], "unchanged_reads": prior.get("unchanged_reads", 0) + 1 if unchanged else 0})
        return {"status": "UNCHANGED" if unchanged else "OK", "revision": view["revision"],
                "state_reference": "trip_state",
                "message": "当前状态已在 trip_state 中；没有新资料时，请依据已读检查决定下一步。"}

    def inspect_plan(self, artifact_id, day_offset=0, issue_offset=0):
        c = self.context
        state = c.repository.workflow_state(c.task_run_id)
        allowed = [state.get(key) for key in ("latest_plan", "best_deliverable")]
        snapshot = next((row for row in allowed if row and row["artifact_id"] == artifact_id), None)
        if snapshot is None or day_offset < 0 or issue_offset < 0:
            return {"status": "REJECTED", "reason": "只能读取当前或保留草案，分页偏移不能为负。"}
        plan = c.repository.artifact(artifact_id, c.trip_id, "plan")["payload"]
        revision = draft_revision(snapshot, plan)
        inspections = state.get("manager_inspections", {})
        inspection = inspections.get(artifact_id, {})
        if inspection.get("revision") != revision:
            inspection = {"revision": revision, "pages": {}, "days": {}, "unchanged_reads": 0}
        page_key = f"{day_offset}:{issue_offset}"
        issues = snapshot["validation"]["issues"] + snapshot["quality"].get("issues", [])
        page = {"day_offset": day_offset, "issue_offset": issue_offset,
                "next_day_offset": day_offset + 5 if day_offset + 5 < len(plan["days"]) else None,
                "next_issue_offset": issue_offset + 20 if issue_offset + 20 < len(issues) else None}
        already_read = page_key in inspection["pages"]
        if already_read:
            inspection["unchanged_reads"] += 1
        else:
            inspection["pages"] = {**inspection["pages"], page_key: page}
            inspection["days"] = {**inspection["days"], **{
                day["date"]: compact_day(day) for day in plan["days"][day_offset:day_offset + 5]}}
        # Retain only available drafts; historical artifacts remain in storage.
        ids = {row["artifact_id"] for row in allowed if row}
        c.repository.update_workflow(c.task_run_id, c.lease, manager_inspections={
            **{key: value for key, value in inspections.items() if key in ids}, artifact_id: inspection})
        reference = "trip_state.latest_plan" if (state.get("latest_plan") or {}).get("artifact_id") == artifact_id else "trip_state.best_deliverable"
        if already_read:
            return {"status": "UNCHANGED", "artifact_id": artifact_id, "revision": revision,
                    "state_reference": reference, **page,
                    "message": "该页已读取且草案与检查未变化；已读日程和检查要点保留在状态中。"}
        return {"status": "OK", "artifact_id": artifact_id, "revision": revision,
                "days": plan["days"][day_offset:day_offset + 5],
                "issues": issues[issue_offset:issue_offset + 20], **page}

    def record_refinement(self, action, instructions, artifact_id):
        refinement.complete(self.context, action, instructions, artifact_id)

    def refinement_rejection(self, action, instructions, *, purpose="discover", planning_input=None, final_only=False):
        """Admit a proposal from Manager. Only Manager chooses which tool to call."""
        c = self.context
        state = c.repository.workflow_state(c.task_run_id)
        if action == "research" and state.get("reuse_reports_only"):
            return "用户限定沿用已有资料，本轮不能重新研究。"
        latest = state.get("latest_plan")
        if action == "research" and purpose == "verify" and not self.manager_state()["needs_web_verification"]:
            return "本次没有须网页核验的用户要求或证据冲突。常规营业、预约和价格未知作为出发前提醒。"
        if not latest:
            return None  # Initial exploration and first draft use the normal tool budgets.
        if reason := refinement.rejection(c, action, instructions):
            return reason
        if not instructions or not any(str(item).strip() for item in instructions):
            return "返工必须说明要修的具体问题和预期改动。"
        # Manager may also notice qualitative issues absent from program warnings.
        if action == "planning" and not state.get("report_ids"):
            return "缺少可供 Planning 使用的候选报告。"

        settings = get_settings()
        budgets = c.budget_state()
        if action == "research":
            if purpose == "verify":
                if not settings.tavily_api_key or budgets["web_remaining"] <= 0:
                    return "本次没有可用的网页核验额度。"
            elif budgets["search_remaining"] <= 0 or budgets["http_remaining"] <= 0:
                return "本次没有可用的地点查询额度。"

        # Candidate discovery leaves capacity for a new arrangement. Pure fact
        # verification can recheck the same draft and needs no Planning reserve.
        plan_input = planning_input if planning_input is not None else {
            "requirements": c.requirements.model_dump(mode="json"),
            "reports": [c.repository.artifact(key, c.trip_id, "research")["payload"]
                        for key in current_report_ids(c)],
            "instructions": instructions,
        }
        from .model_budget import protected_tokens, output_tokens_for
        closing_cost = protected_tokens(c, "planning_final")
        planned_cost = 0
        if action == "planning" or purpose == "discover":
            try:
                admitted = admit_request(c, plan_input, phase="repair_final" if final_only else "repair",
                                         requested_output=output_tokens_for("repair"))
            except ModelRequestBudgetExceeded:
                return "规划返工额度不足，请交付已保存的最好版本。"
            planned_cost = admitted.estimated_input + admitted.max_output_tokens
        research_cost = 0
        if action == "research":
            phase = "verification" if purpose == "verify" else "discovery"
            research_cost = token_estimate({"instructions": instructions, "research_state": c.research_state()}) + 2000
            if phase_remaining(c, phase) < research_cost:
                return "定向研究额度不足，请交付已保存的最好版本。"
        if remaining_tokens(c) < planned_cost + research_cost + closing_cost:
            return "剩余额度不足以完成本次返工和最终审查，请交付已保存的最好版本。"
        refinement.begin(c, action, instructions)
        return None

    def _recover_unchecked_draft(self):
        """A restart between saving a plan and checking it must keep the saved work."""
        c = self.context
        latest = self.delivery.latest() or {}
        plans = [row for row in c.repository.artifacts(c.trip_id, "plan") if row["run_id"] == c.task_run_id]
        if plans and plans[-1]["id"] != latest.get("artifact_id"):
            self.register_draft(plans[-1]["id"])

    def finish_manager(self, outcome=None, *, failure=None):
        """Finish or fall back to the best eligible version without delegating more work."""
        c = self.context
        if not failure or failure["code"] not in {"EXECUTION_CONFLICT", "RUN_TIMEOUT"}:
            try:
                self._recover_unchecked_draft()
            except (NotFound, ValueError):
                # A malformed later draft must not hide a previously checked plan.
                if failure is None:
                    raise
            if saved := self.delivery.best():
                artifact, plan, validation = saved
                summary = outcome.summary if outcome and outcome.plan_id == artifact["id"] else None
                if validation.verdict == Verdict.PASS:
                    if self.publish(artifact, failure=failure, summary=summary).verdict == Verdict.PASS:
                        return
                if self.complete_suggestion(artifact, summary or f"已保存建议行程：{plan.title}。", failure=failure):
                    return
        latest = self.delivery.latest()
        if outcome and outcome.status == "ASK_USER" and not latest:
            status = RunStatus.WAITING_USER
        elif latest:
            status = RunStatus.PARTIAL
            if not failure or failure["code"] not in {"EXECUTION_CONFLICT", "RUN_TIMEOUT"}:
                if c.repository.workflow_state(c.task_run_id).get("best_deliverable") or latest["eligible"]:
                    self.register_draft(latest["artifact_id"], discard_best=True)
            outcome = ManagerOutcome(status="PARTIAL", plan_id=latest["artifact_id"],
                                     summary="已保留草案，请先处理校验中标出的阻碍。", questions=[])
        else:
            partial = any(row["run_id"] == c.task_run_id for row in c.repository.artifacts(c.trip_id))
            status = RunStatus.PARTIAL if partial or outcome and outcome.status == "PARTIAL" else RunStatus.FAILED
            if outcome and outcome.status == "PLAN_READY":
                outcome = ManagerOutcome(status="UNABLE", summary="没有可交付的草案。", questions=[])
        c.repository.finish(c.task_run_id, c.lease, status,
                            outcome.model_dump(mode="json") if outcome else None,
                            failure["message"] if failure else None, failure)

    def complete_suggestion(self, artifact, summary, *, failure=None):
        """Complete a saved suggestion while retaining its UNKNOWN verdict."""
        c = self.context
        plan, validation = self.validate(artifact)
        if not self.delivery.is_deliverable(plan, validation):
            return False
        with c.repository.transaction() as session:
            run = c.repository.guard(session, c.task_run_id, c.lease)
            trip = session.scalar(select(Trip).where(Trip.id == c.trip_id).with_for_update())
            if trip.revision != run.base_revision or trip.current_plan_id != plan.base_plan_id:
                raise Conflict("旅行版本已变更，拒绝覆盖")
            if artifact["run_id"] != c.task_run_id:
                raise Conflict("只能交付本次执行生成的建议行程")
            session.add(ValidationRecord(run_id=run.id, artifact_id=artifact["id"], payload=validation.model_dump(mode="json")))
            run.status, run.lease, run.artifact_id = RunStatus.COMPLETED, None, artifact["id"]
            display = self.delivery.display_snapshot(run.workflow_state or {}, artifact["id"])
            run.workflow_state = {**(run.workflow_state or {}), **display, "phase": "TERMINAL", "delivery_level": "SUGGESTED"}
            run.outcome = {"status": "PLAN_READY", "summary": summary, "plan_id": artifact["id"], "questions": []}
            c.repository.event(session, run.id, "finished", {"status": "COMPLETED", "outcome": run.outcome, "failure": failure})
        return True

    def publish(self, artifact, *, failure=None, summary=None):
        c = self.context
        # Revalidate immediately before the transaction, including freshness and original requirements.
        plan, report = self.validate(artifact)
        if report.verdict != Verdict.PASS:
            return report
        with c.repository.transaction() as s:
            run = c.repository.guard(s, c.task_run_id, c.lease)
            trip = s.scalar(select(Trip).where(Trip.id == c.trip_id).with_for_update())
            if trip.revision != run.base_revision or trip.current_plan_id != plan.base_plan_id:
                raise Conflict("旅行版本已变更，拒绝覆盖")
            if artifact["run_id"] != c.task_run_id:
                raise Conflict("不能直接发布其他执行任务的草案")
            record = ValidationRecord(run_id=run.id, artifact_id=artifact["id"], payload=report.model_dump(mode="json"))
            s.add(record)
            s.flush()
            base = s.get(Artifact, trip.current_plan_id).payload if trip.current_plan_id else None
            version = PlanVersion(trip_id=trip.id, run_id=run.id, version=trip.current_version + 1,
                                  artifact_id=artifact["id"], validation_id=record.id, payload=plan.model_dump(mode="json"),
                                  diff=PlanDiffService.compare(base, plan.model_dump(mode="json")))
            s.add(version)
            trip.current_version += 1
            trip.current_plan_id = artifact["id"]
            trip.revision += 1
            run.stage, run.status, run.lease = "PUBLISH", "COMPLETED", None
            run.artifact_id = artifact["id"]
            display = self.delivery.display_snapshot(run.workflow_state or {}, artifact["id"])
            run.workflow_state = {**(run.workflow_state or {}), **display, "phase": "TERMINAL", "delivery_level": "VERIFIED"}
            run.outcome = {"status": "PLAN_READY", "summary": summary or plan.title, "plan_id": artifact["id"], "questions": []}
            c.repository.event(s, run.id, "published", {"version": trip.current_version, "plan_id": artifact["id"]})
            c.repository.event(s, run.id, "finished", {"status": "COMPLETED", "outcome": run.outcome, "failure": failure})
        return report

    async def execute(self):
        c = self.context
        try:
            missing = c.requirements.missing()
            if missing:
                names = {"destination": "目的地", "start_date": "出发日期", "days": "结束日期或天数", "travelers": "同行人数"}
                outcome = ManagerOutcome(status="ASK_USER", summary="需要补齐必要旅行信息", questions=["请补充：" + "、".join(names[k] for k in missing)])
                c.repository.finish(c.task_run_id, c.lease, RunStatus.WAITING_USER, outcome.model_dump(mode="json"))
                return
            from .requirements import planning_time_questions
            run = c.repository.run(c.task_run_id)
            time_questions = planning_time_questions(c.requirements, aware(run["started_at"])) if run["started_at"] else []
            if time_questions:
                outcome = ManagerOutcome(status="ASK_USER", summary="本次开始时间已经过去，请确认可执行的出发时刻。", questions=time_questions)
                c.repository.finish(c.task_run_id, c.lease, RunStatus.WAITING_USER, outcome.model_dump(mode="json"))
                return
            deadline = c.repository.run(c.task_run_id)["deadline_at"]
            remaining = max(0.01, (aware(deadline) - utcnow()).total_seconds()) if deadline is not None else None
            async with asyncio.timeout(remaining):
                intent = prepare_run_context(c)
                if isinstance(intent, ManagerOutcome):
                    self.finish_manager(intent)
                    return
                self._recover_unchecked_draft()
                outcome = await self.runtime.run_manager(self, intent)
                self.finish_manager(outcome)
        except asyncio.CancelledError:
            # Worker shutdown preserves RUNNING + lease; recovery starts from durable artifacts.
            raise
        except Exception as exc:
            partials = [a for a in c.repository.artifacts(c.trip_id) if a["run_id"] == c.task_run_id]
            # Do not persist external exception strings that may contain credentials.
            run = c.repository.run(c.task_run_id)
            if isinstance(exc, TimeoutError):
                code, error = "RUN_TIMEOUT", "任务达到运行时间上限，已停止本次执行；已保存的阶段资料可继续查看。"
            elif isinstance(exc, BudgetExceeded):
                counters = run["counters"]
                if counters.get("model_input_tokens", 0) + counters.get("model_output_tokens", 0) >= effective_token_budget(c):
                    code, error = "MODEL_TOKEN_BUDGET_EXCEEDED", "模型累计 token 预算已耗尽，已保存阶段资料；请查看具体缺口后继续调整。"
                elif isinstance(exc, ModelRequestBudgetExceeded):
                    code, error = "MODEL_REQUEST_BUDGET_INSUFFICIENT", "本次模型请求或阶段的 token 余量不足，已保留草案与验证结果。"
                else:
                    code, error = "CALL_BUDGET_EXCEEDED", "Agent 调用次数预算已耗尽，请查看阶段结果后继续调整。"
            elif isinstance(exc, IncompleteModelOutput):
                code, error = "MODEL_OUTPUT_INCOMPLETE", "模型未返回完整结构化结果，实际用量已记录；已保存的行程与验证结果仍可查看。"
            elif isinstance(exc, Conflict):
                code, error = "EXECUTION_CONFLICT", "旅行版本或执行租约已变化，本次执行已停止。"
            else:
                provider_error = exc
                while provider_error is not None and not hasattr(provider_error, "diagnostic"):
                    provider_error = provider_error.__cause__ or provider_error.__context__
                if provider_error is not None:
                    if getattr(provider_error, "code", None) == "MODEL_BALANCE_INSUFFICIENT":
                        code, error = "MODEL_BALANCE_INSUFFICIENT", "模型服务账户余额不足，请为当前 API Key 对应平台充值后继续；已保存行程仍可查看。"
                    else:
                        code, error = "MODEL_REQUEST_INCOMPATIBLE", "模型拒绝请求格式，请检查模型与结构化输出能力；原样重试不会解决。"
                else:
                    code, error = "EXECUTION_ERROR", f"执行失败（{type(exc).__name__}），请检查配置或重试"
            failure = {"code": code, "message": error, "stage": run["stage"],
                       "elapsed_seconds": round((utcnow() - aware(run["started_at"])).total_seconds(), 1),
                       "recoverable": code not in ("EXECUTION_CONFLICT", "MODEL_REQUEST_INCOMPATIBLE"), "partial_artifact_ids": [a["id"] for a in partials][-12:],
                       "diagnostics": exception_diagnostics(exc)}
            if code == "MODEL_REQUEST_BUDGET_INSUFFICIENT":
                failure["diagnostics"].update(phase=exc.phase, estimated_input_tokens=exc.estimated_input,
                                              remaining_tokens=exc.remaining)
            try:
                self.finish_manager(failure=failure)
            except (Conflict, NotFound, ValueError):
                # Another task may already own this trip or the lease has expired.
                status = RunStatus.PARTIAL if partials else RunStatus.FAILED
                c.repository.finish(c.task_run_id, c.lease, status, error=error, failure=failure)
            logger.warning("Trip execution ended run_id=%s error_type=%s", c.task_run_id, type(exc).__name__)
