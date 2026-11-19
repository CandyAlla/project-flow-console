"""Validate optional, bounded collaboration reports without scheduling agents.

These are declarations preserved with the existing Plan/execution result. They
are not telemetry, proof that a tool ran, or a second source of task approval.
"""
from __future__ import annotations

import posixpath
import copy
from typing import Any


REPORT_FIELDS = {
    "mode", "reason", "shared_constraints", "acceptance_criteria", "expected_units",
    "max_concurrency", "rounds", "units", "decision", "uncovered_scope", "resolved_gaps",
}
UNIT_FIELDS = {
    "id", "owner", "scope", "inputs", "allowed_files", "deliverable", "verification",
    "stop_condition", "status", "evidence_refs", "conclusion", "retry_count",
}


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _texts(value: Any, *, allow_empty: bool = False) -> bool:
    return isinstance(value, list) and (allow_empty or bool(value)) and all(_text(item) for item in value)


def _integer(value: Any, lower: int, upper: int) -> bool:
    return type(value) is int and lower <= value <= upper


def _write_path(value: Any) -> str:
    if not _text(value):
        return ""
    path = value.strip().replace("\\", "/")
    parts = path.split("/")
    if (path.startswith(("/", "~")) or ":" in path or any(part in {"", ".", ".."} for part in parts)
            or any(char in path for char in "*?[]{}") or any(ord(char) < 32 for char in path)):
        return ""
    return posixpath.normpath(path).casefold()


def validate(report: Any) -> list[str]:
    """Return existing-gate blockers; absent legacy reports remain compatible.

    A valid report only establishes a consistent declaration. Its evidence must
    still be checked by the main agent and the normal version/Review/acceptance
    gates. In particular, this cannot observe real tool concurrency or writes.
    """
    if report is None:
        return []
    if not isinstance(report, dict):
        return ["协作记录必须是结构化对象，不能据此确认覆盖完成。"]
    errors: list[str] = []
    if set(report) != REPORT_FIELDS:
        errors.append("协作记录字段不完整或包含未支持字段。")
    mode = report.get("mode")
    if not isinstance(mode, str) or mode not in {"partitioned", "comparison"}:
        errors.append("协作方式必须是分片 partitioned 或方案比较 comparison。")
    for name, label in (("reason", "采用原因"), ("decision", "主代理结论")):
        if not _text(report.get(name)):
            errors.append(f"协作记录缺少{label}。")
    for name, label in (("shared_constraints", "共同约束"), ("acceptance_criteria", "共同验收标准")):
        if not _texts(report.get(name)):
            errors.append(f"协作记录缺少有效的{label}。")
    if not _integer(report.get("max_concurrency"), 1, 2):
        errors.append("协作声明的最大并发必须为 1–2，不能扩展为无限调度。")
    if not _integer(report.get("rounds"), 1, 1):
        errors.append("协作试点仅允许一轮方案或分片汇总。")
    uncovered = report.get("uncovered_scope")
    if not _texts(uncovered, allow_empty=True):
        errors.append("协作记录的未覆盖范围必须是明确的文本列表。")
    elif uncovered:
        errors.append("协作仍有未覆盖范围：" + "；".join(uncovered))
    resolved = report.get("resolved_gaps")
    if not isinstance(resolved, list):
        errors.append("协作缺口关闭记录必须是明确的列表。")
    else:
        gaps: list[str] = []
        for item in resolved:
            if (not isinstance(item, dict) or set(item) != {"gap", "evidence_refs"}
                    or not _text(item.get("gap")) or not _texts(item.get("evidence_refs"))):
                errors.append("协作缺口关闭记录必须保留具体缺口和非空证据引用。")
                continue
            gap = item["gap"].strip()
            if gap in gaps:
                errors.append("协作缺口关闭记录不能重复。")
            if _texts(uncovered) and item["gap"] in uncovered:
                errors.append("同一协作缺口不能同时声明已关闭和未覆盖。")
            gaps.append(gap)

    expected = report.get("expected_units")
    valid_expected = _texts(expected) and len(expected) <= 2
    if not valid_expected:
        errors.append("必须列出 1–2 个预定分片或候选 ID，用于核对遗漏。")
        expected = []
    else:
        expected = [item.strip() for item in expected]
        if len(set(expected)) != len(expected):
            errors.append("预定分片或候选 ID 不能重复。")
    units = report.get("units")
    if not isinstance(units, list) or not 1 <= len(units) <= 2:
        errors.append("协作记录必须包含 1–2 个分片或候选，缺失项也应如实保留。")
        units = units if isinstance(units, list) else []
    if mode == "comparison" and (len(expected) != 2 or len(units) != 2):
        errors.append("同题比较必须使用两个候选、同一轮及共同验收标准。")

    seen: list[str] = []
    writers: list[tuple[int, str, str]] = []
    for index, unit in enumerate(units):
        label = f"单元 {index + 1}"
        if not isinstance(unit, dict):
            errors.append(f"{label}不是有效的协作记录。")
            continue
        if set(unit) != UNIT_FIELDS:
            errors.append(f"{label}字段不完整或包含未支持字段。")
        identity = unit.get("id")
        if _text(identity):
            identity = identity.strip()
            label = f"单元 {identity}"
            seen.append(identity)
        else:
            errors.append(f"{label}缺少 ID。")
        for name, description in (("owner", "负责人"), ("scope", "范围"), ("deliverable", "交付物"),
                                  ("verification", "验证方法"), ("stop_condition", "停止条件")):
            if not _text(unit.get(name)):
                errors.append(f"{label}缺少{description}。")
        if not _texts(unit.get("inputs")):
            errors.append(f"{label}缺少有效输入依据。")
        if not _integer(unit.get("retry_count"), 0, 1):
            errors.append(f"{label}重试声明不得超过一次。")
        status = unit.get("status")
        if not isinstance(status, str) or status not in {"completed", "failed", "missing"}:
            errors.append(f"{label}状态未知，不能据此确认完成。")
        elif status != "completed":
            errors.append(f"{label}{'失败' if status == 'failed' else '缺失或掉线'}，覆盖缺口尚未关闭。")
        evidence = unit.get("evidence_refs")
        if not _texts(evidence, allow_empty=status != "completed"):
            errors.append(f"{label}缺少有效证据引用，完成自报不能代替主代理核实。")
        if not isinstance(unit.get("conclusion"), str) or (status == "completed" and not _text(unit.get("conclusion"))):
            errors.append(f"{label}缺少结论。")
        allowed = unit.get("allowed_files")
        if not _texts(allowed, allow_empty=True):
            errors.append(f"{label}允许写入文件必须是明确的相对文件路径列表。")
            continue
        if mode == "comparison" and allowed:
            errors.append(f"{label}属于方案比较，必须只读且 allowed_files 为空。")
        paths: list[str] = []
        for value in allowed:
            path = _write_path(value)
            if not path:
                errors.append(f"{label}允许写入路径无效；不能使用绝对路径、通配符或目录穿越。")
            elif path in paths:
                errors.append(f"{label}重复声明同一写入路径。")
            else:
                paths.append(path)
                writers.append((index, label, path))

    if len(set(seen)) != len(seen):
        errors.append("实际分片或候选 ID 重复，不能证明预定范围均已覆盖。")
    if set(seen) != set(expected):
        missing = sorted(set(expected) - set(seen))
        extra = sorted(set(seen) - set(expected))
        detail = ("；遗漏 " + ", ".join(missing) if missing else "") + ("；未预定 " + ", ".join(extra) if extra else "")
        errors.append("实际分片与预定覆盖范围不一致" + detail + "。")
    for index, (owner, label, path) in enumerate(writers):
        for other_owner, other_label, other_path in writers[index + 1:]:
            if owner != other_owner and (path == other_path or path.startswith(other_path + "/") or other_path.startswith(path + "/")):
                errors.append(f"{label}与{other_label}争用写入范围 {path} / {other_path}；共享状态应由单一负责人写入。")
    return list(dict.fromkeys(errors))


