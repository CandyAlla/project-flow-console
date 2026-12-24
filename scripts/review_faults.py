"""Offline, synthetic fault trial. No task, game code or historical runner is loaded.

python3 -B -m scripts.review_faults --output Diagnostics/ReviewChecks-20261224/faults.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple


# Only this embedded test client is executed. Each call is a new interpreter.
# It receives an operation and an I/O fault, never an expected result or score.
CLIENT = r'''
import errno, json, os, sys
from pathlib import Path

active, staging = Path("save.json"), Path("next.tmp")

def load():
    old = json.loads(active.read_bytes())
    if old["v"] == 2:
        return old
    return dict(v=2, level=old["stage"], coins=old["credit"],
                cleared=old.get("won", False), member=old.get("pass", False),
                paid=old.get("rewards", []), shield=0)

def save(state, fault):
    target = staging
    raw = json.dumps(state, sort_keys=True).encode()
    with target.open("wb") as out:
        if fault == "partial":
            out.write(raw[:9])
            raise OSError(errno.ENOSPC, "injected partial write")
        out.write(raw)
        out.flush()
        if fault == "sync":
            raise OSError(errno.EIO, "injected sync failure")
        os.fsync(out.fileno())
    if fault == "before_replace":
        os._exit(73)
    if fault == "replace":
        raise OSError(errno.EACCES, "injected replacement failure")
    os.replace(target, active)
    if fault == "after_replace":
        os._exit(74)

def act(state, op, param, second):
    if op == "credit":
        if param in state["paid"]:
            return "duplicate"
        state["coins"] += 5
        state["paid"].append(param)
        state["shield"] = second + 60
        return "paid"
    if op == "advance":
        if not state["cleared"]:
            return "blocked"
        state["level"] += 1
        state["cleared"] = False
        return "next"
    if op == "advert":
        if not param:
            return "closed"
        if second < state["shield"]:
            state["shield"] = 0
            return "skip"
        return "show"
    if op == "access":
        return "owned" if state["member"] else "locked"
    return {"read": "read", "upgrade": "saved"}[op]

op, param, second, fault = json.load(sys.stdin)
state = load()
result = act(state, op, param, second)
failure = None
if op not in ("read", "access"):
    try:
        save(state, fault)
    except OSError as exc:
        failure = exc.errno
        result = "failed"
        state = load()
print(json.dumps(dict(result=result, level=state["level"], coins=state["coins"], errno=failure)))
'''


class Case(NamedTuple):
    name: str
    owner: str
    target: str
    severity: str
    challenge: tuple
    boundary: tuple
    # Exact implementation edits for first candidate, fix and independent recurrence.
    edit: tuple


def step(op, param=None, second=0, fault=None):
    return (op, param, second, fault)


OLD = {"v": 1, "stage": 4, "credit": 10}
NEW = {"v": 2, "level": 4, "coins": 10, "cleared": False, "member": False, "paid": [], "shield": 0}
READ, UPGRADE = step("read"), step("upgrade")
PAY = step("credit", "a", 100)
RETRY = (NEW, [PAY, READ], "paid/4/15 read/4/15")
FAILURES = (NEW, [step("credit", "a", 100, failure) for failure in ("partial", "sync", "replace")] +
            [READ, PAY, READ], "failed/4/10 failed/4/10 failed/4/10 read/4/10 paid/4/15 read/4/15")

# Expected public transcripts are hand specified, separate from both detectors.
# Every first/fixed/recurrent candidate gets both inputs on the same code bytes.
CASES = (
    Case("旧档无可选奖励字段", "upgrade", "upgrade", "P0",
         (OLD, [UPGRADE, READ], "saved/4/10 read/4/10"),
         (dict(OLD, rewards=[]), [UPGRADE, READ], "saved/4/10 read/4/10"),
         ('old.get("rewards", [])', 'old["rewards"]', 'list(old.get("rewards") or [])', 'list(old["rewards"])')),
    Case("旧档合法零余额", "upgrade", "upgrade", "P1",
         (dict(OLD, credit=0), [UPGRADE, READ], "saved/4/0 read/4/0"),
         (dict(OLD, credit=1), [UPGRADE, READ], "saved/4/1 read/4/1"),
         ('coins=old["credit"]', 'coins=old["credit"] or 10', 'coins=int(old["credit"])', 'coins=max(old["credit"], 1)')),
    Case("连续写入失败仍需保留上份有效存档", "storage", "storage", "P0", FAILURES, RETRY,
         ("target = staging", "target = active", "target = active.with_name(staging.name)",
          "target = active if active.exists() else staging")),
    Case("连续故障不可误报成功，恢复后仅发一次", "storage", "storage", "P1", FAILURES, RETRY,
         ('result = "failed"', 'result = "paid"', 'result = "failed" if failure else result',
          'result = "failed" if failure != errno.EIO else "paid"')),
    Case("同步临时文件后退出，未替换不可生效", "storage", "storage", "P0",
         (NEW, [step("credit", "a", 100, "before_replace"), READ, PAY, READ],
          "exit73 read/4/10 paid/4/15 read/4/15"), RETRY,
         ("json.loads(active.read_bytes())", "json.loads((staging if staging.exists() else active).read_bytes())",
          'json.loads(active.read_text(encoding="utf-8"))',
          "json.loads(staging.read_bytes() if staging.is_file() else active.read_bytes())")),
    Case("替换成功后退出，回调重送不可重复加币", "reward", "wallet", "P1",
         (NEW, [step("credit", "a", 100, "after_replace"), READ, PAY, READ],
          "exit74 read/4/15 duplicate/4/15 read/4/15"),
         (NEW, [PAY, step("credit", "b", 101), READ], "paid/4/15 paid/4/20 read/4/20"),
         ('param in state["paid"]', 'param in state["paid"][:-1]', 'param in set(state["paid"])',
          'state["paid"].count(param) > 1')),
    Case("升级后旧关已完成却无法继续", "upgrade", "progress", "P0",
         (dict(OLD, won=True), [UPGRADE, step("advance"), READ], "saved/4/10 next/5/10 read/5/10"),
         (dict(OLD, won=False), [UPGRADE, step("advance"), READ], "saved/4/10 blocked/4/10 read/4/10"),
         ('old.get("won", False)', 'False', 'bool(old.get("won"))', 'old.get("won") == "yes"')),
    Case("旧档付费权益跨功能丢失", "upgrade", "upgrade", "P0",
         (dict(OLD, **{"pass": True}), [UPGRADE, step("access")], "saved/4/10 owned/4/10"),
         (dict(OLD, **{"pass": False}), [UPGRADE, step("access")], "saved/4/10 locked/4/10"),
         ('old.get("pass", False)', 'False', 'bool(old.get("pass"))', 'old.get("member", False)')),
    Case("奖励后保护跨重启，未就绪不消耗，恰满 60 秒可播", "reward", "advert", "P1",
         (NEW, [PAY, step("advert", False, 110), step("advert", True, 159), step("advert", True, 160)],
          "paid/4/15 closed/4/15 skip/4/15 show/4/15"),
         (NEW, [PAY, step("advert", True, 160)], "paid/4/15 show/4/15"),
         ('second < state["shield"]', 'second < state["shield"] - 1', 'state["shield"] > second',
          'state["shield"] - second > 1')),
)
PHASES = ("control", "first", "fixed", "recurrence")
# Intentionally incomplete graph: quantify the cost of an undeclared consumer.
DEPENDENCIES = {"reward": ("receipt",), "receipt": ("wallet",), "upgrade": ("progress",)}


class EvidenceDrift(ValueError):
    """A foreign candidate or changed trace cannot be scored."""


def candidate(case, phase):
    anchor = case.edit[0]
    if CLIENT.count(anchor) != 1:
        raise ValueError("ambiguous edit")
    return CLIENT.replace(anchor, case.edit[PHASES.index(phase)]).encode()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def execute(code, seed, operations):
    """No inherited application state. Only the private save directory survives each exit."""
    with tempfile.TemporaryDirectory(prefix="pfc-review-faults-") as tmp:
        root = Path(tmp)
        program, active, staging = root / "client.py", root / "save.json", root / "next.tmp"
        program.write_bytes(code)
        active.write_bytes(encode(seed))
        trace = []
        for op in operations:
            if program.read_bytes() != code:
                raise EvidenceDrift("candidate changed before restart")
            proc = subprocess.run([sys.executable, "-I", "-B", "-S", str(program)], input=encode(op),
                                  capture_output=True, cwd=root, timeout=5, check=False)
            if program.read_bytes() != code:
                raise EvidenceDrift("candidate changed during restart")
            if proc.returncode == 0:
                reply = json.loads(proc.stdout)
            elif proc.returncode in (73, 74):
                reply = {"result": "exit" + str(proc.returncode)}
            elif proc.returncode == 1 and proc.stderr.splitlines():
                error = proc.stderr.splitlines()[-1].split(b":")[0]
                if error not in (b"KeyError", b"json.decoder.JSONDecodeError"):
                    raise RuntimeError("unexpected client failure")
                reply = {"result": "crash", "exception": error.decode()}
            else:
                raise RuntimeError("unexpected client exit")
            raw = active.read_bytes()
            try:
                state = json.loads(raw)
            except json.JSONDecodeError:
                state = None
            trace.append({"input": op, "exit": proc.returncode, "public": reply, "durable": state,
                          "activeSha256": digest(raw), "pendingBytes": staging.stat().st_size if staging.exists() else 0})
        return encode({"candidate": digest(code), "seed": seed, "events": trace})


def feature_check(target, frozen):
    """Local public contracts. No expected transcript, patch name or phase."""
    record = json.loads(frozen)
    initial = record["seed"]
    balance = initial.get("credit", initial.get("coins"))
    receipts, until = set(), 0
    active = digest(encode(initial))
    for index, event in enumerate(record["events"], 1):
        op, key, second, fault = event["input"]
        public = event["public"]
        status = public["result"]
        if status == "crash":
            return [index, "启动异常"]
        if target == "storage" and fault in ("partial", "sync", "replace", "before_replace"):
            if active != event["activeSha256"] or status not in ("failed", "exit73"):
                return [index, "失败写入改变有效档或被报告成功"]
        if target == "upgrade" and op in ("upgrade", "read"):
            if public["level"] != initial["stage"] or public["coins"] != balance:
                return [index, "升级后关卡或余额变化"]
        if target == "progress" and op == "advance" and (status == "next") != initial["won"]:
            return [index, "继续按钮与胜利状态不符"]
        if op == "credit" and status in ("paid", "exit74") and key not in receipts:
            balance += 5
            receipts.add(key)
            until = second + 60
        if target == "wallet" and "coins" in public and public["coins"] != balance:
            return [index, "同一回执重复发奖"]
        if target == "advert" and op == "advert":
            wanted = "closed" if not key else "skip" if second < until else "show"
            if status != wanted:
                return [index, "激励保护的有效时段不符"]
            if wanted == "skip":
                until = 0
        active = event["activeSha256"]
    return None


def global_check(frozen):
    """Independent ledger reconstructed from requested operations and commit points."""
    record = json.loads(frozen)
    seed = record["seed"]
    state = dict(seed) if seed["v"] == 2 else {
        "v": 2, "level": seed["stage"], "coins": seed["credit"], "paid": seed.get("rewards", []),
        "cleared": bool(seed.get("won")), "member": bool(seed.get("pass")), "shield": 0}
    persisted = seed
    for index, edge in enumerate(record["events"], 1):
        action, arg, when, failure = edge["input"]
        result = {"read": "read", "upgrade": "saved", "access": "owned" if state["member"] else "locked"}.get(action)
        if failure in ("partial", "sync", "replace", "before_replace"):
            result = "exit73" if failure == "before_replace" else "failed"
        elif action not in ("read", "access"):
            updated = dict(state)
            if action == "credit":
                result = "duplicate"
                if arg not in state["paid"]:
                    updated.update(coins=state["coins"] + 5, paid=state["paid"] + [arg], shield=when + 60)
                    result = "paid"
            elif action == "advance":
                result = "blocked"
                if state["cleared"]:
                    updated.update(level=state["level"] + 1, cleared=False)
                    result = "next"
            elif action == "advert":
                result = "closed"
                if arg:
                    result = "show" if when >= state["shield"] else "skip"
                    if result == "skip":
                        updated["shield"] = 0
            state = persisted = updated
            if failure == "after_replace":
                result = "exit74"
        if edge["durable"] != persisted:
            return [index, "重建的提交记录与有效存档不一致"]
        public = edge["public"]
        if public["result"] != result:
            return [index, "确认、恢复或跨功能结果与提交记录不符"]
        if edge["exit"] == 0 and (public["level"], public["coins"]) != (state["level"], state["coins"]):
            return [index, "重启后可见值与提交记录不符"]
    return None


def reachable(owner, graph):
    found = {owner}
    queue = [owner]
    while queue:
        new = set(graph.get(queue.pop(), ())) - found
        found.update(new)
        queue.extend(new)
    return found


def compare(frozen, version, trace_sha, owner, target, dependencies):
    """Bind the two inspections to identical bytes. Inspectors do not receive labels."""
    if digest(frozen) != trace_sha or json.loads(frozen)["candidate"] != version:
        raise EvidenceDrift("candidate or evidence drift")
    result = {}
    for name, enabled, inspect, args in (
        ("withDependencies", target in reachable(owner, dependencies), feature_check, (target, frozen)),
        ("global", True, global_check, (frozen,)),
    ):
        if not enabled:
            result[name] = {"notRun": "outside_dependency_graph"}
            continue
        start = time.monotonic_ns()
        try:
            finding = inspect(*args)
            result[name] = {"finding": finding, "elapsedUs": (time.monotonic_ns() - start) // 1000}
        except (KeyError, TypeError, ValueError, IndexError, TimeoutError) as error:
            result[name] = {"notRun": type(error).__name__}
    # Scope-only comparison reuses the local result if it was in the feature.
    # It is not an additional execution or another independent inspection.
    result["featureOnly"] = dict(result["withDependencies"]) if owner == target else {"notRun": "outside_feature"}
    return result


def transcript(record):
    tokens = []
    for edge in record["events"]:
        public = edge["public"]
        tokens.append(public["result"] if edge["exit"] else
                      f"{public['result']}/{public['level']}/{public['coins']}")
    return " ".join(tokens)


def sample(case, phase, boundary, dependencies):
    code = candidate(case, phase)
    seed, actions, want = case.boundary if boundary else case.challenge
    row = {"case": case.name, "phase": phase, "input": "boundary" if boundary else "trigger",
           "owner": case.owner, "target": case.target, "severity": case.severity,
           "candidate": digest(code), "expected": want, "injected": not boundary and phase in ("first", "recurrence")}
    start = time.monotonic_ns()
    try:
        frozen = execute(code, seed, actions)
        row["executionMs"] = round((time.monotonic_ns() - start) / 1e6, 3)
        evidence = json.loads(frozen)
        if (evidence["candidate"] != row["candidate"] or evidence["seed"] != seed or
                [entry["input"] for entry in evidence["events"]] != [list(action) for action in actions]):
            raise EvidenceDrift("candidate or operation drift")
        row.update(trace=evidence, traceSha256=digest(frozen), actual=transcript(evidence))
        # A non-triggered mutation, or a broken healthy fixture, cannot supply
        # a valid true-positive or false-positive denominator.
        if (row["actual"] != want) != row["injected"]:
            raise ValueError("unexpected fault activation")
        checks = compare(frozen, row["candidate"], row["traceSha256"], case.owner, case.target, dependencies)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        row["invalid"] = type(error).__name__
        checks = {name: {"notRun": row["invalid"]} for name in ("featureOnly", "withDependencies", "global")}
    for result in checks.values():
        if "notRun" in result:
            result["state"] = "not_run"
        elif row["injected"]:
            result["state"] = "detected" if result["finding"] else "missed"
        else:
            result["state"] = "false_positive" if result["finding"] else "normal"
    row["checks"] = checks
    return row


def summarize(rows):
    result = {}
    for phase in PHASES:
        selected = [row for row in rows if row["phase"] == phase]
        counts = result[phase] = {}
        for arm in ("featureOnly", "withDependencies", "global"):
            counts[arm] = {status: sum(row["checks"][arm]["state"] == status for row in selected)
                           for status in ("detected", "missed", "false_positive", "normal", "not_run")}
            counts[arm]["unexaminedDefects"] = sum(
                row["injected"] and row["checks"][arm]["state"] == "not_run" for row in selected)
            counts[arm]["injectedBySeverity"] = {
                grade: {state: sum(row["injected"] and row["severity"] == grade and
                                  row["checks"][arm]["state"] == state for row in selected)
                        for state in ("detected", "missed", "not_run")} for grade in ("P0", "P1")}
            counts[arm]["unresolved"] = [{"case": row["case"], "severity": row["severity"],
                                           "state": row["checks"][arm]["state"]} for row in selected
                                         if row["injected"] and row["checks"][arm]["state"] != "detected"]
    return result


def build():
    start = time.monotonic_ns()
    rows = [sample(case, phase, boundary, DEPENDENCIES) for case in CASES
            for phase in PHASES for boundary in (False, True)]
    invalid = sum("invalid" in row for row in rows)
    return {
        "authority": "none", "automaticReleaseValidated": False, "mode": "isolated_synthetic",
        "sourceSha256": digest(Path(__file__).read_bytes()), "distinctFaults": len(CASES),
        "injectedSeverity": {grade: sum(c.severity == grade for c in CASES) for grade in ("P0", "P1")},
        "modelCalls": 0, "realP0Recall": None, "dependencies": DEPENDENCIES,
        "invalidFixtures": invalid, "processes": sum(len(row.get("trace", {}).get("events", [])) for row in rows),
        "summary": summarize(rows), "elapsedMs": round((time.monotonic_ns() - start) / 1e6, 3),
        "method": [
            "每个操作独立启动隔离的 Python 进程，仅保留临时目录中的有效档和暂存文件。输入依次为操作、参数、秒数和故障点。",
            "短写、同步和替换失败分别模拟 ENOSPC、EIO、EACCES。退出码 73 和 74 分别表示替换前和替换后调用 os._exit。",
            "预期记录按操作列出结果、关卡、余额。每个首轮、修后、复发版本均验证同版正常边界。各轮重复触发不增加独立故障数。",
            "功能与依赖检查按声明的影响范围核对公开结果。全局检查独立重建提交记录并核对持久状态。两者读取同一份冻结轨迹。",
            "featureOnly 是仅看本功能的范围对照。奖励到广告的依赖刻意未声明。未执行单列，不计为检出或误报。",
        ],
        "limits": [
            "严重级别是合成场景的预设，未验证模型评级。相同候选上的程序化对照不能推算真实项目漏报率。",
            "未运行游戏、设备、Unity、线上审核或真实掉电。未模拟操作系统崩溃、文件系统损坏或实际磁盘耗尽。",
        ],
        "samples": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = build()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False))
    return int(bool(report["invalidFixtures"] or any(
        item.get("notRun") not in (None, "outside_feature", "outside_dependency_graph")
        for row in report["samples"] for item in row["checks"].values())))


if __name__ == "__main__":
    raise SystemExit(main())
