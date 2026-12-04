"""Consume one task-scoped local Git authorization after independent review."""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path
import subprocess
import uuid

import baseline_log_checks
import blocker_recovery
import commit_business_recheck
import commit_operations
import reviewed_external_commit
import task_rules


FIELD = 'commitAuthorization'


def scope(task):
    plan = task.get('plan') or {}
    tree = task.get('worktree') or {}
    snapshot = (task.get('sourceRead') or {}).get('snapshot') or {}
    if not (plan.get('approved') and tree.get('path') and tree.get('branch')):
        return ''
    basis = [task['id'], task.get('source'), snapshot.get('digest'),
        plan.get('result'), plan.get('markdown'), task_rules.current_digest(task),
        tree['path'], tree['branch'], tree.get('base'), task.get('acceptanceMode'), task.get('acceptancePlatforms')]
    if history := task.get('directorDecisionHistory'):
        basis.append(history[-1]['path'])
    return commit_operations._hash(basis)


def set_authorization(c, task_id, payload):
    enabled = payload.get('enabled')
    with c.mutate_task(task_id) as task:
        c.ensure_task_open(task)
        managed = enabled is True and c.require_current_director_decision(task)
        prior = task.get(FIELD) or {}
        if (type(enabled) is not bool or task.get('archivedAt') or not payload.get('scope') or payload['scope'] != scope(task)
                or payload.get('previousId', '') != prior.get('id', '')
                or task.get('activeJob') == commit_operations.JOB or (task.get('git') or {}).get('committed')
                or (task.get('bugfix') or {}).get('status', 'idle') != 'idle'):
            raise c.WorkflowError('提交授权所对应的方案、工作树或操作已变化，请刷新任务。')
        message = payload.get('message', '')
        if enabled and (not isinstance(message, str) or not message.strip() or len(message) > 120 or '\n' in message or '\r' in message):
            raise c.WorkflowError('请提供本次任务的单行提交标题（最多 120 字）。')
        task[FIELD] = {'id': str(uuid.uuid4()), 'enabled': enabled, 'scope': payload['scope'],
                       'message': message.strip() if enabled else '', 'at': c.now_iso(),
                       'requirement': commit_business_recheck.requirement_revision(c, task) if enabled else '',
                       'checkout': str(Path(task['worktree']['path']).resolve())}
        if managed:
            task[FIELD]['directorManaged'] = True
        task.pop('commitHandoffNotice', None)
        c.add_event(task, '已授权本任务在独立审查和提交门禁通过后本地提交，或核实并登记同一受审提交。' if enabled else '已取消本任务的自动提交和登记授权。', 'info')


def _review_key(task):
    e = task.get('execution') or {}
    run = e.get('lastCodexRun') or {}
    if (e.get('status') != 'complete' or e.get('reviewStatus') != 'complete' or e.get('reviewBindingErrors')
            or (e.get('review') or {}).get('verdict') != 'pass' or e['review'].get('findings')
            or run.get('sessionSlot') != 'review' or not run.get('runId') or not run.get('finishedAt')):
        return ''
    return commit_operations._hash([run['runId'], e['review'], e.get('result'), task.get('userInputHistory'),
                                    task_rules.current_digest(task), e.get('reviewInputDigest')])


def capture(task, status, fingerprints, requirement=None):
    key = _review_key(task)
    e = task.get('execution') or {}
    paths = sorted(set(e.get('taskChangedFiles') or []))
    owned = e.get('taskChangedFileFingerprints') or {}
    if (not key or not status.get('digest') or not status.get('head') or not status.get('branch')
            or status['digest'] != e.get('reviewInputDigest') or not paths
            or any(not owned.get(p) or owned[p] != fingerprints.get(p) for p in paths)
            or set(paths).intersection(e.get('taskMixedChangedFiles') or [])):
        return None
    return {'review': key, 'head': status['head'], 'branch': status['branch'], 'digest': status['digest'],
            'files': {p: owned[p] for p in paths}, 'changes': dict(fingerprints), 'scope': scope(task),
            'requirement': requirement}


