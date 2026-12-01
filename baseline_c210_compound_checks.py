"""Reobserve one reviewed compound diagnostic without weakening command identity.

The original failed row remains failed. A fixed controller observer redoes every
assertion in the reviewed companion; no worktree or /tmp Python is imported or
executed. Its business dependencies and independent-review gate stay required.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

import approved_plan
import baseline_log_checks as logs
import check_dependencies
from blocker_recovery import latest_user_inputs
import task_rules
import verification_results

_LOADED_RUNNER_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
KIND = "reobserved_c210_compound_log_diagnostic"
CHECK_ID = "C210-MAINTENANCE-LOG"
# Full original failed ledger row, including its controller run and evidence.
REVIEWED_ROW_SHA256 = "0a9ef9d23ad8627a86e0165c784249ae0878e5e691f1291872002396ee55f3bc"
SCOPE = "任务日志查询ios-ad-floor-queue-experiments及扫描发现的全库日志格式错误归属。"
SCAN = "python3 -B Tools/Docs/search_maintenance_logs.py --scope task --query ios-ad-floor-queue-experiments --format json"
COMPANION = "python3 -B /tmp/postcommit_facts.py"
HELPER_SHA = "40909ffd37b1a20926f9e083a66b7d754f1f0fdad324447a8c869d9107cf9d22"
BASE = "1ad6af3686564978ce4d3b08bebd0ba0d3f587dd"
START = "2414825a57d45821dc2f2827a910e8f66a1a29e2"
APPROVED_SHA = "593736bf4862afaf1aee85ae7b92f5bbb551b5ba422d8bcac6b438a0b874654d"
MERGE_SHA = "4d393fc21d75d2f64d53eafc0f7b710d4a4fa5179d5019ece95ac411bb199978"
SOURCE_SHA = "4a2f552e28e06cfd6fef4a293e3e2d059a44ac43c0e3c250d01cbdec050a8fc7"
REVIEW_SHA = "0c4915d2f0d9bdc76f45aa487fae21c3e1285d306af737fffc486528e08e9884"
PLAN = "Doc/plans/active/2026-11-19-ios-ad-floor-queue-experiments.md"
MANIFEST = "Doc/plans/active/2026-11-19-ios-ad-floor-queue-experiments.evidence/postcommit-inputs.json"
PARSER = "Tools/verify_ios_max3_sdk.py"
COMMENTS = "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py"
PINNED = {PARSER: "b654c706d88216da7fb632acbb7747f354d2f5edcdf198bf8ffdc11d48f4ff1e",
          logs.SCANNER: "42e4fa652f0577536748da8c7e4f4b70fd23079e89d53af360839b6a54d904fa",
          MANIFEST: "f6ce16447078c43663df7853dcb0763482d48036f90ad22ff882160683755ba9"}
REVIEW_INPUTS = {"c210-review-before.json": "0a47fa689567799bbb35b26417d26cc1e629852885576b63cd50f370a632b773",
                 "c210-review-after.json": "a543053dc5474ae519ca455e73969dc433236b54d84f3280b8b990cae50f824a"}
MATERIALS = {
    "lark-read-96587813c2fb45deab71dca434f55547.json": "0e1093bb7e4634776b41beb1d43c67f22e0e8d1a6dd076ac1ea1584682e03b55",
    "lark-read-1613aa19424346a994d12f403b936e11.json": "aacdf9c4a019d0ab906bd987b603ca029a99b173cd1cbe24009aec9d195a3762",
    "lark-read-e3614e9a0c6e4fa6a40c93eccd8e9232.json": "a32d1d05e7e9b2c2d9e19751e1eadccdb58b5393126d3ab77d326c6139c1f370",
    "lark-read-988a6bb14e644805a757aab21f4ffab0.json": "cef615076ca20db48568c42cb78bd9a87780092782b52265170dbc3058ce5715",
}
REQUIRED_CHECKS = frozenset(("C210-CONFIG-SCOPE", "C210-AB-CONTRACT", "C210-POOL-AND-SELECTION",
    "C210-REQUEST-CROSS-MATRIX", "C210-PRICE-AND-CALLBACK-REVIEW", "C210-CHECKER-VALIDITY", "C210-INDEPENDENT-REVIEW"))
COMMENT_FUNCTION_SHA = 'c6e5df598dde4bf109879a24000532019bc3ce7661878b79be1b29b490f35df7'
TASK_ID = "460d4124-9a83-4f5f-b8c9-33119d32c78e"
TASK_ROOT = Path(__file__).resolve().parent / ".runtime/pawdoku/tasks" / TASK_ID
REVIEW_ROOT = Path(__file__).resolve().parent / "Diagnostics/20261120-task-monitor"
TAGS = ("1.14.0-ios", "1.15.0-ios", "1.17.0-ios", "1.17.1-ios", "1.18.0-ios", "1.19.0-ios", "1.20.0-ios")
PROTECTED = ("ProjectSettings/ProjectSettings.asset", "Packages/manifest.json",
    "Assets/UDFramework/Scripts/Utilities/CPlayerPrefs.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/Strategy/NormalAdStrategy.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyAdsMgr.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/PaulAdEvent.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/StrategyMaxReward.cs")
START_PROTECTED = ("Assets/Scripts/MainGame/Helpers/AdsHelper.cs",
    "Assets/Scripts/MainGame/Helpers/IosMaxFirstRevenueService.cs",
    "Assets/Scripts/MainGame/Save/IosMaxFirstRevenueStateStore.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/IosMax3DisplayPriceSession.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/StrategyMaxInterstitial.cs")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _digest(value):
    return _sha(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def _candidate(row):
    return bool(isinstance(row, dict) and row.get("check_id") == CHECK_ID and row.get("scope") == SCOPE
                and row.get("status") == "failed" and "spec" not in row
                and row.get("command") == SCAN + "\n" + COMPANION
                and logs._signature(row) == REVIEWED_ROW_SHA256)


def scope_requires_compound(task):
    try:
        if (task.get("id") != TASK_ID or not task.get("plan", {}).get("approved")
                or task_rules.validate_binding(task) or not task_rules.current_digest(task)
                or approved_plan.context(task).get("status") != "approved_saved_body"
                or logs.scope_requires_global_logs(task)):
            return True
        # A composite business obligation cannot be downgraded to a notice.
        return any(row.get("check_id") == CHECK_ID and row.get("required") is True
                   for row in task_rules.view(task).get("checks", []))
    except (OSError, ValueError, TypeError, KeyError):
        return True


def _safe(path):
    path = Path(os.path.abspath(path))
    if path.resolve() != path or not path.is_file():
        raise ValueError("Linked or absent observer input")
    return path


def _git(root, *args, codes=(0,)):
    if args[0] not in {"show", "rev-parse", "grep", "diff", "ls-tree", "diff-tree", "ls-files"}:
        raise ValueError("Unexpected observer Git command")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(["git", "--no-replace-objects", "--no-optional-locks", "-c", "core.fsmonitor=false",
                           "-c", "diff.external=", *args], cwd=root, env=env, capture_output=True, timeout=30)
    if proc.returncode not in codes:
        raise ValueError("Observer Git read failed")
    return proc


def _source_exclusions(task, root):
    excluded = []
    for p in ((task.get("plan") or {}).get("finalPath") or task["paths"].get("planRelative"),
              (task.get("plan") or {}).get("htmlPath") or task["paths"].get("htmlRelative")):
        if p:
            absolute = (Path(p) if Path(p).is_absolute() else root / p).resolve()
            try:
                excluded.append(str(absolute.relative_to(root)))
            except ValueError:
                pass
    return sorted(excluded)


def _fresh_source(root, excluded):
    with verification_results.source_snapshot_scope():
        return verification_results.source_fingerprint(root, excluded)


def _business_receipts(task, result, root, current):
    # Use the controller's live evidence contract, including the approved Plan
    # revision for checks with declared dependencies.
    if not current or current.get("worktree") != str(root):
        raise ValueError("Missing business evidence context")
    required = [r for r in task_rules.view(task)["checks"] if r.get("required") and r.get("phase") == "implementation"]
    ids = {r["check_id"] for r in required}
    if ids != REQUIRED_CHECKS or len(required) != len(REQUIRED_CHECKS):
        raise ValueError("Missing complete business scope")
    runs = {r.get("id"): r for r in (task.get("knowledgeUsage") or {}).get("runs", [])}
    observed = []
    for rule in required:
        rows = [r for r in result.get("verification", []) if r.get("check_id") == rule["check_id"]
                and r.get("scope") == rule["scope"]]
        if not rows or any(r.get("status") == "failed" for r in rows):
            raise ValueError("Business check has unresolved failure")
        good = [r for r in rows if r.get("status") == "passed" and r.get("command") and r.get("evidence")
                and verification_results.evidence_freshness(r.get("verification_context"),
                    verification_results.context_for_check(current, r, binding=rule), require_run=True)["status"] == "current"]
        if len(good) != 1:
            raise ValueError("Business receipt is not current and exact")
        row = good[0]
        run = runs.get(row["verification_context"]["run_id"], {})
        if (run.get("status") != "completed" or run.get("outputApplied") is not True
                or Path(run.get("cwd") or "/").resolve() != root):
            raise ValueError("Missing completed controller receipt")
        observed.append({"check_id": row["check_id"], "scope": row["scope"], "signature": logs._signature(row),
                         "run_id": run["id"], "status": run["status"], "cwd": run["cwd"], "outputApplied": True})
    return {"context": current, "rows": observed}


def _task_signature(task, result):
    required_ids = {r["check_id"] for r in task_rules.view(task)["checks"]
                    if r.get("required") and r.get("phase") == "implementation"}
    checks = [r for r in result.get("verification", []) if r.get("check_id") in required_ids or _candidate(r)]
    supporting_runs = {(r.get("verification_context") or {}).get("run_id") for r in checks}
    fields = {"source": task.get("source"), "sourceRead": task.get("sourceRead"), "rules": task.get("ruleContract"),
              "plan": {k: task.get("plan", {}).get(k) for k in ("approved", "approvedContext", "ruleContractDigest")},
              "inputs": latest_user_inputs(task, limit=40), "checks": checks,
              "log_scope": {k: task.get("execution", {}).get(k) for k in
                            ("taskChangedFiles", "taskMixedChangedFiles", "taskChangedFileFingerprints")},
              "runs": [{k: r.get(k) for k in ("id", "status", "outputApplied", "cwd")}
                       for r in task.get("knowledgeUsage", {}).get("runs", []) if r.get("id") in supporting_runs]}
    return _digest(fields)


def _pure_parsers(parser, comments):
    """Load only independently pinned pure functions, never module imports."""
    if _sha(parser) != PINNED[PARSER]:
        raise ValueError("Parser changed")
    tree = ast.parse(comments.decode())
    comment_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "strip_csharp_comments")
    comment_code = ast.get_source_segment(comments.decode(), comment_node)
    # ast.get_source_segment(FunctionDef) omits decorators. Reject them before
    # compiling so an unpinned expression cannot execute at definition time.
    if comment_node.decorator_list or _sha(comment_code.encode()) != COMMENT_FUNCTION_SHA:
        raise ValueError("Comment lexer changed")
    namespace = {"re": re}
    exec(compile(ast.Module(body=[comment_node], type_ignores=[]), "<fixed-comment-lexer>", "exec"), namespace)
    nodes = [n for n in ast.parse(parser.decode()).body if isinstance(n, ast.FunctionDef) and n.name in {"canonical", "method"}]
    if {n.name for n in nodes} != {"canonical", "method"}:
        raise ValueError("Parser functions missing")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<fixed-companion-parser>", "exec"), namespace)
    return namespace["method"], namespace["canonical"]


def _observer(task, result, root, context, log_assessment):
    """Controller-owned equivalent of the reviewed companion's assertions."""
    files = {}
    def read(path):
        path = _safe(path)
        data = path.read_bytes()
        key = str(path)
        state = [_sha(data), path.stat().st_mode]
        if key in files and files[key] != state:
            raise ValueError("Observer input changed")
        files[key] = state
        return data
    def source(relative):
        return read(logs._safe_path(root, relative))
    def historic(ref, path):
        return _git(root, "show", ref + ":" + path).stdout
    # /tmp is a platform alias on macOS; the command identity remains exact,
    # while reads use its fixed canonical location and reject other links.
    if _sha(read("/private/tmp/postcommit_facts.py")) != HELPER_SHA:
        raise ValueError("Reviewed companion changed")
    source_text = read(TASK_ROOT / "source/document-1.md")
    if _sha(source_text) != SOURCE_SHA:
        raise ValueError("Original requirement changed")
    documents = task.get("sourceRead", {}).get("documents", [])
    if len(documents) != 4:
        raise ValueError("Missing original requirement material")
    observed_materials = set()
    for document in documents:
        if document.get("status") != "ready" or document.get("coverage") != "complete":
            raise ValueError("Incomplete original requirement material")
        material = _safe(document["materialPath"])
        if material.parent != TASK_ROOT / "source":
            raise ValueError("Unexpected original material location")
        if _sha(read(material)) != MATERIALS.get(material.name):
            raise ValueError("Original material changed")
        observed_materials.add(material.name)
    if observed_materials != set(MATERIALS):
        raise ValueError("Incomplete original material set")
    saved = read(TASK_ROOT / "approved-plan-context" / (APPROVED_SHA + ".md"))
    if _sha(saved) != APPROVED_SHA or approved_plan.context(task).get("body") != saved.decode():
        raise ValueError("Approved scope changed")
    merge = json.loads(read(TASK_ROOT / ("commit-merge-context-" + MERGE_SHA + ".json")))
    if _sha(json.dumps(merge, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()) != MERGE_SHA:
        raise ValueError("Merge approval changed")
    report_bytes = read(REVIEW_ROOT / "c210-final-independent-review.json")
    if _sha(report_bytes) != REVIEW_SHA:
        raise ValueError("Independent review changed")
    report = json.loads(report_bytes)
    if report.get("verdict") != "pass" or report.get("findings") or report.get("reviewed_head") != context["head"]:
        raise ValueError("Independent review not passed on current HEAD")
    manifests = []
    for key in ("before", "after"):
        filename = report["source_stability"][key]
        data = read(REVIEW_ROOT / filename)
        if _sha(data) != REVIEW_INPUTS.get(filename):
            raise ValueError("Independent review manifest changed")
        manifests.append(json.loads(data))
    prior, after = manifests
    if prior["sha256"] != after["sha256"] or len(after["sha256"]) != 971:
        raise ValueError("Incomplete independent review inputs")
    for path, digest in after["sha256"].items():
        if _sha(source(path)) != digest:
            raise ValueError("Independent reviewed source changed")
    if _sha(source(PLAN)) != report["current_plan_sha256"]:
        raise ValueError("Independent reviewed Plan changed")
    method, canonical = _pure_parsers(source(PARSER), source(COMMENTS))
    raw = re.findall(r"^\[row=\d+\]\s*(Pawdoku[^,]*),([0-9a-f]{16}),(\d+)\s*$", source_text.decode(), re.M)
    expected = {kind: [(n.strip(), u, int(p)) for n, u, p in raw if marker in n]
                for kind, marker in (("reward", "_RV_"), ("inter", "_Inter_"))}
    for kind, name, count in (("reward", "ios_max3_dynamic_reward_queue_210.json", 13),
                              ("inter", "ios_max3_dynamic_interstitial_queue_200.json", 22)):
        entries = json.loads(source("Assets/Resources/Config/AdConfigs/" + name))["entries"]
        actual = [(r["name"].strip(), r["adUnit"], r["floorEcpm"]) for r in entries]
        if actual != expected[kind] or len(actual) != count:
            raise ValueError("Original configuration table mismatch")
    floors = [r[2] for r in expected["inter"]]
    prices = [None, 0, -1, 84.99, 85, 85.01, float("nan"), float("inf"), -float("inf")]
    prices += [p + delta for p in floors for delta in (-.01, 0, .01)] + [86.99, 87, 87.01]
    policy = method(source("Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/IosMax3Commercialization210Policy.cs").decode(), "Select")
    if "entries[i].FloorEcpm > displayedEcpm" not in policy or "System.Math.Max(0, i - 2)" not in policy:
        raise ValueError("Selection source differs")
    for price in prices:
        valid = price is not None and math.isfinite(price) and price >= 85
        got = []
        if valid:
            for i, floor in enumerate(floors):
                if floor > price:
                    continue
                got = floors[max(0, i-2):i+1]
                break
            floor = max(p for p in floors if p <= price)
            want = sorted([floor] + sorted(p for p in floors if p > floor)[:2], reverse=True)
        else:
            want = []
        if got != want or price == 85 and got != [142, 110, 85]:
            raise ValueError("Independent boundary expectation differs")
    for ref, paths in ((BASE, PROTECTED), (START, START_PROTECTED)):
        for path in paths:
            if source(path) != historic(ref, path):
                raise ValueError("Protected owner changed: " + path)
    inter = START_PROTECTED[-1]
    if canonical(method(source(inter).decode("utf-8-sig"), "OnPaidEvent")) != canonical(method(historic(BASE, inter).decode("utf-8-sig"), "OnPaidEvent")):
        raise ValueError("Paid event changed")
    refs = {}
    for tag in TAGS:
        commit = _git(root, "rev-parse", tag + "^{commit}").stdout.decode().strip()
        if not re.fullmatch("[a-f0-9]{40}", commit):
            raise ValueError("Invalid historical object")
        refs[tag] = commit
        prefs = historic(commit, "Assets/UDFramework/Scripts/Utilities/CPlayerPrefs.cs").decode("utf-8-sig")
        app = historic(commit, "Assets/Scripts/GameFoundation/App/AppVersionMgr.cs").decode("utf-8-sig")
        if ("MMKV.GetString" not in method(prefs, "GetString") or "MMKV.SaveString" not in method(prefs, "SetString")
                or "if (AppVersion == 0)" not in method(app, "Init") or "IsFirstOpen = true" not in method(app, "Init")):
            raise ValueError("Historical persistence contract differs")
        found = _git(root, "grep", "-n", "-E", "pawdoku_max_first_revenue_v1|TEST_RV_Dymatic_ADD|TEST_PAW_MAX_V[567]", commit, "--", "Assets/Scripts", codes=(1,))
        if found.stdout or found.stderr:
            raise ValueError("Unexpected historical feature key")
    manifest_bytes = source(MANIFEST)
    if _sha(manifest_bytes) != PINNED[MANIFEST]:
        raise ValueError("Companion manifest changed")
    manifest = json.loads(manifest_bytes)
    if len(manifest["sha256"]) != 4078 or manifest["head"] != context["head"]:
        raise ValueError("Companion manifest coverage changed")
    for path, digest in manifest["sha256"].items():
        if _sha(source(path)) != digest:
            raise ValueError("Companion input changed: " + path)
    if _sha(source(PLAN)) != manifest["plan_sha256"]:
        raise ValueError("Companion Plan differs")
    # Rerun the original fixed scanner on isolated HEAD documents too, as the
    # companion did. Never invoke its mutable /tmp output or reported result.
    scanner = source(logs.SCANNER)
    if _sha(scanner) != PINNED[logs.SCANNER] or scanner != historic(context["head"], logs.SCANNER):
        raise ValueError("Scanner changed")
    for path in log_assessment["affected_paths"]:
        if "ios-ad-floor-queue-experiments" in path or source(path) != historic(context["head"], path):
            raise ValueError("Historical log changed or belongs to task")
    for path, digest in log_assessment["task_log_content_fingerprints"].items():
        if _sha(source(path)) != digest:
            raise ValueError("Observed task log changed")
    with tempfile.TemporaryDirectory(prefix="pfc-c210-compound-") as temporary:
        temporary = Path(temporary).resolve()
        for path in _git(root, "ls-tree", "-r", "--name-only", context["head"], "--", "Doc").stdout.decode().splitlines():
            if path.startswith(("Doc/logs/", "Doc/log-archive-before-")) or path == "Doc/log.md":
                dest = temporary / path
                if dest.resolve().relative_to(temporary) != Path(path):
                    raise ValueError("Nonlocal HEAD document")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(historic(context["head"], path))
        script = temporary / "scanner.py"
        script.write_bytes(scanner)
        headscan = logs._report(script, temporary, ["--scope", "task", "--query", "ios-ad-floor-queue-experiments"])
        if headscan["errors"] != log_assessment["errors"]:
            raise ValueError("Historical log scan differs")
    # Descriptive original helper Git reads were not pass predicates, but the
    # object availability and their source are still bound to this observation.
    for args in (("diff", "--no-ext-diff", "--no-textconv", "--name-only", BASE, START),
                 ("diff", "--no-ext-diff", "--no-textconv", "--shortstat", BASE, START),
                 ("diff-tree", "--no-commit-id", "--name-only", "-r", "e125b9aa7f08767c87d6daf5948fe3fe2a74b096"),
                 ("diff-tree", "--no-commit-id", "--name-only", "-r", START)):
        _git(root, *args)
    excluded = _source_exclusions(task, root)
    return {"files": files, "refs": refs, "source_revision": {"source_revision": _fresh_source(root, excluded)},
            "source_exclusions": excluded,
            "observed": {"raw_tables": [13, 22], "price_cases": len(prices), "protected_owners": 12,
                         "history_versions": 7, "manifest_inputs": 4078, "reviewed_inputs": 971,
                         "companion_status": "passed", "log_status": "failed"}}


def _log_inputs_revision(root):
    """Bind the fixed scanner's entry, archives and entire task log directory."""
    doc = root / "Doc"

    def archives():
        if doc.is_symlink():
            raise ValueError("Linked scanner directory")
        try:
            return sorted("Doc/" + path.name for path in doc.iterdir()
                          if path.name.startswith("log-archive-before-") and path.name.endswith(".md"))
        except FileNotFoundError:
            return []

    names = archives()
    revision = check_dependencies.fingerprint(root, ["Doc/log.md", "Doc/logs", *names])
    if archives() != names:
        raise ValueError("Archive membership changed during observation")
    return revision


def _inputs_match(observation, root):
    try:
        if not isinstance(observation, dict) or not observation.get("log_inputs_revision"):
            return False
        for raw, state in observation["files"].items():
            p = _safe(raw)
            if [_sha(p.read_bytes()), p.stat().st_mode] != state:
                return False
        if _fresh_source(root, observation["source_exclusions"]) != observation["source_revision"]["source_revision"]:
            return False
        if any(_git(root, "rev-parse", tag + "^{commit}").stdout.decode().strip() != ref
               for tag, ref in observation["refs"].items()):
            return False
        return observation["log_inputs_revision"] == _log_inputs_revision(root)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False


def _runner_digest():
    return _sha(Path(__file__).read_bytes())


def classify(task, result, context, round_paths=(), *, evidence_context=None):
    try:
        if task.get("id") != TASK_ID or evidence_context is None:
            return None
        runner_sha = _runner_digest()
        if runner_sha != _LOADED_RUNNER_SHA:
            return None
        rows = [r for r in result.get("verification", []) if _candidate(r)]
        if not rows or scope_requires_compound(task):
            return None
        basis = {k: str(context.get(k) or "") for k in logs.BASIS_KEYS}
        if not all(basis[k] for k in ("worktree", "head", "code_digest", "plan_digest")) or basis["head"] != START:
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path(task["worktree"]["path"]).resolve() or _git(root, "rev-parse", "HEAD").stdout.decode().strip() != basis["head"]:
            return None
        signature = _task_signature(task, result)
        receipts = _business_receipts(task, result, root, evidence_context(task, root, context))
        # This copy requests the fixed scanner; the original ledger row is
        # neither replaced nor relabeled. Its exact signature is bound below.
        scanner_rows = [{**r, "command": SCAN} for r in rows]
        log_revision = _log_inputs_revision(root)
        log_assessment = logs.classify(task, {**result, "verification": scanner_rows}, context, round_paths)
        if not log_assessment:
            return None
        observation = _observer(task, result, root, context, log_assessment)
        observation["log_inputs_revision"] = log_revision
        if (_task_signature(task, result) != signature
                or _business_receipts(task, result, root, evidence_context(task, root, context)) != receipts
                or _runner_digest() != runner_sha
                or _git(root, "rev-parse", "HEAD").stdout.decode().strip() != basis["head"]
                or not _inputs_match(observation, root)):
            return None
        return {"kind": KIND, "task_id": task["id"], "basis": basis, "runner_sha256": runner_sha,
                "task_signature": signature, "observation": observation, "business_receipts": receipts,
                "log_assessment": log_assessment,
                "checks": [{"check_id": r["check_id"], "scope": r["scope"], "command": r["command"],
                            "signature": logs._signature(r)} for r in rows], "check_ids": [CHECK_ID],
                "affected_paths": log_assessment["affected_paths"],
                "evidence": ["原复合记录仍为 failed；日志扫描的历史错误未修复。",
                    "服务端固定只读观察重新执行已审 companion 的全部断言：13/22 原表、78 价格边界、12 保护文件、7 历史源版本、4078 当前输入及独立 Review 971 输入。",
                    "未执行 /tmp helper 或工作区模块；helper 字节、规则、批准 Plan、原需求、历史 Git 引用及源码均绑定并复验。",
                    "当前全部必需业务检查及完整独立源码 Review 的原执行凭证仍有效；仅此精确诊断不阻塞本任务，后续控制台 Review 和人工验收不被替代。"]}
    except (OSError, ValueError, TypeError, KeyError, AssertionError, StopIteration, SyntaxError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get("kind") == KIND
                and assessment.get("runner_sha256") == _runner_digest() == _LOADED_RUNNER_SHA
                and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment, root):
    return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
                and assessment.get("runner_sha256") == _runner_digest() == _LOADED_RUNNER_SHA
                and Path(root).resolve() == Path(assessment.get("basis", {}).get("worktree") or "/").resolve()
                and _inputs_match(assessment.get("observation") or {}, Path(root).resolve()))


def current_task_matches(task, assessment):
    try:
        return bool(not scope_requires_compound(task) and assessment.get("task_id") == task.get("id")
                    and logs.current_task_matches(task, assessment.get("log_assessment") or {})
                    and assessment.get("task_signature") == _task_signature(task, task.get("execution", {}).get("result") or {}))
    except (OSError, ValueError, TypeError, KeyError):
        return False