def prompt(stage: str = "execution") -> str:
    """Explain the optional report without choosing or launching collaboration."""
    stage_label = "方案阶段" if stage == "plan" else "实施阶段"
    return f"""{stage_label}的有界协作记录（按需）：
普通单人修改省略 collaboration；若当前请求 Schema 要求该字段则填 null，不因该字段自动启动子代理、竞争候选或多轮评判。
只有实际使用分片或真实设计分歧的同题比较时才填写：mode 为 partitioned 或 comparison，记录采用原因、共同约束、共同验收标准、预定覆盖 ID 和主代理最终结论。
最多两个单元，声明 max_concurrency 为 1–2、rounds=1，每个单元 retry_count 为 0–1；宿主实际可用额度更小时遵守更小额度，不自行新增调度器。
每个单元记录 id、owner 负责人、输入、范围、允许写入的具体相对文件路径、交付物、验证方法、停止条件、状态、证据引用与结论。共享状态由单一负责人写入，不分配重叠路径；不能用通配符或目录路径隐含扩大授权。
方案比较严格两个只读候选，allowed_files=[]，接受同一约束和验收标准；主代理据证据综合取舍，多数赞同不是结论依据。
失败或掉线保留 failed/missing；未完成分片和遗漏范围写入 uncovered_scope，不能删除预定 ID 冒充完整覆盖。后续关闭旧缺口时，用 resolved_gaps 的 gap 和 evidence_refs 明确对应原缺口与新依据；没有关闭项填 []。主代理核实交付与证据后才能写 completed；记录仍是 Agent 声明，不代表服务端观测到实际并发、读写、验证或用量。
未授权的运行风险保留为待验证，协作不能代替原版本、Review、检查和人工验收门禁。这里只限制次数与声明范围，不提供 token 或费用硬上限；没有真实 usage 不统计用量。"""


