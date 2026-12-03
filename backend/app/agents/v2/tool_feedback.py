"""Safe schema feedback without echoing model arguments or provider text."""
import json

from pydantic import ValidationError


def argument_issues(error, schema, *, raw=None, argument_type=None):
    if argument_type is not None:
        try:
            argument_type.model_validate_json(raw)
        except ValidationError as validation_error:
            # Some SDK paths intentionally erase the original exception cause.
            error = validation_error
    names = set()
    def collect(node):
        if isinstance(node, dict):
            names.update(node.get("properties", {}))
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
    collect(schema)
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ValidationError):
            return [{"path": ".".join(str(part) if isinstance(part, int) or part in names else "[unexpected_field]"
                                     for part in item["loc"]), "type": item["type"]}
                    for item in error.errors(include_input=False, include_url=False)[:8]]
        error = error.__cause__ or error.__context__
    return []


def failed_field_targets(raw, context, issues):
    """A rejected typed batch still needs to participate in the scoped retry."""
    targets = []
    try:
        payload = json.loads(raw)
        known = context.places()
        for key, field in (("opening_hours", "opening_hours"), ("reservation_rules", "reservation")):
            for item in payload.get(key, []):
                if isinstance(item, dict) and isinstance(item.get("place_id"), str) and item["place_id"] in known:
                    targets.append({"entity_id": item["place_id"], "field": field, "parameter_issues": issues})
    except (ValueError, TypeError, AttributeError):
        pass
    return targets
