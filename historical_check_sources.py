"""Collect immutable Git inputs for historical comparisons in approved implementation checks."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import approved_plan
import check_baselines
import check_dependencies
import reviewed_check_inputs as reviewed
import task_rules


_COMMIT = re.compile(r"(?<![0-9a-zA-Z])(?:[0-9a-f]{64}|[0-9a-f]{40})(?![0-9a-zA-Z])")
_HISTORY = re.compile(r"历史(?:对照|源码|格式|基线|版本)|任务起点.{0,60}(?:基线|候选|对照)|historical (?:source|baseline|comparison)|task.start.{0,20}baseline", re.I)
_MULTI = re.compile(r"历史(?:格式|版本)|多版本|multi.version", re.I)
_FILE = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_./-]+/[A-Za-z0-9_.-]+\.(?:cs|py|json|md|js|ts|java|kt|go|c|cpp|h|swift|yaml|yml))\b", re.ASCII)
_VERSION_TAG = re.compile(r"(?:(?:android|ios)[_-])?v?\d+\.\d+(?:\.\d+)?(?:[-_/][A-Za-z0-9_.-]+)?", re.I)
_EXCLUDED = re.compile(r"无需|不需|不要求|不包括|不包含|不检查|不读取|禁止|跳过|out of scope|do not|not required", re.I)


def _requested(check):
    if not isinstance(check, dict) or check.get("phase") != "implementation":
        return False
    criterion = str(check.get("scope") or "") + "。" + str(check.get("pass_criteria") or "")
    return check.get("historical_sources") or any(
        _HISTORY.search(clause) and not _EXCLUDED.search(clause) for clause in re.split(r"[。；;\n]", criterion))


def _plan_citations(body):
    """Locate full commits and their unambiguous short references in the saved approved text."""
    commits = {match[0] for match in _COMMIT.finditer(body)
               if not re.search(r"(?:digest|sha256|摘要)\s*[=:：]\s*$", body[max(0, match.start()-32):match.start()], re.I)}
    citations = {}
    for clause in re.split(r"[。；;\n]", body):
        for token in re.findall(r"(?<![A-Za-z0-9])[0-9a-f]{4,64}(?![A-Za-z0-9])", clause):
            matches = [commit for commit in commits if commit.startswith(token)]
            if len(matches) == 1 and (len(token) >= 7 or not token.isdigit()):
                lines = citations.setdefault(matches[0], [])
                position = clause.index(token)
                excerpt = clause[max(0, position - 80):position + len(token) + 180].strip()
                if excerpt not in lines and len(lines) < 8:
                    lines.append(excerpt)
    return citations


def requests(task):
    contract = task.get("ruleContract") or {}
    if not any(_requested(check) for check in contract.get("checks", [])):
        return []
    plan = approved_plan.context(task)
    if plan.get("status") != "approved_saved_body" or task_rules.validate_binding(task):
        return []
    contract = task_rules.view(task)
    worktree = task.get("worktree") or {}
    start = next((ref for ref in (worktree.get("dispatchCommit"), worktree.get("preparedCommit"),
                  (task.get("execution") or {}).get("initialCheckHead"), worktree.get("base"))
                  if isinstance(ref, str) and _COMMIT.fullmatch(ref)), "")
    rules = {rule["id"]: rule for rule in contract["rules"]}
    inputs = {"user": check_baselines._user_inputs_digest(task),
              "attachments": (task.get("execution") or {}).get("attachments"),
              "source": task.get("source"), "snapshot": (task.get("sourceRead") or {}).get("snapshot")}
    input_digest = hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    rows = []
    for check in contract["checks"]:
        if not _requested(check):
            continue
        source = check.get("historical_sources")
        criterion = check["scope"] + " " + check["pass_criteria"]
        citations = {}
        if source:
            refs = [start if ref == "task_start" else ref for ref in source["revisions"]]
            paths = source["paths"]
        else:
            linked = " ".join(rules[ident]["source"] for ident in check["rule_ids"] if ident in rules)
            refs = _COMMIT.findall(criterion) or ([start] if start else _COMMIT.findall(linked))
            paths = _FILE.findall(criterion + " " + linked)
            if not refs and paths:
                citations = _plan_citations(plan["body"].partition("\n## 持久需求规则")[0])
                refs = list(citations)[:16]
        rows.append({"task_id": task["id"], "worktree": str(Path(worktree["path"]).resolve()),
                     "plan_digest": plan["sha256"], "rule_digest": contract["digest"], "input_digest": input_digest,
                     "check_id": check["check_id"], "scope": check["scope"],
                     "revisions": sorted(set(refs)), "paths": sorted(set(paths)),
                     "plan_citations": citations, "legacy": source is None,
                     "include_tags": not source and not citations and bool(_MULTI.search(criterion))})
    return rows


def _resolve_paths(root, commit, paths):
    """Older contracts often cite source paths relative to a module; only unambiguous suffixes match."""
    names = reviewed.git_bytes(root, "ls-tree", "-rz", "--name-only", commit).decode().split("\0")
    resolved, unknown = [], []
    for path in paths:
        matches = [path] if path in names else [name for name in names if name.endswith("/" + path)]
        if len(matches) == 1:
            resolved.append(matches[0])
        else:
            unknown.append(path)
    return sorted(set(resolved)), unknown


def _tag_sources(root, commit):
    listing = reviewed.git_bytes(root, "for-each-ref", "--merged=" + commit, "--sort=-creatordate",
                                "--format=%(refname:strip=2)%09%(objectname)%09%(*objectname)", "refs/tags/")
    sources = {}
    for line in listing.decode().splitlines():
        name, obj, peeled = line.split("\t")
        if _VERSION_TAG.fullmatch(name) and _COMMIT.fullmatch(peeled or obj):
            sources[name] = peeled or obj
    return sources


def recovery_basis(task):
    """Wake a legacy waiting task when its missing, approved historical inputs become available."""
    execution = task.get("execution") or {}
    pending = {(row.get("check_id"), row.get("scope")) for row in (execution.get("checkResults") or {}).get("items", [])
               if row.get("route") == "blocking"}
    if not pending:
        return []
    basis = []
    for request in requests(task):
        if (request["check_id"], request["scope"]) not in pending:
            continue
        found = {}
        root = Path(request["worktree"])
        for ref in filter(None, request["revisions"]):
            try:
                actual = reviewed.git_bytes(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
                found[ref] = actual == ref
                if request["include_tags"] and actual == ref:
                    found.update(_tag_sources(root, ref))
            except (OSError, ValueError, subprocess.SubprocessError):
                found[ref] = False
        if found:
            basis.append({"request": request, "resolved": found, "producer": "git_object_read_v1"})
    return basis


def _archive(directory, record):
    data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
    destination = directory / (hashlib.sha256(data).hexdigest() + ".json")
    if directory.is_symlink() or destination.is_symlink():
        raise ValueError("历史取证目录或回执链接无效。")
    directory.mkdir(parents=True, exist_ok=True)
    if not destination.is_file() or destination.read_bytes() != data:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
    return str(destination)


def _prior_receipt(previous, directory, request, refs):
    if directory.is_symlink():
        return None
    for item in previous:
        if not isinstance(item, dict) or item.get("check_id") != request["check_id"] or item.get("scope") != request["scope"]:
            continue
        path = Path(str(item.get("receipt") or ""))
        if path.parent != directory or not re.fullmatch(r"[0-9a-f]{64}\.json", path.name) or path.is_symlink():
            continue
        try:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != path.stem:
                continue
            record = json.loads(data)
            if (all(record.get(key) == value for key, value in request.items())
                    and record.get("producer") == "git_object_read_v1" and record["refs"] == refs
                    and refs and set(record["observations"]) == set(refs.values())):
                return {"check_id": request["check_id"], "scope": request["scope"], "receipt": str(path),
                        "revisions_read": len(record["observations"]), "gaps": record["gaps"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def collect(requests, directory, previous=()):
    """Record observation facts separately from check results, including partial coverage."""
    items, read = [], {}
    for request in requests:
        root = Path(request["worktree"])
        refs = {ref: ref for ref in request["revisions"] if ref}
        paths = request["paths"]
        gaps, observations = [], {}
        try:
            if request.get("plan_citations"):
                gaps.append("历史提交来自批准正文引文；按各段原文区分任务起点及其他对照版本。")
            if not refs or "" in request["revisions"]:
                gaps.append("缺少可核实的固定历史提交。")
            if request["legacy"] and refs:
                anchor = next(iter(refs))
                if request["include_tags"]:
                    tags = _tag_sources(root, anchor)
                    if not tags:
                        gaps.append("固定起点之前未找到可用于对照的版本标签。")
                    if len(tags) > 32:
                        gaps.append("版本标签超过 32 个，仅摘录最近的 32 个，需核实实际发布和覆盖范围。")
                    refs.update(list(tags.items())[:32])
            cached = _prior_receipt(previous, directory, request, refs)
            if cached:
                items.append(cached)
                continue
            if not paths:
                gaps.append("缺少可读取的仓库路径。")
            for commit in sorted(set(refs.values())) if paths else []:
                try:
                    selected, missing = _resolve_paths(root, commit, paths) if request["legacy"] else (paths, [])
                    if missing:
                        gaps.append(commit + " 的路径未唯一定位：" + "、".join(missing))
                    if not selected:
                        continue
                    key = (root, commit, tuple(selected))
                    if key not in read:
                        actual = reviewed.git_bytes(root, "rev-parse", "--verify", "--end-of-options",
                                                    commit + "^{commit}").decode().strip()
                        if actual != commit:
                            raise ValueError("声明的对象不是固定提交。")
                        read[key] = check_dependencies.manifest(root, selected, revision=commit)
                    manifest = read[key]
                    observations[commit] = manifest
                    if any(row[0] == "missing" for row in manifest.values()):
                        gaps.append(commit + " 的部分声明路径不存在。")
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    gaps.append(commit + "：" + str(exc))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            gaps.append(str(exc))
        record = {**request, "producer": "git_object_read_v1", "refs": refs, "observations": observations, "gaps": gaps}
        location = _archive(directory, record)
        items.append({"check_id": request["check_id"], "scope": request["scope"], "receipt": location,
                      "revisions_read": len(observations), "gaps": gaps})
    return items


def prompt(items):
    if not items:
        return ""
    return ("\n历史源码取证回执（按任务、批准检查及固定提交实际读取 Git 对象）。读取相应回执，"
            "以 commit:path 核实需要的原文、语义和已发布版本；标签单独不能证明已发布。"
            "若批准检查要求运行历史校验器，用对应固定提交的隔离副本实际执行获准命令，记录退出码、首错与早停后未运行的范围。"
            "路径缺失或只覆盖部分版本时继续按原标准取证。源码回执不替代实际运行、当前候选审查或真机验收。\n"
            + json.dumps(items, ensure_ascii=False))
