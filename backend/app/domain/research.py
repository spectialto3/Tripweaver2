"""Bounded candidate discovery. Selection is a heuristic, never fact verification."""
from collections import Counter
import json
import re
import unicodedata

from ..contracts.trips import Place, ResearchSelection, TripRequirements
from .coverage_policy import CoveragePolicy

POI_FIELDS = ("id", "name", "address", "location", "type", "cityname", "adname", "adcode", "parent", "typecode")


def normalize_query(city, query):
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", query)).strip().lower()
    prefix = (city or "").strip().lower()
    if prefix and value.startswith(prefix):
        value = value[len(prefix):].strip()
    return value


def place_role(place: Place, metadata=None):
    code = str((metadata or {}).get("typecode") or "")
    category = place.category
    if code.startswith("05") or category == "meal" or "餐饮" in category:
        return "meal"
    if code.startswith("10") or category == "hotel" or "住宿" in category:
        return "hotel"
    if code.startswith(("11", "1401", "1402", "0610")) or category == "activity" or any(k in category for k in ("景点", "景区", "风景", "公园", "博物馆", "展览馆", "特色商业街")):
        return "activity"
    return "other"


def select_candidates(requirements: TripRequirements, places: dict[str, Place], metadata: dict[str, dict]):
    keep = {c.value.strip() for c in requirements.hard_constraints if c.kind == "keep"}
    exclude = {c.value.strip() for c in requirements.hard_constraints if c.kind == "exclude"}
    rejected = Counter()

    def parent(pid):
        value = metadata.get(pid, {}).get("parent")
        return value if isinstance(value, str) and value else None

    def family(pid):
        seen = []
        current = pid
        while current not in seen:
            seen.append(current)
            next_id = parent(current)
            if not next_id:
                return current
            if next_id not in places:
                return next_id
            current = next_id
        return min(seen[seen.index(current):])  # Some provider parent chains contain cycles.

    ranked = []
    for index, p in enumerate(places.values()):
        required = p.id in keep or p.name in keep
        if p.id in exclude or p.name in exclude:
            rejected["excluded_by_user"] += 1
            continue
        role = place_role(p, metadata.get(p.id))
        facility = re.search(r"停车场|售票处|请香处|卫生间|洗手间|出入口|游客服务|休息亭|码头|地铁站|公交站", p.name)
        interior = parent(p.id) and re.search(r"[-·].*(?:殿|堂|亭|门|水塘|瀑布|请香处)$", p.name)
        if not required and ((role not in ("meal", "hotel") and (facility or interior)) or role == "other"):
            rejected["facility_or_unclassified"] += 1
            continue
        if required and role == "other":
            role = "activity"
        score = 1000 if required else 0
        score += 100 if p.name in metadata.get(p.id, {}).get("_queries", []) else 0
        score += 20 if not parent(p.id) else 0
        score += 10 if "-" not in p.name else 0
        score += 5 if str(metadata.get(p.id, {}).get("typecode", "")).startswith("1102") else 0
        ranked.append((-score, index, p, role, required))
    groups = {k: [] for k in ("activity", "meal", "hotel")}
    families, brands = {}, {}
    for _, _, p, role, required in sorted(ranked, key=lambda item: item[:2]):
        group = family(p.id)
        brand = re.split(r"[（(]", p.name)[0].strip()
        groups[role].append(p)
        if role == "activity":
            families.setdefault(group, []).append(p.id)
        else:
            brands.setdefault((role, brand), []).append(p.id)
    selected = [p for group in groups.values() for p in group]
    unresolved_keep = sorted(v for v in keep if not any(v in (p.id, p.name) for p in selected))
    related = [{"kind": "scenic_family", "place_ids": ids} for ids in families.values() if len(ids) > 1]
    related += [{"kind": "same_brand", "place_ids": ids} for ids in brands.values() if len(ids) > 1]
    return {"places": selected, "available_places": selected, "metadata": metadata, "roles": {p.id: role for role, group in groups.items() for p in group},
            "groups": groups, "counts": {k: len(v) for k, v in groups.items()},
            "available_counts": {k: len(v) for k, v in groups.items()}, "related_groups": related,
            "missing_categories": [], "unresolved_keep": unresolved_keep, "discovery_complete": False,
            "assessment_status": "PENDING", "selection": None,
            "rejected": dict(rejected), "recommended_action": "ASSESS_CANDIDATES"}


