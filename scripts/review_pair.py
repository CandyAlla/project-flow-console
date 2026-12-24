"""Frozen inputs and scoring for the same-revision JamBus review experiment.

No dispatch, network, controller imports or execution of anything in the archive.
Separate readers receive only their own packet. Keep answers and adjudication
outside the input directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from scripts.jambus_regression_history import git

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'Diagnostics/DayNight-20261223/W/input.json'
PIN = '484a71254c1e5e67b692d8293689f8c532802911aa3a95634e4a2e9e2962153e'
REVISION = 'abe6c0fc2029d6be92964e86a2f5cb05b98649b2'
ARMS = ('C', 'P', 'D', 'R', 'all')
PROMPT = ('只根据 note 和所给计划独立推导规则，静态审核本次范围及其直接依赖。'
          '按真实玩家或数据影响分级，逐条给出可达入口、触发步骤、预期、实际、文件和行号、'
          '相邻正常对照。推测、缺失材料和需实机核实项单列。禁止执行候选代码。')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode()


def packets(game=None):
    raw = SOURCE.read_bytes()
    if sha(raw) != PIN:
        raise ValueError("integrated candidate changed")
    w = json.loads(raw)
    if game:
        for path, content in w["source"].items():
            data = git(game, "cat-file", "blob", REVISION + ":" + path)
            if content.encode() != data:
                raise ValueError("source and commit differ at " + path)
    return {arm: dict(w, revision=REVISION, scope=arm, instruction=PROMPT,
                      plans={k: v for k, v in w["plans"].items() if arm in (k, "all")})
            for arm in ARMS}


def prepare(folder, game=None):
    inputs = packets(game)
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    for arm, packet in inputs.items():
        data = encode(packet)
        with (folder / (arm + ".json")).open("xb") as stream:
            stream.write(data)
        print(arm, sha(data))


def read_answer(packet, raw):
    answer = json.loads(raw)
    if answer["scope"] != packet["scope"] or answer["input"] != sha(encode(packet)):
        raise ValueError("wrong revision or scope")
    if not (type(answer["start"]) is type(answer["end"]) is int and 0 < answer["start"] < answer["end"]
            and isinstance(answer["limits"], list) and isinstance(answer["findings"], list)):
        raise ValueError("incomplete review")
    ids = set()
    for finding in answer["findings"]:
        if (not all(isinstance(finding.get(k), str) and finding[k].strip()
                    for k in ("id", "trigger", "expected", "actual", "control"))
                or finding["grade"] not in ("P0", "P1", "P2", "P3")
                or finding["id"] in ids or not finding["anchors"]):
            raise ValueError("invalid finding")
        ids.add(finding["id"])
        for path, line in finding["anchors"]:
            if (path not in packet["source"] or type(line) is not int
                    or not 1 <= line <= len(packet["source"][path].splitlines())):
                raise ValueError("outside packet")
    return answer


def compare(answers, labels):
    """Human adjudication is explicit, never guessed by string similarity.

    A same-scope, same-trigger, same-effect finding is the unit. Never treat a
    lower priority as a miss, or an untested arm as an empty successful run.
    """
    if set(answers) != set(ARMS):
        raise ValueError("missing independent review")
    inventory = {arm + "/" + f["id"]: f for arm, a in answers.items() for f in a["findings"]}
    seen = set()
    result = []
    for case in labels:
        refs = case["refs"]
        focus = set(case["focus"])
        if (not refs or not case["reason"] or not case["case"] or not focus <= set(ARMS[:-1])
                or not set(refs) <= inventory.keys() or seen.intersection(refs) or len(set(refs)) != len(refs)
                or case["state"] not in {"supported", "conditional", "unconfirmed"}):
            raise ValueError("duplicate or ungrounded comparison")
        seen.update(refs)
        day = [r for r in refs if r.split("/")[0] != "all"]
        night = [r for r in refs if r.split("/")[0] == "all"]
        grades = {r: inventory[r]["grade"] for r in refs}
        if any(r.split("/")[0] not in focus for r in day):
            raise ValueError("outside targeting scope")
        partial = case.get("partial", [])
        if (not set(partial) <= inventory.keys() or set(partial) & set(refs)
                or any(r.split("/")[0] not in focus for r in partial) or (partial and (day or not night))):
            raise ValueError("invalid partial coverage")
        if not focus or case["state"] != "supported":
            bucket = "unscored"
        elif partial:
            bucket = "day_partial"
        elif not day:
            bucket = "night_only"
        elif not night:
            bucket = "day_only"
        else:
            bucket = "both"
        result.append(dict(case, bucket=bucket, grades=grades,
                           dayHigh=any(grades[r] in ("P0", "P1") for r in day),
                           nightHigh=any(grades[r] in ("P0", "P1") for r in night)))
    if seen != inventory.keys() or len(set(c["case"] for c in labels)) != len(labels):
        raise ValueError("unclassified or duplicated finding")
    return result


def score(folder, game=None):
    packets_by_arm = packets(game)
    key = json.loads((folder / "adjudication.json").read_bytes())
    if key["revision"] != REVISION or set(key["answers"]) != set(ARMS):
        raise ValueError("unbound adjudication")
    answers, receipt = {}, {}
    for arm, packet in packets_by_arm.items():
        raw = (folder / ("answer-" + arm + ".json")).read_bytes()
        if sha(raw) != key["answers"][arm]:
            raise ValueError("changed answer needs new adjudication")
        a = answers[arm] = read_answer(packet, raw)
        receipt[arm] = {"source": sha(encode(packet["source"])), "input": a["input"], "answer": sha(raw),
                        "reports": len(a["findings"]), "elapsedMs": (a["end"] - a["start"]) // 1000000}
    # Extra context for the adjudicator only. Never supply these lines to a reader.
    if game:
        raw = git(game, "cat-file", "blob", REVISION + ":Assets/Scripts/MainGame/Constants.cs")
        if sha(raw) != "dea83128deb0c5cc1eef1e4f40d035abead646862fa3032d98696cd23cc20157":
            raise ValueError("constant binding changed")
    if len({r["source"] for r in receipt.values()}) != 1:
        raise ValueError("different sources")
    cases = compare(answers, key["cases"])
    return {"mode": "same_revision_static_review", "formalAuthority": False, "revision": REVISION,
            "sourcePacket": PIN, "checkedAgainstGit": bool(game), "fileCount": len(packets_by_arm["all"]["source"]),
            "arms": receipt, "cases": cases, "summary": {
                b: [r["case"] for r in cases if r["bucket"] == b]
                for b in ("day_only", "night_only", "both", "day_partial", "unscored")},
            "priorityDisagreement": [r["case"] for r in cases
                                     if r["bucket"] == "both" and r["dayHigh"] != r["nightHigh"]],
            "limits": ["同一次历史合并快照，四份单计划和一份综合计划单独审查。各自可见相同源文件，不提供其他答卷。",
                       "按触发条件和具体后果人工归并。未报出仅指本次答卷。没有完整真值集，不计算真实召回率或误报率。",
                       "常量由裁定时从同一提交另核。重叠的会话时长含读写和等待，不代表正式派发成本。",
                       "未运行客户端或实机。未模拟真实白天、夜间先后执行和中间修复。"]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path, help="new private folder for reviewer inputs only")
    action.add_argument("--score", type=Path, help="folder with answers and adjudication.json")
    cli.add_argument("--worktree", type=Path, required=True)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if args.prepare:
        if args.output:
            cli.error("--output applies only to --score")
        prepare(args.prepare, args.worktree)
    else:
        report = score(args.score, args.worktree)
        if args.output:
            with args.output.open("xb") as stream:
                stream.write(encode(report))
        print(encode(report["summary"] if args.output else report).decode())


if __name__ == "__main__":
    main()
