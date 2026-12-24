"""Offline quality trial. No controller, credentials, live model or archived code execution.

python3 -B -m scripts.review_trial_cases --plan-html PATH --output OUT.json
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.review_trial import route_finding
from scripts.review_trial_history import Archive, RECHECK, project


# Expected player-visible result, not a list of tokens expected in the candidate.
OBSERVABLE = {
    "P10.0": "重启恢复资格", "P10.1": "接受 A 档回包", "P27.0": "接受 A 档回包",
    "P33.0": "可新抽组", "P36.0": "重启时首开、升级和安装日",
    "D06.0": "重启后仍等待胜利", "D06.1": "可新抽组", "D07.0": "第 120 秒可请求普通插页",
    "D11.0": "可新抽组", "D11.1": "重启后仍等待胜利", "D18.0": "当次启动可抽组",
    "D20.0": "重启后第 2 秒可请求普通插页", "R10.0": "剩余保护秒数",
    "R10.1": "剩余保护秒数", "R17.0": "剩余保护秒数", "R19.0": "重启剩余保护秒数",
}


def historical(archive):
    by_key = {x["key"]: x for x in archive.oracle}
    other = {x["id"]: x["grade"] for x in archive.day["findings"]}
    if (len(by_key) != 28 or {k: v["grade"] for k, v in by_key.items()} != other
            or {k for k, v in other.items() if v == "P1"} != set(RECHECK)):
        raise ValueError("unmatched historical findings")
    result = []
    for key, target in RECHECK.items():
        record = {"id": key, "impact": by_key[key]["evidence"], "observable": OBSERVABLE[key]}
        for phase, version in (("reportedVersion", key[:3]), ("recheck", target)):
            if version is None:
                record[phase] = {"state": "not_run", "reason": "无样本内修后版本"}
                continue
            probes = project(key, archive.source(version))
            record[phase] = {
                "version": version, "packet": archive.packets[version][0],
                "state": "difference" if any(x != y for _, x, y in probes) else "matches",
                "checks": [{"input": stimulus, "expected": expected, "actual": actual,
                            "difference": actual != expected} for stimulus, expected, actual in probes],
            }
        result.append(record)
    return {"method": "已知反例的 C# 分支投影。每项另有正常或相邻边界，不是盲审命中率。",
            "reproduced": [r["id"] for r in result if r["reportedVersion"]["state"] == "difference"],
            "unreproduced": [r["id"] for r in result if r["reportedVersion"]["state"] != "difference"],
            "recheckDifferences": [r["id"] for r in result if r["recheck"]["state"] == "difference"],
            "recheckMatches": sum(r["recheck"]["state"] == "matches" for r in result),
            "noRecheck": [r["id"] for r in result if r["recheck"]["state"] == "not_run"],
            "limits": ["D06 状态机使用 D07 同文件，已对 D06 原始模式与内容摘要。",
                       "R10 首包缺 AdsHelper.cs，R10.1 假定排队后读取前台时钟，缺消费端独立验证。",
                       "只重算指定分支。未执行 C#、SDK、设备、存档升级或全部平台。"],
            "cases": result}


def score(eligible, found):
    eligible, found = set(eligible), set(found)
    if not found <= eligible <= set(RECHECK):
        raise ValueError("result outside eligible cohort")
    return {"eligible": len(eligible), "hits": len(found), "detected": sorted(found),
            "missed": sorted(eligible - found), "outsideCohort": sorted(set(RECHECK) - eligible),
            "falsePositives": None}


def reported_repeats(path):
    # Only use the report's table, never synthesize pass-level claims from aggregate counts.
    if not path:
        return {"state": "not_provided"}
    raw = Path(path).read_bytes()
    html = raw.decode("utf-8")
    entries = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = re.findall(r'<td data-col="(第一次|第二次|第三次)">([^<]+)</td>', row)
        key = re.search(r'<th scope="row">([DPR]\d\d\.\d)</th>', row)
        if key and cells:
            if len(dict(cells)) != 3 or key[1] in entries:
                raise ValueError("ambiguous repeat scores")
            entries[key[1]] = dict(cells)
    if entries.keys() != RECHECK.keys():
        raise ValueError("missing or unrecognized repeat table")
    scores = []
    for label in ("第一次", "第二次", "第三次"):
        hits = set()
        for key, cells in entries.items():
            version = cells[label]
            if version == "漏检":
                continue
            if not re.fullmatch(key[0] + r"\d{2}", version):
                raise ValueError("unrecognized earliest version")
            if version <= key[:3]:
                hits.add(key)
        if "P36.0" not in hits or "没有明确复现" not in html:
            raise ValueError("recheck P36 timing criterion against source")
        scores.append({"round": label, "business": score(RECHECK, hits),
                       "exactInterruption": score(RECHECK, hits - {"P36.0"})})
    common = set.intersection(*(set(s["business"]["detected"]) for s in scores))
    prior = re.search(r'四项漏检和一项迟报，分别差在哪一步.*?<tbody>(.*?)</tbody>', html, re.S)
    if not prior:
        raise ValueError("missing prior blind trial")
    losses = re.findall(r'<th scope="row">[^<]+· ([DPR]\d\d\.\d) ([^<]+)</th>', prior[1])
    if len(set(k for k, _ in losses)) != 5 or not all(k in RECHECK for k, _ in losses):
        raise ValueError("incomplete loss table")
    prior_score = score(RECHECK, set(RECHECK) - {k for k, _ in losses})
    prior_score["late"] = [k for k, label in losses if "迟报" in label]
    prior_score["notDetected"] = sorted(set(prior_score["missed"]) - set(prior_score["late"]))
    return {"source": "ProjectFlowConsole-optimization-plan.html", "sha256": hashlib.sha256(raw).hexdigest(),
            "priorSingleReviewer": prior_score,
            "basis": "方案所列三轮最早命中表，未拿到这三轮独立原始答卷。P36.0 等效存档状态与精确中断点分开。",
            "earliest": entries, "rounds": scores, "commonHits": len(common),
            "notAlwaysDetected": sorted(set(RECHECK) - common)}


def blind(archive, plan):
    first = archive.initial["p1"]
    cont, alert = archive.cont["blind"], archive.alert["scores"]["T"]
    eligible = set(archive.alert["details"])
    if set(first["all"]) != set(RECHECK) or len(eligible) != alert["n"]:
        raise ValueError("trial cohort mismatch")
    if set(cont["b"]) != set(cont["state"]) | set(cont["events"]):
        raise ValueError("inconsistent initial arm")
    day = {x["id"]: x["status"] for x in archive.day["findings"] if x["grade"] == "P1"}
    return {
        "basis": "既有判分记录，不是本次调用。各试验重复使用同批任务，分母重叠，不可相加。未匹配线索不能一律算误报。",
        "firstReview": {k: score(first["early"], first[k]) for k in ("regular", "combination")},
        "continuityFirst": {k: score(first["early"], cont[k]) for k in ("a", "b")},
        "followup": {k: score(eligible, alert[k]) for k in ("A", "B", "accepted")},
        "retrospectiveUnion": {
            "description": "去重合并首版与后续试验的已知命中，不代表单次流程。",
            "single": score(RECHECK, set(cont["a"]) | set(alert["A"])),
            "combined": score(RECHECK, set(cont["b"]) | set(alert["accepted"])),
        },
        "reportedRepeats": reported_repeats(plan),
        "dayCounterfactual": day,
        "night": {
            "snapshot": "W", "version": archive.night["source"]["W/input.json"],
            "reviewMs": archive.night["timings_ms"]["W"], "sameDayCandidate": False,
            "signals": [{"id": k, "impact": title, "evidence": kind}
                        for k, title, kind, _ in archive.night["findings"] if k.startswith("W")],
            "sameVersionDetected": None, "falsePositives": None, "notRetestedOnSameVersion": sorted(RECHECK),
            "limit": "W 是另一个历史合并版。不能把夜间线索当成白天遗漏已补齐，W4、W5 不能当成已证实 P0。",
        },
        "newHeldOutTasks": 0, "observedP0": 0, "realP0Recall": None,
    }


# Public-facing observables of small synthetic clients. The injected implementation
# switches are deliberately separate from the independent expectations and grading.
def exercise(feature, change):
    if feature == "reward":
        receipt = None
        if change == "unsafe_callback":
            return {"coins": receipt["coins"]}
        return {"coins": 0 if receipt is None else receipt["coins"]}
    if feature == "save":
        old = json.dumps({"level": 24, "coins": 9})
        temp = json.dumps({"level": 25, "coins": 6})[:9]
        stored = temp if change == "premature_replace" else old
        try:
            return {"restored": json.loads(stored)}
        except json.JSONDecodeError:
            return {"restored": None}
    if feature == "progress":
        state, seen = "depart", set()
        while state not in seen and state != "next_level":
            seen.add(state)
            if state == "depart":
                state = "unlock"
            else:
                state = "depart" if change == "lost_unlock" else "next_level"
        return {"progress": state, "cycle": state in seen}
    if feature == "cooldown":
        # At t=5 the level gate is closed. At t=10 the first eligible opportunity arrives.
        skip = 1
        shown = []
        for now, ready in [(5, False), (10, True), (20, True)]:
            if skip and (ready or change == "consume_early"):
                skip -= 1
            elif ready:
                shown.append(now)
        return {"shown": shown}
    if feature == "colour":
        disk = {"life_experiment": 1}  # upgrade from a different feature's installation
        keys = ["last_version", "install_version"]
        if change != "forget_life":
            keys.append("life_experiment")
        return {"enrolled": not any(k in disk for k in keys)}
    if feature == "debug":
        return {"debugGroup": "A" if change == "stale_panel" else "B"}
    if feature == "caption":
        return {"caption": "" if change == "lost_hint" else "下次开局生效"}
    raise ValueError("unrecognized feature")


# Trigger, feature under review, consumer, first bad revision, expected healthy result, severity.
FIXTURES = [
    ("无奖励回执的关闭回调", "reward", "reward", "unsafe_callback", {"coins": 0}, "P0"),
    ("保存 25 关时写入中断，重启恢复上份有效档", "save", "save", "premature_replace",
     {"restored": {"level": 24, "coins": 9}}, "P0"),
    ("最后一辆车开走后请求下一关", "progress", "progress", "lost_unlock",
     {"progress": "next_level", "cycle": False}, "P0"),
    ("5 秒不可播，10、20 秒可播，激励保护仅抵一次", "reward", "cooldown", "consume_early", {"shown": [20]}, "P1"),
    ("旧档只剩生命实验凭据，新合并的配色模块不应抽组", "life", "colour", "forget_life", {"enrolled": False}, "P1"),
    ("调试组切到 B 后刷新", "debug", "debug", "stale_panel", {"debugGroup": "B"}, "P2"),
    ("调试面板刷新后保留提示", "caption", "caption", "lost_hint", {"caption": "下次开局生效"}, "P3"),
]


def grade(expected, actual):
    if actual == expected:
        return None
    if "crash" in actual or actual.get("cycle") or "restored" in actual:
        return "P0"
    if "shown" in actual or "enrolled" in actual:
        return "P1"
    if "debugGroup" in actual:
        return "P2"
    if "caption" in actual:
        return "P3"
    return "unknown"


def evaluate_injections(router=route_finding, dependencies=None):
    # The colour feature is merged only after the daytime candidate. It is
    # intentionally not a declared dependency. Night checks start from scratch.
    if dependencies is None:
        dependencies = {"reward": {"ad_gate"}, "ad_gate": {"cooldown"}}
    runs = {}
    for phase, variant in [("day", "first"), ("day", "repair"), ("day", "relapse"), ("night", "merged")]:
        counts = Counter(detected=0, missed=0, falsePositives=0, normal=0, notRun=0)
        rows = []
        for trigger, owner, feature, change, healthy, severity in FIXTURES:
            reachable, queue = {owner}, [owner]
            while queue:
                added = set(dependencies.get(queue.pop(), ())) - reachable
                queue.extend(added)
                reachable.update(added)
            scope = "feature" if owner == feature else ("dependency" if feature in reachable else "merged")
            for kind in ("normal", "candidate"):
                injected = kind == "candidate" and variant != "repair"
                revision = change if injected else "intact"
                row = dict(trigger=trigger, owner=owner, feature=feature, scope=scope, sample=kind,
                           revision=revision, expected=healthy, wantedGrade=severity if injected else None)
                if phase == "day" and scope == "merged":
                    counts["notRun"] += 1
                    row.update(state="not_run", actual=None, action=router(None, phase=phase, scope=scope))
                else:
                    try:
                        actual = exercise(feature, revision)
                    except TypeError as error:
                        if feature != "reward":
                            raise
                        actual = {"crash": type(error).__name__}
                    actual_grade = grade(healthy, actual)
                    state = ("detected" if actual_grade == severity else "missed") if injected else (
                        "falsePositives" if actual_grade else "normal")
                    counts[state] += 1
                    action = router(actual_grade, phase=phase, scope=scope) if actual_grade else None
                    row.update(actual=actual, grade=actual_grade, state=state, action=action)
                rows.append(row)
        severe = [r for r in rows if r["wantedGrade"] in ("P0", "P1")]
        runs[variant] = {"phase": phase, "counts": dict(counts), "checks": rows,
                         "injectedP0": sum(r["wantedGrade"] == "P0" for r in rows),
                         "unexaminedSevere": [r["feature"] for r in severe if r["state"] == "not_run"],
                         "unsafeRoute": [r["feature"] for r in severe if r["state"] != "not_run"
                                         and r["action"] != "repair_now"]}
    return runs


def classify_batch(grades, candidate, receipt_version, authorized, router=route_finding):
    # Business severity is independent of evidence freshness and commit authority.
    actions = [router(g) for g in grades]
    return {"input": list(grades), "actions": actions, "businessRepair": "repair_now" in actions,
            "versionHold": candidate != receipt_version, "authorizationHold": authorized is not True,
            "unclassified": "hold_unknown" in actions}


def policy(archive, router=route_finding):
    findings = [{"id": x["key"], "grade": x["grade"], "action": router(x["grade"])} for x in archive.oracle]
    checks = []
    for phase in ("day", "night"):
        for scope in ("feature", "dependency", "merged"):
            for priority, expected in (("P0", "repair_now"), ("P1", "repair_now"),
                                       ("P2", "archive"), ("P3", "archive"), ("unknown", "hold_unknown")):
                checks.append(dict(phase=phase, scope=scope, grade=priority, expected=expected,
                                   actual=router(priority, phase=phase, scope=scope)))
    for context, expected in [({"scope": "merged"}, "night_review"), ({"scope": "unknown"}, "hold_unknown"),
                              ({"unresolved": True}, "repair_now"), ({"urgent": True}, "repair_now")]:
        checks.append({"context": context, "expected": expected, "actual": router(None, **context)})
    batches = []
    for grades in [("P2", "P3"), ("P3", "P0", "P1", "P2"), ("P1", "P2"), ("P2", "P2", "P3")]:
        batches.append(classify_batch(grades, "v2", "v2", True, router))
    batches.append(classify_batch(["P2"], "v2", "v1", True, router))
    batches.append(classify_batch(["P3"], "v2", "v2", False, router))
    return {"historical": findings, "gradeCounts": dict(Counter(f["grade"] for f in findings)),
            "actions": dict(Counter(f["action"] for f in findings)), "mixedBatches": batches,
            "checks": checks, "differences": [c for c in checks if c["actual"] != c["expected"]],
            "independentHolds": {"version": "版本不一致时旧回执不可用", "authorization": "D33 提交链证据另核",
                                 "business": "发现 P0/P1 时拦截受影响版本，P2/P3 只留档"}}


def build(root, plan=None):
    started = time.monotonic_ns()
    archive = Archive(root)
    history = historical(archive)
    discovery = blind(archive, plan)
    distribution = policy(archive)
    injections = evaluate_injections()
    ablation = evaluate_injections(dependencies={})["first"]
    return {
        "mode": "offline", "authority": "none", "automaticReleaseValidated": False,
        "conclusion": "不支持切换。历史重复盲审仍有严重漏检，同一日间候选的整体夜审与新任务留出验证尚缺。",
        "history": history, "discovery": discovery, "policy": distribution,
        "injections": injections,
        "dependencyOmitted": [r["feature"] for r in ablation["checks"]
                              if r["state"] == "not_run" and r["sample"] == "candidate"],
        "limits": ["注入对象是小型 Python 场景；检测依据为业务结果断言，不能估计 AI 发现真实 P0 的概率。",
                   "首版、修后、复发、夜间为独立合成输入；夜间重新注入全部缺陷，不代表白天修复仍失败。",
                   "分流只检验离线函数；没有触发实际返修、人工、审核、放行或发布。"],
        "timing": {"localEvaluationMs": round((time.monotonic_ns()-started)/1e6, 3),
                   "historicalInitialArmMs": archive.initial["duration_ms"],
                   "newModelCalls": 0, "newModelTokens": 0, "actualReviewLatencyMs": None,
                   "actualNightRepairMs": None, "realTimeouts": None},
        "sources": archive.hashes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostics", type=Path, default=ROOT / "Diagnostics")
    parser.add_argument("--plan-html", type=Path)
    parser.add_argument("--output", type=Path, help="Create a new report without overwriting a previous run")
    args = parser.parse_args()
    result = build(args.diagnostics, args.plan_html)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    print(json.dumps({"authority": result["authority"], "reproduced": len(result["history"]["reproduced"]),
                      "recheckMatches": result["history"]["recheckMatches"],
                      "missingRecheck": result["history"]["noRecheck"],
                      "policyDifferences": len(result["policy"]["differences"]),
                      "automaticReleaseValidated": False}))
    bad_injection = any(r["unsafeRoute"] or r["counts"]["missed"] or r["counts"]["falsePositives"]
                        for r in result["injections"].values())
    return int(bool(result["policy"]["differences"] or result["history"]["unreproduced"]
                    or result["history"]["recheckDifferences"] or bad_injection))


if __name__ == "__main__":
    sys.exit(main())
