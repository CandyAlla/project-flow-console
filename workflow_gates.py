"""Deterministic workflow gates, including explicit markers in older Plans."""

from __future__ import annotations

import re
from typing import Any


def explicit_plan_gate(markdown: str, states: str) -> bool:
    frontmatter = re.match(r"\A\s*---\s*\n(.*?)\n---(?:\s*\n|$)", markdown, re.DOTALL)
    if frontmatter and re.search(
        rf"^\s*boundary_gate\s*:\s*['\"]?(?:{states})['\"]?\s*(?:#.*)?$",
        frontmatter.group(1), re.IGNORECASE | re.MULTILINE,
    ):
        return True
    return bool(re.search(
        rf"^\s*(?:\|\s*|[-*]\s+)?(?:\*\*)?Boundary Gate(?:\*\*)?\s*(?:\||[:：])\s*[`*]*(?:{states})[`*]*\s*(?:\||$)",
        markdown, re.IGNORECASE | re.MULTILINE,
    ))


def discussion_ready(discussion: dict[str, Any]) -> bool:
    result = discussion.get("result") or {}
    return bool(
        discussion.get("status") == "ready"
        and result.get("ready_for_plan") is True
        and not result.get("questions")
        and not result.get("blocking_issues")
    )


def plan_blocking_issues(plan: dict[str, Any]) -> list[str]:
    result = plan.get("result") or {}
    issues = [str(item).strip() for item in result.get("blocking_issues") or [] if str(item).strip()]
    # Legacy Plans recorded the implementation gate in Markdown and risks.
    # Only explicit current gate markers count; prose such as "0 BLOCKING"
    # and acceptance instructions mentioning BLOCKED must not block approval.
    for risk in result.get("risks") or []:
        if re.match(r"^\s*BLOCKING\s*[:：]", str(risk), re.IGNORECASE):
            issues.append(str(risk).strip())
    markdown = str(plan.get("markdown") or result.get("markdown") or "")
    if explicit_plan_gate(markdown, "BLOCKED|FAIL|FAILED"):
        issues.append("Plan 的 boundary_gate 尚未通过。")
    for line in markdown.splitlines():
        if re.match(r"^\s*\|\s*[`*]*(?:BD|D|T)[-－]?\d+\b", line, re.IGNORECASE) and re.search(
            r"\|\s*[`*]*(?:BLOCKING|BLOCKED)[`*]*\s*\|", line, re.IGNORECASE,
        ):
            issues.append(line.strip())
    return list(dict.fromkeys(issues))
