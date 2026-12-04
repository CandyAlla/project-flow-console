"""Read explicitly referenced acceptance steps from the saved approved Plan.

A projection contains source lines for display and cache validation. It never
changes a case, merges separate cases, or establishes an acceptance result.
"""
from __future__ import annotations

import re

import approved_plan
import manual_cases


_CASE_ID = r"[A-Za-z][A-Za-z0-9_-]{0,63}"
_REFERENCE = re.compile(
    r"(?:按(?:照)?|依照|执行|运行|"
    r"(?i:follow|run|execute)\s+)"
    r"\s*(?P<plan>(?i:plan)\s*|批准方案\s*)?(?P<case>(?i:case)\s+|用例\s*)?`?"
    rf"(?P<id>{_CASE_ID})`?(?![A-Za-z0-9_-])"
)
_MENTION = re.compile(r"(?:参考|参见|引用|(?i:see)\s+)\s*(?:(?i:plan|case)\s*|用例\s*)*`?"
                      rf"(?P<id>{_CASE_ID})")
_ID_HEADERS = {"case", "case id", "用例", "用例 id", "用例id", "用例编号"}
_OP_HEADERS = {"初始状态和操作", "操作", "操作步骤", "步骤", "steps", "operation", "actions"}
_EXPECT_HEADERS = {"每步预期与失败判据", "预期", "预期结果", "预期与失败判据", "expected", "expected result", "expected results"}


def contains_reference(step):
    """A reference synopsis, including a negated one, is not an inline operation."""
    return any(_named_reference(match)
               for pattern in (_REFERENCE, _MENTION) for match in pattern.finditer(step))


def _named_reference(match):
    return (any(char.isdigit() for char in match["id"])
            or bool(match.groupdict().get("plan") or match.groupdict().get("case")))


def _references_in(case):
    if (not isinstance(case, dict) or case.get("required") is not True or case.get("issue_id")
            or case.get("rule_check_id") or not isinstance(case.get("steps"), list)):
        return []
    refs = []
    for index, step in enumerate(case["steps"]):
        if not isinstance(step, str):
            return []
        for clause in re.split(r"[。；;\n]", step):
            match = _REFERENCE.match(clause.strip())
            if not match:
                continue
            key = match["id"]
            # Ordinary words such as "Plan" or "the" are not case references.
            if not _named_reference(match):
                continue
            suffix = clause.strip()[match.end():].lstrip()
            if suffix and (not re.match(r"测试|执行|验证|检查|核对|复验|[.]$", suffix) or re.search(
                    r"可选|只记录|仅参考|无需|不执行|跳过", suffix)):
                return []
            refs.append((index, key))
    return refs


def _case_rows(body, *, named_upgrade=False):
    """Only an actual case table defines a row. Ambiguous definitions stay unusable."""
    rows = {}
    previous = []
    columns = None
    fence = ""
    comment = False
    for number, raw in enumerate(body.splitlines(), 1):
        line = raw.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", line):
                fence = ""
            continue
        opening = re.match(r"^(`{3,}|~{3,})", line)
        if opening:
            fence = opening[1]
        if "<!--" in line:
            comment = True
        hidden = comment or bool(opening) or raw.startswith(("    ", "\t"))
        if "-->" in line:
            comment = False
        if hidden or "|" not in line:
            previous, columns = [], None
            continue
        content = line.removeprefix("|").removesuffix("|")
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", content)]
        if (previous and len(cells) == len(previous)
                and all(re.fullmatch(r":?-{3,}:?", value) for value in cells)):
            headers = [cell.casefold() for cell in previous]
            columns = None
            if headers[0] in _ID_HEADERS:
                operations = [i for i, header in enumerate(headers) if header in _OP_HEADERS]
                expectations = [i for i, header in enumerate(headers) if header in _EXPECT_HEADERS]
                # Extra columns may carry preconditions or limits we cannot project.
                columns = ()
                plain_table = len(headers) == 3 and not named_upgrade
                upgrade_table = named_upgrade and headers == ["用例", "操作", "预期", "取证"]
                if (plain_table or upgrade_table) and len(operations) == len(expectations) == 1:
                    columns = operations[0], expectations[0]
        elif columns is not None:
            key = cells[0].strip("`")
            if named_upgrade:
                match = re.fullmatch(rf"({_CASE_ID})\s+(Android|iOS)升级", key)
                key = match.group(1) + " " + match.group(2) if match else ""
            if key and (named_upgrade or re.fullmatch(_CASE_ID, key)):
                if key in rows or not columns or len(cells) != (4 if named_upgrade else 3) or not all(cells):
                    rows[key] = None
                else:
                    operation, expected = columns
                    rows[key] = {"id": key, "line": number, "operation": cells[operation], "expected": cells[expected]}
        previous = cells
    return rows


def named_upgrade_destination(task, case):
    """Resolve one candidate destination from the same named and platform-bound case."""
    match = re.fullmatch(rf"({_CASE_ID})\s+(Android|iOS)覆盖升级与存储", case["title"])
    if not match or not any(re.fullmatch(
            r"保留数据执行跳版本(?:及|和)连续覆盖升级(?:[；;]不能卸载重装代替)?[。.]?", s) for s in case["steps"]):
        return None
    plan = approved_plan.context(task)
    if plan["status"] != "approved_saved_body":
        return None
    row = _case_rows(plan["body"], named_upgrade=True).get(match.group(1) + " " + match.group(2))
    if not row:
        return None
    first = re.split(r"[。；;]", row["operation"])[0]
    terms = " ".join([row["operation"], row["expected"], case["precondition"], *case["steps"]])
    if (not re.fullmatch(r"旧[A-Za-z0-9]+(?:、旧[A-Za-z0-9]+)*各?保留数据覆盖(?:安装)?候选包", first)
            or re.search(r"(?:无需|不必|不做|不执行|跳过|取消|禁止|可选|仅作示例|不验证).{0,16}(?:覆盖|升级|候选|本项|本用例)", terms)
            or re.search(r"(?:不再|不得|不必|不|未能|无法|无需)(?:保留|保持|恢复)", case["expected"])):
        return None
    return {"plan_sha256": plan["sha256"], "case_version": manual_cases.content_version(case), "rows": [row]}


def references(task, cases):
    """Map case indexes to the unique approved operations and expectations they cite."""
    if not isinstance(cases, list):
        return {}
    requests = {i: refs for i, case in enumerate(cases) if (refs := _references_in(case))}
    if not requests:
        return {}
    plan = approved_plan.context(task)
    if plan["status"] != "approved_saved_body":
        return {}
    rows = _case_rows(plan["body"])
    resolved = {}
    for index, refs in requests.items():
        if not all(rows.get(key) for _, key in refs):
            continue
        # Preserve source order and the first step that explicitly calls each row.
        first_steps = {}
        for step, key in refs:
            first_steps.setdefault(key, step)
        resolved[index] = {
            "plan_sha256": plan["sha256"], "case_version": manual_cases.content_version(cases[index]),
            "rows": [{**rows[key], "step_index": step} for key, step in first_steps.items()],
        }
    return resolved