def _legacy_material(task):
    """Only take requirement bytes/decisions from the actual independent Review round."""
    e = task.get('execution') or {}
    run = e.get('lastCodexRun') or {}
    record = e.get('reviewObligations') or {}
    basis = record.get('basis') or {}
    if (run.get('runId') and (record.get('run') or {}).get('runId') == run['runId']
            and record.get('raw') == e.get('review') and not record.get('errors')
            and basis.get('requirement_revision') and basis.get('user_inputs') == blocker_recovery.latest_user_inputs(task)
            and basis.get('rule_contract_digest') == task_rules.current_digest(task)):
        return True, basis['requirement_revision']
    director = e.get('directorReviewBasis') or {}
    try:
        end = datetime.fromisoformat(run['finishedAt'])
        if any(not x.get('time') or datetime.fromisoformat(x['time']) >= end
               for x in blocker_recovery.latest_user_inputs(task, limit=40)):
            return False, None
    except (KeyError, TypeError, ValueError):
        return False, None
    if run.get('runId') and director.get('runId') == run['runId'] and director.get('requirement'):
        return True, director['requirement']
    return not task.get('source') and not blocker_recovery.latest_user_inputs(task), None


def _proof(task):
    proof = task.get('reviewedCommitCandidate')
    if 'reviewedCommitCandidate' not in task:
        valid, requirement = _legacy_material(task)
        if not valid:
            return None
        # Old tasks retain the Review input Git status and worker's per-file fingerprints.
        # A refreshed / newer Git view must never be mistaken for that observation.
        e = task.get('execution') or {}
        last = (e.get('implementationAttempt') or {}).get('afterSnapshot') or {}
        status = task.get('git') or {}
        basis = (e.get('checkResults') or {}).get('basis') or {}
        if (status.get('digest') != e.get('reviewInputDigest') and basis.get('head') and basis.get('code_digest')
                and basis['code_digest'] == e.get('reviewInputDigest') and basis.get('worktree') == task['worktree']['path']):
            status = {'branch': task['worktree']['branch'], 'head': basis['head'], 'digest': basis['code_digest']}
        proof = capture(task, status, last, requirement)
    if not (proof and proof['review'] == _review_key(task) and proof['scope'] == scope(task)):
        return None
    return proof


def _eligible(task):
    return ('directorDecisionPending' not in task and task.get('stage') == 'commit'
            and not task.get('archivedAt') and not (task.get('manualCompletion') or {}).get('at')
            and not (task.get('git') or {}).get('committed') and (task.get('bugfix') or {}).get('status', 'idle') == 'idle'
            and not task.get('activeJob') and task.get('jobState') not in {'queued', 'running'})


def _authorization(c, task, expected):
    c.require_current_director_decision(task)
    grant = task.get(FIELD) or {}
    if not (grant.get('enabled') and grant.get('id') == expected and grant.get('scope') == scope(task)):
        raise c.WorkflowError('本轮缺少与当前批准方案和工作树匹配的提交授权。')
    proof = _proof(task)
    if not proof:
        raise c.WorkflowError('缺少与当前文件归属和独立审查一致的候选记录，请核对任务的提交清单。')
    if baseline_log_checks.conflicting_delivery_directive(task):
        raise c.WorkflowError('全库日志扫描仍失败，工作树方案中的通过要求与已批准范围不一致。请核对该条款后再交接提交。')
    current = commit_business_recheck.requirement_revision(c, task)
    if (grant.get('requirement') != current or proof.get('requirement') and proof['requirement'] != current
            or grant.get('checkout') != str(Path(task['worktree']['path']).resolve())):
        raise c.WorkflowError('需求正文或任务工作树已偏离授权时的依据。')
    return proof


