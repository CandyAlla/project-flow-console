"""Qualify the specific diagnostics a reviewed commit can retain through device testing."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import subprocess
import tempfile

import baseline_log_checks
import save_upgrade_checks
from reviewed_external_commit import _git


INVENTORY = "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py"
INVENTORY_SHA256 = "055004d1a4e96aa873435a6a7fa352f16d94e57234940b91f48d46ec66c51ed0"
AB_DIR = "Assets/Scripts/GameFoundation/ABTest"
OVERLAP = "[ERROR] Random entry and finalized policy overlap on the same platform: "


def _observed(run, command, exit_code):
    """Only inspect exact receipts. Never interpret or execute task-supplied shell."""
    forms = {command, f"/bin/zsh -lc '{command}'", f"/bin/bash -lc '{command}'"}
    matches = [entry.get("exitCode") for entry in run.get("commandExecutions") or []
               if entry.get("command") in forms]
    return bool(matches) and all(type(code) is int and code == exit_code for code in matches)


def _overlap(evidence):
    errors = re.findall(r"\[ERROR\][^。；;\n]*", "\n".join(evidence))
    # The audited checker reports every overlap on one line. Multiple keys,
    # unknown output, or a second failure require their own investigation.
    if len(errors) == 1 and errors[0].startswith(OVERLAP):
        match = re.fullmatch(r"(TEST_[A-Za-z0-9_]+)\((iOS)\)", errors[0][len(OVERLAP):].strip())
        if match:
            return match.group(1)
    return None


def _historical_overlap(root, base, head, key):
    # Narrow observer for the reviewed checker's iOS binary assignment and
    # finalized-policy diagnostic. Different checker versions or source layouts
    # require their own proof. The normal review has already checked the tree.
    policy = f"{AB_DIR}/ABTestMgr.Pawdoku.Finalized.cs"
    owner = f"{AB_DIR}/ABTestMgr.Pawdoku.Ios.cs"
    unchanged = (str(Path(INVENTORY).parent), "ProjectSettings/ProjectSettings.asset", owner, policy)
    if _git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", base, head, "--", *unchanged):
        return False
    if hashlib.sha256(baseline_log_checks._head_bytes(root, head, INVENTORY)).hexdigest() != INVENTORY_SHA256:
        return False
    # A changed reference elsewhere (including a removed call, new writer, or
    # symbol declaration) must not borrow this key's previous result.
    if _git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-G" + key, base, head, "--", "Assets"):
        return False
    ios = baseline_log_checks._head_bytes(root, head, owner).decode()
    fixed = baseline_log_checks._head_bytes(root, head, policy).decode()
    helper = re.search(r"^(?P<indent>[ \t]*)private\s+void\s+AssignBinaryIosCommercializationExperiment"
                       r"\s*\([^)]*\)\s*\{(?P<body>.*?)^(?P=indent)\}", ios, re.M | re.S)
    return bool(helper and "Random.value" in helper["body"]
                and re.search(r"\bSetAbTestGroup\s*\(\s*testKey\s*,", helper["body"])
                and re.search(r"\bpublic\s+const\s+string\s+" + key + r'\s*=\s*"' + key + '"', ios)
                and re.search(r"\bAssignBinaryIosCommercializationExperiment\s*\(\s*" + key + r"\s*,", ios)
                and re.search(r"\bnew\s*\(\s*" + key + r"\s*,\s*FinalizedExperimentStatus\.\w+\s*,"
                              r"\s*ABGroup\.\w+\s*,\s*FinalizedExperimentAudience\.\w+\s*,"
                              r"\s*FinalizedExperimentPlatform\.Ios\s*\)", fixed))


def _upgrade_case(result):
    if save_upgrade_checks._upgrade_cases(result):
        return True
    # This path always binds device results to the candidate commit. Accept
    # the equivalent mandatory case that describes an in-place upgrade without
    # repeating "candidate" in its setup.
    for case in result.get("manual_cases") or []:
        if (case.get("required") is not True or not case.get("title") or not case.get("precondition")
                or not save_upgrade_checks._strings(case.get("steps"))
                or not save_upgrade_checks._strings(case.get("failure_signals"))):
            continue
        direct_and_sequential = any(re.match(r"^\s*保留数据执行跳版本(?:及|和)连续覆盖升级(?:[。；;]|$)", step)
                                    for step in case["steps"])
        expected = case.get("expected") or ""
        if (re.search(r"旧包|旧版|历史包", case["precondition"]) and direct_and_sequential
                and re.search(r"存档|残局|进度", expected)
                and re.search(r"保持|保留|恢复|不丢|不重置", expected)):
            return True
    return False


def _manual_report(root, base, head):
    scanner = baseline_log_checks._head_bytes(root, head, save_upgrade_checks.SCANNER)
    if hashlib.sha256(scanner).hexdigest() not in save_upgrade_checks.TRUSTED_SCANNER_SHA256:
        return False
    # Run only the controller's previously audited standalone scanner, with
    # fixed arguments in an isolated Python process. Validate the complete JSON.
    with tempfile.TemporaryDirectory(prefix="pfc-external-upgrade-") as temp:
        script = Path(temp) / "check_save_upgrade_risks.py"
        script.write_bytes(scanner)
        _, code = save_upgrade_checks._report(script, root, base)
    return code == 2


def qualifies(task, rows):
    """Fail closed unless every open row has a current, positively identified origin."""
    try:
        execution = task["execution"]
        recheck = execution["blockerRecheck"]
        run, basis = recheck["run"], recheck["baseline"]
        root = Path(task["worktree"]["path"]).resolve()
        head = basis["head"]
        if (not re.fullmatch(r"[0-9a-f]{40,64}", head) or basis["worktree"] != str(root)
                or run["sessionSlot"] != "blockerRecheck" or not run["runId"] or not run["threadId"]
                or not run["finishedAt"] or run["toolCompletions"] < 1):
            return False
        runs = [item for item in task["knowledgeUsage"]["runs"] if item.get("stage") == "blocker-recheck"]
        if (not runs or runs[-1].get("id") != run["runId"] or runs[-1].get("threadId") != run["threadId"]
                or runs[-1].get("status") != "completed" or runs[-1].get("outputApplied") is not True):
            return False
        parents = _git(root, "rev-list", "-1", "--parents", "HEAD").decode().split()
        if len(parents) != 2 or parents[0] != head:
            return False
        base = parents[1]
        inventory = f"python3 -B {INVENTORY} --source "
        commands = {
            inventory + "working-tree --print-source-inventory": "current",
            inventory + f"revision --revision {base} --print-source-inventory": "baseline",
            f"python3 -B {save_upgrade_checks.SCANNER} --base {base} --json": "upgrade",
        }
        checks = {item["id"]: item for item in recheck["result"]["checks"]}
        observed = {}
        for row in rows:
            if row.get("route") != "blocking":
                continue
            command = row.get("command")
            kind = commands.get(command)
            current = row["context"]["current"]
            if (not kind or kind in observed or row["freshness"]["status"] != "current"
                    or any(not basis.get(k) or current.get(k) != basis[k]
                           for k in ("worktree", "head", "code_digest", "plan_digest"))
                    or not _observed(run, command, 2 if kind == "upgrade" else 1)):
                return False
            observed[kind] = True
            check = checks[row["recovery_issue_id"]]
            if check["status"] != "open" or not save_upgrade_checks._strings(check.get("evidence")):
                return False
            if kind == "upgrade":
                evidence = "\n".join(row["evidence"])
                if (not re.search(r"\bMANUAL_UPGRADE_REQUIRED\b", evidence) or not re.search(r"\bRED\b", evidence)
                        or "[ERROR]" in evidence or "[ERROR]" in "\n".join(check["evidence"])
                        or not _upgrade_case(execution["result"]) or not _manual_report(root, base, head)):
                    return False
            else:
                key = _overlap(row["evidence"])
                if not key or _overlap(check["evidence"]) != key:
                    return False
                observed[kind] = key
        if {"current", "baseline"} & observed.keys():
            key = observed.get("current")
            return bool(key and key == observed.get("baseline") and _historical_overlap(root, base, head, key))
        return bool(observed.get("upgrade"))
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        return False
