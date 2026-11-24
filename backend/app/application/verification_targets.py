"""Field-specific verification goals shared by collection and final review."""
from ..contracts.trips import utcnow
from ..domain.evidence_requirements import FactCodec


FIELD_TERMS = {
    "opening_hours": ("营业", "开放时间", "开门", "闭馆", "opening"),
    "reservation": ("预约", "预订", "reservation"),
    "cost": ("费用", "价格", "票价", "门票", "收费", "cost"),
    "dietary": ("过敏", "忌口", "配料", "饮食", "dietary"),
    "accessibility": ("无障碍", "轮椅", "accessibility"),
    "walking_distance": ("步行距离", "walking_distance"),
}


def requested_targets(context, task):
    data = task.model_dump(mode="json") if hasattr(task, "model_dump") else task or {}
    if data.get("targets"):
        return data["targets"]
    # Historical/direct callers have free-text questions. New Manager calls
    # must supply targets, so this compatibility path cannot expand new work.
    questions = data.get("questions") or [data.get("goal", "")]
    places = context.candidate_pool()["places"]
    targets = []
    for question in questions:
        named = [p for p in places if p.id in question or p.name in question]
        for field, terms in FIELD_TERMS.items():
            if any(term in question for term in (*terms, field)):
                targets.extend({"place_id": p.id, "field": field} for p in named or places)
    return [dict(pair) for pair in dict.fromkeys(tuple(target.items()) for target in targets)]


def unresolved_targets(context, task):
    from datetime import timedelta
    dates = [context.requirements.start_date + timedelta(days=i) for i in range(context.requirements.days)]
    facts = list(context.evidence().values())
    def supported(target):
        matching = [fact for fact in facts if fact.entity_id == target["place_id"]
                    and fact.field == target["field"] and fact.fresh(utcnow())]
        try:
            return all(any(FactCodec.supports_date(fact, on) for fact in matching) for on in dates)
        except (ValueError, TypeError):
            return False
    return [target for target in requested_targets(context, task) if not supported(target)]


def relevant_body(page, target):
    text = " ".join(segment["text"] for segment in page.get("segments", []))
    return (target["place_id"] in page["place_ids"] and page["trusted_domain"]
            and page["body_available"] and not page["content_truncated"]
            and any(term in text for term in FIELD_TERMS[target["field"]]))
