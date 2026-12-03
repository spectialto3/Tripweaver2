"""Compact current research, retaining every selected identity and source state."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
import json
import re

from ..config import get_settings
from ..contracts.trips import utcnow
from ..domain.research import progress_view
from ..domain.coverage_policy import CoveragePolicy
from ..domain.source_catalog import official_domain_hints, operating_topic_relevance
from ..domain.sources import authority, entity_aliases, public_https_url, source_id


def compact_research_report(payload, artifact_id=None):
    """Provide Research's candidate pool and its current factual support.

    Places are options for Planning, rather than a final itinerary. Request
    admission checks the complete input before a paid model call and preserves
    every candidate identity and its evidence references.
    """
    facts = payload.get("facts", [])
    counts = dict(Counter(f["field"] for f in facts))
    gaps = {}
    for gap in payload.get("gaps", []):
        key = (gap.get("field"), gap.get("entity_id"), gap.get("date"), gap.get("category"))
        if key not in gaps:
            gaps[key] = {k: gap.get(k) for k in ("id", "field", "entity_id", "date", "category", "critical", "resolved_by")}
            gaps[key]["message"] = str(gap.get("message", ""))[:300]
    output = {"goal": payload.get("goal", ""), "summary": payload.get("summary", "")[:1600],
              "places": payload.get("places", []),
              "facts": [{k: f.get(k) for k in ("id", "entity_id", "field", "value", "status", "source_url",
                                                "observed_at", "expires_at", "schema_version", "applies_on")}
                        for f in facts if f["field"] != "poi"],
              "fact_fields": counts, "poi_identity_count": counts.get("poi", 0),
              "non_poi_fact_count": sum(v for k, v in counts.items() if k != "poi"),
              "gaps": list(gaps.values()), "candidate_selection": payload.get("candidate_selection"),
              "planning_guidance": "places为Research提供的候选池，Planning按动线与需求取舍，无需全部安排；替换地点仍须来自此池。",
              "missing_facts": list(dict.fromkeys(payload.get("missing_facts", []))),
              "status": "OK", "report_status": "PARTIAL" if payload.get("missing_facts") else "READY"}
    if artifact_id:
        output.update(artifact_id=artifact_id, report_id=artifact_id)
    # Text origins are retained on the raw artifact; one structured obligation
    # per scope is enough in a model request.
    if output["gaps"]:
        output["missing_facts"] = []
    return deepcopy(output)


def _fresh_payload(payload):
    try:
        expires = payload.get("expires_at")
        expires = datetime.fromisoformat(expires) if isinstance(expires, str) else expires
        return payload.get("status") == "OK" and expires is not None and expires > utcnow()
    except (ValueError, TypeError):
        return False


def source_pipeline(context, selected):
    """Keep URLs and retrieval state; a search/extraction never counts as proof."""
    rows = context.projection.observations()
    pages, searches, checks, failures = {}, [], {}, {}
    for observation in rows:
        payload = observation["payload"]
        data = payload.get("data") or {}
        operation = payload.get("operation")
        if operation == "web_search":
            searches.append((data, payload))
        elif operation == "web_extract" and isinstance(data, dict):
            url = public_https_url(data.get("url"))
            if url:
                pages[url] = {"read_status": payload.get("status"), "body_available": _fresh_payload(payload),
                              "read_error": payload.get("provider_code"),
                              "content_truncated": bool(data.get("content_truncated", False))}
        elif operation == "verify_public_fact":
            claim = data.get("claim") or {}
            if claim.get("entity_id"):
                failures.setdefault(claim["entity_id"], {})[claim.get("field")] = data.get("reason") or payload.get("provider_code") or "UNKNOWN"
    # A later unsuccessful alternative claim does not invalidate a fresh fact.
    # Certification is derived from canonical evidence, never a search receipt.
    now = utcnow()
    for fact in context.evidence().values():
        if fact.field != "poi" and fact.status == "VERIFIED" and fact.fresh(now):
            checks.setdefault(fact.entity_id, {})[fact.field] = "VERIFIED"
    for pid, verified in checks.items():
        failures[pid] = {field: reason for field, reason in failures.get(pid, {}).items() if field not in verified}
    result = {}
    settings = get_settings()
    for place in selected:
        found = {}
        for data, payload in reversed(searches):
            query = data.get("query", "")
            if data.get("place_id") != place.id and place.name not in query:
                continue
            for page in data.get("results", []):
                url = public_https_url(page.get("url"))
                if not url or url in found:
                    continue
                trusted = authority(url, settings)["trusted"]
                found[url] = {"source_id": source_id(url), "url": url, "title": str(page.get("title", ""))[:120],
                              "trusted_domain": trusted, "search_status": payload.get("status"),
                              "snippet": str(page.get("content", ""))[:220],
                              "operating_topic_relevance": page.get("operating_topic_relevance") or operating_topic_relevance(page.get("title"), page.get("content")),
                              **pages.get(url, {"read_status": "NOT_READ", "body_available": False})}
            if len(found) >= 3:
                break
        candidates = sorted(found.values(), key=lambda page: (not page["trusted_domain"], not page["body_available"]))[:3]
        result[place.id] = {"pages": candidates, "verified_fields": checks.get(place.id, {}),
                            "verification_failures": failures.get(place.id, {}),
                            "status": "NOT_SEARCHED" if not candidates else "HAS_BODY" if any(p["body_available"] for p in candidates) else "SEARCHED_ONLY"}
    return result


def candidate_index(context, pool, selected_ids, max_unselected):
    """Balance the context page across requested roles, not discovery order."""
    required = CoveragePolicy.from_requirements(context.requirements).required_categories
    roles = [role for role in ("activity", "meal", "hotel") if role in required]
    other_roles = [role for role in ("activity", "meal", "hotel") if role not in roles]
    roles = roles or other_roles
    groups = {role: [place for place in pool["available_places"]
                     if place.id not in selected_ids and pool["roles"][place.id] == role] for role in roles}
    ordered = []
    # This is only a display window. Research may inspect and select any count
    # through the paginated canonical pool; it is not a candidate quota.
    while len(ordered) < max(0, max_unselected):
        added = False
        for role in roles:
            if groups[role] and len(ordered) < max_unselected:
                ordered.append(groups[role].pop(0))
                added = True
        if not added:
            break
    if len(ordered) < max_unselected:
        for place in pool["available_places"]:
            if place.id not in selected_ids and place not in ordered:
                ordered.append(place)
                if len(ordered) >= max_unselected:
                    break
    return [{"id": p.id, "name": p.name, "category": pool["roles"][p.id], "address": p.address[:120],
             "longitude": p.longitude, "latitude": p.latitude}
            for p in ordered]


def build_research_context(context, *, max_unselected=6, include_sources=True, full_index=False):
    pool = context.candidate_pool()
    selection = pool.get("selection") or {}
    reasons = {item["place_id"]: item["reason"] for item in selection.get("candidates", [])}
    selected = [place for place in pool["places"] if place.id in reasons]
    selected_ids = set(reasons)
    facts = context.evidence()
    now = utcnow()
    by_entity = {}
    for fact in facts.values():
        if fact.entity_id in selected_ids:
            by_entity.setdefault(fact.entity_id, []).append(fact)
    identities = []
    evidence = []
    for place in selected:
        current = by_entity.get(place.id, [])
        counts = Counter(f.field for f in current if f.fresh(now))
        usage = next(item.get("usage", "visitable_stop") for item in selection["candidates"] if item["place_id"] == place.id)
        identities.append({**place.model_dump(mode="json"), "reason": reasons[place.id][:240], "usage": usage,
                           "entry_kind": next(item.get("entry_kind", "unknown") for item in selection["candidates"] if item["place_id"] == place.id),
                           "fact_fields": dict(counts), "poi_identity_verified": bool(counts.get("poi")),
                           "operating_facts_verified": any(counts.get(field) for field in ("opening_hours", "reservation", "cost"))})
        for fact in current:
            if fact.field == "poi":
                continue
            evidence.append({key: value for key, value in fact.model_dump(mode="json").items()
                             if key in {"id", "entity_id", "field", "value", "status", "source_url", "expires_at"}})
    state = {**progress_view(pool), "selected_ids": [p.id for p in selected], "selected_places": identities,
             "selection": {"coverage": selection.get("coverage", []), "rationale": selection.get("rationale", "")[:800]} if selection else None,
             "available_index": candidate_index(context, pool, selected_ids, max_unselected),
             "available_total": len(pool["available_places"]),
             "related_groups": [g for g in pool["related_groups"] if any(p in selected_ids for p in g["place_ids"])][:10],
             "rationale": selection.get("rationale"), "selected_evidence": evidence,
             "fact_counts": dict(Counter(f.field for f in facts.values() if f.entity_id in selected_ids and f.fresh(now))),
             "official_domain_hints": official_domain_hints(context.requirements.destination, get_settings()),
             "budgets": context.budget_state()}
    state["search_history"] = [{"query": row["payload"].get("query"), "status": row["payload"].get("status"),
                                 "code": row["payload"].get("provider_code")}
                                for row in context.projection.observations()
                                if row["payload"].get("query")][-24:]
    if include_sources:
        state["source_pipeline"] = source_pipeline(context, selected)
    # Keep selected identities, reasons and evidence IDs in every stage's view.
    encoded = lambda: len(json.dumps(state, ensure_ascii=False).encode("utf-8"))
    if encoded() > 24_000:
        if not full_index:
            state["available_index"] = state["available_index"][:3]
        for item in state.get("source_pipeline", {}).values():
            item["pages"] = [{k: v for k, v in p.items() if k != "snippet"} for p in item["pages"][:2]]
        for fact in state["selected_evidence"]:
            if len(fact.get("value", "")) > 800:
                fact["value_preview"] = fact.pop("value")[:200]
                fact["view_truncated"] = True
    if encoded() > 24_000:
        state["selected_evidence"] = [{k: v for k, v in fact.items() if k in {"id", "entity_id", "field", "status", "expires_at"}}
                                      for fact in state["selected_evidence"]]
        state["source_pipeline"] = {pid: {"status": item["status"], "verified_fields": item["verified_fields"],
                                         "verification_failures": item["verification_failures"], "pages": item["pages"][:1]}
                                    for pid, item in state.get("source_pipeline", {}).items()}
        for place in state["selected_places"]:
            place["address"] = place["address"][:80]
            place["reason"] = place["reason"][:120]
    state["context_bytes"] = encoded()
    return state


def _source_segments(content, names, limit):
    """Separate exact contiguous slices; never manufacture a combined quote."""
    if limit <= 0:
        return []
    if len(content) <= limit:
        return [{"start": 0, "end": len(content), "text": content}]
    positions = sorted({match.start() for name in names if name
                        for match in re.finditer(re.escape(name), content)})
    fields = {
        "opening_hours": re.compile(r"营业|开放|参观时间|开馆|闭馆|闭园|入馆|入场|检票|[0-2]?\d[:：][0-5]\d"),
        "reservation": re.compile(r"预约|预订|订票|售票|购票"),
        "cost": re.compile(r"门票|票价|免费|收费"),
    }
    candidates = {}
    by_field = {field: [] for field in fields}
    for field, pattern in fields.items():
        for match in pattern.finditer(content):
            pos = match.start()
            start = content.rfind("\n", 0, pos) + 1
            end = content.find("\n", match.end())
            end = len(content) if end < 0 else end
            # Keep complete normal paragraphs, including their date and
            # exception language. A provider may also return one enormous line.
            if end - start > 1200:
                start, end = max(start, pos - 250), min(end, pos + 850)
            # Preserve a nearby named heading as part of the same exact span.
            previous = content.rfind("\n", 0, max(0, start - 1)) + 1
            if start - previous <= 220 and any(name in content[previous:start] for name in names):
                start = previous
            span = (start, end)
            text = content[start:end]
            score = (4 * min(4, len(re.findall(r"[0-2]?\d[:：][0-5]\d", text)))
                     + 6 * bool(re.search(r"(?:无需|无须|不用|不需要|需要|必须|须|需|免).{0,8}预约", text))
                     + 3 * bool(re.search(r"全年|全天|24小时|每天|每日|每周|星期|周[一二三四五六日天]", text))
                     + 3 * any(name in text for name in names)
                     + sum(bool(p.search(text)) for p in fields.values()))
            candidates[span] = max(score, candidates.get(span, 0))
            by_field[field].append(span)
    # One useful paragraph per field precedes repeated navigation/name hits.
    # Windows remain source slices; no text is reordered inside a quoted span.
    preferred = [(0, min(300, limit, len(content)))]
    for spans in by_field.values():
        if spans:
            preferred.append(max(spans, key=lambda span: (candidates[span], -span[0])))
    preferred += sorted(candidates, key=lambda span: (-candidates[span], span[0]))
    preferred += [(max(0, pos - 150), min(len(content), pos + 1200)) for pos in positions[:12]]
    if not positions and not candidates:
        preferred = [(0, min(limit, len(content)))]

    def merged(spans):
        result = []
        for start, end in sorted(set(spans)):
            if result and start <= result[-1][1]:
                result[-1] = (result[-1][0], max(end, result[-1][1]))
            elif end > start:
                result.append((start, end))
        return result

    chosen = []
    for span in preferred:
        proposal = merged([*chosen, span])
        if sum(end - start for start, end in proposal) <= limit:
            chosen = proposal
    return [{"start": start, "end": end, "text": content[start:end]} for start, end in chosen]


def build_verification_input(context, task, *, include_bodies=True):
    """Fresh canonical input for each verification turn, with no tool history.

    This only projects saved observations. Page segments are bounded views of
    originals, and verification continues to read the complete cached original.
    """
    full_state = build_research_context(context, max_unselected=0)
    from .verification_targets import unresolved_targets, FIELD_TERMS
    targets = unresolved_targets(context, task)
    task_data = task.model_dump(mode="json") if hasattr(task, "model_dump") else deepcopy(task)
    target_ids = {target["place_id"] for target in targets}
    # Explicit delegation is authoritative. Legacy free-text callers retain
    # their selected identities, including when no field can be inferred.
    scoped = bool(task_data.get("targets"))
    state = {"selected_places": [{key: place[key] for key in ("id", "name", "address", "category", "entry_kind") if key in place}
                                for place in full_state["selected_places"] if not scoped or place["id"] in target_ids],
             "source_pipeline": {pid: pipeline for pid, pipeline in full_state.get("source_pipeline", {}).items()
                                 if not scoped or pid in target_ids},
             "official_domain_hints": full_state["official_domain_hints"]}
    selected = {place["id"]: place for place in state["selected_places"]}
    canonical_places = context.places()
    roles = context.candidate_pool()["roles"]
    aliases = {pid: entity_aliases(canonical_places[pid]) for pid in selected if pid in canonical_places}
    linked = {}
    for pid, pipeline in state.get("source_pipeline", {}).items():
        for page in pipeline["pages"]:
            linked.setdefault(page["url"], set()).add(pid)
    saved, failures = {}, []
    seen_failures = set()
    settings = get_settings()
    for observation in reversed(context.projection.observations()):
        payload = observation["payload"]
        data = payload.get("data") or {}
        operation = payload.get("operation")
        if operation == "verify_public_fact" and payload.get("status") != "OK":
            claim = data.get("claim") or {}
            pid, field = claim.get("entity_id"), claim.get("field")
            reason = data.get("reason") or payload.get("provider_code") or "UNKNOWN"
            key = (pid, field, reason, payload.get("source"))
            verified = state.get("source_pipeline", {}).get(pid, {}).get("verified_fields", {})
            if pid in selected and field not in verified and key not in seen_failures and len(failures) < 12:
                seen_failures.add(key)
                failures.append({"place_id": pid, "field": field, "reason": reason,
                                 "source_url": public_https_url(payload.get("source")),
                                 "message": str(payload.get("error") or "")[:200]})
        if operation != "web_extract":
            continue
        url = public_https_url(data.get("url"))
        if not url:
            continue
        content = data.get("content") if isinstance(data.get("content"), str) else ""
        related = set(linked.get(url, set()))
        related.update(pid for pid, names in aliases.items() if any(name in content for name in names))
        if not related and (scoped or observation.get("run_id") != context.task_run_id):
            continue
        page = saved.setdefault(url, {"url": url, "source_id": source_id(url),
            "place_ids": sorted(related), "trusted_domain": authority(url, settings)["trusted"],
            "read_status": payload.get("status"), "read_error": payload.get("provider_code"),
            "operating_topic_relevance": operating_topic_relevance("", content, scope="saved_body"),
            "body_available": False, "content_truncated": bool(data.get("content_truncated", False)),
            "evidence_status": "UNKNOWN", "_content": ""})
        page["place_ids"] = sorted(set(page["place_ids"]) | related)
        if not page["body_available"] and _fresh_payload(payload) and content:
            page.update(body_available=True, content_truncated=bool(data.get("content_truncated", False)),
                        operating_topic_relevance=operating_topic_relevance("", content, scope="saved_body"),
                        _content=content)
    # Give new, trusted bodies needing certification priority. All other URLs
    # remain visible with an explicit omitted-body marker rather than vanishing.
    def priority(page):
        matching = [target for target in targets if target["place_id"] in page["place_ids"]]
        topic_match = any(term in page.get("_content", "") for target in matching for term in FIELD_TERMS[target["field"]])
        return (not bool(matching), not page["trusted_domain"], not topic_match, not page["body_available"])
    pages = sorted(saved.values(), key=priority)
    body_count = sum(page["body_available"] for page in pages)
    per_page = min(4000, 6000 // min(3, max(1, body_count)))
    remaining = 6000
    for page in pages:
        content = page.pop("_content")
        names = [name for pid in page["place_ids"] for name in aliases.get(pid, [])]
        names += [term for target in targets if target["place_id"] in page["place_ids"] for term in FIELD_TERMS[target["field"]]]
        segments = _source_segments(content, names, min(per_page, remaining)) if page["body_available"] and include_bodies else []
        shown = sum(segment["end"] - segment["start"] for segment in segments)
        remaining -= shown
        certification_note = ("供应商返回的正文已截断，需取得完整原文后才能认证。" if page["content_truncated"] else
                              "核验仍使用保存的完整原文。")
        page.update(segments=segments, original_chars=len(content), omitted_chars=len(content) - shown,
                    view_truncated=shown < len(content),
                    message="各segment是同一原文中的独立连续片段；省略区间不能拼接摘录。" + certification_note +
                            "正文和搜索结果均不等于已认证事实。")
    return {"requirements": context.requirements.model_dump(mode="json"),
            "task": {key: value for key, value in task_data.items() if key in {"goal", "questions", "purpose"}},
            "research_state": state, "source_pages": pages, "recent_verification_failures": failures,
            "unresolved_targets": targets,
            "source_body_chars": 6000 - remaining, "source_body_char_limit": 6000,
            "budgets": context.budget_state()}
