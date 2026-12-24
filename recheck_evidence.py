"""Admit fresh check evidence from completed read-only command receipts.

Receipt matching proves that the declared command ran in this recheck, not
that a model's interpretation is correct. The ordinary required-check, Review
and manual gates remain responsible for judging the resulting delivery.
"""
from __future__ import annotations

import copy
import shlex

import task_rules


def verification_row_origin(run, row):
    recovery = (run or {}).get('reportRecovery') or {}
    child = recovery.get('run') or {}
    def normalized(value):
        result = copy.deepcopy(value)
        if result.get('status') == 'failed':
            result['supersedes'] = []
        return result
    value = normalized(row)
    if (recovery.get('status') == 'validated' and recovery.get('kind') == 'reportSupplement'
            and child.get('runId') and child.get('finishedAt') and child.get('toolCompletions')
            and child.get('sessionSlot') == 'reportSupplement'
            and any(normalized(item) == value for item in recovery.get('addedVerification') or [])
            and not any(normalized(item) == value for item in recovery.get('originalVerification') or [])):
        return child
    return run


def command_text(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        text = value.strip()
        tokens = shlex.split(text)
        if (len(tokens) == 3 and tokens[0].rsplit('/', 1)[-1] in {'sh', 'bash', 'zsh'}
                and tokens[1] in {'-c', '-lc'}):
            text = tokens[2].strip()
        return text or None
    except ValueError:
        return None


def _command_receipts(run):
    """Index one producer's complete commands, keeping every exit and retry."""
    receipts = {}
    for item in run.get('commandExecutions') or []:
        if isinstance(item, dict) and type(item.get('exitCode')) is int:
            command = command_text(item.get('command'))
            if command:
                receipts.setdefault(command, []).append(item)
    return receipts


def partition_updates(task, report, run):
    """Partition evidence row by row; an unusable positive cannot hide a failure.

    Unknown failures remain blocking observations. Only receipt-backed rows get
    new execution provenance; unverified failures are retained without it.
    Full source/task lifecycle guards belong to the calling controller.
    """
    partition = {'verified': [], 'unverified_failures': [], 'diagnostics': []}
    updates = report.get('verification') or []
    if not updates:
        return partition
    rules = task_rules.ReadSnapshot(task)
    valid_run = bool(isinstance(run, dict) and run.get('sessionSlot') == 'blockerRecheck'
                     and run.get('runId') and run.get('finishedAt') and run.get('toolCompletions'))
    commands = _command_receipts(run) if valid_run else {}
    supplementary = None
    failed_pairs = {(row.get('check_id'), row.get('scope')) for row in updates
                    if isinstance(row, dict) and row.get('status') == 'failed'
                    and isinstance(row.get('check_id'), str) and isinstance(row.get('scope'), str)}
    adopted_pairs = set()

    def diagnostic(index, row, disposition, code, reason):
        partition['diagnostics'].append({'index': index, 'check_id': row.get('check_id'),
            'scope': row.get('scope'), 'status': row.get('status'),
            'disposition': disposition, 'code': code, 'reason': reason})

    for index, original in enumerate(updates):
        row = copy.deepcopy(original)
        row_commands = commands
        recovery = (run or {}).get('reportRecovery') or {}
        if (recovery.get('status') == 'validated' and recovery.get('kind') == 'reportSupplement'
                and original in (recovery.get('addedVerification') or [])
                and original not in (recovery.get('originalVerification') or [])):
            if supplementary is None:
                child = recovery.get('run') or {}
                supplementary = (_command_receipts(child)
                                 if child.get('sessionSlot') == 'reportSupplement' and child.get('runId')
                                 and child.get('finishedAt') and child.get('toolCompletions') else {})
            row_commands = supplementary
        identity = row.get('check_id'), row.get('scope')
        valid_identity = all(isinstance(value, str) and value.strip() for value in identity)
        binding = rules.check_binding(*identity) if rules.digest and valid_identity else None
        command = command_text(row.get('command'))
        completed = row_commands.get(command, [])
        has_evidence = isinstance(row.get('evidence'), str) and bool(row['evidence'].strip())
        receipt = bool(valid_run and command and completed and has_evidence)

        if row.get('status') == 'failed':
            # Supersedes cannot migrate unrelated identities in a read-only
            # observation, but refusing that request must not discard a failure.
            migration = bool(row.get('supersedes'))
            row['supersedes'] = []
            if receipt and valid_identity:
                partition['verified'].append(row)
                diagnostic(index, original, 'adopted_failure', 'current_failure',
                           '保留本轮命令回执支持的失败；补充检查也不能因未列入必测契约而丢失。'
                           + (' 未采用 supersedes 身份迁移请求。' if migration else ''))
            else:
                partition['unverified_failures'].append(row)
                diagnostic(index, original, 'preserved_unverified_failure', 'failure_requires_verification',
                           '缺少完整本轮执行回执或原始证据，失败报告保留为待核查阻塞，未记为本轮已验证结果。'
                           + (' 未采用 supersedes 身份迁移请求。' if migration else ''))
            continue
        if valid_identity and identity in failed_pairs:
            diagnostic(index, original, 'rejected', 'conflicting_failure',
                       '同一精确检查身份在本报告中仍有 failed，不能用通过或跳过覆盖它。')
            continue
        if (not binding or binding.get('phase') != 'implementation'):
            diagnostic(index, original, 'rejected', 'outside_implementation_binding',
                       '该行不属于当前批准的实施检查；原文保留，不能据此通过检查或代替人工验收。')
            continue
        if row.get('supersedes'):
            diagnostic(index, original, 'rejected', 'identity_migration_not_adopted',
                       '只读复核不迁移其他历史检查身份；该行未覆盖原账本。')
            continue
        if row.get('status') == 'passed' and not receipt:
            diagnostic(index, original, 'rejected', 'missing_current_receipt',
                       '缺少本轮实际完成的精确命令或非空证据，不能刷新旧通过结论。')
            continue
        if row.get('status') == 'skipped' and not valid_run:
            diagnostic(index, original, 'rejected', 'missing_recheck_run',
                       '缺少本轮工具完成记录；未执行说明保留在原报告，未刷新账本。')
            continue
        if row.get('status') == 'passed' and any(item['exitCode'] != 0 for item in completed):
            diagnostic(index, original, 'rejected', 'nonzero_exit',
                       '本轮对应命令存在非零退出结果，不能登记为通过；原失败仍保留。')
            continue
        if row.get('status') not in {'passed', 'skipped'}:
            diagnostic(index, original, 'rejected', 'invalid_status', '检查状态无效，未覆盖原账本。')
            continue
        if identity in adopted_pairs:
            diagnostic(index, original, 'rejected', 'duplicate_identity',
                       '同一精确身份的重复行未再次覆盖账本；所有原文保留供核查。')
            continue
        adopted_pairs.add(identity)
        partition['verified'].append(row)
        diagnostic(index, original, 'adopted', 'current_implementation_result',
                   '采纳本轮实施检查记录；skipped 继续保留缺口，不视为通过。')
    return partition