def validate(c, task, grant_id, status, *, external=False):
    proof = _authorization(c, task, grant_id)
    if not proof['branch'] or status['branch'] != proof['branch'] or status['branch'] != task['worktree']['branch']:
        raise c.WorkflowError('当前分支与受审任务工作树不一致。')
    root = Path(task['worktree']['path']).resolve()
    files = proof['files']
    if external:
        # A controller-generated Plan may have been included by the external author.
        # It is recorded only if both its reviewed bytes and the commit contents match.
        remaining = c.worktree_change_snapshot(root)
        plan = (task.get('paths') or {}).get('planRelative')
        committed = dict(files)
        if plan in proof['changes'] and plan not in remaining:
            committed[plan] = proof['changes'][plan]
        if remaining != {p: value for p, value in proof['changes'].items() if p not in committed}:
            raise c.WorkflowError('外部提交后剩余文件与审查时的工作树不一致。')
        basis = {'head': proof['head'], 'changed_files': list(committed)}
        candidate = {'context': basis, 'scope': list(committed), 'scope_fingerprints': committed}
        if not reviewed_external_commit._matches_git(root, status['head'], candidate, None, retained=remaining):
            raise c.WorkflowError('当前 SHA 的父提交、文件或内容与独立审查候选不一致。')
    elif any(c.entry_has_staged_change(entry) and entry['path'] not in files for entry in status['entries']):
        raise c.WorkflowError('暂存区含有其他文件，请先核对现有暂存区。')
    elif any(c.entry_has_staged_change(entry) and entry['code'][1:] != ' ' for entry in status['entries']):
        raise c.WorkflowError('受审文件有不同的暂存内容，请先核对部分暂存的修改。')
    elif status['head'] != proof['head'] or c.worktree_change_snapshot(root) != proof['changes']:
        raise c.WorkflowError('当前改动已偏离独立审查时的候选，请核对新改动。')
    return sorted(files)


def advance(c, task, *, authorized=lambda: True):
    grant = task.get(FIELD) or {}
    if not _eligible(task) or not grant.get('enabled'):
        return None
    key = grant['id']
    try:
        if not authorized():
            return None
        prior = commit_operations.state(task)
        retry = None
        if prior.get('status') in {'interrupted', 'needs_attention'}:
            if (prior.get('status') == 'interrupted' and prior.get('authorization') == key
                    and prior.get('phase') in {'queued', 'validating'} and not prior.get('mayHaveCreatedCommit')
                    and not prior.get('createdCommitId')):
                # The durable phase proves no Git write was attempted. Continue once using the original grant.
                retry = prior['id']
            else:
                raise c.WorkflowError('上次提交中断，需要先核对已有提交操作的实际结果。')
        proof = _authorization(c, task, key)
        status = c.git_status(Path(task['worktree']['path']))
        if status['head'] == proof['head']:
            paths = validate(c, task, key, status)
            if not authorized():
                return None
            operation = commit_operations.start(c, task['id'], {'message': grant['message'], 'digest': status['digest'],
                'paths': paths, 'requestId': 'handoff-' + commit_operations._hash([key, proof['review'],
                    commit_operations.task_binding(task), status['digest'], retry])}, authorization=key)
            if operation['status'] in commit_operations.ACTIVE:
                return 'running', '正在按授权提交本轮受审文件。'
            return 'waiting', operation.get('error') or operation['summary']
        if not authorized():
            return None
        head = c.confirm_manual_commit(task['id'], status['digest'], authorization=key, expected_head=status['head'])
        return 'waiting', f'已核实并登记外部提交 {head[:12]}。'
    except (c.WorkflowError, OSError, ValueError, subprocess.SubprocessError) as exc:
        message = str(exc)[:1200] or '请核对提交状态。'
        with c.LOCK:
            live = c.TASKS.get(task['id']) or {}
            if (_eligible(live) and (live.get(FIELD) or {}).get('id') == key and live.get('commitHandoffNotice') != message):
                with c.mutate_task(task['id']) as current:
                    current['commitHandoffNotice'] = message
        return 'waiting', message


def poll(c):
    with c.LOCK:
        tasks = [copy.deepcopy(t) for t in c.TASKS.values() if not t.get('directorRequirementId')
                 and (t.get(FIELD) or {}).get('enabled') and _eligible(t)]
    for task in tasks:
        advance(c, task)