def schema_for_report(schema: dict[str, Any]) -> dict[str, Any]:
    """Make only this request's optional report native-strict and nullable."""
    result = copy.deepcopy(schema)
    properties = result.get("properties") or {}
    if "collaboration" not in properties:
        return result
    field = properties["collaboration"]
    if not any(branch.get("type") == "null" for branch in field.get("anyOf", [])):
        properties["collaboration"] = {
            "anyOf": [field, {"type": "null"}],
            "description": "Use null for ordinary single-owner work. A report is a declaration, not observed tool execution or task approval.",
        }
    result["required"] = list(dict.fromkeys([*result.get("required", []), "collaboration"]))
    return result


def continuation_errors(previous: Any, update: Any) -> list[str]:
    """Do not let a later report silently discard earlier coverage obligations."""
    if update is None:
        return []
    if not isinstance(update, dict):
        return ["后续协作记录无效，不能替换原覆盖记录。"] if previous is not None else []
    errors: list[str] = []
    old = previous if isinstance(previous, dict) else {}
    old_gaps = old.get("uncovered_scope")
    old_resolved = old.get("resolved_gaps")
    known_gaps = set(old_gaps) if _texts(old_gaps) else set()
    if isinstance(old_resolved, list):
        known_gaps.update(item["gap"] for item in old_resolved
                          if isinstance(item, dict) and _text(item.get("gap")))
    resolutions = update.get("resolved_gaps")
    resolved_gaps = set()
    for item in resolutions if isinstance(resolutions, list) else []:
        if isinstance(item, dict) and _text(item.get("gap")) and _texts(item.get("evidence_refs")):
            if item["gap"] not in known_gaps:
                errors.append("协作关闭记录引用了不存在的原缺口：" + item["gap"])
            else:
                resolved_gaps.add(item["gap"])
    if not isinstance(previous, dict):
        return errors
    old_ids, new_ids = previous.get("expected_units"), update.get("expected_units")
    if _texts(old_ids):
        if not _texts(new_ids) or not set(item.strip() for item in old_ids).issubset(item.strip() for item in new_ids):
            errors.append("后续协作记录不能删除原预定分片或候选 ID。")
    if isinstance(previous.get("mode"), str) and previous.get("mode") in {"partitioned", "comparison"} and previous.get("mode") != update.get("mode"):
        errors.append("后续协作记录不能改换方式并抹去原覆盖义务。")
    for key, label in (("shared_constraints", "共同约束"), ("acceptance_criteria", "验收标准")):
        old_values, new_values = previous.get(key), update.get(key)
        if _texts(old_values):
            if not _texts(new_values) or not set(old_values).issubset(new_values):
                errors.append(f"后续协作记录不能省略原{label}；需保留具体缺口与可核对依据。")
    remaining = update.get("uncovered_scope")
    if _texts(old_gaps):
        kept_gaps = set(remaining) if _texts(remaining, allow_empty=True) else set()
        if not set(old_gaps).issubset(kept_gaps | resolved_gaps):
            errors.append("后续协作记录不能删除原未覆盖范围；关闭旧缺口需在 resolved_gaps 中逐项提供依据。")
    old_units, new_units = previous.get("units"), update.get("units")
    if isinstance(old_units, list) and isinstance(new_units, list):
        for old in old_units:
            if not isinstance(old, dict) or not _text(old.get("id")):
                continue
            matches = [item for item in new_units if isinstance(item, dict) and _text(item.get("id"))
                       and item["id"].strip() == old["id"].strip()]
            if len(matches) == 1 and _text(old.get("scope")) and old["scope"] != matches[0].get("scope"):
                errors.append(f"单元 {old['id']} 不能改写原范围来关闭先前缺口。")
            if len(matches) == 1 and _integer(old.get("retry_count"), 0, 1) and _integer(matches[0].get("retry_count"), 0, 1):
                if matches[0]["retry_count"] < old["retry_count"]:
                    errors.append(f"单元 {old['id']} 不能重置已使用的重试次数。")
    return list(dict.fromkeys(errors))


def merge(previous: Any, update: Any) -> Any:
    """Preserve absent/null continuations; reject dropping earlier obligations.

    Non-completion statuses remain reportable: callers use validate() to expose
    their blockers instead of losing the interrupted or failed raw report.
    """
    if update is None:
        return copy.deepcopy(previous)
    errors = continuation_errors(previous, update)
    if errors:
        raise ValueError("；".join(errors))
    result = copy.deepcopy(update)
    if isinstance(previous, dict) and isinstance(result, dict):
        old = previous.get("resolved_gaps")
        new = result.get("resolved_gaps")
        if isinstance(old, list) and isinstance(new, list):
            for item in old:
                if isinstance(item, dict) and item not in new:
                    # Keep the latest evidence for an already-known gap, while
                    # retaining earlier closure mappings that were omitted.
                    if not any(isinstance(value, dict) and value.get("gap") == item.get("gap") for value in new):
                        new.append(copy.deepcopy(item))
    return result
