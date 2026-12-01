"""Observe the known save-risk diagnostic without approving upgrade compatibility.

The reviewed scanner's exit 2 requests detailed cases, multi-version review and
manual upgrade evidence. Only that diagnostic may move from implementation to
verification; the reported failed row and every other failure remain untouched.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from typing import Any

import baseline_log_checks as baseline
import check_specs
from codex_output import parse_structured_output
import task_rules
import verification_results


SCANNER = "Tools/check_save_upgrade_risks.py"
KIND = "manual_save_upgrade_verification"
BASIS_KEYS = baseline.BASIS_KEYS
# This exact revision uses only the Python standard library, reads Git/files,
# and distinguishes exit 2 (manual verification) from exit 1 (incomplete scan).
# Changed scanner code or new local dependencies require a fresh review.
TRUSTED_SCANNER_SHA256 = {"13b6001ee3f457311c38d41add4fba42dc4daa40172f57421c631d78f9de4ab1"}
_RULES = {"SAVE", "RECORD", "ENTRY", "BANK", "CONTRACT", "SERIALIZER"}
_ARTIFACTS = {"detailed_test_cases", "multi_version_upgrade_review", "manual_upgrade_evidence"}
_REPORT_KEYS = {"status", "severity", "required_artifacts", "repo", "base", "head", "scope",
                "changed_files", "findings", "limit"}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _strings(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(_text(item) for item in value)


def _separate_package_routes(steps: list[str]) -> bool:
    """Recognize a source-to-candidate install followed by a separate intermediate route."""
    for index, step in enumerate(steps):
        install = re.search(r"不卸载[，,\s]*覆盖(?:安装)?(?:到|至)?候选", step)
        if not install:
            continue
        prefix = " ".join([*steps[:index], step[:install.start()]])
        origin = re.search(r"(?:从|在|启动|还原|恢复)(?:真实)?(?:旧包|旧安装|历史包|历史安装|旧版)", prefix)
        if (not origin or re.search(r"中间(?:包|版本)|候选|(?:^|[。，,；;\s]|先|已)(?:清档|清除数据|卸载旧包)",
                                    prefix[origin.end():])
                or re.search(r"(?:未执行|不执行|无需|跳过|禁止|是否|能否|仅记录|只记录).{0,12}$", step[:install.start()])):
            continue
        for branch in steps[index + 1:]:
            if (re.match(r"\s*(?:另从|另用|另取|重新从|再从).{0,35}(?:经|安装|升至|升级到).{0,12}"
                         r"中间(?:包|版本).{0,35}(?:再|后).{0,8}(?:升级|覆盖候选|安装候选)", branch)
                    and not re.search(r"(?:无需|不必|跳过|禁止|不再|不执行)", branch)):
                return True
    return False


def _upgrade_cases(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Require concrete mandatory cases, never infer acceptance from a title."""
    selected = []
    for index, case in enumerate(result.get("manual_cases") or []):
        if not isinstance(case, dict) or case.get("required") is not True:
            continue
        if not (_text(case.get("title")) and _text(case.get("precondition"))
                and _text(case.get("expected")) and _strings(case.get("steps"))
                and _strings(case.get("failure_signals"))):
            continue
        steps = " ".join(case["steps"])
        setup = _text(case.get("precondition")) + " " + steps
        expected = _text(case.get("expected"))
        # A step explicitly recording old/new packages supplies both package
        # identities. Merely mentioning that spelling in a title or reference
        # is insufficient; all upgrade paths and preservation checks below
        # still have to be present in this same mandatory case.
        recorded_packages = any(re.search(
            r"(?:^|[。；;\n])\s*(?:记录|留存|保存)[^。；;\n]{0,40}旧\s*/\s*新包", step)
            for step in case["steps"])
        source = recorded_packages or re.search(
            r"旧包|历史包|源包|旧版|旧档|历史版本|旧安装|历史安装|旧残局"
            r"|(?:old|source|historical) (?:build|package|save|version)", setup, re.I)
        destination = recorded_packages or re.search(r"候选|candidate", setup, re.I)
        # A feature-named case needs an explicit package action. Older
        # upgrade-titled cases can use shorthand such as “覆盖到 2.2.0”.
        upgrade_action = re.search(r"升级|upgrade|覆盖(?:安装|候选|旧包|新包|目标包)", steps, re.I)
        if not upgrade_action and "覆盖" in steps:
            upgrade_action = re.search(r"升级|upgrade", case["title"], re.I)
        if not (source and destination and upgrade_action
                and (re.search(r"直接|跳版本|direct|skip", steps, re.I) or _separate_package_routes(case["steps"]))
                and re.search(r"连续|中间|sequential|intermediate", steps, re.I)
                and re.search(r"存档|原题|残局|进度|关号|盘面|库存|save|progress|board|state", expected, re.I)
                and re.search(r"保留|保持|不丢|不换|不推进|不覆盖|不重置|恢复|preserv|unchanged|retain|restore", expected, re.I)):
            continue
        selected.append({"index": index, "title": case["title"], "signature": baseline._signature(case)})
    return selected


