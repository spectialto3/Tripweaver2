"""Runtime guards for specialist tools, independent of prompt compliance."""
from copy import copy
import json

from ...application.verification_targets import requested_targets


def verification_scope(tool, context):
    guarded = copy(tool)
    original = tool.on_invoke_tool

    async def invoke(ctx, raw):
        task = getattr(context, "verification_task", None)
        if task is not None:
            allowed = {(target["place_id"], target["field"]) for target in requested_targets(context, task)}
            try:
                args = json.loads(raw)
                if tool.name == "submit_research_fields":
                    submitted = [(item.get("place_id"), field) for field, key in
                                 (("opening_hours", "opening_hours"), ("reservation", "reservation_rules"))
                                 for item in args.get(key, [])]
                    submitted += [(item.get("place_id"), item.get("field")) for item in args.get("unknowns", [])]
                else:
                    submitted = [(item.get("place_id"), item.get("field")) for item in args.get("claims", [])]
            except (ValueError, TypeError, AttributeError):
                return await original(ctx, raw)  # Standard schema feedback owns malformed arguments.
            if any(pair not in allowed for pair in submitted):
                return json.dumps({"status": "REJECTED", "reason": "本次只能提交委派 targets 内的地点和字段。"}, ensure_ascii=False)
        return await original(ctx, raw)

    guarded.on_invoke_tool = invoke
    return guarded
