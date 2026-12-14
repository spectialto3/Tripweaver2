"""Authoritative request preparation and compatibility for earlier workflow records."""
import json
import re
from datetime import timedelta
from ..config import get_settings
from ..contracts.trips import (
    ArtifactRef, CandidateChoice, CardBoardEdits, ManagerOutcome, PlanDraft, PlanningTask,
    ResearchReport, ResearchSelection, ResearchTask, TripRequirements, utcnow,
)
from ..persistence.repository import NotFound, digest
from .plan_assembler import revision_intent, requested_days


def verified_fact_state(c, issues=None):
    """A new report, receipt or ID is not new applicable verified evidence."""
    from ..domain.evidence_requirements import FactCodec
    now = utcnow()
    req = c.requirements
    dates = [req.start_date + timedelta(days=i) for i in range(req.days or 0)] if req.start_date else []
    fields = None
    if issues is not None:
        fields = set()
        aliases = {"last_admission": {"opening_hours"}, "budget": {"cost"},
                   "reservation_channel": {"reservation", "reservation_channel"},
                   "reservation_window": {"reservation", "reservation_window"}}
        for issue in issues:
            rule = issue.get("rule", "")
            if rule == "evidence":
                fields = None  # A missing evidence reference may need a POI identity.
                break
            if rule == "research_gap":
                match = re.search(r"字段\s+([a-z_]+)\b", issue.get("message", ""))
                rule = match.group(1) if match else rule
            fields.update(aliases.get(rule, {rule}))
    result = set()
    for fact in c.evidence().values():
        if (fact.field == "weather" or fields is not None and fact.field not in fields
                or issues is None and fact.field == "poi" or not fact.fresh(now)):
            continue
        if dates and not any(FactCodec.supports_date(fact, on) for on in dates):
            continue
        value = fact.payload
        if value is None:
            try:
                value = json.loads(fact.value)
            except (ValueError, TypeError):
                value = fact.value
        result.add((fact.entity_id, fact.field, json.dumps(value, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")), tuple(sorted(str(on) for on in fact.applies_on))))
    return result


def supplement_questions(c, state, issues):
    """Send each canonical obligation once, retaining unmatched rule feedback."""
    gaps = [dict(gap) for gap in (state.get("gap_resolution") or {}).get("unresolved", [])
            if gap.get("critical") and gap.get("field") != "route"]
    if not gaps:
        return [issue["message"] for issue in issues]
    scopes = {(gap["field"], gap.get("entity_id"), gap.get("date")) for gap in gaps}
    gap_messages = {f"{gap['message']}（字段 {gap['field']} · 地点 {gap.get('entity_id') or '本次所选地点'} · 日期 {gap.get('date') or '实际安排日期'}）"
                    for gap in gaps}
    activities = {}
    if state.get("plan_id"):
        plan = c.repository.artifact(state["plan_id"], c.trip_id, "plan")["payload"]
        activities = {activity["id"]: (activity["place_id"], day["date"])
                      for day in plan["days"] for activity in day["activities"]}
    messages = []
    for issue in issues:
        if issue.get("rule") == "research_gap" and issue["message"] in gap_messages:
            continue
        targets = [activities.get(key) for key in issue.get("activity_ids", [])]
        if targets and all(target and (issue.get("rule"), *target) in scopes for target in targets):
            # Keep a precise conflict/parse diagnostic on its canonical gap,
            # rather than adding a second question about the same obligation.
            for gap in gaps:
                if (gap["field"], gap.get("entity_id"), gap.get("date")) in {(issue.get("rule"), *target) for target in targets}:
                    notes = gap.setdefault("validation_notes", [])
                    if issue["message"] not in notes:
                        notes.append(issue["message"])
            continue
        messages.append(issue["message"])
    return [json.dumps(gap, ensure_ascii=False) for gap in gaps] + messages


def requests_time_edits(message):
    return bool(re.search(r"(?:只|仅)(?:调整|修改|修复|改|修)(?:一下)?(?:时段|时间|交通衔接|路线衔接)|修复(?:交通衔接|路线衔接)", message))


def research_reuse_intent(message, *, exact_time=False):
    """Negated place changes do not turn a time repair into rediscovery."""
    positive = re.sub(r"(?:不要|无需|不用|不再|不)(?:更换|替换|换|调整|改变|重新(?:选择|挑选|选))[^，。；;\n]{0,12}?(?:地点|景点|餐厅|酒店|候选)", "", message)
    positive = re.sub(r"(?:地点|景点|餐厅|酒店)(?:保持)?不变|保持(?:原有|已有|现有)?(?:地点|景点|餐厅|酒店)", "", positive)
    change_places = bool(re.search(r"更换|替换|换成|换为|改去|换一家|换个|重新(?:选择|挑选|选)|(?:换|新增|增加|移除|删除|取消|另选|调整|改变)(?:地点|景点|餐厅|酒店|候选)|(?:其他|别的)餐厅", positive))
    timing_only = requests_time_edits(message)
    no_research = bool(re.search(r"(?:不|不要|无需|不用|不再)(?:重新)?(?:研究|搜索|补查|查资料)", message))
    reuse = bool(exact_time or timing_only or no_research or re.search(r"(?:复用|使用)(?:已有|现有|已保存|之前)?研究", message))
    supplement_text = re.sub(r"(?:不|不要|无需|不用|不再)(?:重新)?(?:补查|核实)", "", message)
    wants_fact_check = bool(re.search(r"(?:请|需要|同时|并|继续).{0,8}(?:补查|补充核实)|(?:补查|核实).{0,12}(?:字段|营业|预约|事实)", supplement_text))
    return reuse and not change_places, (timing_only or no_research) and not wants_fact_check


def restore_base_research(c, base):
    """Reuse same-scope reports and their real selection without a model call."""
    from ..domain.research import apply_selection
    try:
        reports = [c.repository.artifact(key, c.trip_id, "research") for key in base.report_ids]
        if not reports or any(TripRequirements.model_validate(c.repository.run(report["run_id"])["requirements"]) != c.requirements
                              for report in reports):
            return False
        selections = [report["payload"].get("candidate_selection") for report in reports if report["payload"].get("candidate_selection")]
        if not selections:
            return False
        selection = ResearchSelection.model_validate(selections[-1])
        pool = apply_selection(c.requirements, c.candidate_pool(), selection)
        required = {activity.place_id for day in base.days for activity in day.activities}
        selected = {place.id for place in pool["places"]}
        if not pool["discovery_complete"] or not required <= selected:
            return False
        places = {place["id"]: place for report in reports for place in report["payload"]["places"]}
        facts, now = c.evidence(), utcnow()
        if any(pid not in places or not any(key in facts and facts[key].field == "poi"
               and facts[key].entity_id == pid and facts[key].fresh(now) for key in places[pid]["evidence_ids"])
               for pid in required | selected):
            return False
        c.record_selection(selection)
        return True
    except (NotFound, ValueError):
        return False


def _card_edits_changed_dates(card_edits: CardBoardEdits, base: PlanDraft | None, requirements: TripRequirements) -> list[str]:
    valid_dates = {
        str(requirements.start_date + timedelta(days=i))
        for i in range(requirements.days or 0)
    } if requirements.start_date else set()
    if not card_edits.days:
        return sorted(valid_dates)
    base_by_date = {
        str(day.date): [(act.place_id, act.kind) for act in day.activities]
        for day in (base.days if base else [])
    }
    changed = []
    for staged_day in card_edits.days:
        day_str = str(staged_day.date)
        if valid_dates and day_str not in valid_dates:
            continue
        staged_seq = [(item.place_id or item.custom_query, item.kind) for item in staged_day.items]
        if base is None or base_by_date.get(day_str) != staged_seq:
            changed.append(day_str)
    return sorted(set(changed)) or sorted(valid_dates)


def restore_card_board_research(c, base: PlanDraft | None, card_edits: CardBoardEdits) -> list[str] | None:
    """Reuse prior trip POIs for dragged-in real cards without triggering fresh Research."""
    from ..domain.research import apply_selection
    if any(not item.place_id for day in card_edits.days for item in day.items):
        return None
    if base is None or base.requirements != c.requirements:
        return None
    staged_ids = {item.place_id for day in card_edits.days for item in day.items if item.place_id}
    if not staged_ids:
        return None
    try:
        reports = [c.repository.artifact(key, c.trip_id, "research") for key in base.report_ids]
        if not reports:
            return None
        selections = [
            report["payload"].get("candidate_selection")
            for report in reports
            if report["payload"].get("candidate_selection")
        ]
        if not selections:
            return None
        selection = ResearchSelection.model_validate(selections[-1])
        base_pool = c.candidate_pool()
        available = {place.id: place for place in base_pool["available_places"]}
        if not staged_ids <= set(available):
            return None

        facts, now = c.evidence(), utcnow()
        def _has_fresh_poi(pid: str) -> bool:
            place = available.get(pid)
            return bool(place and any(
                key in facts and facts[key].field == "poi" and facts[key].entity_id == pid and facts[key].fresh(now)
                for key in place.evidence_ids
            ))

        existing_map = {choice.place_id: choice for choice in selection.candidates}
        needs_extended_report = any(
            pid not in existing_map or existing_map[pid].usage != "visitable_stop"
            for pid in staged_ids
        )
        if not needs_extended_report:
            return base.report_ids if restore_base_research(c, base) else None

        updated_choices = list(selection.candidates)
        for pid in sorted(staged_ids):
            if pid in existing_map:
                updated_choices = [
                    choice.model_copy(update={"usage": "visitable_stop"}) if choice.place_id == pid else choice
                    for choice in updated_choices
                ]
            else:
                updated_choices.append(
                    CandidateChoice(
                        place_id=pid,
                        reason="用户通过卡片看板手动拖入行程",
                        usage="visitable_stop",
                        entry_kind="unknown",
                    )
                )
        updated_selection = selection.model_copy(update={"candidates": updated_choices})
        pool = apply_selection(c.requirements, base_pool, updated_selection)
        selected_ids = {place.id for place in pool["places"]}
        if not pool["discovery_complete"] or not staged_ids <= selected_ids:
            return None
        if any(not _has_fresh_poi(pid) for pid in staged_ids | selected_ids):
            return None

        c.record_selection(updated_selection)
        latest_payload = reports[-1]["payload"]
        chosen_ids = {place.id for place in pool["places"]}
        report_facts = [
            f for f in facts.values()
            if f.entity_id in chosen_ids or f.field in ("weather", "route")
        ]
        merged_report = ResearchReport(
            goal=latest_payload.get("goal") or "沿用卡片看板候选重规划",
            summary=latest_payload.get("summary") or "沿用已有研究候选并纳入用户拖入的真实地点。",
            places=pool["places"],
            facts=report_facts,
            missing_facts=list(latest_payload.get("missing_facts", [])),
            candidate_selection=updated_selection,
            gaps=list(latest_payload.get("gaps", [])),
        )
        saved = c.repository.save_artifact(
            c.task_run_id,
            c.lease,
            "research",
            digest(["card_board_reuse", sorted(chosen_ids), base.report_ids]),
            merged_report.model_dump(mode="json"),
        )
        return [saved["id"]]
    except (NotFound, ValueError):
        return None


def prepare_run_context(c):
    """Load authoritative request boundaries and eligible prior research for the Manager."""
    c.check()
    constraints = c.requirements.hard_constraints
    keep = {item.value.strip() for item in constraints if item.kind == "keep"}
    exclude = {item.value.strip() for item in constraints if item.kind == "exclude"}
    if keep & exclude:
        return ManagerOutcome(status="ASK_USER", summary="必去地点与排除地点存在冲突。",
                              questions=["请在需求表单中确认冲突地点应保留还是排除，再提交。"])
    state = c.repository.workflow_state(c.task_run_id)
    message = (state.get("revision_intent") or {}).get("goal")
    if message is None:
        message = c.repository.run(c.task_run_id)["input"]
    if any(day < 1 or day > (c.requirements.days or 0) for day in requested_days(message)):
        return ManagerOutcome(status="ASK_USER", summary="指定修改的日期超出当前行程范围。",
                              questions=["请确认需要修改第几天；如需增加天数，请在表单中修改日期并确认。"])
    intent = state.get("revision_intent")
    if intent is None:
        run = c.repository.run(c.task_run_id)
        raw_card_edits = state.get("card_edits")
        card_edits = CardBoardEdits.model_validate(raw_card_edits) if raw_card_edits else None
        current = c.repository.trip(c.trip_id, c.user_id)["current_plan_id"]
        earlier = [a for a in c.repository.artifacts(c.trip_id, "plan") if a["run_id"] != c.task_run_id]
        draft_id = None
        if card_edits and card_edits.base_artifact_id:
            try:
                c.repository.artifact(card_edits.base_artifact_id, c.trip_id, "plan")
                if not current:
                    draft_id = card_edits.base_artifact_id
            except NotFound:
                pass
        if not current and not draft_id and earlier:
            previous = c.repository.run(earlier[-1]["run_id"])
            selected = (previous.get("outcome") or {}).get("plan_id") or previous.get("artifact_id")
            previous_ids = {a["id"] for a in earlier if a["run_id"] == previous["id"]}
            draft_id = selected if selected in previous_ids else earlier[-1]["id"]
        base = PlanDraft.model_validate(c.repository.artifact(current or draft_id, c.trip_id, "plan")["payload"]) if current or draft_id else None
        intent = revision_intent(c.requirements, run["input"], base)
        intent["base_plan_id"] = current
        intent["base_draft_id"] = draft_id
        intent["prior_report_ids"] = base.report_ids if base else []
        if card_edits is not None:
            intent["changed_dates"] = _card_edits_changed_dates(card_edits, base, c.requirements)
            intent["card_edits"] = card_edits.model_dump(mode="json")
        state = c.repository.update_workflow(c.task_run_id, c.lease, revision_intent=intent, phase="READY")
        if card_edits is not None:
            reused_ids = restore_card_board_research(c, base, card_edits)
            if reused_ids:
                state = c.repository.update_workflow(
                    c.task_run_id, c.lease,
                    report_ids=reused_ids,
                    current_research_report_id=reused_ids[-1],
                    reuse_reports_only=True,
                    research_reused=True,
                    research_closed=True,
                    phase="READY",
                )
        else:
            reuse, reports_only = research_reuse_intent(run["input"], exact_time=bool(intent.get("target_start_time")))
            if base and base.requirements == c.requirements and reuse:
                if restore_base_research(c, base):
                    state = c.repository.update_workflow(c.task_run_id, c.lease, report_ids=base.report_ids,
                                                         reuse_reports_only=reports_only, research_reused=True,
                                                         time_edits_only=requests_time_edits(run["input"]), phase="READY")
                elif reports_only:
                    return ManagerOutcome(status="PARTIAL", summary="已有研究的范围、候选或地点证据已不满足安全复用条件；已保留原草案，未重新启动研究。",
                                          plan_id=current or draft_id, questions=[])
            elif reuse and reports_only:
                return ManagerOutcome(status="PARTIAL", summary="当前需求与已有草案不一致，无法仅调整时段；未重新启动研究。",
                                      questions=[])
        if not base and re.search(r"继续生成|使用已保存|复用研究", run["input"]):
            from ..domain.research import apply_selection
            candidates = [a for a in c.repository.artifacts(c.trip_id, "research")
                          if a["run_id"] != c.task_run_id and not a["idempotency_key"].startswith("checkpoint:")
                          and a["payload"].get("candidate_selection")]
            for report in reversed(candidates):
                prior = c.repository.run(report["run_id"])
                if prior["requirements"] != run["requirements"]:
                    continue
                try:
                    pool = apply_selection(c.requirements, c.candidate_pool(), ResearchSelection.model_validate(report["payload"]["candidate_selection"]))
                except ValueError:
                    continue
                facts = c.evidence()
                if pool["discovery_complete"] and all(any(key in facts and facts[key].fresh(utcnow()) for key in p.evidence_ids) for p in pool["places"]):
                    state = c.repository.update_workflow(c.task_run_id, c.lease, report_ids=[report["id"]], phase="READY")
                    break
    return intent


class PlanningWorkflow:
    """Compatibility for historical recovery checks. The SDK Manager owns active delegation."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.context = runtime.context

    async def advance(self, feedback=None):
        c, runtime = self.context, self.runtime
        c.check()
        intent = prepare_run_context(c)
        if isinstance(intent, ManagerOutcome):
            return intent
        state = c.repository.workflow_state(c.task_run_id)
        if feedback is None:
            feedback = state.get("pending_feedback")
        elif feedback:
            state = c.repository.update_workflow(c.task_run_id, c.lease, pending_feedback=feedback,
                                                  pending_feedback_plan_id=state.get("plan_id"))
        c.repository.consume(c.task_run_id, c.lease, "workflow", 3)
        report_ids = state.get("report_ids", [])
        if feedback and feedback.get("kind") == "manager":
            # Manager assigns the next agent. Planning retains all candidates
            # unless Manager explicitly requests more exploration or facts.
            if feedback["manager_action"] == "RESEARCH":
                runtime.allow_research_recovery = True
                c.repository.update_workflow(c.task_run_id, c.lease, research_closed=False)
                report_ids = await self.research(intent, report_ids, feedback["instructions"],
                                                 purpose=feedback.get("research_purpose", "discover"))
        elif feedback and feedback.get("kind") != "quality":
            issues = feedback.get("issues", [])
            unknown = [i for i in issues if i["verdict"] == "UNKNOWN"]
            failures = [i for i in issues if i["verdict"] == "FAIL"]
            # Route gaps are resolved by deterministic route acquisition, not
            # by official-web research.
            planning_rules = {"route", "cross_day_route", "route_identity", "schedule", "cross_day_schedule",
                              "timezone", "revision", "dates", "activity_identity", "coverage"}
            def belongs_to_planning(issue):
                return (issue.get("rule") in planning_rules
                        or issue.get("rule") == "research_gap" and re.search(r"字段\s+route\b", issue.get("message", "")))
            research_unknown = [i for i in unknown if not belongs_to_planning(i)]
            facts_before = verified_fact_state(c, research_unknown)
            web_available = bool(get_settings().tavily_api_key and (get_settings().auto_trust_government_sources or get_settings().verified_source_domains.strip()))
            researchable = [i for i in research_unknown if web_available or i.get("rule") in {"poi", "evidence"}]
            if researchable:
                budgets = c.budget_state()
                # Research owns its own allowance. A previous planning request
                # must not erase the capacity reserved for critical fact repair.
                web_ready = web_available and budgets["web_remaining"] > 0
                poi_ready = budgets["search_remaining"] > 0 and budgets["http_remaining"] > 0
                researchable = [i for i in researchable if web_ready or i.get("rule") in {"poi", "evidence"} and poi_ready]
                research_left = budgets.get("research_remaining_tokens", budgets.get("collection_remaining_tokens", 0))
                token_ready = (research_left > 0
                               and budgets["model_remaining_tokens"] >= max(10000, int(get_settings().model_token_budget * .25)))
                can_research = bool(researchable) and token_ready and c.remaining_seconds > 90 and not state.get("reuse_reports_only")
            else:
                can_research = False
            research_ready = state.get("research_ready_for_plan", False)
            resuming_research = state.get("phase") == "RESEARCH" and not research_ready
            if can_research and (not state.get("supplemented") or resuming_research):
                runtime.allow_research_recovery = True
                c.repository.update_workflow(c.task_run_id, c.lease, supplemented=True, research_closed=False)
                report_ids = await self.research(intent, report_ids, supplement_questions(c, state, researchable), purpose="verify")
            new_evidence = bool(verified_fact_state(c, research_unknown) - facts_before)
            # Route acquisition already ran independently of the model after
            # this draft. Unknown data cannot be fixed by regenerating the same
            # plan from the same reports; preserve its explicit validation.
            if unknown and not failures and not new_evidence and state.get("plan_id"):
                return ManagerOutcome(status="PARTIAL", summary="已生成建议行程；关键事实尚未确认，请逐项查看验证结果。",
                                      plan_id=state["plan_id"], questions=[])
            if failures and state.get("plan_id"):
                from .model_budget import can_afford_request
                # Keep at most one completed validation repair. An interrupted
                # attempt may resume against the same source draft, while a
                # second failed draft remains visible instead of looping.
                repair_source = state.get("validation_repair_source")
                if (repair_source and repair_source != state["plan_id"]
                        or not can_afford_request(c, {"feedback": feedback, "report_ids": report_ids,
                                                      "requirements": c.requirements}, phase="repair")):
                    return ManagerOutcome(status="PARTIAL", summary="建议行程仍有明确校验问题，已保留草案和失败项供调整。",
                                          plan_id=state["plan_id"], questions=[])
                c.repository.update_workflow(c.task_run_id, c.lease, validation_repair_source=state["plan_id"])
        if not report_ids:
            report_ids = await self.research(intent, intent.get("prior_report_ids", []))
        if not report_ids:
            return ManagerOutcome(status="PARTIAL", summary="研究未形成足够的候选评估，已保留资料与具体缺口。", questions=[])
        if c.remaining_seconds < 15:
            return ManagerOutcome(status="PARTIAL", summary="规划时间不足，已保留研究检查点。", questions=[])
        from .weather_context import collect_weather
        await collect_weather(c, report_ids[-1])
        c.repository.update_workflow(c.task_run_id, c.lease, phase="PLANNING", report_ids=report_ids)
        task = PlanningTask(trip_id=c.trip_id, report_ids=report_ids, base_plan_id=intent["base_plan_id"],
                            goal=intent["goal"], changed_dates=intent["changed_dates"])
        ref = await runtime.plan(task, intent, feedback)
        c.repository.update_workflow(c.task_run_id, c.lease, phase="VALIDATION", plan_id=ref.artifact_id,
                                     pending_feedback=None, pending_feedback_plan_id=None, research_ready_for_plan=False)
        return ManagerOutcome(status="PLAN_READY", summary=ref.summary, plan_id=ref.artifact_id, questions=[])

    async def research(self, intent, report_ids, questions=None, *, purpose="discover"):
        c = self.context
        c.repository.update_workflow(c.task_run_id, c.lease, phase="RESEARCH")
        task = ResearchTask(trip_id=c.trip_id, goal=intent["goal"], report_ids=report_ids,
                            questions=questions or [], purpose=purpose)
        ref = await self.runtime.research(task)
        if ref is None:
            return []
        from .weather_context import collect_weather
        await collect_weather(c, ref.artifact_id)
        ids = list(dict.fromkeys([*report_ids, ref.artifact_id]))
        c.repository.update_workflow(c.task_run_id, c.lease, report_ids=ids, research_ready_for_plan=True)
        return ids
