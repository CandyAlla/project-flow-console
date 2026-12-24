"""Offline replay of daytime and merged-version review costs. No controller API.

Run from the repository root with python3 -B -m scripts.review_trial.
To reproduce the plan including its slower quoted repeat, append
--night-repeat-ms 222340 --write. Omit that option for original clocks only.
No command, program, or prompt embedded in the evidence is executed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

import shadow_history


def route_finding(priority: str | None, *, scope="feature", phase="day",
                  urgent=False, unresolved=False) -> str:
    """Route known findings separately from work not examined until night.

    unresolved means an earlier serious issue is still open. A known issue
    cannot be deferred by calling its affected path a shared dependency.
    """
    if phase not in ("day", "night") or scope not in ("feature", "dependency", "merged"):
        return "hold_unknown"
    if urgent or unresolved or priority in ("P0", "P1"):
        return "repair_now"
    if priority in ("P2", "P3"):
        return "archive"
    if priority is None and phase == "day" and scope == "merged":
        return "night_review"
    return "hold_unknown"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _finding_id(raw):
    # The original review-obligation identity includes the original grade,
    # not the later business regrade. Line moves preserve identity.
    identity = {field: raw[field].strip() for field in ("title", "detail", "file", "severity")}
    payload = json.dumps(identity, sort_keys=True, ensure_ascii=False, indent=2)
    return "review-finding-" + _sha(payload.encode())[:20]


def _rejected_questions(tasks, row):
    """Recover the original negative questions, independent of later answers."""
    path = tasks / row["task"] / "task.json"
    _require(not path.is_symlink() and not path.parent.is_symlink(), "unsafe task")
    execution = json.loads(path.read_bytes())["execution"]
    questions = {}
    for item in [*execution.get("recheckDiagnosticsHistory", []), execution.get("recheckDiagnostics")]:
        if not item or item["status"] != "rejected" or item["run"]["runId"] != row["run"]:
            continue
        for negative in item["negative_findings"]:
            raw = negative["raw"]
            if not raw["id"].startswith("unvalidated-review-"):
                continue
            key = _finding_id(json.loads(raw["evidence"][0]))
            digest = _sha(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode())
            questions[key] = "rejected-check-" + digest[:20]
    return questions


def _grade(history, bodies, oracle, tasks):
    """Match exact receipt text and positions before using business grades."""
    by_key = {item["key"]: item for item in oracle}
    _require(len(by_key) == len(oracle), "duplicate grade")
    matched, findings, by_location = set(), {}, defaultdict(list)
    for row in history:
        if row["stage"] != "review":
            continue
        call = row["id"]
        questions = _rejected_questions(tasks, row) if row["rejected"] else {}
        for pos, raw in enumerate(bodies[call]["findings"]):
            key = f"{call}.{pos}"
            identity = _finding_id(raw)
            if row["rejected"]:
                _require(identity in questions, "missing rejected review evidence")
            findings[key] = {
                "key": key, "raw": raw["severity"], "file": raw["file"],
                "rejected": row["rejected"], "reference": questions.get(identity, identity),
            }
            if key in by_key:
                item = by_key[key]
                _require(item["detail"] == raw["detail"], "grade linked to different finding")
                _require(route_finding(item["grade"]) != "hold_unknown", "invalid business grade")
                findings[key]["grade"] = item["grade"]
                matched.add(key)
                if not row["rejected"]:
                    by_location[(row["task"], raw["file"], raw["line"], raw["severity"])].append(key)
    _require(matched == by_key.keys(), "orphan business grade")
    for key in findings.keys() - matched:
        # Only this handoff finding was independently adjudicated as a duplicate.
        # Sharing a file and line by itself never authorizes dropping a finding.
        call, pos = key.split(".")
        raw = bodies[call]["findings"][int(pos)]
        task = next(row["task"] for row in history if row["id"] == call)
        candidates = by_location[(task, raw["file"], raw["line"], raw["severity"])]
        _require(key == "D06.2" and findings[key]["rejected"] and candidates == ["D07.1"]
                 and findings[candidates[0]]["grade"] == raw["severity"] == "P3",
                 "unmatched finding or ambiguous duplicate")
        findings[key].update(alias=candidates[0], grade=raw["severity"])
    return findings


def _reviews(history, bodies, runs, findings):
    """Walk each task in time order, without borrowing a later verdict.

    The cost model counts work only. A budgeted follow-up is not proof that
    the changed candidate received the resolution recorded on the old one.
    """
    branches = defaultdict(lambda: "day")
    previous = {}
    outstanding, touched = defaultdict(dict), defaultdict(set)
    evidence = defaultdict(dict)
    rows = []
    for h in history:
        task, key = h["task"], h["id"]
        source, body = runs[key], bodies[key]
        kind = source["kind"]
        scope, lane, reason = "preserved", "day", "required_activity"
        active = outstanding[task]
        before = sorted(active)
        # Negative leads only close on matching checks, never because another
        # review was accepted. Repairs and evidence are tracked separately.
        if h["stage"] == "blocker-recheck" and not h["rejected"] and h["status"] == "completed":
            answers = {c["id"] for c in body.get("checks", [])
                       if c["status"] == "resolved" and c.get("evidence")}
            for ref in list(active):
                if active[ref]["reference"] in answers:
                    evidence[ref]["historical_resolution"] = key
                    del active[ref]
        if h["status"] != "completed":
            reason = h["status"]
        elif h["stage"] == "review":
            external = bool(body.get("external_chain_review"))
            res = body.get("finding_resolutions", [])
            fresh_audit = (previous.get(task) == "pass" and not res and not external
                           and not active and not h["rejected"])
            scope = ("commit_chain" if external else "merged" if fresh_audit else
                     "dependency" if task in previous else "feature")
            lane = branches[task]
            if external:
                lane, reason = "day", "submission_evidence_reserved"
            elif h["rejected"]:
                lane, reason = "day", "rejected_leads_only"
            elif fresh_audit:
                lane = route_finding(None, scope="merged")
                reason = "substitute_one_merged_review"
            elif lane == "archive":
                reason = "recheck_of_unmade_minor_change"
            elif lane == "next_day":
                reason = "conditional_recheck_after_night"
            else:
                reason = "feature_and_dependencies" if not previous.get(task) else "affected_paths"
            if not h["rejected"]:
                closed = {v["finding_id"] for v in res
                          if v["status"] == "resolved" and v.get("evidence_refs")}
                for ref in list(active):
                    if active[ref]["reference"] in closed:
                        evidence[ref]["historical_resolution"] = key
                        del active[ref]
            new = [findings[f"{key}.{i}"] for i in range(len(body["findings"]))]
            _require(h["reported_decision"] in ("needs_fix", "pass")
                     and bool(new) == (h["reported_decision"] == "needs_fix"),
                     "inconsistent review outcome")
            for f in new:
                action = route_finding(f["grade"], scope="dependency" if external else scope,
                                       phase="night" if lane == "night_review" else "day")
                if lane == "archive" and action != "archive":
                    raise ValueError("severe issue on unpriced branch")
                evidence[f["key"]].update(
                    action=action, lane=lane, raw_grade=f["raw"], grade=f["grade"],
                    rejected_lead=f["rejected"], duplicate_of=f.get("alias"),
                    path_seen_in_changes=f["file"] in touched[task],
                )
                if action == "repair_now":
                    active[f["key"]] = f
            # Do not discard technical checks after a rejected report. Once
            # all its affected files have a repair, subsequent proof checks
            # still run even if no new *business* repair is warranted.
            unaddressed = [k for k in active if not active[k]["rejected"]
                           or not evidence[k].get("first_repair_touching_path")]
            if not external:
                if h["rejected"]:
                    branches[task] = "day"
                elif lane in ("night_review", "next_day") and unaddressed:
                    branches[task] = "next_day"
                elif not unaddressed and new:
                    branches[task] = "archive"
                elif lane != "archive":
                    branches[task] = "day"
                if not h["rejected"]:
                    previous[task] = h["reported_decision"]
        elif kind == "client":
            lane = branches[task]
            reason = {"day": "retain_full_repair_batch", "archive": "minor_only",
                      "next_day": "conditional_repair_after_night"}[lane]
            if lane == "day" and active:
                reason = "retain_unresolved_or_mixed_batch"
            for ref, f in active.items():
                if f["file"] in body.get("changed_files", []):
                    evidence[ref].setdefault("first_repair_touching_path", key)
            previous[task] = "modified"
        elif h["rejected"]:
            reason = "rejection_preserved"
        if lane == "day":
            touched[task].update(body.get("changed_files", []))
        rows.append({
            "id": key, "task": key[0], "kind": kind, "status": h["status"],
            "historical_decision": h["decision"], "reported": h["reported_decision"],
            "scope": scope, "lane": lane, "reason": reason,
            "prior_severe": before, "open_by_direct_id": sorted(active),
            "receipt_sha256": h["receipt_sha256"], "commands": len(h["commands"]),
            "failed": h["expected_failed"], "unknown_exit": h["expected_unknown"],
            "review": h["stage"] == "review", "repair": kind == "client",
        })
    # A same-path edit never proves a rejected lead was resolved. Reserving
    # only the evidence check is conditional on retaining its specific answer.
    for row in rows:
        if row["lane"] != "archive":
            continue
        conditions = {}
        for ref in row["prior_severe"]:
            proof = evidence[ref]
            _require(proof["rejected_lead"] and proof.get("historical_resolution"),
                     "cannot omit work with an unresolved negative lead")
            conditions[ref] = proof["historical_resolution"]
        if conditions:
            row["conditional_on_recheck"] = conditions
    return rows, dict(evidence)


def _price(rows, runs, comparison, handoff, tail_ms):
    _require(type(tail_ms) is int and tail_ms >= 0, "invalid tail budget")
    for row in rows:
        key = row["id"]
        run, old, link = runs[key], comparison[key], handoff[key]
        original, tail, launch, work = (run[k] for k in ("ms", "after", "launch", "live"))
        _require(all(type(x) is int and x >= 0 for x in (original, tail, launch, work))
                 and original == tail + launch + work, "inconsistent activity time")
        _require(old["after"] == tail and old["ms"] == original
                 and link["original"]["ended"] == old["clock_after"]
                 and row["task"] == link["task"], "different timing sources")
        completed = row["status"] == "completed"
        budget = launch + work + tail_ms if completed else original
        _require(old["all30_ms"] == (launch + work + 30000 if completed else original),
                 "independent 30 second ledger disagrees")
        gap = link["original"]["outside"] - link["original"].get("backend", 0)
        row.update(original_ms=original, launch_ms=launch, work_ms=work, original_tail_ms=tail,
                   wall_tail_delta_ms=old["clock_after"] - tail, budget_ms=budget,
                   day_ms=budget if row["lane"] == "day" else 0,
                   next_day_ms=budget if row["lane"] == "next_day" else 0,
                   routine_handoff_ms=gap if link["type"] not in ("terminal", "external") else 0,
                   external_gap_ms=gap if link["type"] == "external" else 0)


def _usage(rows, runs):
    usage = [runs[r["id"]].get("usage_estimate") for r in rows]
    known = [v for v in usage if v]
    result = {key: sum(v[key] for v in known)
              for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
    return dict(result, known=len(known), missing=len(rows) - len(known))


def _totals(rows, runs):
    day = [r for r in rows if r["lane"] == "day"]
    future = [r for r in rows if r["lane"] == "next_day"]

    def amounts(group):
        return dict(calls=len(group), reviews=sum(r["review"] for r in group),
                    repair_batches=sum(r["repair"] for r in group))

    observed = sum(r["original_ms"] for r in rows)
    budget = sum(r["budget_ms"] for r in rows)
    daytime = sum(r["day_ms"] for r in rows)
    next_day = sum(r["next_day_ms"] for r in rows)
    archived = sum(r["budget_ms"] for r in rows if r["lane"] == "archive")
    displaced = sum(r["budget_ms"] for r in rows if r["lane"] == "night_review")
    _require(budget == daytime + archived + displaced + next_day, "overlapping costs")
    return {
        "historical": dict(amounts(rows), ms=observed, usage=_usage(rows, runs)),
        "day": dict(amounts(day), ms=daytime, usage_proxy=_usage(day, runs)),
        "next_day": dict(amounts(future), ms=next_day, usage_proxy=_usage(future, runs)),
        "day_with_next_ms": daytime + next_day, "all_calls_repriced_ms": budget,
        "tail_saving_ms": observed - budget, "review_work_shifted_ms": budget - daytime,
        "day_saving_ms": observed - daytime, "minor_chain_ms": archived,
        "independent_review_replaced_ms": displaced,
        "review_change_only_day_ms": sum(r["original_ms"] for r in day),
        "keep_known_severe_audit_day_ms": daytime + displaced + next_day,
        "cap_only_day_ms": sum(min(r["original_ms"], r["budget_ms"]) for r in day),
        "routine_handoffs_original_ms": sum(r["routine_handoff_ms"] for r in rows),
        "external_gaps_original_ms": sum(r["external_gap_ms"] for r in rows),
    }


def _night(merged, results, adjudication, launches, tasks, tail_ms, repeat_ms):
    _require(set(merged["plans"]) == tasks, "historical merge has different tasks")
    measured_ms = round((results["end_ns"] - results["start_ns"]) / 1_000_000)
    _require(measured_ms > 0 and measured_ms == adjudication["timings_ms"]["W"],
             "night clock mismatch")
    _require(repeat_ms is None or (type(repeat_ms) is int and repeat_ms > 0),
             "invalid optional night estimate")
    combined = [(stamp, value[0]) for stamp, value in adjudication["reflog"].items()
                if set(value[1]) == tasks]
    _require(len(combined) == 1, "ambiguous merged snapshot")
    observations = [{"id": key, "assessment": grade} for key, _, grade, _ in adjudication["findings"]
                    if key.startswith("W")]
    _require(len(results["findings"]) == len(observations), "night observations missing")
    startup = max(launches)
    return {
        "reviews": 1, "snapshot": combined[0][1], "snapshot_time": combined[0][0],
        "observations": observations, "same_as_day_candidate": False,
        "measured_body_ms": measured_ms, "max_review_launch_ms": startup,
        "plan_repeat_estimate_ms": repeat_ms, "tail_budget_ms": tail_ms,
        "measured_body_with_budget_ms": measured_ms + startup + tail_ms,
        "budget_ms": max(measured_ms, repeat_ms or 0) + startup + tail_ms,
        "new_tokens": None, "charge": "one_shared_review_not_per_task",
        "scope": ["shared_save", "startup", "ad_callbacks", "feature_interactions"],
        "severe_finding": "repair_immediately_and_block_affected_release",
    }


def replay(root=ROOT, *, tail_ms=30000, night_repeat_ms=None):
    root = Path(root)
    base = root / "Diagnostics"
    study, tasks = base / "WeeklyCallStudy-20261223", root / ".runtime/jambus/tasks"
    day = base / "DayNight-20261223"
    hashes = {}

    def read(path, expected=None):
        _require(not path.is_symlink(), "unsafe input")
        raw = path.read_bytes()
        digest = _sha(raw)
        hashes[str(path.relative_to(root))] = digest
        _require(expected is None or expected == digest, "historical evidence hash mismatch")
        return json.loads(raw)

    audited = read(base / "ParallelReview-20261223/protocol.json",
                   "c6c50711369203ce2642dbcc3a87524a1f361af9308e20e5ff58241500b8f4a4")["source"]
    adjudication = read(day / "adjudicated.json", audited["Diagnostics/DayNight-20261223/adjudicated.json"])
    source = adjudication["source"]
    protocol = read(day / "protocol.json", source["protocol.json"])
    oracle = read(base / "FirstReview-20261223/audit/oracle.json", protocol["oracle"])
    merged = read(day / "W/input.json", source["W/input.json"])
    results = read(day / "W/result.json", source["W/result.json"])
    _require(protocol["packs"]["W"] == source["W/input.json"]
             and protocol["assign"]["W"] == "merged", "wrong night input")
    raw_runs = read(study / "runs.json", protocol["source"]["Diagnostics/WeeklyCallStudy-20261223/runs.json"])
    runs = {r["id"]: r for r in raw_runs}
    history = shadow_history.load_history(study, tasks)
    links = read(study / "handoff-replay/results.json",
                 "7d0f5025ffba34691283f2ae1ac02c6f6527661f0006764ad675b40fb4bec382")
    handoff = read(study / "handoff-replay/protocol.json", links["data_hash"]["protocol.json"])
    comparison = read(study / "event-replay/comparison.json",
                      handoff["source"]["Diagnostics/WeeklyCallStudy-20261223/event-replay/comparison.json"])["runs"]
    links = links["runs"]
    _require(len(raw_runs) == len(runs) == len(history)
             and runs.keys() == protocol["receipts"].keys() == comparison.keys() == links.keys(),
             "inconsistent cohort")
    history.sort(key=lambda h: datetime.fromisoformat(runs[h["id"]]["started"]))
    bodies = {}
    for row in history:
        key = row["id"]
        _require(not row["issues"] and row["decision"] != "unknown", "unverified historical row")
        raw = Path(row["receipt"]).read_bytes()
        _require(_sha(raw) == row["receipt_sha256"] and
                 protocol["receipts"][key] == (_sha(raw) if raw else None),
                 "different receipt bytes")
        bodies[key] = json.loads(raw) if raw else {}
    grades = _grade(history, bodies, oracle, tasks)
    rows, findings = _reviews(history, bodies, runs, grades)
    _price(rows, runs, comparison, links, tail_ms)

    # Consult the prior model only after deriving every route and time.
    prior = read(day / "day-replay.json", source["day-replay.json"])["ledger"]
    _require(prior.keys() == runs.keys(), "prior ledger incomplete")
    differences = []
    for row in rows:
        old = prior[row["id"]]
        if ((row["lane"] == "day") != bool(old["day_ms"])
                or (row["lane"] == "next_day") != bool(old["if_second_day_ms"])
                or row["original_ms"] != old["duration_ms"]):
            differences.append(row["id"])

    groups = defaultdict(list)
    task_map = defaultdict(set)
    for row in history:
        task_map[row["id"][0]].add(row["task"])
    _require(all(len(ids) == 1 for ids in task_map.values())
             and len(set(r["task"] for r in history)) == len(task_map), "ambiguous task labels")
    for row in rows:
        groups[row["task"]].append(row)
    totals = _totals(rows, runs)
    token_source = read(study / "stats.json",
                        "26ac3ccc4814fca04973cf70360402781bf9eb244cd9f5e538c3bfd97d598fb0")["tokens"]
    _require(all(totals["historical"]["usage"][k] == v for k, v in token_source["estimate"].items()),
             "token usage estimates disagree")
    per_task = {key: _totals(group, runs) for key, group in groups.items()}
    launch = [row["launch_ms"] for row in rows if row["review"]]
    night = _night(merged, results, adjudication, launch, set(groups), tail_ms, night_repeat_ms)
    day_only, extra = totals["day"]["ms"], totals["next_day"]["ms"]
    day_night = day_only + night["budget_ms"]
    full = day_night + extra
    totals.update(
        day_night_ms=day_night, day_night_and_next_ms=full,
        keep_known_severe_audit_with_night_ms=totals["keep_known_severe_audit_day_ms"] + night["budget_ms"],
        saving_with_night_and_next_ms=totals["historical"]["ms"] - full,
        without_unverified_repeat_ms=day_only + night["measured_body_with_budget_ms"] + extra,
    )
    paul = groups["P"]
    start = max(i for i, r in enumerate(paul) if r["repair"])
    extra_round = sum(r["budget_ms"] for r in paul[start:])
    p_ms = per_task["P"]["day"]["ms"]
    routine = per_task["P"]["routine_handoffs_original_ms"]
    return {
        "mode": "offline_cost_trial", "authority": "none", "release_evaluated": False,
        "tail_budget_ms": tail_ms, "total": totals, "tasks": per_task, "night": night,
        "paul_sensitivity": {
            "margin_to_five_hours_ms": 5 * 3600000 - p_ms, "day_with_handoffs_ms": p_ms + routine,
            "extra_round_proxy": [r["id"] for r in paul[start:]], "extra_round_ms": extra_round,
            "day_with_extra_round_ms": p_ms + extra_round,
            "day_with_both_ms": p_ms + routine + extra_round,
        },
        "independent_checks": {
            "submission_evidence": [r["id"] for r in rows if r["scope"] == "commit_chain"],
            "technical_rechecks": [r["id"] for r in rows if r["kind"] == "blocker-recheck"],
            "version_verified_on_hypothetical_candidate": False,
            "authorization_evaluated": False, "device_acceptance_evaluated": False,
        },
        "counts": {
            "commands": sum(r["commands"] for r in rows), "unknown_exit": sum(r["unknown_exit"] for r in rows),
            "failed_including_unknown": sum(r["failed"] for r in rows),
            "new_model_calls": 0,
            "rejections": [r["id"] for r in rows if r["historical_decision"] == "rejected"],
            "cancelled": [r["id"] for r in rows if r["status"] == "cancelled"],
            "raw_findings": len(findings), "unique_grades": dict(Counter(i["grade"] for i in oracle)),
            "by_lane": dict(Counter(r["lane"] for r in rows)), "prior_ledger_differences": differences,
            "no_direct_severe_resolution": sorted(k for k, f in findings.items()
                                                 if f["action"] == "repair_now"
                                                 and "historical_resolution" not in f),
        },
        "assumptions": [
            "只重算调用内活动时长。保留原启动和正文，完成轮统一预留收尾，取消按原价。交接等待单列。",
            "功能审查以该功能和依赖为目标，复查限定改动、依赖和旧失败。首次修改同一路径不能证明修复或完整依赖覆盖。",
            "已知 P0/P1 立即拦截返修。P2/P3 只留档，无自动返修或人工排队。混合批次保留整批用时。",
            "按历史实际报告模拟，未运行新模型、命令或合并。档案中的解决记录仅适用于原候选。新版本仍须同版复验。",
            "夜间整体独审计一次，启动取原审查最大值。可选复查时长来自优化方案，缺第二份原始计时，另列可复核值。",
            "次日为相当工作量，按夜审能触发历史后续两批估价。新的夜审发现、修后回归、合并、排队与模型用量均未知。",
            "用量使用原活动台账 usage_estimate，R20 缺记录。新模型调用数为零，历史估计不代表实际计费。",
        ],
        "risks": [
            "D06 退回的负面线索继续追踪。D09 只新报 P3 仍保留 D10，D15 才有对应核证。D33 是独立提交链核验证据预算。",
            "P36 安装日及升级识别、R19 重启保护仍未闭合。R20 有写入但被取消。R10 的两项有 R11、R12 返修复核，但缺逐项 Review 关闭 ID。",
            "D18 首装两次拒写可在提前版复现。以往提前版抽查漏报，合并样本已修过。D20 在后续版本发现，缺提前版同版证据。",
            "把 D18 及相关返修留在白天的预算另列。已知严重问题不能等到夜间。夜间真实发现严重问题必须拦截受影响发布。",
            "原任务授权、拒收、失败、提交凭证、外部依赖、真机和升级验收独立保留。缺版本、缺测试或证据不全均不得据此批准。",
        ],
        "findings": findings, "rows": rows, "source_sha256": hashes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tail-ms", type=int, default=30000)
    parser.add_argument("--night-repeat-ms", type=int, help="Optional plan estimate, not a new measurement")
    parser.add_argument("--write", action="store_true", help="Write the offline diagnostic in Diagnostics")
    args = parser.parse_args()
    report = replay(tail_ms=args.tail_ms, night_repeat_ms=args.night_repeat_ms)
    raw = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.write:
        directory = ROOT / "Diagnostics/Priorities-20261224"
        path = directory / "review-trial.json"
        _require(not any(p.is_symlink() for p in (directory.parent, directory, path)), "unsafe output")
        directory.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            draft = Path(temp) / path.name
            draft.write_text(raw, encoding="utf-8")
            draft.chmod(0o600)
            draft.replace(path)
    else:
        print(raw, end="")


if __name__ == "__main__":
    main()
