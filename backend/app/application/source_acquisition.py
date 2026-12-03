"""One bounded source-body recovery before the reserved fact-review phase."""
from ..config import get_settings
from ..domain.sources import authority, entity_aliases, public_https_url
from .research_context import _fresh_payload, source_pipeline


def _body_coverage(context, selected, pipeline, targets=()):
    from .verification_targets import FIELD_TERMS
    required = {place.id: {target["field"] for target in targets if target["place_id"] == place.id} for place in selected}
    seen_fields = {place.id: set() for place in selected}
    aliases = {place.id: entity_aliases(place) for place in selected}
    linked = {pid: {page["url"] for page in pipeline[pid]["pages"]
                   if any(name in str(page.get("title") or "") + "\n" + str(page.get("snippet") or "") for name in names)}
              for pid, names in aliases.items()}
    found = {place.id: [] for place in selected}
    for observation in reversed(context.projection.observations()):
        payload = observation["payload"]
        data = payload.get("data") or {}
        url = public_https_url(data.get("url"))
        content = data.get("content")
        if (payload.get("operation") == "web_extract" and url and _fresh_payload(payload)
                and not data.get("content_truncated", False) and isinstance(content, str) and content.strip()
                and authority(url, get_settings())["trusted"]):
            for pid, names in aliases.items():
                if (url in linked[pid] or any(name in content for name in names)) and url not in found[pid]:
                    found[pid].append(url)
                    seen_fields[pid].update(field for field in required[pid] if any(term in content for term in FIELD_TERMS[field]))
    return {pid: urls if required[pid] <= seen_fields[pid] else [] for pid, urls in found.items()}


async def ensure_verification_bodies(context, task=None):
    """Reuse bodies per selected entity and batch-read up to three missing leads.

    Search ranking does not create authority or entity binding. Candidates must
    be selected, policy-trusted and name-matched in the actual title/snippet.
    Acquiring text does not certify any claim. All HTTP admission, extraction
    accounting and original-observation persistence use the normal tool path.
    """
    context.check()
    pool = context.candidate_pool()
    selection = pool.get("selection") or {}
    ids = {choice["place_id"] for choice in selection.get("candidates", [])}
    selected = [place for place in pool["places"] if place.id in ids]
    targets = []
    if task is not None:
        from .verification_targets import unresolved_targets
        targets = unresolved_targets(context, task)
        target_ids = {target["place_id"] for target in targets}
        selected = [place for place in selected if place.id in target_ids]
    if not selected:
        return {"status": "SKIPPED", "reason": "NO_SELECTED_PLACES", "source_urls": []}
    pipeline = source_pipeline(context, selected)
    coverage = _body_coverage(context, selected, pipeline, targets)
    urls = []
    from ..tools.web_research import failed_source
    for place in selected:
        if coverage[place.id]:
            continue
        names = entity_aliases(place)
        for page in pipeline[place.id]["pages"]:
            url = public_https_url(page.get("url"))
            text = str(page.get("title") or "") + "\n" + str(page.get("snippet") or "")
            from .verification_targets import FIELD_TERMS
            fields = {target["field"] for target in targets if target["place_id"] == place.id}
            if fields and not any(term in text for field in fields for term in FIELD_TERMS[field]):
                continue
            if url and not failed_source(context, url) and authority(url, get_settings())["trusted"] and any(name in text for name in names):
                if url not in urls:
                    urls.append(url)
                break
        if len(urls) == 3:
            break
    if not urls:
        return {"status": "SKIPPED", "reason": "FRESH_BODY_AVAILABLE" if all(coverage.values()) else "NO_MATCHING_TRUSTED_URL",
                "source_urls": [], "complete_body_urls": list(dict.fromkeys(url for group in coverage.values() for url in group)),
                "covered_place_ids": [pid for pid, bodies in coverage.items() if bodies],
                "uncovered_place_ids": [pid for pid, bodies in coverage.items() if not bodies]}
    from ..tools.web_research import read_source_pages_impl
    result = await read_source_pages_impl(context, urls, complete_only=True)
    coverage = _body_coverage(context, selected, source_pipeline(context, selected), targets)
    ready = list(dict.fromkeys(url for group in coverage.values() for url in group))
    obtained = any(url in ready for url in urls)
    return {"status": "OK" if obtained else "UNKNOWN", "reason": "BODY_READY" if obtained else "BODY_UNAVAILABLE",
            "source_urls": urls, "complete_body_urls": ready,
            "covered_place_ids": [pid for pid, bodies in coverage.items() if bodies],
            "uncovered_place_ids": [pid for pid, bodies in coverage.items() if not bodies],
            "provider_code": result.get("provider_code"), "evidence_status": "UNKNOWN"}
