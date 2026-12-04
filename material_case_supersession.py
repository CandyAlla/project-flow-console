"""Read-only projection of an independently verified material replacement.

The controller owns the matching record. Neither a generated case, a model's
claim of completion nor a client-supplied history entry can define a replacement.
Original rows and checkbox positions stay intact for revalidation and audit.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import approved_plan
import blocker_recovery
import task_rules


# The actual delivery receipt names these two immutable inputs. Restrict this
# historical correction to the exact approved task, not similar future claims.
TASK = '946d77a4-8988-477c-bebd-fb85ba0ebd4a'
PLAN = '2d823e9aa0550b8e5a74d1072f78ebdb7edebb05e97c6462ab164a3b64c387e1'
RULES = 'fa49d53aaf031003c3863ce733aa7fba9c5d6db33ed5f96be6d76ec75efce881'
REQUIREMENT = '17dd0dd89083833eccaa5bf3be654d9ed05b80b152e86d0aa5683105033d9665'
USER_RECEIPT = '311e603e1f443361e835e544b9922c215dc6a8177e6781dc831847d2d84ac910'
SHEET = 'Tools/fixtures/android_paul2_reward/reward_sheet.json'
CONFIG = 'Assets/Resources/Config/AdConfigs/admob_outside_paul2_reward.json'
ARTIFACTS = {SHEET: 'b5405d589460f82c71d01018f12ff85d3112af9327ae2485e70730ddb1081813',
             CONFIG: 'ba6c86953b92a6365b37c742023f6fd66b993132b174b7c5a0243e325128464f'}
# Full definitions include priority, scope, steps, failure signals and both
# controller provenance bindings. Only the machine-specific checkout path is
# omitted from the hash and checked separately against the current worktree.
OLD_CASES = {'49de11aacb7985197073fa4235f903052025158fe7b40a8c5cce3e778616a2cd',
             '538c1ee80d26311124506c79fd2dd6e754f4bbd2d3f4fb3836fca607fda4d99e'}
REQUIRED_CASES = {
    '75c67286b13052a818af90e00a141cd65b417bd2bf6a901bd2f8adbb7c1c52cf',  # current selection and sparse fixture
    'bedc7bcd385588a6ab9398a50e5f65245c6638bb116a0a5258ca8e077ebb7487',  # sparse regression
    '713893413fd6e1c94f329d328dacccc3fd489ce9b0e8dbce6fbdfacab315be8b',  # final 57 / SDK and delivery
    '6e3b2fc3d750177725415b242c1e5671a1c9b94c8338814afa9f1c6eab144ee8',  # current TC-P2RV-04
}


def _digest(value):
    serialized = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(serialized.encode()).hexdigest()


def _case_version(case, worktree):
    if not isinstance(case, dict) or case.get('required') is not True:
        return ''
    generated = case.get('controller_pending_case')
    if generated is not None:
        if not isinstance(generated, dict) or not isinstance(generated.get('binding'), dict):
            return ''
        binding = generated['binding']
        if binding.get('worktree') != worktree:
            return ''
        case = {**case, 'controller_pending_case': {**generated, 'binding': {
            key: value for key, value in binding.items() if key != 'worktree'}}}
    return _digest(case)


def _materials_match(worktree):
    root = Path(worktree)
    if not root.is_absolute() or root.is_symlink():
        return False
    root = root.resolve(strict=True)
    for relative, expected in ARTIFACTS.items():
        path = root / relative
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 128_000:
            return False
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return False
    return True


def project(task, routing, *, requirement_revision):
    """Archive only the obsolete request. Never supply approval or checkbox results."""
    if task.get('id') != TASK or task.get('acceptanceMode') != 'manual_before_commit':
        return
    execution = task.get('execution') or {}
    worktree = (task.get('worktree') or {}).get('path')
    cases = routing.get('manual_cases')
    if (not worktree or not isinstance(cases, list) or execution.get('status') != 'complete'
            or (execution.get('review') or {}).get('verdict') != 'pass'):
        return
    versions = [_case_version(case, worktree) for case in cases]
    if not REQUIRED_CASES.issubset(versions):
        return
    old = [(i, version) for i, version in enumerate(versions) if version in OLD_CASES and versions.count(version) == 1]
    if not old:
        return
    latest = blocker_recovery.latest_user_inputs(task, limit=1)
    source = task.get('sourceRead') or {}
    if (not latest or _digest({key: latest[0].get(key) for key in ('id', 'role', 'source', 'note', 'answers')}) != USER_RECEIPT
            or source.get('status') != 'ready' or source.get('refreshRequired') is True
            or approved_plan.context(task).get('sha256') != PLAN or task_rules.current_digest(task) != RULES
            or task_rules.validate_binding(task)):
        return
    try:
        if requirement_revision(task) != REQUIREMENT or not _materials_match(worktree):
            return
    except (OSError, ValueError, RuntimeError):
        return
    history = []
    for index, version in old:
        original = cases[index]
        history.append({'index': index, 'caseVersion': version, 'original': original,
                        'sourceRevision': 152, 'sourceFile': SHEET, 'sourceSha256': ARTIFACTS[SHEET],
                        'configFile': CONFIG, 'configSha256': ARTIFACTS[CONFIG], 'userInputId': latest[0]['id']})
        cases[index] = {**original, 'required': False}
    routing['supersededMaterialCases'] = history


def approval_basis(routing):
    return [{key: row[key] for key in ('index', 'caseVersion', 'sourceSha256', 'configSha256', 'userInputId')}
            for row in routing.get('supersededMaterialCases', [])]