def missing_required_upgrade_case(task: dict[str, Any]) -> bool:
    """Current-state guard for cached observations; it never creates a case."""
    result = (task.get("execution") or {}).get("result") or {}
    return not bool(_upgrade_cases(result))


def manual_cases_match(task: dict[str, Any], assessment: dict[str, Any]) -> bool:
    """A cached observation cannot outlive its detailed, mandatory manual cases."""
    result = (task.get("execution") or {}).get("result") or {}
    current = _upgrade_cases(result)
    return bool(current) and any(case in current for case in assessment.get("manual_cases") or [])


def _request(check: dict[str, Any]) -> tuple[tuple[str, str | None], ...] | None:
    if (check.get("status") != "failed" or not _text(check.get("check_id"))
            or not _text(check.get("scope")) or "spec" in check):
        return None
    # Narrative evidence can contain historical errors or other tools' exits.
    # Select only the declared fixed commands here; their fresh child-process
    # results and strict reports below decide routing. Keep the raw row intact.
    command = _text(check.get("command"))
    lines = [line.strip() for line in command.split("\n") if line.strip()]
    if not lines or len(lines) > 8 or len(command) > 8192:
        return None
    refs = []
    for line in lines:
        # Reuse the maintenance adapter's narrow historical environment
        # prefixes, but not its log-only output redirection/pipeline support.
        # Only fixed scanner arguments survive; no supplied environment or
        # shell text reaches the actual runner below.
        if any(character in line for character in ";&|<>()"):
            return None
        words = check_specs._legacy_words(line)
        if words is None:
            return None
        args = ["python3", *words]
        if len(args) not in (4, 5, 6, 7) or args[:2] != ["python3", SCANNER]:
            return None
        options = {}
        index = 2
        while index < len(args):
            flag = args[index]
            if flag not in {"--base", "--head", "--json"} or flag in options:
                return None
            index += 1
            if flag == "--json":
                options[flag] = True
            else:
                if index == len(args):
                    return None
                options[flag] = args[index]
                index += 1
        # Text and JSON are both presentation forms of this fixed diagnostic;
        # the actual runner always requests and validates its own JSON report.
        if "--base" not in options:
            return None
        base, head = options["--base"], options.get("--head")
        for ref in (base, head):
            if ref is not None and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", ref)
                    or ".." in ref or "//" in ref or ref.endswith(("/", ".", ".lock"))):
                return None
        refs.append((base, head))
    # Committed history can supplement, never replace a scan that covers the
    # current working tree and untracked files named by this diagnostic scope.
    return tuple(refs) if any(head is None for _, head in refs) else None


def _commit(root: Path, ref: str) -> str:
    value = baseline._git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    if not re.fullmatch(r"[a-f0-9]{40,64}", value):
        raise ValueError("Unresolved save-risk base")
    return value


def _report(script: Path, root: Path, base: str, head: str | None = None) -> tuple[dict[str, Any], int]:
    command = [sys.executable, "-I", "-B", str(script), "--repo-root", str(root), "--base", base]
    if head is not None:
        command.extend(["--head", head])
    command.append("--json")
    completed = subprocess.run(command, cwd=root, capture_output=True, check=False, timeout=45)
    if completed.returncode not in (0, 2) or completed.stderr or len(completed.stdout) > 4_000_000:
        raise ValueError("Not a complete manual-upgrade diagnostic")
    report = parse_structured_output(completed.stdout.decode("utf-8"))[0]
    if (set(report) != _REPORT_KEYS or report["base"] != base or report["head"] != head
            or report["scope"] != ("commits_only" if head is not None else "base_to_worktree_including_untracked")
            or not isinstance(report["repo"], str) or Path(report["repo"]).resolve() != root
            or type(report["changed_files"]) is not int or report["changed_files"] < 0
            or not _text(report["limit"])):
        raise ValueError("Unexpected save-risk report")
    if completed.returncode == 0:
        if (report["status"] != "NO_KNOWN_RULE_MATCH" or report["severity"] is not None
                or report["required_artifacts"] != {} or report["findings"] != []):
            raise ValueError("Unexpected clean diagnostic report")
        return report, completed.returncode
    if (report["status"] != "MANUAL_UPGRADE_REQUIRED" or report["severity"] != "RED"
            or report["changed_files"] <= 0):
        raise ValueError("Unexpected manual-upgrade diagnostic report")
    artifacts = report["required_artifacts"]
    if (not isinstance(artifacts, dict) or set(artifacts) != _ARTIFACTS
            or any(not _text(value) for value in artifacts.values())):
        raise ValueError("Missing required upgrade artifacts")
    findings = report["findings"]
    if not isinstance(findings, list) or not findings or len(findings) > report["changed_files"]:
        raise ValueError("Missing actual risk findings")
    seen = set()
    for finding in findings:
        if not isinstance(finding, dict) or set(finding) != {"path", "rules"}:
            raise ValueError("Malformed risk finding")
        path, rules = finding["path"], finding["rules"]
        if (not isinstance(path, str) or not path or "\\" in path or "\x00" in path
                or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts or path in seen
                or not _strings(rules) or len(set(rules)) != len(rules) or not set(rules) <= _RULES):
            raise ValueError("Unknown risk finding")
        seen.add(path)
    return report, completed.returncode


