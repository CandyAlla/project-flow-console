"""Build native-strict output schemas without breaking stored legacy results.

The files under schemas/ accept optional usage fields for historical payloads.
At a new request boundary, the controller enables those fields only if that
request includes supplied knowledge or carried-forward action obligations.
"""

from __future__ import annotations

import copy
from typing import Any


def schema_for_usage(
    schema: dict[str, Any], enabled: bool, review: bool = False,
) -> dict[str, Any]:
    """Return a request-local schema; never mutate a shared schema or fixture.

    Native structured output requires every declared property to be required.
    With usage context, require the stage's usage output and stable case IDs.
    Without it, remove the new optional properties entirely. The caller must
    use the returned schema for both the actual request and response validation.
    This only validates shape: actual IDs, applicability and evidence belong to
    the usage ledger and its completion gate. Optional fixed-check specs remain
    available in stored results; request-local output uses the recorded command
    instead of introducing nullable specs or nullable scanner arguments.
    """
    result = copy.deepcopy(schema)
    properties = result.get("properties", {})
    selected = "knowledge_review" if review else "knowledge_usage"
    required = list(result.get("required", []))
    for field in ("knowledge_usage", "knowledge_review"):
        if field in properties and enabled and field == selected:
            if field not in required:
                required.append(field)
        else:
            properties.pop(field, None)
            required = [value for value in required if value != field]
    result["required"] = required
    if "can_continue" in properties and "checks" in properties and "verification" in properties:
        # Stored legacy rechecks can omit this field. New native requests use
        # null when no check was actually executed during the read-only turn.
        result["required"] = list(dict.fromkeys([*required, "verification"]))

    manual_cases = properties.get("manual_cases", {}).get("items", {})
    case_properties = manual_cases.get("properties", {})
    if "platforms" in case_properties:
        manual_cases["required"] = list(dict.fromkeys([*manual_cases.get("required", []), "platforms"]))
    if "case_id" in case_properties:
        case_required = list(manual_cases.get("required", []))
        if enabled:
            if "case_id" not in case_required:
                case_required.append("case_id")
        else:
            case_properties.pop("case_id", None)
            case_required = [value for value in case_required if value != "case_id"]
        manual_cases["required"] = case_required

    verification_schema = properties.get("verification", {})
    verification = verification_schema.get("items", {})
    if not verification and "anyOf" in verification_schema:
        verification = next((branch.get("items", {}) for branch in verification_schema["anyOf"]
                             if branch.get("type") == "array"), {})
    check_properties = verification.get("properties", {})
    if "spec" in check_properties and "spec" not in verification.get("required", []):
        # Native strict output cannot omit properties. Requiring spec:null would
        # disable the existing command adapter: explicit invalid specs fail
        # closed in check_specs.request. Keep that distinction and the stored
        # schema unchanged; models report the command they actually executed.
        check_properties.pop("spec")
        description = str(verification.get("description") or "").strip()
        verification["description"] = (description + " " if description else "") + (
            "This request omits the optional spec field. Record only the command "
            "actually executed and its evidence; if the check was not run, use "
            "an empty command and status skipped. Do not invent execution evidence."
        )
    return result
