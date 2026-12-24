"""Read pinned pre-fix packets, Git blobs and the current candidate, without executing game code.

python3 -B -m scripts.jambus_regression_history --worktree /path/to/JamBus --output NEW.json
The exit status describes evidence collection only. A recorded candidate failure
is still a failure. This module is never consulted by the controller.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
from scripts import jambus_regression as checks

# AlertReplay-20261224/audit/{plan,evaluation}.json binds each review to these bytes.
PACKETS = {
    "P36": ("q3/3/src.json", "050a0465601033c780ac3f620b3b38e590231d769fbd82246c18bd4a2279cc99"),
    "R19": ("q8/2/src.json", "51b7d25a8f3a0c5e370bbff8f9ddce3cffd7ec6a098c081c52c2af50ffdc2dcc"),
}
COMMITS = {
    "P36": ["45c576e47731691edd00d9a2ea95f41b3d2bb31b"],
    "R19": ["30788764a816dea7c7e8e7d92e99e9ef7df25850",
            "3ef11dca0a7d336af0ae4bfd322f72063ce0f9a8",
            "6c1c26fdf9f9dafb7ffda5b0dd88e15f341dff9c"],
}


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(root), *args],
                          capture_output=True, check=True, env=env, timeout=20).stdout


def read_inputs(root, label, version):
    keys = (checks.PAUL if label == "P36" else checks.RESTART).split()
    sources, texts = {}, {}
    if version in PACKETS:
        packet, fingerprint = PACKETS[version]
        raw = checks.read_candidate(ROOT / "Diagnostics/AlertReplay-20261224", packet)
        if checks.digest(raw) != fingerprint:
            raise checks.Unsupported("archive fingerprint changed")
        bundle = json.loads(raw)["source"]
        keys = [k for k in keys if checks.FILES[k].endswith(".cs")]
    for key in keys:
        rel = checks.FILES[key]
        if version in PACKETS:
            raw = bundle[rel].encode()
        elif version == "worktree":
            raw = checks.read_candidate(root, rel)
        else:
            raw = git(root, "cat-file", "blob", version + ":" + rel)
        sources[rel] = checks.digest(raw)
        text = raw.decode("utf-8-sig")
        texts[key] = checks.compact(text) if rel.endswith(".cs") else text
    if version == "worktree":
        for rel, fingerprint in sources.items():
            if checks.digest(checks.read_candidate(root, rel)) != fingerprint:
                raise checks.Unsupported("candidate changed during observation")
    return texts, sources


def paul_probes():
    for x, expected in checks.paul_samples(True):
        for days in (0, 1, 7):
            yield dict(x, daysUntilRelaunch=days), dict(expected, age_days=days)


def replay(root, label, version):
    is_packet = version in PACKETS
    entry = {"version": version, "status": "unknown"}
    try:
        source, entry["sources"] = read_inputs(root, label, version)
        if is_packet:
            entry.update(archivePath="AlertReplay-20261224/" + PACKETS[version][0],
                         packetSha256=PACKETS[version][1], checker="not_in_packet")
        if label == "P36":
            facts = checks.paul_source(source, archive=is_packet)
            cases = paul_probes()
        else:
            facts = checks.restart_source(source, archive=is_packet)
            cases = checks.restart_samples(facts["rule"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        entry["reason"] = str(exc) if isinstance(exc, checks.Unsupported) else type(exc).__name__
        return entry
    rows = []
    for stimulus, expected in cases:
        trace = {}
        if label == "P36":
            actual = checks.paul_run(facts, stimulus)
            group = stimulus["cut"]
        else:
            actual = checks.restart_run(facts, stimulus, trace=trace)
            group = "legacyRead" if "legacySeconds" in stimulus else "closedWhileUnfocused"
        different = [k for k in expected if expected[k] != actual[k]]
        rows.append({"scenario": group, "input": stimulus, "expected": expected, "actual": actual,
                     "mismatches": different, **({"trace": trace} if trace else {})})
    entry["summary"] = {}
    for group in sorted({r["scenario"] for r in rows}):
        subset = [r for r in rows if r["scenario"] == group]
        entry["summary"][group] = {"tested": len(subset), "failed": sum(bool(r["mismatches"]) for r in subset)}
    if label == "R19":
        entry["querySeconds"] = [0, 5, 59.999, 60]
    entry.update(facts=facts, samples=rows, status="failed" if any(r["mismatches"] for r in rows) else "passed")
    return entry


def describe(label, versions):
    baseline, candidate = versions[0], versions[-1]
    if baseline["status"] != "failed" or candidate["status"] == "unknown":
        return "insufficient_evidence"
    if label == "P36":
        return "reproduced_on_candidate" if candidate["status"] == "failed" else "no_longer_reproduced"
    if candidate["status"] == "failed":
        return "candidate_regression"
    fixed = any(v["status"] == "passed" and v["facts"]["rule"] == "carry" for v in versions[1:-1])
    if not fixed:
        return "no_verified_carry_fix"
    if candidate["facts"]["rule"] == "clear":
        return "historical_carry_fix_verified_then_restart_rule_changed"
    return "carry_fix_verified"


def build(root):
    head = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    cases = {}
    for label, commits in COMMITS.items():
        path = [*commits, head]
        for parent, child in zip(path, path[1:]):
            git(root, "merge-base", "--is-ancestor", parent, child)
        versions = [replay(root, label, v) for v in (label, *path, "worktree")]
        original = versions[0].get("samples", [])
        expected_inputs = [r["input"] for r in original]
        for v in versions:
            if v["status"] != "unknown" and expected_inputs and [r["input"] for r in v["samples"]] != expected_inputs:
                raise ValueError("unequal probes")
        cases[label + ".0"] = {"finding": describe(label, versions), "versions": versions}
    candidate = checks.evaluate(root)
    for key, result in cases.items():
        latest = result["versions"][-1]
        if any(candidate["sources"].get(p) != h for p, h in latest.get("sources", {}).items()):
            raise ValueError("candidate changed between evaluations")
    if git(root, "rev-parse", "--verify", "HEAD").decode().strip() != head:
        raise ValueError("worktree changed HEAD")
    return {"authority": "none", "mode": "offline_source_projection", "head": head, "cases": cases,
            "candidate": candidate,
            "limits": ["只读归档 C#、Git 文件及候选源码，未调用历史脚本、Unity、SDK 或设备。",
                       "历史数据包不含检查脚本。按原触发点重算业务分支，不能代替真实设备断电与升级验证。",
                       "P36 假设 Android 真首装，日期落盘后中断。观察资格成功和资格、备用均失败两种情况。",
                       "R19 假设已展示有效激励，关停前台时钟后关闭。续用和立即重启是同一关闭后的两种独立分支。",
                       "R19 历史规则要求跨启动保留；后续规则要求冷启动忽略所有旧余量。合格插页的其他条件假设均满足。",
                       "legacyRead 是独立旧余量读取边界，不能和原始失焦关闭反例混算。"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = build(args.worktree.resolve())
    if args.output:
        if args.worktree.resolve() in args.output.resolve().parents:
            parser.error("report must be outside the game checkout")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
    summary = {label: item["finding"] for label, item in data["cases"].items()}
    print(json.dumps({"assessment": summary, "candidate": data["candidate"]["summary"]}))
    return 2 if any(v["status"] == "unknown" for item in data["cases"].values() for v in item["versions"]) else 0


if __name__ == "__main__":
    sys.exit(main())
