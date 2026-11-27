"""Apply a project's configured device acceptance mode to selected director work."""
import re

import device_acceptance


def configured(c):
    return (c.PROJECT_PROFILE.get("verification") or {}).get("directorAcceptanceMode") == device_acceptance.DEVICE


_PLATFORM = r"(?:iOS|Android|安卓|苹果)"
_ONLY = re.compile(rf"(?:仅(?:限|支持|覆盖|适用)?|只(?:限|支持|做)?|only)\s*({_PLATFORM})(?:端)?(?:$|[，,、;；\s])", re.I)
_LABEL = re.compile(r"[【\[（(]([^】\]）)\n]+)[】\]）)]")
_FIELD = re.compile(r"^\s*(?:适用平台|目标平台|验收平台|平台范围|平台)\s*[：:]\s*([^\n]+)$", re.M)
_DECLARATION = re.compile(r"^(?:已确认\s*[：:]?\s*)?(?:本(?:次需求|需求|任务|次验收|功能))\s*[：:]?\s*(.+)$")
_BOTH = re.compile(r"(?:iOS\s*(?:和|与|[+/、&])\s*(?:Android|安卓)|(?:Android|安卓)\s*(?:和|与|[+/、&])\s*iOS)", re.I)


def _target(requirement, task):
    existing = device_acceptance.required_platforms(task)
    if len(existing) == 1:
        return existing
    recorded = (task.get("deviceAcceptance") or {}).get("requiredPlatforms")
    if recorded in (["android"], ["ios"]):
        return list(recorded)
    title = requirement.get("title") or task.get("title") or ""
    task_title = task.get("title") or ""
    labels = [title.strip(), *_LABEL.findall(title), task_title.strip(), *_LABEL.findall(task_title),
              *_FIELD.findall(requirement.get("description") or "")]
    discussion = (task.get("discussion") or {}).get("result") or {}
    for fact in discussion.get("confirmed_facts") or []:
        if isinstance(fact, str):
            labels.extend(_FIELD.findall(fact))
            declared = _DECLARATION.fullmatch(fact.strip())
            if declared:
                labels.append(declared[1])
    # Platform names in historical notes or implementation details are not
    # declarations of this requirement's acceptance scope.
    found = set()
    for label in labels:
        label = label.strip().rstrip("。.")
        if label in {"双端", "两端"} or _BOTH.fullmatch(label):
            return list(device_acceptance.PLATFORMS)
        match = _ONLY.match(label) or re.fullmatch(rf"({_PLATFORM})(?:端)?(?:\s+only)?", label, re.I)
        if match:
            other = label[match.end():].strip()
            if re.search(_PLATFORM, other, re.I) and not re.fullmatch(rf"{_PLATFORM}\s*(?:delay|延期|延后|暂缓)", other, re.I):
                return existing
            found.add("ios" if match[1].lower() in {"ios", "苹果"} else "android")
    return [platform for platform in device_acceptance.PLATFORMS if platform in found] if found else existing


def creation_fields(c, requirement):
    if not configured(c):
        return {}
    return {"acceptanceMode": device_acceptance.DEVICE, "acceptancePlatforms": _target(requirement, {})}


def pending(c, requirement, task):
    if (not configured(c) or not task or task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or task.get("archivedAt") or (task.get("git") or {}).get("committed")
            or (task.get("deviceAcceptance") or {}).get("runs") or c.manual_completion_active(task)
            or task.get("directorRequirementId") and task["directorRequirementId"] != requirement.get("id")):
        return False
    return not device_acceptance.enabled(task) or device_acceptance.required_platforms(task) != _target(requirement, task)


def adopt(c, requirement, task_id, authorized):
    with c.LOCK:
        task = c.TASKS.get(task_id)
        if pending(c, requirement, task) and authorized():
            c.set_acceptance_mode(task_id, device_acceptance.DEVICE, _target(requirement, task), return_task=False)
