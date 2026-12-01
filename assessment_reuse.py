"""Process-owned reuse of deterministic log observations on identical inputs.

Never accepts a cache record from a task/model or invents a passing check.
Every lookup re-reads complete log inputs (including ignored/new files), index,
ownership and approved scope. Other observers retain their original behavior.
"""
from __future__ import annotations

from collections import OrderedDict
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import threading

import check_dependencies
from blocker_recovery import latest_user_inputs

_LOCK = threading.Lock()
_CACHE: OrderedDict[str, dict] = OrderedDict()
_LIMIT = 64


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def key(task, result, context, round_paths=()):
    """Return unknown on unreadable inputs; never narrow an approved business check."""
    try:
        root = Path(context['worktree']).resolve()
        if (not all(context.get(name) for name in ('head', 'code_digest', 'plan_digest'))
                or not (task.get('plan') or {}).get('approved')):
            return None
        index = subprocess.run(['git', 'ls-files', '--stage', '-z'], cwd=root,
                               check=True, capture_output=True).stdout
        execution = task.get('execution') or {}
        owner = {name: execution.get(name) for name in ('taskChangedFiles', 'taskMixedChangedFiles',
            'taskChangedFileFingerprints', 'roundChangedFiles', 'writeOwnership', 'writeOwnershipHistory')}
        states = [execution.get('writeOwnership'), *(execution.get('writeOwnershipHistory') or [])]
        run_ids = {state['runId'] for state in states if isinstance(state, dict)
                   and isinstance(state.get('runId'), str) and state['runId']}
        receipt_runs = [{name: row.get(name) for name in
                         ('id', 'stage', 'status', 'cwd', 'outputApplied', 'createdAt', 'updatedAt')}
                        for row in (task.get('knowledgeUsage') or {}).get('runs', [])
                        if isinstance(row, dict) and row.get('id') in run_ids]
        # The scanner also discovers Doc/log.md and historical archives at the
        # Doc root. Include directory membership and ignored files, not only
        # task logs: newly discovered inputs must invalidate the observation.
        paths = ['Doc', 'Tools/Docs/search_maintenance_logs.py']
        for values in (owner['taskChangedFiles'], owner['taskMixedChangedFiles'], owner['roundChangedFiles'],
                       result.get('changed_files'), round_paths):
            paths.extend(values or [])
        inputs = check_dependencies.fingerprint(root, sorted(set(paths)))
        implementation = {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                          for name in ('assessment_reuse.py', 'baseline_log_checks.py', 'approved_plan.py', 'check_specs.py',
                                       'check_dependencies.py', 'blocker_recovery.py')}
        return _digest({'task_id': task.get('id'), 'title': task.get('title'),
            'plan': {k: (task.get('plan') or {}).get(k) for k in
                     ('approved', 'result', 'markdown', 'finalPath', 'ruleContractDigest')},
            'worktree': task.get('worktree'), 'source': task.get('source'),
            'rules': task.get('ruleContract'), 'amendments': task.get('checkTimingAmendments'),
            'inputs': latest_user_inputs(task, limit=40), 'ownership': owner, 'receipt_runs': receipt_runs,
            'verification': result.get('verification'), 'changed_files': result.get('changed_files'),
            'context': context, 'round_paths': sorted(round_paths), 'input_revision': inputs,
            'index': hashlib.sha256(index).hexdigest(), 'implementation': implementation})
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return None


def get(token):
    if not token:
        return None
    with _LOCK:
        record = _CACHE.get(token)
        if record is not None:
            _CACHE.move_to_end(token)
            return copy.deepcopy(record)
    return None


def remember(token, assessment):
    if not token or not isinstance(assessment, dict) or not assessment.get('checks'):
        return
    with _LOCK:
        _CACHE[token] = copy.deepcopy(assessment)
        _CACHE.move_to_end(token)
        while len(_CACHE) > _LIMIT:
            _CACHE.popitem(last=False)


def clear():
    with _LOCK:
        _CACHE.clear()