def classify(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any],
             round_paths: Any = ()) -> dict[str, Any] | None:
    """Rerun a fixed diagnostic; never turn it into passed or approved evidence."""
    try:
        cases = _upgrade_cases(result)
        if (not (task.get("plan") or {}).get("approved") or not cases
                or task_rules.validate_binding(task)):
            return None
        basis = {key: str(context.get(key) or "") for key in BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path((task.get("worktree") or {}).get("path") or "").resolve():
            return None
        if _commit(root, "HEAD") != basis["head"]:
            return None
        execution = task.get("execution") or {}
        changed = set(round_paths or []) | set(result.get("changed_files") or [])
        changed |= set(execution.get("taskChangedFiles") or []) | set(execution.get("taskMixedChangedFiles") or [])
        changed |= set(execution.get("roundChangedFiles") or [])
        if SCANNER in changed:
            return None
        candidates = []
        for check in result.get("verification") or []:
            if not isinstance(check, dict) or (refs := _request(check)) is None:
                continue
            binding = task_rules.check_binding(task, check["check_id"], check["scope"])
            # A diagnostic observer cannot weaken an exact, approved obligation
            # to complete this check during implementation, even after rerun.
            if binding and binding["required"] and binding["phase"] == "implementation":
                continue
            candidates.append((check, refs))
        if not candidates:
            return None
        scanner = baseline._head_bytes(root, basis["head"], SCANNER)
        scanner_hash = hashlib.sha256(scanner).hexdigest()
        if scanner_hash not in TRUSTED_SCANNER_SHA256:
            return None
        before = verification_results.source_fingerprint(root)
        accepted, reports, report_exit_codes = [], {}, {}
        with tempfile.TemporaryDirectory(prefix="pfc-save-upgrade-") as temporary:
            script = Path(temporary) / "check_save_upgrade_risks.py"
            script.write_bytes(scanner)
            for check, refs in candidates:
                check_rows = []
                for ref, head_ref in refs:
                    base = _commit(root, ref)
                    head = _commit(root, head_ref) if head_ref is not None else None
                    key = base if head is None else base + ".." + head
                    if key not in reports:
                        reports[key], report_exit_codes[key] = _report(script, root, base, head)
                    row = {"check_id": check["check_id"], "scope": check["scope"],
                           "command": check["command"], "signature": baseline._signature(check),
                           "base_ref": ref, "base": base, "exit_code": report_exit_codes[key]}
                    if head_ref is not None:
                        row.update({"head_ref": head_ref, "head": head})
                    check_rows.append(row)
                if not any(row["exit_code"] == 2 for row in check_rows):
                    raise ValueError("No actual manual-upgrade diagnostic for this failed check")
                accepted.extend(check_rows)
        if (verification_results.source_fingerprint(root) != before or _commit(root, "HEAD") != basis["head"]
                or any(not _refs_match(root, row) for row in accepted)
                or baseline._head_bytes(root, basis["head"], SCANNER) != scanner):
            return None
        return {"kind": KIND, "task_id": str(task.get("id") or ""), "basis": basis,
                "checks": accepted, "check_ids": list(dict.fromkeys(row["check_id"] for row in accepted)),
                "source_revision": before, "scanner_sha256": scanner_hash,
                "manual_cases": cases, "reports": copy.deepcopy(reports),
                "report_exit_codes": report_exit_codes, "route": "verification",
                "evidence": [
                    f"服务端以固定只读命令实际复跑存档风险扫描：{len(reports)} 个范围，"
                    f"其中 {sum(code == 2 for code in report_exit_codes.values())} 个 exit=2、status=MANUAL_UPGRADE_REQUIRED、severity=RED，含有效风险命中；"
                    f"{sum(code == 0 for code in report_exit_codes.values())} 个 exit=0、status=NO_KNOWN_RULE_MATCH，仅作补充诊断，不抵消历史 RED。",
                    "每项均包含当前工作区及未跟踪文件的扫描；指定 --head 的提交范围扫描仅作历史补充，不代替当前工作区覆盖。",
                    f"扫描器与 HEAD {basis['head']} 字节一致，属于已核实的标准库独立实现；扫描前后源码内容指纹一致。",
                    "该退出码要求人工升级验证，不证明功能故障或兼容通过；原 failed 及风险命中完整保留。",
                    "已有必需升级用例：" + "、".join(case["title"] for case in cases),
                    "阶段要求：详细测试用例、多版本升级 Review 资料须在兼容性 Review 收口前提供；本阶段 required 实施检查和控制台后续独立 Review 仍须实际完成。真实缺陷及明确要求在实施阶段完成的义务不能豁免。",
                    "固定实测风险诊断及尚待准备的真实升级验收安装包、实际支持版本与旧档样本、运行证据属于 pending_verification；若本阶段实施和审查资料已完整，不得仅因这些运行验收准备未完成而判定实施缺陷或返回 partial/blocked。该风险诊断不阻止代码提交、制作测试包或继续修复，其他真实门禁仍有效。",
                    "真实候选包覆盖升级证据须在发布放行前补齐；原 failed、未关闭问题及人工验收要求保留，不自动改写问题状态，不标记 passed、兼容已验收或可发布。",
                ]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def _refs_match(root: Path, row: dict[str, Any]) -> bool:
    # Old assessments have no head fields and remain valid working-tree scans.
    return (_commit(root, row["base_ref"]) == row["base"]
            and (_commit(root, row["head_ref"]) == row.get("head") if row.get("head_ref")
                 else row.get("head") is None))


def _recorded_requests_match(rows: Any) -> bool:
    """Missing head metadata cannot downgrade a cached commit scan to worktree."""
    if not isinstance(rows, list) or not rows:
        return False
    groups = {}
    for row in rows:
        if not isinstance(row, dict):
            return False
        if (not re.fullmatch(r"[a-f0-9]{40,64}", _text(row.get("base")))
                or (not re.fullmatch(r"[a-f0-9]{40,64}", _text(row.get("head")))
                    if row.get("head_ref") else row.get("head") is not None)):
            return False
        identity = tuple(_text(row.get(key)) for key in ("check_id", "scope", "signature", "command"))
        if not all(identity):
            return False
        groups.setdefault(identity, []).append((row.get("base_ref"), row.get("head_ref")))
    for (check_id, scope, _, command), actual in groups.items():
        expected = _request({"check_id": check_id, "scope": scope, "command": command, "status": "failed"})
        if expected is None or tuple(actual) != expected:
            return False
    return True


def current_inputs_match(assessment: dict[str, Any], root: Path) -> bool:
    try:
        root = root.resolve()
        basis = assessment.get("basis") or {}
        return bool(assessment.get("source_revision")) and _recorded_requests_match(assessment.get("checks")) and (
            str(root) == basis.get("worktree") and _commit(root, "HEAD") == basis.get("head")
            and hashlib.sha256(baseline._head_bytes(root, basis["head"], SCANNER)).hexdigest()
                == assessment.get("scanner_sha256") in TRUSTED_SCANNER_SHA256
            and verification_results.source_fingerprint(root) == assessment["source_revision"]
            and all(_refs_match(root, row) for row in assessment.get("checks") or [])
        )
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False


def matches(check: dict[str, Any], assessment: Any, context: dict[str, Any]) -> bool:
    if (not isinstance(assessment, dict) or assessment.get("kind") != KIND
            or assessment.get("route") != "verification" or _request(check) is None
            or not assessment.get("manual_cases")):
        return False
    basis = assessment.get("basis") or {}
    if (not all(basis.get(key) for key in ("worktree", "head", "code_digest", "plan_digest"))
            or any(basis.get(key, "") != str(context.get(key) or "") for key in BASIS_KEYS)):
        return False
    rows = [row for row in assessment.get("checks") or []
            if isinstance(row, dict) and row.get("check_id") == check.get("check_id")
            and row.get("scope") == check.get("scope") and row.get("signature") == baseline._signature(check)]
    return (bool(rows) and all(row.get("command") == check.get("command") for row in rows)
            and _recorded_requests_match(rows))


def route(check: dict[str, Any], assessment: dict[str, Any]) -> str:
    return "verification" if matches(check, assessment, assessment.get("basis") or {}) else "blocking"
