"""Deterministic workflow gates, including explicit markers in older Plans."""

from __future__ import annotations

import re
from typing import Any


def _plan_frontmatter(markdown: str) -> re.Match[str] | None:
    return re.match(r"\A\s*---\s*\n(.*?)\n---(?:\s*\n|$)", markdown, re.DOTALL)


def _heading_scope(title: str) -> bool | None:
    """Only explicit history/current labels change scope, not topics like historical users."""
    title = re.sub(r"^[\d]+(?:\.[\d]+)*[.)、]?\s*", "", title).strip(" *`_")
    # A date/annotation may qualify a label; arbitrary trailing topic words may not.
    suffix = r"(?:\s*[:：/—–(（\[].*|\s+-\s+.*|\s+\d{4}(?:[-/].*)?)?$"
    if re.match(
        r"^(?:当前(?:(?:实施前|实施|边界)?(?:门槛|门禁)|(?:仍未解决|未解决)?阻塞|决策(?:表|登记)?|状态|方案|计划)|"
        r"current\s+(?:(?:boundary|implementation)\s+gate|blocking\s+issues|gate|blockers?|decisions?|status|plan))"
        + suffix, title, re.IGNORECASE,
    ):
        return True
    if re.match(
        r"^(?:历史(?:(?:记录|快照|方案|计划|结论|状态|门禁|决策|阻塞)(?:记录|快照)?)?|"
        r"旧版(?:方案|计划|门禁|状态|记录)|归档(?:方案|计划|记录)|变更记录|修订记录|变更历史|执行历史|"
        r"history|historical(?:\s+(?:notes?|records?|snapshots?|plans?|gates?|decisions?|blockers?))?|"
        r"previous\s+(?:plans?|gates?|decisions?|blockers?)|archived\s+(?:plans?|notes?)|"
        r"changelog|revision\s+history|change\s+history)" + suffix, title, re.IGNORECASE,
    ):
        return False
    return None


def _current_plan_body(markdown: str) -> str:
    """Remove quoted examples and explicitly historical sections from current gate input.

    Heading scope lasts through nested subsections, ending at a sibling/ancestor.
    An explicit current-gate subsection is still enforced inside a history section.
    Unlabelled legacy markers remain authoritative; PASS never erases blockers.
    """
    frontmatter = _plan_frontmatter(markdown)
    body = markdown[frontmatter.end():] if frontmatter else markdown
    body = re.sub(r"<!--.*?(?:-->|$)", "", body, flags=re.DOTALL)
    lines = body.splitlines()
    current: list[str] = []
    headings: list[tuple[int, bool]] = []
    fence = ""
    for index, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        if re.match(r"^(?: {4}|\t| {0,3}>)", line):
            continue
        heading = re.match(r"^ {0,3}(#{1,6})\s+(.+?)(?:\s+#+\s*)?$", line)
        underline = (re.fullmatch(r" {0,3}(=+|-+)\s*", lines[index + 1])
                     if index + 1 < len(lines) and line.strip() else None)
        if heading or underline:
            level = len(heading[1]) if heading else (1 if underline[1][0] == "=" else 2)
            title = heading[2] if heading else line.strip()
            while headings and headings[-1][0] >= level:
                headings.pop()
            scope = _heading_scope(title)
            headings.append((level, scope if scope is not None else (headings[-1][1] if headings else True)))
        if not headings or headings[-1][1]:
            current.append(line)
    return "\n".join(current)


def explicit_plan_gate(markdown: str, states: str) -> bool:
    frontmatter = _plan_frontmatter(markdown)
    if frontmatter and re.search(
        rf"^\s*boundary_gate\s*:\s*['\"]?(?:{states})['\"]?\s*(?:#.*)?$",
        frontmatter.group(1), re.IGNORECASE | re.MULTILINE,
    ):
        return True
    return bool(re.search(
        rf"^\s*(?:\|\s*|[-*]\s+)?(?:\*\*)?Boundary Gate(?:\*\*)?\s*(?:\||[:：])\s*[`*]*(?:{states})[`*]*\s*(?:\||$)",
        _current_plan_body(markdown), re.IGNORECASE | re.MULTILINE,
    ))


def discussion_blocking_issues(discussion: dict[str, Any]) -> list[str]:
    result = discussion.get("result") or {}
    checks = result.get("technical_checks") or []
    technical_ids = {str(check.get("id") or "").strip() for check in checks} - {""}
    issues = [str(item).strip() for item in result.get("blocking_issues") or [] if str(item).strip()]
    for check in checks:
        if check.get("status") == "blocked":
            issues.append(f"{check.get('id', '')}：{check.get('finding', '')}；下一步：{check.get('next_action', '')}")
    distinct = []
    seen = set()
    for issue in issues:
        prefix = re.match(r"^([^:：]+)[:：]", issue)
        identity = prefix[1].strip() if prefix else issue
        # Only a known technical ID can join differently worded findings.
        # Keep the first blocker; evidence and next actions remain in technical_checks.
        key = ("technical", identity) if identity in technical_ids else ("text", issue)
        if key not in seen:
            seen.add(key)
            distinct.append(issue)
    return distinct


def normalize_discussion_result(result: dict[str, Any]) -> dict[str, Any]:
    """Do not let a contradictory ready flag bypass unresolved technical facts."""
    normalized = dict(result)
    normalized["blocking_issues"] = discussion_blocking_issues({"result": result})
    normalized.setdefault("technical_checks", [])
    if normalized["blocking_issues"] or normalized.get("questions"):
        normalized["ready_for_plan"] = False
    return normalized


def discussion_ready(discussion: dict[str, Any]) -> bool:
    result = discussion.get("result") or {}
    return bool(
        discussion.get("status") == "ready"
        and result.get("ready_for_plan") is True
        and not result.get("questions")
        and not discussion_blocking_issues(discussion)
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
    for line in _current_plan_body(markdown).splitlines():
        if re.match(r"^\s*\|\s*[`*]*(?:BD|D|T)[-－]?\d+\b", line, re.IGNORECASE) and re.search(
            r"\|\s*[`*]*(?:BLOCKING|BLOCKED)[`*]*\s*\|", line, re.IGNORECASE,
        ):
            issues.append(line.strip())
    return list(dict.fromkeys(issues))
