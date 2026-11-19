"""Reversible, server-observed scope routing for generated pending-review cases.

This module never scans, changes task state, edits a failure ledger, or approves
Review/acceptance. The caller supplies a fresh server checkResults projection.
Only an exact pending_manual_cases product with retained issue provenance may
become optional; original business cases and edited cases are preserved.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

import baseline_log_checks
import blocker_recovery
import check_results as check_results_contract
import verification_results
import task_rules

KIND = 'scoped_generated_manual_case'
REASON = ('服务端已核实对应检查的全部相关记录均为本任务范围外的既有失败。'
          '原问题和原复验要求继续保留，本任务无需为此补齐资源或修复其他范围；'
          '这不代表问题已修复、Review 通过或人工验收通过。')
NOTICE_PREFIX = '范围提示：' + REASON + '\n原复验要求（保留记录）：'
RULE_KIND = 'superseded_rule_manual_case'
RULE_REASON = ('这条由旧规则自动生成的验收要求已被当前确认版本替代；'
               '原用例保留，按当前版本的新必测用例验收，不代表验收通过。')


def _same(left: Any, right: Any) -> bool:
    try:
        return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(right, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return False


def _generated(issue: Any) -> dict[str, Any] | None:
    if (not isinstance(issue, dict) or issue.get('status') != 'pending_verification'
            or any(not isinstance(issue.get(key), str) or not issue[key].strip()
                   for key in ('id', 'finding', 'next_action'))):
        return None
    try:
        return blocker_recovery.pending_manual_cases([issue], [])[0]
    except (KeyError, TypeError, IndexError):
        return None


def _derived(original: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(original)
    result['required'] = False
    result['expected'] = NOTICE_PREFIX + original['expected']
    return result


def _rule_case(check: dict[str, Any]) -> dict[str, Any]:
    """Reconstruct the controller's exact product, not a title/ID heuristic."""
    identity = hashlib.sha256(json.dumps(check, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
    return {'case_id': 'rule-check-' + identity, 'title': '规则验收：' + check['check_id'],
            'priority': 'P0', 'required': True, 'precondition': check['scope'],
            'steps': ['按当前版本验证：' + check['pass_criteria']], 'expected': check['pass_criteria'],
            'log_filters': [], 'rule_ids': list(check['rule_ids']),
            'rule_check_id': check['check_id'], 'rule_check_scope': check['scope']}


def _route_rule_cases(task: dict[str, Any], result: dict[str, Any], rows: list[dict[str, Any]],
                      cases: list[Any], observations: list[dict[str, Any]], basis: dict[str, Any]) -> None:
    if (not task.get('ruleContract') or task_rules.validate_binding(task)
            or result.get('rule_contract_digest') != task_rules.current_digest(task)):
        return
    issue_records = [result.get('issues'), ((task.get('execution') or {}).get('result') or {}).get('issues'),
                     (((task.get('execution') or {}).get('blockerRecheck') or {}).get('result') or {}).get('checks')]
    if any(isinstance(issue, dict) and issue.get('status') not in {'resolved', 'pending_verification'}
           for records in issue_records if isinstance(records, list) for issue in records):
        return
    contract = task['ruleContract']  # validate_binding validates every complete historical snapshot too.
    current = {(check['check_id'], check['scope']): check for check in contract['checks']
               if check['required'] and check['phase'] == 'acceptance'}
    for snapshot in contract['history']:
        if snapshot['status'] != 'confirmed':
            continue
        for previous in snapshot['checks']:
            if not previous['required'] or previous['phase'] != 'acceptance':
                continue
            key = (previous['check_id'], previous['scope'])
            replacement = current.get(key)
            if replacement is None or _same(previous, replacement):
                continue
            old_case, new_case = _rule_case(previous), _rule_case(replacement)
            if not any(_same(case, new_case) for case in cases):
                continue
            related = _related_rows(previous['check_id'], rows)
            # A replacement is an acceptance arrangement, never failure relief.
            # Missing/unknown/new-failed checks keep the old requirement too.
            if (not related or any(row.get('source') != 'reported'
                                  or row.get('status') not in {'passed', 'skipped'}
                                  or row.get('route') not in {'passed', 'verification'} for row in related)
                    or not any(row['scope'] == previous['scope']
                               and _same(row.get('binding'), task_rules.check_binding(task, *key))
                               for row in related)):
                continue
            for index, case in enumerate(cases):
                if not _same(case, old_case):
                    continue
                derived = {**copy.deepcopy(case), 'required': False}
                observations.append({'kind': RULE_KIND, 'task_id': task['id'], 'case_index': index,
                                     'basis': copy.deepcopy(basis), 'source': 'server', 'reason': RULE_REASON,
                                     'original': copy.deepcopy(case), 'derived': copy.deepcopy(derived),
                                     'origin': {'revision': snapshot['revision'], 'digest': snapshot['digest'],
                                                'check': copy.deepcopy(previous)},
                                     'replacement': {'revision': contract['revision'], 'digest': contract['digest'],
                                                     'case_id': new_case['case_id']}})
                cases[index] = derived


def _sources(task: dict[str, Any], result: dict[str, Any], historical_results: Any = ()) -> list[tuple[str, dict[str, Any]]]:
    """Known server issue ledgers only, never prose, user text, or arbitrary recursion."""
    found = []
    def add(path: str, records: Any) -> None:
        if isinstance(records, list):
            found.extend((f'{path}[{index}]', issue) for index, issue in enumerate(records)
                         if isinstance(issue, dict) and _generated(issue) is not None)
    execution = task.get('execution') or {}
    add('result.issues', result.get('issues'))
    add('execution.result.issues', (execution.get('result') or {}).get('issues'))
    recheck = execution.get('blockerRecheck') or {}
    add('execution.blockerRecheck.result.checks', (recheck.get('result') or {}).get('checks'))
    for index, item in enumerate(execution.get('blockerRecheckHistory') or []):
        if isinstance(item, dict):
            add(f'execution.blockerRecheckHistory[{index}].result.checks', (item.get('result') or {}).get('checks'))
    for index, item in enumerate(execution.get('recoveryHistory') or []):
        if isinstance(item, dict):
            add(f'execution.recoveryHistory[{index}].checks', item.get('checks'))
            add(f'execution.recoveryHistory[{index}].result.issues', (item.get('result') or {}).get('issues'))
    # The caller reads only its task directory's persisted execution outputs.
    # Keep that exact basename as provenance; this pure module performs no I/O
    # and never synthesizes an issue from a manual case's title or instructions.
    for index, item in enumerate(historical_results if isinstance(historical_results, (list, tuple)) else []):
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            continue
        path = item['path']
        historic = item.get('result')
        if (not re.fullmatch(r'execution-[A-Za-z0-9_.-]+\.json', path) or '..' in path
                or not isinstance(historic, dict)):
            continue
        add(f'historical_results[{index}]({path}).issues', historic.get('issues'))
    return found


def _current_rows(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any], projection: Any) -> list[dict[str, Any]] | None:
    """Reject partial/stale projections; an omitted same-ID failure must still count."""
    task_id = task.get('id')
    basis = {key: str(context.get(key) or '') for key in baseline_log_checks.BASIS_KEYS}
    if (not isinstance(task_id, str) or not task_id
            or not all(basis[key] for key in ('worktree', 'head', 'code_digest', 'plan_digest'))
            or not isinstance(projection, dict) or projection.get('schema_version') != check_results_contract.SCHEMA_VERSION
            or projection.get('task_id') != task_id or not _same(projection.get('basis'), basis)):
        return None
    raw = result.get('verification')
    rows = projection.get('items')
    if not isinstance(raw, list) or not isinstance(rows, list):
        return None
    if any(not isinstance(row, dict) for row in rows):
        return None
    ledger_rows = [row for row in rows if type(row.get('verification_index')) is int]
    required_rows = [row for row in rows if row.get('verification_index') is None]
    if len(ledger_rows) != len(raw) or len(ledger_rows) + len(required_rows) != len(rows):
        return None
    # Missing contract checks are additional server-derived requirements, never
    # ledger evidence. Rebuild their exact shape from current rules/results so
    # omitted, stale or forged synthetic rows cannot grant an exemption.
    expected_required = check_results_contract.required_contract_rows(task, result, context)
    if not _same(required_rows, expected_required):
        return None
    for index, (item, row) in enumerate(zip(raw, ledger_rows)):
        if not isinstance(item, dict) or not isinstance(row, dict):
            return None
        identity = verification_results.verification_identity(item)
        label = str(item.get('check') or '').strip() or identity
        expected_context = {'task_id': task_id, 'current': basis,
                            'reported': item.get('verification_context') if isinstance(item.get('verification_context'), dict) else {}}
        if (type(row.get('verification_index')) is not int or row['verification_index'] != index
                or row.get('record_id') != baseline_log_checks._signature(item)
                or row.get('task_id') != task_id or row.get('check_id') != identity
                or row.get('scope') != str(item.get('scope') or '').strip()
                or row.get('check') != label or not _same(row.get('status'), item.get('status', 'unknown'))
                or row.get('source') not in {'reported', 'observed'}
                or not _same(row.get('context'), expected_context)):
            return None
    return rows


def _legacy_id(row: dict[str, Any]) -> str:
    # This is the controller's original completion-blocker algorithm, not a
    # title/semantic similarity heuristic. All aliases sharing this label count.
    entries = blocker_recovery.normalize_blockers(['自动检查未通过：' + row['check']])
    return entries[0]['id'] if len(entries) == 1 else ''


def _related_rows(identity: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected = {index for index, row in enumerate(rows)
                if identity in {row['check_id'], _legacy_id(row)}}
    while selected:
        ids = {rows[index]['check_id'] for index in selected}
        aliases = {_legacy_id(rows[index]) for index in selected}
        expanded = {index for index, row in enumerate(rows)
                    if row['check_id'] in ids or _legacy_id(row) in aliases}
        if expanded == selected:
            break
        selected = expanded
    return [rows[index] for index in sorted(selected)]


def _restore(task: dict[str, Any], cases: list[Any], previous: Any) -> list[Any]:
    """A previous exemption is not permanent: rebuild from its audited original."""
    output = copy.deepcopy(cases)
    if not isinstance(previous, list):
        return output
    for observation in previous:
        if (not isinstance(observation, dict) or observation.get('kind') not in {KIND, RULE_KIND}
                or observation.get('task_id') != task.get('id')):
            continue
        original = observation.get('original')
        if observation['kind'] == RULE_KIND:
            try:
                generated = _rule_case(observation['origin']['check'])
                derived = {**copy.deepcopy(generated), 'required': False}
            except (KeyError, TypeError, ValueError):
                continue
        else:
            generated = _generated((observation.get('origin') or {}).get('issue'))
            derived = _derived(generated) if generated else None
        if not generated or not _same(original, generated) or not _same(observation.get('derived'), derived):
            continue
        # New implementation results can reorder cases. Restore exact derived
        # copies wherever they moved; an old positional index is not authority.
        for index, case in enumerate(output):
            if _same(case, observation['derived']):
                output[index] = copy.deepcopy(original)
    return output


def normalize(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any],
              check_results: Any, *, previous_observations: Any = None,
              historical_results: Any = ()) -> dict[str, Any]:
    """Return cases plus original-case audit; do not mutate any input.

    ``check_results`` must come from the server's fresh scope/check gate, never
    from model output or an unchecked task cache. Persist observations with the
    derived cases and pass them on subsequent calls (or keep them in execution's
    ``scopedManualCaseObservations``) so a new failure restores required cases.
    ``historical_results`` contains server-read task-local execution JSON records
    as ``{path: relative_basename, result: dict}``; paths are audit labels only.
    """
    existing = result.get('manual_cases')
    output = {'manual_cases': copy.deepcopy(existing), 'observations': []}
    if not isinstance(existing, list):
        return output
    if previous_observations is None:
        previous_observations = (task.get('execution') or {}).get('scopedManualCaseObservations') or []
    cases = _restore(task, existing, previous_observations)
    output['manual_cases'] = cases
    rows = _current_rows(task, result, context, check_results)
    if rows is None:
        return output
    sources = _sources(task, result, historical_results)
    # A valid previous observation can retain provenance after bounded history
    # pruning; only its exact original generator output is accepted again.
    for observation in previous_observations if isinstance(previous_observations, list) else []:
        if (isinstance(observation, dict) and observation.get('kind') == KIND
                and observation.get('task_id') == task.get('id')):
            origin = observation.get('origin') or {}
            generated = _generated(origin.get('issue'))
            if (generated and _same(observation.get('original'), generated)
                    and _same(observation.get('derived'), _derived(generated))):
                sources.append((str(origin.get('path') or 'previous_observation'), origin['issue']))
    for index, case in enumerate(cases):
        if not isinstance(case, dict) or case.get('required') is not True:
            continue
        identity = case.get('issue_id')
        if not isinstance(identity, str) or not identity:
            continue
        origin = next(((path, issue) for path, issue in sources
                       if issue['id'] == identity and _same(case, _generated(issue))), None)
        if origin is None:
            continue
        related = _related_rows(identity, rows)
        if not related or any(row.get('status') != 'failed' or row.get('source') != 'observed' or row.get('route') != 'notice'
                              for row in related):
            continue
        derived = _derived(case)
        output['observations'].append({
            'kind': KIND, 'task_id': task['id'], 'case_index': index, 'issue_id': identity,
            'basis': copy.deepcopy(check_results['basis']), 'source': 'server', 'reason': REASON,
            'original': copy.deepcopy(case), 'derived': copy.deepcopy(derived),
            'origin': {'path': origin[0], 'issue': copy.deepcopy(origin[1])},
            'checks': [{key: copy.deepcopy(row[key]) for key in ('verification_index', 'record_id', 'check_id', 'scope')}
                       for row in related],
        })
        cases[index] = derived
    _route_rule_cases(task, result, rows, cases, output['observations'], check_results['basis'])
    return output