class ResearchSelectionError(ValueError):
    """A model's candidate choice violates the saved pool or coverage contract."""


def apply_selection(requirements, pool, selection: ResearchSelection):
    policy = CoveragePolicy.from_requirements(requirements)
    if not policy.required_categories:
        raise ValueError("规划范围为空，请先明确需要游览、餐饮还是住宿")
    known = {p.id: p for p in pool["available_places"]}
    if any(c.place_id not in known for c in selection.candidates):
        raise ResearchSelectionError("候选必须来自工具预筛后的真实地点；排除地点或内部设施不能直接选入")
    selected = [known[c.place_id] for c in selection.candidates]
    visitable = {choice.place_id for choice in selection.candidates if choice.usage == "visitable_stop"}
    groups = {role: [p for p in selected if p.id in visitable and pool["roles"][p.id] == role]
              for role in ("activity", "meal", "hotel")}
    for assessment in selection.coverage:
        if assessment.status == "NOT_NEEDED" and assessment.category in policy.required_categories:
            raise ResearchSelectionError(f"已确认需求需要 {assessment.category}，不能声明 NOT_NEEDED")
        if assessment.status == "SUFFICIENT" and not groups[assessment.category]:
            raise ResearchSelectionError("该类别没有选中候选，不能声明 SUFFICIENT")
        if assessment.status == "NOT_NEEDED" and groups[assessment.category]:
            raise ResearchSelectionError("已选择该类别候选，不能同时声明 NOT_NEEDED")
    unresolved = sorted(c.value for c in requirements.hard_constraints if c.kind == "keep"
                        and not any(c.value.strip() in (p.id, p.name) for p in selected))
    missing = [c.category for c in selection.coverage if c.status == "NEEDS_MORE"]
    complete = not missing and not unresolved
    return {**pool, "places": selected, "groups": groups, "counts": {k: len(v) for k, v in groups.items()},
            "missing_categories": missing, "unresolved_keep": unresolved, "discovery_complete": complete,
            "assessment_status": "ASSESSED", "selection": selection.model_dump(mode="json"),
            "recommended_action": "VERIFY_AND_REPORT" if complete else "RESEARCH_GAPS"}


def observation_candidates(requirements, observations, run_id=None):
    places, metadata = {}, {}
    selection = None
    for o in observations:
        payload = o.get("payload", o)
        if (run_id is None or o.get("run_id") == run_id) and payload.get("operation") == "select_candidates" and payload.get("status") == "OK":
            selection = ResearchSelection.model_validate(payload["data"])
        for p in payload.get("places", []):
            places[p["id"]] = Place.model_validate(p)
        for f in payload.get("facts", []):
            if f.get("field") == "poi":
                try:
                    raw = json.loads(f["value"])
                    if isinstance(raw, dict):
                        metadata[f["entity_id"]] = raw
                except (ValueError, TypeError):
                    pass
        # Older normalized facts omitted parent/typecode; recover from raw data.
        data = payload.get("data")
        if isinstance(data, dict):
            for raw in data.get("pois", []):
                if isinstance(raw, dict) and raw.get("id"):
                    metadata.setdefault(raw["id"], {}).update(raw)
                    if payload.get("query"):
                        metadata[raw["id"]].setdefault("_queries", []).append(payload["query"])
    pool = select_candidates(requirements, places, metadata)
    return apply_selection(requirements, pool, selection) if selection else pool


def progress_view(pool):
    return {k: pool[k] for k in ("counts", "available_counts", "assessment_status", "missing_categories", "unresolved_keep",
                                "discovery_complete", "rejected", "recommended_action")}
