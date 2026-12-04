"""Project the applicable target platforms without rewriting a case or its evidence."""
from __future__ import annotations

import re

PLATFORMS = ("android", "ios")
_MARKERS = {"android": r"(?<![A-Za-z])Android(?![A-Za-z])|安卓",
            "ios": r"(?<![A-Za-z])iOS(?![A-Za-z])|苹果端"}
_SUBJECT = re.compile(r"^(?:(?:适用|目标)平台[：:]\s*|(?:AT|EC)-\d+\s*[：:]?\s*|提交后自动真机流程执行)?"
                      r"(Android|安卓|iOS|苹果端)\s*(?=$|[：:。；;，,]|(?:A/B|NEW|OLD|device)(?![A-Za-z])|"
                      r"设备|手机|候选|真正|新安装|已自然|自然两组|两组|覆盖升级|首次|专属|专用|独占)", re.I)


def scope(case):
    if not isinstance(case, dict):
        return PLATFORMS
    # A runtime log or a platform named in an exclusion is not a positive test target.
    source = [str(case.get(k) or "").strip() for k in ("title", "precondition", "rule_check_scope")]
    definition = " ".join([*source, str(case.get("expected") or ""), *(str(step) for step in case.get("steps") or [])])
    mentioned = {p for p, pattern in _MARKERS.items() if re.search(pattern, definition, re.I)}
    if len(mentioned) > 1 or re.search(r"双端|两端|多端|各端|(?:双|两|全|跨|其他|其它|另一)平台|both platforms|cross.platform", definition, re.I):
        return PLATFORMS
    if any(re.search(r"(?:Android|安卓|iOS|苹果端)(?:手机|设备|端)?\s*(?:不适用|无须执行|无需验收|仅作参考|仅供参考)", text, re.I)
           for text in source):
        return PLATFORMS
    explicit = case.get("platforms")
    if isinstance(explicit, list) and explicit and all(p in PLATFORMS for p in explicit):
        requested = tuple(p for p in PLATFORMS if p in explicit)
        if len(requested) == 2 or mentioned == set(requested) and any(_SUBJECT.match(text) for text in source):
            return requested
        return PLATFORMS
    if explicit is not None:
        return PLATFORMS
    if len(mentioned) == 1 and any(_SUBJECT.match(text) for text in source):
        return tuple(mentioned)
    return PLATFORMS


def matrix(task):
    cases = ((task.get("execution") or {}).get("result") or {}).get("manual_cases") or []
    state = task.get("deviceAcceptance") or {}
    plans = [*(state.get("casePlanHistory") or []), state.get("casePlan")]

    def projected(rows, depth):
        import device_case_plan
        plan = plans[depth] if depth >= 0 else None
        if not isinstance(plan, dict):
            return [scope(row) for row in rows]
        originals = plan.get("originalCases")
        if (not isinstance(originals, list) or plan.get("sourceDigest") != device_case_plan.digest(originals)
                or plan.get("preparedCaseDigest") != device_case_plan.digest(rows)):
            # A detached grouping has no proven source mapping.
            return [PLATFORMS if isinstance(row, dict) and "sourceIndexes" in row else scope(row) for row in rows]
        prior = projected(originals, depth - 1)
        result = []
        for row in rows:
            indexes = row.get("sourceIndexes") if isinstance(row, dict) else None
            if not isinstance(indexes, list) or not indexes or any(type(i) is not int or not 0 <= i < len(prior) for i in indexes):
                result.append(PLATFORMS)
                continue
            result.append(tuple(p for p in PLATFORMS if any(p in prior[i] for i in indexes)))
        return result

    return projected(cases, len(plans) - 1)


def indexes(scopes, platform):
    return [i for i, platforms in enumerate(scopes) if platform in platforms]
