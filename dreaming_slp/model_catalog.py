"""Project a bounded Codex model/list reply into inert picker options."""
import re

from .store import Rejected

_MAX_ROWS = 100
_MAX_EFFORTS = 16
_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}")
_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def picker_models(payload):
    if (not isinstance(payload, dict) or payload.get("nextCursor") is not None
            or not isinstance(data := payload.get("data"), list) or not 1 <= len(data) <= _MAX_ROWS):
        raise Rejected("MODEL_CATALOG_UNCONFIRMED")
    result = []
    seen_model = set()
    seen_id = set()
    for row in data:
        if not isinstance(row, dict) or row.get("hidden") is not False:
            raise Rejected("MODEL_CATALOG_UNCONFIRMED")
        model_id, model, default = (row.get(k) for k in ("id", "model", "defaultReasoningEffort"))
        if (any(type(x) is not str or not _SLUG.fullmatch(x) for x in (model_id, model))
                or model in seen_model or model_id in seen_id or type(default) is not str):
            raise Rejected("MODEL_CATALOG_UNCONFIRMED")
        raw = row.get("supportedReasoningEfforts")
        if not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_EFFORTS:
            raise Rejected("MODEL_CATALOG_UNCONFIRMED")
        efforts = []
        for entry in raw:
            if (not isinstance(entry, dict) or type(effort := entry.get("reasoningEffort")) is not str
                    or not _EFFORT.fullmatch(effort) or effort in efforts):
                raise Rejected("MODEL_CATALOG_UNCONFIRMED")
            efforts.append(effort)
        if default not in efforts:
            raise Rejected("MODEL_CATALOG_UNCONFIRMED")
        seen_model.add(model)
        seen_id.add(model_id)
        result.append({"id":model_id,"model":model,"efforts":efforts,"defaultEffort":default})
    return result


def assert_model_effort(options, *, model, effort):
    """An exact advertised pair is valid for this catalog, never a launch grant."""
    if type(model) is not str or type(effort) is not str or not any(
            entry["model"] == model and effort in entry["efforts"] for entry in options):
        raise Rejected("MODEL_EFFORT_UNSUPPORTED")
