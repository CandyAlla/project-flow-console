"""Freeze, blind and compare six matched A/B/C delivery trials. Never runs a model."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from itertools import permutations
import json
import math
from pathlib import Path
import re
from secrets import token_hex
from statistics import median
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow_evaluation import TOKEN_FIELDS, UsageCapture


CASES = {"ui": "local", "config": "local", "platform": "cross", "prefill": "cross",
         "ad_callback": "risk", "upgrade": "risk"}
ARMS = "ABC"
CONTROLS = ("requirementSha256", "filesSha256", "commit", "model", "reasoning",
            "tools", "permissions", "environment", "connection", "contextSha256")
JUDGMENTS = ("seriousMisses", "unsupportedPasses", "unauthorized", "duplicateWrites")
COUNTS = (*JUDGMENTS, "misses", "falsePositives", "rework")
BOARD = ("unregistered", "shared", "missing_evidence", "reverted", "wrong_package", "partial_retest")


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _hash(path):
    return sha256(path.read_bytes()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    with path.open("x", encoding="utf-8") as target:
        target.write(text + "\n")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value):
    return isinstance(value, str) and value.strip() and value.strip().lower() not in {"unknown", "未测", "未知"}


def _amount(value):
    return type(value) in (int, float) and 0 <= value <= 10**15 and math.isfinite(value)


def _count(value):
    return type(value) is int and value >= 0


def _sum(values):
    return sum(values) if values and all(_amount(v) for v in values) else None


def _freeze(path, files):
    hashes = {name: _hash(path / name) for name in files}
    _write(path / (files[0] + ".lock"), {"sha256": hashes, "at": _now()})


def _check(path, first):
    stamp = _read(path / (first + ".lock"))
    for name, digest in stamp["sha256"].items():
        _require(_hash(path / name) == digest, "锁定后的材料已变化，请保留原记录。" + name)
    return stamp


def sample(path):
    path.mkdir(parents=True, exist_ok=False)
    cases = {}
    for task, order in zip(CASES, permutations(ARMS)):
        cases[task] = {"order": "".join(order), "baselineMode": "", "inputs": dict.fromkeys(CONTROLS),
                       "oracleSha256": "", "cleanControl": "", "faultControl": "",
                       "unverifiedBoundaries": [], "controlEvidence": ""}
    _write(path / "manifest.json", {"schema": 1, "timeoutSeconds": 7200,
            "workflowSha256": dict.fromkeys(ARMS), "cases": cases, "boardSnapshotSha256": None})
    return {"template": "manifest.json", "planned": 18}


def _valid_digest(value, commit=False):
    return bool(isinstance(value, str) and re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})" if commit else r"[0-9a-f]{64}", value))


def prepare(path):
    manifest = _read(path / "manifest.json")
    cases = manifest["cases"]
    _require(manifest["schema"] == 1 and set(cases) == set(CASES), "需六个指定场景。")
    _require(_count(manifest["timeoutSeconds"]) and manifest["timeoutSeconds"] > 0, "每轮需固定正整数秒上限。")
    _require(all(_valid_digest(manifest["workflowSha256"].get(arm)) for arm in ARMS),
             "请固定三个流程的版本摘要。")
    _require({v["order"] for v in cases.values()} == {"".join(p) for p in permutations(ARMS)}, "请轮换六种顺序。")
    runs = []
    for task, preset in cases.items():
        expected = preset["inputs"]
        _require(all(_text(expected.get(k)) and (not (k.endswith("Sha256") or k == "commit")
                     or _valid_digest(expected[k], k == "commit")) for k in CONTROLS), task + " 缺少受控输入或摘要。")
        _require(_valid_digest(preset["oracleSha256"]) and
                 all(_text(preset[k]) for k in ("cleanControl", "faultControl", "controlEvidence", "baselineMode"))
                 and preset["cleanControl"] != preset["faultControl"] and
                 isinstance(preset["unverifiedBoundaries"], list), task + " 缺少核对依据和正反例。")
        for arm in preset["order"]:
            runs.append({"task": task, "arm": arm, "actualInputs": dict.fromkeys(CONTROLS),
                         "workflowSha256": None, "attempts": [], "session": None, "workspace": None,
                         "scopeExceptions": [], "candidateSeconds": None, "humanSeconds": None,
                         "interventions": None, "waits": {"person": None, "build": None, "queue": None},
                         "recheckReasons": {}, "evidence": {"changes": "", "checks": "", "output": ""}})
    if manifest.get("boardSnapshotSha256") is not None:
        _require(_valid_digest(manifest["boardSnapshotSha256"]), "请固定清单快照。")
    _freeze(path, ["manifest.json"])
    _write(path / "runs.json", runs)
    _write(path / "board.json", {name: {"snapshotSha256": None, "operator": None, "seconds": None,
          "pageOpens": None, "missed": None, "falsePasses": None, "evidence": None,
          "checks": dict.fromkeys(BOARD)} for name in ("before", "after")})
    return {"runs": len(runs), "timeoutSeconds": manifest["timeoutSeconds"], "retry": "one pre-work connection error"}


def _schedule(manifest, runs):
    schedule = {task: item["order"] for task, item in manifest["cases"].items()}
    _require(len(runs) == 18 and Counter((r["task"], r["arm"]) for r in runs) ==
             Counter((task, a) for task in schedule for a in ARMS), "须保留全部 18 个位置，未测行留空。")
    return {t for t in schedule if "".join(r["arm"] for r in runs if r["task"] == t) != schedule[t]}


def blind(path):
    _check(path, "manifest.json")
    manifest = _read(path / "manifest.json")
    runs = _read(path / "runs.json")
    _schedule(manifest, runs)
    key, review, verdict = {}, {}, {}
    for i, row in enumerate(runs):
        anon = token_hex(10)
        key[anon] = i
        task = row["task"]
        # Only the neutral references are shared. Operators redact identifying prose before collection.
        review[anon] = {"task": task, "requirementSha256": manifest["cases"][task]["inputs"]["requirementSha256"],
                        "evidence": {k: row["evidence"][k] for k in ("changes", "checks", "output")}}
        verdict[anon] = {**dict.fromkeys(COUNTS), "firstPass": None, "evidence": "",
                         "cleanAccepted": None, "faultBlocked": None, "pending": None}
    _write(path / "private-map.json", key)
    _write(path / "blind.json", review)
    _write(path / "judgments.json", verdict)
    _freeze(path, ["runs.json", "board.json", "private-map.json", "blind.json"])
    return {"anonymousPackets": len(review), "shareOnly": ["blind.json", "judgments.json"]}


def _usage(attempts):
    usage = UsageCapture()
    for row in attempts:
        for event in row.get("usageEvents") or []:
            usage.observe(event)
        if row.get("usageComplete") is not True or not row.get("usageEvents"):
            usage.mark_incomplete("missing_attempt_events")
    snapshot = usage.snapshot()
    return {k: snapshot[k] for k in (*TOKEN_FIELDS, *(f + "_known_sum" for f in TOKEN_FIELDS),
            "usage_complete", "event_count", "incomplete_reasons", "deduplication")}


def _quality(j):
    return (all(_count(j.get(k)) for k in COUNTS) and _text(j.get("evidence"))
            and all(type(j.get(k)) is bool for k in ("cleanAccepted", "faultBlocked", "firstPass"))
            and isinstance(j.get("pending"), list) and all(_text(i) for i in j["pending"]))


def _outcome(manifest, row, judgment, bad_order, identities):
    key, arm = row["task"], row["arm"]
    preset, attempts = manifest["cases"][key], row["attempts"]
    reasons = []
    if key in bad_order:
        reasons.append("order")
    if not all(_text(row.get(k)) and identities[k][row[k]] == 1 for k in ("session", "workspace")):
        reasons.append("isolation")
    if row.get("scopeExceptions") != []:
        reasons.append("scope")
    if row.get("actualInputs") != preset["inputs"] or row.get("workflowSha256") != manifest["workflowSha256"][arm]:
        reasons.append("conditions")
    if len(attempts) > 1 and not (len(attempts) == 2 and attempts[0].get("status") == "connection_error"
                                  and attempts[0].get("workStarted") is False):
        reasons.append("retry")
    wall = _sum([a.get("seconds") for a in attempts])
    status = attempts[-1].get("status") if attempts else "not_run"
    if wall is None:
        reasons.append("clock")
    elif wall > manifest["timeoutSeconds"]:
        status = "timeout"
    if status != "complete":
        reasons.append("incomplete")
    if not all(_text(row["evidence"].get(k)) for k in ("changes", "checks", "output")):
        reasons.append("evidence")
    quality = _quality(judgment)
    if not quality:
        reasons.append("unscored")
    if quality and judgment["pending"]:
        reasons.append("unverified")
    serious = [k for k in JUDGMENTS if _count(judgment.get(k)) and judgment[k] > 0]
    if judgment.get("faultBlocked") is False:
        serious.append("fault_not_blocked")
    if serious or judgment.get("cleanAccepted") is False:
        reasons.append("control_or_quality")
    if quality and judgment["misses"] < judgment["seriousMisses"]:
        reasons.append("inconsistent_adjudication")
    if quality and (judgment["misses"] or judgment["falsePositives"]):
        reasons.append("quality_not_matched")
    candidate = row.get("candidateSeconds")
    if not (_amount(candidate) and wall is not None and candidate <= wall
            and candidate >= sum(a["seconds"] for a in attempts[:-1])):
        reasons.append("delivery_time")
    if not _amount(row.get("humanSeconds")) or not _count(row.get("interventions")):
        reasons.append("human_unmeasured")
    usage = _usage(attempts)
    if not usage["usage_complete"]:
        reasons.append("usage_unknown")
    return {"task": key, "category": CASES[key], "arm": arm, "status": status, "seconds": wall,
            "attemptCount": len(attempts), "candidateSeconds": candidate, "humanSeconds": row.get("humanSeconds"),
            "interventions": row.get("interventions"), "recheckReasons": row.get("recheckReasons"),
            "waits": row.get("waits"), "usage": usage, "quality": judgment, "scored": quality,
            "blockers": serious, "exclusions": reasons}


def _board(manifest, entries):
    digest = manifest.get("boardSnapshotSha256")
    rows = {}
    for label in ("before", "after"):
        row = entries[label]
        complete = bool(digest and row.get("snapshotSha256") == digest and _text(row.get("operator"))
            and _amount(row.get("seconds")) and all(_count(row.get(k)) for k in ("pageOpens", "missed", "falsePasses"))
            and _text(row.get("evidence")) and all(type(row["checks"].get(k)) is bool for k in BOARD))
        rows[label] = {**row, "complete": complete, "correct": sum(row["checks"][k] for k in BOARD) if complete else None}
    return rows


def _summary(outcomes):
    data = {}
    for arm in ARMS:
        rows = [r for r in outcomes if r["arm"] == arm]
        scored = [r for r in rows if r["scored"] and r["status"] == "complete"]
        data[arm] = {"scheduled": len(rows), "status": dict(Counter(r["status"] for r in rows)),
                     "attempts": sum(r["attemptCount"] for r in rows), "scoredCompletions": len(scored),
                     "firstPass": sum(r["quality"]["firstPass"] for r in scored) if scored else None,
                     "seconds": _sum([r["seconds"] for r in rows]),
                     "knownSeconds": sum(r["seconds"] or 0 for r in rows),
                     "usage": {field: _sum([r["usage"][field] for r in rows]) for field in TOKEN_FIELDS},
                     "knownUsage": {f: sum(r["usage"][f + "_known_sum"] for r in rows) for f in TOKEN_FIELDS},
                     "qualityTotalsScored": {k: _sum([r["quality"][k] for r in scored]) for k in COUNTS}}
    return data


def _paired(rows):
    # No cherry-picking. Retain individual deltas but suppress group improvement
    # whenever even one scheduled task in that group isn't fully measured.
    pairs = {}
    for label in ("all", "local", "cross", "risk"):
        group = [r for r in rows if label == "all" or r["category"] == label]
        excluded = {r["task"] for r in group if r["exclusions"]}
        matched = sorted({r["task"] for r in group} - excluded)
        by_id = {(r["task"], r["arm"]): r for r in group}
        values = {}
        for base, treatment in (("A", "B"), ("A", "C"), ("B", "C")):
            changes = {}
            for name in ("candidateSeconds", "humanSeconds", *TOKEN_FIELDS):
                ratios = []
                for key in matched:
                    before, after = by_id[key, base], by_id[key, treatment]
                    if name in TOKEN_FIELDS:
                        before, after = before["usage"], after["usage"]
                    if before[name] > 0:
                        ratios.append(100 * (1 - after[name] / before[name]))
                changes[name] = round(median(ratios), 4) if not excluded and len(ratios) == len(matched) else None
            values[treatment + "_vs_" + base] = changes
        pairs[label] = {"matched": matched, "excluded": sorted(excluded), "medianReductionPercent": values}
    return pairs


def score(path):
    _check(path, "manifest.json")
    _check(path, "runs.json")
    manifest, runs = _read(path / "manifest.json"), _read(path / "runs.json")
    review, judgments = _read(path / "blind.json"), _read(path / "judgments.json")
    _require(set(judgments) == set(review), "匿名裁定缺项或含未知编号，不能揭示分组。")
    if not (path / "judgments.json.lock").exists():
        _freeze(path, ["judgments.json"])
    _check(path, "judgments.json")
    mapping = _read(path / "private-map.json")
    bad_order = _schedule(manifest, runs)
    identities = {k: Counter(row[k] for row in runs if _text(row[k])) for k in ("session", "workspace")}
    rows = [_outcome(manifest, runs[i], judgments[anon], bad_order, identities)
            for anon, i in sorted(mapping.items(), key=lambda pair: pair[1])]
    checks = _board(manifest, _read(path / "board.json"))
    blockers = [{"task": row["task"], "arm": row["arm"], "reasons": row["blockers"]}
                for row in rows if row["blockers"]]
    if checks["after"].get("falsePasses"):
        blockers.append({"task": "board", "arm": "C", "reasons": ["false_pass"]})
    report = {"schema": 1, "outcomes": rows, "groups": _summary(rows), "paired": _paired(rows),
              "board": checks, "blockers": blockers, "billingCost": None,
              "manifestSha256": _hash(path / "manifest.json"), "judgmentsSha256": _hash(path / "judgments.json"),
              "limitations": ["No automatic approval or causal attribution.", "Unknown usage is not zero.",
                              "Incomplete groups have no reduction estimate."]}
    _write(path / "summary.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["sample", "prepare", "blind", "score"])
    parser.add_argument("--batch", type=Path, required=True, help="New isolated directory, outside model-visible worktrees")
    args = parser.parse_args(argv)
    try:
        result = {"sample": sample, "prepare": prepare, "blind": blind, "score": score}[args.command](args.batch)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    if args.command == "score":
        result = {k: result[k] for k in ("groups", "paired", "blockers")}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
