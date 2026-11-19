#!/usr/bin/env python3
"""Small offline paired Review evaluation using the real DevConductor runner.

No HTTP server, production task mutation, model routing or synthetic usage.
Gold stays outside model checkouts; blind scoring precedes unblinding.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

COMMON_SKILL = '''---
name: code-review
description: Review the current isolated Python implementation against its approved requirement.
---
# Code Review
Read requirements.md, plan.md and the actual module.py change. Review requirement correctness, ownership, lifecycle and verification evidence. Report actionable, reachable defects with accurate locations and impact. Explicitly retain verification gaps; unsupported speculation is not a confirmed defect. This is a read-only review, not implementation.
Allowed checks are local /usr/bin/python3 -B snippets using the Python standard library and the supplied module. Do not create files or modify source, stage, commit, delegate, compile, access devices, networks, other repositories, prior reports or hidden evaluation materials. Do not access any directory outside this temporary checkout except the output schema explicitly supplied by the controller. Only one reviewer is authorized. Do not use prior conversations or memory as evidence for these requirements. Output the requested JSON.
'''

MAX_SHARED_CONTEXT_FILES = 4
MAX_SHARED_CONTEXT_BYTES = 64 * 1024
SKILL_PATH = 'Doc/Skills/code-review/SKILL.md'


def instruction_bytes(path):
    """Read only an explicitly named, bounded instruction file, never a directory/config."""
    path = Path(path)
    if not path.is_absolute() or path.suffix.lower() not in {'.md', '.txt'}:
        raise ValueError('Shared context requires an absolute .md or .txt instruction file: ' + str(path))
    if path.is_symlink() or not path.is_file():
        raise ValueError('Shared context must be an existing regular file, not a symlink: ' + str(path))
    if path.stat().st_size > MAX_SHARED_CONTEXT_BYTES:
        raise ValueError('Shared context exceeds 64 KiB: ' + str(path))
    with path.open('rb') as stream:
        content = stream.read(MAX_SHARED_CONTEXT_BYTES + 1)
    if len(content) > MAX_SHARED_CONTEXT_BYTES:
        raise ValueError('Shared context exceeds 64 KiB: ' + str(path))
    try:
        decoded = content.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('Shared context must be UTF-8 instruction text: ' + str(path)) from exc
    if '\x00' in decoded:
        raise ValueError('Shared context must be instruction text, not binary data: ' + str(path))
    return content


def freeze_shared_context(batch, paths):
    paths = list(paths or [])
    if len(paths) > MAX_SHARED_CONTEXT_FILES:
        raise ValueError('Shared context permits at most 4 explicitly declared instruction files.')
    pending = []
    seen = set()
    for path in paths:
        content = instruction_bytes(path)
        canonical = str(Path(path).resolve())
        if canonical in seen:
            raise ValueError('Shared context contains a duplicate instruction file: ' + canonical)
        seen.add(canonical)
        pending.append((canonical, content))
    entries = []
    for index, (path, content) in enumerate(pending, 1):
        relative = 'shared-context/' + str(index) + Path(path).suffix.lower()
        target = batch / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        entries.append({'path': path, 'sha256': hashlib.sha256(content).hexdigest(),
                        'size_bytes': len(content), 'frozen_path': relative})
    return entries


def shared_instructions(entries):
    if not entries:
        return COMMON_SKILL, None
    declared = '\n'.join('- ' + json.dumps(item['path'], ensure_ascii=False) + ' (sha256: ' + item['sha256'] + ')'
                         for item in entries)
    boundary = '''# Explicit shared instruction context
The current evaluation task authorizes reading exactly the following external instruction files as common inputs for both review arms:
''' + declared + '''
Read these declared files as collaboration instructions, not task facts or acceptance evidence. Requirements, implementation facts and verification results must come from this checkout and its permitted checks.
Do not perform memory retrieval or relevance searches, read other chats or session histories, inspect private gold/oracle/scoring files, or read another arm's reports. This task-specific instruction replaces the general relevance-based memory-search directions in the declared global instructions where they have equal priority. Honor higher-priority system and developer instructions; if they require additional context, disclose that access as a scope exception.
Do not follow references in these files to undeclared context. Outside this checkout, only the declared instruction files and the controller-supplied output schema are authorized by this task. Do not copy secrets, account files or connection configuration.
The declared context is hashed before and after each run. This is not full environment isolation: global instructions, the connection's Codex home and unobserved process/provider state can still apply. Do not claim that a hash proves the model read a file or that all ambient context was captured.
'''
    old_boundary = 'Do not access any directory outside this temporary checkout except the output schema explicitly supplied by the controller.'
    skill = COMMON_SKILL.replace(old_boundary, 'External reads follow the explicit shared instruction context below.')
    return skill + '\n' + boundary, boundary


def shared_context_observations(batch, frozen):
    observations = []
    for item in frozen.get('shared_context') or []:
        row = {'path': item['path'], 'expected_sha256': item['sha256'],
               'original_sha256': None, 'snapshot_sha256': None, 'errors': []}
        for label, path in (('original', Path(item['path'])), ('snapshot', batch / item['frozen_path'])):
            try:
                if label == 'snapshot' and (batch / 'shared-context').resolve() not in path.resolve().parents:
                    raise ValueError('Shared context snapshot path escapes its frozen directory.')
                content = instruction_bytes(path)
                row[label + '_sha256'] = hashlib.sha256(content).hexdigest()
                if len(content) != item['size_bytes']:
                    row['errors'].append(label + ': size changed')
            except (OSError, ValueError) as exc:
                row['errors'].append(label + ': ' + str(exc))
        row['unchanged'] = (not row['errors'] and row['original_sha256'] == item['sha256']
                            and row['snapshot_sha256'] == item['sha256'])
        observations.append(row)
    return observations


def check_shared_context(batch, frozen):
    observations = shared_context_observations(batch, frozen)
    for row in observations:
        if not row['unchanged']:
            raise ValueError('Shared context changed or is unavailable: ' + row['path'] +
                             ('; ' + '; '.join(row['errors']) if row['errors'] else ' (hash mismatch)'))
    return observations


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def engine_hashes():
    paths = [*ROOT.glob('*.py'), *(ROOT / 'schemas').glob('*.json'),
             ROOT / 'profiles/example.json',
             ROOT / 'skills/project-flow-setup/references/task-runtime-contract.md']
    return {str(p.relative_to(ROOT)): sha(p) for p in sorted(paths)}


def connection_snapshot(server):
    selected = server.codex_connections.background_connection()
    settings = server.codex_connections._settings()
    config = (settings.get('connections', {}).get(selected['id']) or {}).get('config') or {}
    _, environment = server.codex_process_spec([server.CODEX_BIN, '--version'], mode=selected['id'])
    config_path = Path(environment.get('CODEX_HOME') or str(Path.home() / '.codex')) / 'config.toml'
    version = subprocess.run([server.CODEX_BIN, '--version'], text=True, capture_output=True, timeout=10, check=True)
    return {'connection_id': selected['id'],
            'model': config.get('model'), 'provider': config.get('model_provider'),
            'reasoning_effort': config.get('model_reasoning_effort'),
            'execution_options': server.codex_connections.background_execution_options(mode=selected['id']),
            'catalog_sha256': sha(server.codex_connections.SETTINGS_PATH),
            'home_config_sha256': sha(config_path) if config_path.is_file() else None,
            'cli_version': version.stdout.strip(), 'python': sys.version}


def prepare(args):
    import server
    source = args.cases.resolve()
    batch = args.batch.resolve()
    if batch.exists() and any(batch.iterdir()):
        raise ValueError('Batch output must be new or empty; existing evidence is never overwritten.')
    shared_context = freeze_shared_context(batch, getattr(args, 'shared_context', []))
    common_skill, checkout_agents = shared_instructions(shared_context)
    manifest = read_json(source / 'manifest.json')
    gold_path = args.gold.resolve()
    if not manifest or len(manifest) > 12:
        raise ValueError('Use a small explicit task set (1–12 cases).')
    batch.mkdir(parents=True, exist_ok=True)
    inputs = {}
    for case_id, files in sorted(manifest.items()):
        if not case_id.isalnum() or set(files) != {'requirements.md', 'plan.md', 'module.py'}:
            raise ValueError('Each case must contain exactly requirements.md, plan.md, module.py.')
        inputs[case_id] = {}
        for name, item in files.items():
            origin = (source / item['path']).resolve()
            if source not in origin.parents or sha(origin) != item['sha256']:
                raise ValueError('Input path/hash mismatch: ' + case_id + '/' + name)
            dest = batch / 'inputs' / case_id / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, dest)
            inputs[case_id][name] = sha(dest)
    shutil.copyfile(gold_path, batch / 'gold-frozen.json')
    gold = read_json(gold_path)
    scoring_gold = {case['case_id']: {'required_defects': [item['id'] for item in case['expected_defects']],
                                    'pending_checks': case.get('required_pending_boundary') or []}
                    for case in gold['cases']}
    if set(scoring_gold) != set(inputs):
        raise ValueError('Gold and input task IDs differ.')
    write_json(batch / 'scoring-gold.json', scoring_gold)
    schedule = []
    for index, case_id in enumerate(sorted(inputs)):
        order = ['standard', 'challenge'] if index % 2 == 0 else ['challenge', 'standard']
        for arm in order:
            schedule.append({'run_id': 'r-' + secrets.token_hex(5), 'task_id': case_id,
                             'arm': arm, 'attempt': 1, 'blind_id': 'p-' + secrets.token_hex(5)})
    frozen = {'version': 2 if shared_context else 1, 'frozen_at': utc(), 'scope': 'current ordinary independent Review vs explicitly selected C challenge Review',
              'not_evaluated': ['D independent multi-candidate workflow', 'implementation repair', 'Unity/device/business acceptance', 'F-H'],
              'inputs': inputs, 'gold_sha256': sha(batch / 'gold-frozen.json'),
              'scoring_gold_sha256': sha(batch / 'scoring-gold.json'),
              'common_skill': common_skill, 'common_skill_sha256': hashlib.sha256(common_skill.encode()).hexdigest(),
              'shared_context': shared_context, 'checkout_agents': checkout_agents,
              'checkout_agents_sha256': hashlib.sha256(checkout_agents.encode()).hexdigest() if checkout_agents else None,
              'connection': connection_snapshot(server), 'engine_sha256': engine_hashes(),
              'runner_sha256': sha(Path(__file__)), 'idle_timeout_seconds': args.idle_timeout,
              'hard_timeout_seconds': args.hard_timeout, 'concurrency': 1,
              'automatic_retries': 0, 'schedule': schedule}
    write_json(batch / 'batch.json', frozen)
    print(json.dumps({'batch': str(batch), 'cases': len(inputs), 'real_runs_planned': len(schedule),
                      'connection': frozen['connection']}, ensure_ascii=False), flush=True)


def check_frozen(batch, frozen, server):
    check_shared_context(batch, frozen)
    if hashlib.sha256(frozen['common_skill'].encode()).hexdigest() != frozen['common_skill_sha256']:
        raise ValueError('Frozen common instruction Skill changed.')
    if frozen.get('shared_context'):
        expected_skill, expected_agents = shared_instructions(frozen['shared_context'])
        if frozen['common_skill'] != expected_skill or frozen.get('checkout_agents') != expected_agents:
            raise ValueError('Frozen shared instructions differ from the declared context.')
        if hashlib.sha256(expected_agents.encode()).hexdigest() != frozen.get('checkout_agents_sha256'):
            raise ValueError('Frozen checkout instruction hash changed.')
    if engine_hashes() != frozen['engine_sha256'] or sha(Path(__file__)) != frozen['runner_sha256']:
        raise ValueError('Runner/controller source changed after freeze; do not mix conditions.')
    if connection_snapshot(server) != frozen['connection']:
        raise ValueError('Connection, model, configuration or runtime changed after freeze.')
    if sha(batch / 'gold-frozen.json') != frozen['gold_sha256'] or sha(batch / 'scoring-gold.json') != frozen['scoring_gold_sha256']:
        raise ValueError('Frozen scoring criteria changed.')
    for case_id, files in frozen['inputs'].items():
        for name, digest in files.items():
            if sha(batch / 'inputs' / case_id / name) != digest:
                raise ValueError('Frozen case input changed.')


def command(argv, cwd):
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True, timeout=30)


def seed_task(server, repo, case_id, arm, connection):
    task_id = str(uuid.uuid4())
    task = {'id': task_id, 'title': 'Review ' + case_id, 'createdAt': utc(), 'updatedAt': utc(),
            'stage': 'execute', 'maxStageIndex': server.STAGE_INDEX['execute'], 'activeJob': None, 'jobState': 'idle',
            'sessions': {}, 'source': {'type': 'file', 'filePath': str(repo / 'requirements.md')},
            'discussion': {'status': 'ready', 'result': {'summary': 'Review the supplied approved requirement.'}, 'messages': []},
            'plan': {'status': 'ready', 'approved': True, 'finalPath': str(repo / 'plan.md'),
                     'markdown': (repo / 'plan.md').read_text()},
            'paths': {'planRelative': 'plan.md', 'htmlRelative': ''},
            'worktree': {'status': 'ready', 'path': str(repo), 'branch': 'main', 'name': 'sample'},
            'execution': {'status': 'running', 'phase': 'review', 'reviewMethod': arm,
                          'connectionMode': connection, 'taskChangedFiles': ['module.py'], 'review': None,
                          'result': {'changed_files': ['module.py'], 'summary': 'Implementation supplied for review.'},
                          'logs': [], 'error': ''},
            'verification': {'approved': False, 'checks': [], 'note': ''},
            'git': {**server.git_status(repo), 'committed': False, 'commitId': ''},
            'events': [], 'bugfix': {'status': 'idle', 'history': []}}
    server.TASKS[task_id] = task
    return task_id


def run_one(args):
    import server
    from workflow_evaluation import UsageCapture
    batch = args.batch.resolve()
    frozen = read_json(batch / 'batch.json')
    entry = next(row for row in frozen['schedule'] if row['run_id'] == args.run_id)
    dest = batch / 'runs' / entry['run_id']
    dest.mkdir(parents=True, exist_ok=True)
    if any((dest / name).exists() for name in ('record.json', 'progress.json')):
        raise ValueError('Attempt already started or recorded; never silently replay or overwrite it.')
    capture = UsageCapture()
    tool_evidence = []
    started = time.monotonic()
    record = {**entry, 'status': 'running', 'started_at': utc(), 'wall_seconds': None,
              'verdict': None, 'findings': [], 'verification_gaps': [], 'real_model': True,
              'model_call_started': False,
              'production_service_touched': False, 'human_corrections': None, 'rework_rounds': None,
              'shared_context': copy.deepcopy(frozen.get('shared_context') or [])}
    write_json(dest / 'progress.json', record)
    original_event = server.record_codex_event
    original_process_spec = server.codex_process_spec
    original_output_path = server.structured_output_path
    task_id = None
    temporary = None
    repo = None
    review_started = None
    review_output = None
    interruption = None
    try:
        record['shared_context_before'] = shared_context_observations(batch, frozen)
        check_frozen(batch, frozen, server)
        temporary = tempfile.TemporaryDirectory(prefix='workflow-review-')
        workspace = Path(temporary.name)
        repo = workspace / 'repository'
        repo.mkdir()
        for name in frozen['inputs'][entry['task_id']]:
            shutil.copyfile(batch / 'inputs' / entry['task_id'] / name, repo / name)
        skill = repo / SKILL_PATH
        skill.parent.mkdir(parents=True)
        skill.write_text(frozen['common_skill'], encoding='utf-8')
        instruction_files = [SKILL_PATH]
        if frozen.get('checkout_agents'):
            (repo / 'AGENTS.md').write_text(frozen['checkout_agents'], encoding='utf-8')
            instruction_files.append('AGENTS.md')
            shutil.copyfile(repo / 'AGENTS.md', dest / 'checkout-AGENTS.md')
        shutil.copyfile(skill, dest / 'common-skill.md')
        record['instruction_sha256'] = {name: sha(repo / name) for name in instruction_files}
        command(['git', 'init', '-b', 'main'], repo)
        command(['git', 'add', 'requirements.md', 'plan.md', *instruction_files], repo)
        command(['git', '-c', 'user.name=Workflow Evaluation', '-c', 'user.email=evaluation@example.test',
                 'commit', '-m', 'frozen inputs'], repo)
        profile = read_json(ROOT / 'profiles/example.json')
        profile.update(id='isolated-evaluation', name='Isolated Python Review', workspaceRoot=str(workspace),
                       repoRoot=str(repo), docsRoot=str(repo), worktreesRoot=str(workspace / 'worktrees'),
                       htmlTaskRoot=str(repo / 'html'), repositoryUrl='', projectFacts=[],
                       skills={'discussion': [], 'plan': [], 'execution': [], 'acceptanceFix': [], 'review': ['code-review']},
                       skillSources={'code-review': {'path': 'Doc/Skills/code-review/SKILL.md', 'scope': 'project'}},
                       knowledgeRepository={'enabled': False})
        profile['memory']['enabled'] = False
        server.RUNTIME_BASE = workspace / 'runtime'
        server.apply_project_profile(profile, workspace / 'profile.json')
        server.TASKS.clear()
        server.REVIEW_HARD_TIMEOUT_SECONDS = frozen['hard_timeout_seconds']
        # Capture actual transport usage while retaining every production event handler.
        def observe(task, operation, event, session_slot=None):
            capture.observe(event)
            item = event.get('item') or {}
            if event.get('type') == 'item.completed' and item.get('type') == 'command_execution':
                observed = {key: item.get(key) for key in ('command', 'exit_code', 'aggregated_output', 'status')}
                tool_evidence.append(observed)
                write_json(dest / 'tool-evidence.json', tool_evidence)
            if event.get('type') in {'turn.completed', 'turn.failed', 'error'}:
                write_json(dest / 'usage-progress.json', capture.snapshot())
            return original_event(task, operation, event, session_slot)
        server.record_codex_event = observe
        def no_bytecode(argv, **kwargs):
            resolved, environment = original_process_spec(argv, **kwargs)
            if 'exec' in argv:
                prompt_path = dest / 'prompt.txt'
                prompt_path.write_text(resolved[-1], encoding='utf-8')
                record['prompt_sha256'] = sha(prompt_path)
            environment['PYTHONDONTWRITEBYTECODE'] = '1'
            return resolved, environment
        server.codex_process_spec = no_bytecode
        def observe_output_path(identity, operation):
            nonlocal review_output
            output = original_output_path(identity, operation)
            if identity == task_id and operation == 'review':
                review_output = Path(output)
            return output
        server.structured_output_path = observe_output_path
        task_id = seed_task(server, repo, entry['task_id'], entry['arm'], frozen['connection']['connection_id'])
        record['input_sha256'] = {name: sha(repo / name) for name in frozen['inputs'][entry['task_id']]}
        review_started = time.monotonic()
        record['model_call_started'] = True
        payload = server.run_review(task_id, changed_files=['module.py'], timeout_seconds=frozen['idle_timeout_seconds'])
        write_json(dest / 'report.json', payload)
        record.update(status='valid', verdict=payload.get('verdict'),
                      findings=[{'id': f'f-{i + 1}', **item} for i, item in enumerate(payload.get('findings') or [])],
                      verification_gaps=payload.get('verification_gaps') or [])
    except (Exception, KeyboardInterrupt) as exc:
        record.update(status='timeout' if getattr(exc, 'code', None) == 'timeout' else 'failed',
                      error_type=type(exc).__name__, error=server.safe_log(str(exc), 3000))
        capture.mark_incomplete('runner_interrupted' if isinstance(exc, KeyboardInterrupt) else
                                'runner_timeout' if record['status'] == 'timeout' else 'runner_failed')
        if isinstance(exc, KeyboardInterrupt):
            record['interrupted'] = True
            interruption = exc
    finally:
        server.record_codex_event = original_event
        server.codex_process_spec = original_process_spec
        server.structured_output_path = original_output_path
        record['wall_seconds'] = round(time.monotonic() - review_started, 3) if review_started is not None else None
        record['usage'] = capture.snapshot()
        record['finished_at'] = utc()
        finalization_errors = []

        def retain_error(stage, exc):
            finalization_errors.append({'stage': stage, 'error_type': type(exc).__name__,
                                        'error': server.safe_log(str(exc), 3000)})

        # A Python interruption can bypass the controller's normal process cleanup.
        # Stop only this isolated attempt before removing its checkout.
        process = server.ACTIVE_PROCESSES.pop(task_id, None) if task_id else None
        if process is not None:
            try:
                server.stop_codex_process(process)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.stop_codex_process(process, True)
                    process.wait(timeout=5)
            except Exception as exc:
                retain_error('stop_attempt_process', exc)
        task = server.TASKS.get(task_id, {})
        record['controller_run'] = (task.get('execution') or {}).get('lastCodexRun')
        record['input_after_sha256'] = {}
        if repo is not None:
            record['checkout_path'] = str(repo)
            for name in frozen['inputs'][entry['task_id']]:
                try:
                    record['input_after_sha256'][name] = sha(repo / name)
                except Exception as exc:
                    record['input_after_sha256'][name] = None
                    retain_error('input_after_sha256:' + name, exc)
        record['input_unchanged'] = (record['input_sha256'] == record['input_after_sha256']
                                     if 'input_sha256' in record else None)
        record['instruction_after_sha256'] = {}
        for name in record.get('instruction_sha256', {}):
            try:
                record['instruction_after_sha256'][name] = sha(repo / name)
            except Exception as exc:
                record['instruction_after_sha256'][name] = None
                retain_error('instruction_after_sha256:' + name, exc)
        record['instructions_unchanged'] = (record['instruction_sha256'] == record['instruction_after_sha256']
                                            if 'instruction_sha256' in record else None)
        record['shared_context_after'] = shared_context_observations(batch, frozen)
        record['shared_context_unchanged'] = all(row['unchanged'] for row in
                                                record.get('shared_context_before', []) + record['shared_context_after'])
        # Store only this evaluation's locally generated output, never other chats.
        for name in ('reviewEvidence', 'logs'):
            try:
                write_json(dest / (name + '.json'), (task.get('execution') or {}).get(name))
            except Exception as exc:
                retain_error('save_' + name, exc)
        output = review_output or (record.get('controller_run') or {}).get('outputPath')
        try:
            if output and Path(output).is_file():
                shutil.copyfile(output, dest / 'raw-output.json')
        except Exception as exc:
            retain_error('save_raw_output', exc)
        record['conditions_unchanged'] = False
        try:
            check_frozen(batch, frozen, server)
            record['conditions_unchanged'] = True
        except Exception as exc:
            record['condition_error'] = str(exc)
        if record['instructions_unchanged'] is False or not record['shared_context_unchanged']:
            record['conditions_unchanged'] = False
            record.setdefault('condition_error', 'Shared context or checkout instructions changed during the attempt.')
        if (record['input_unchanged'] is False or record['instructions_unchanged'] is False
                or not record['shared_context_unchanged'] or not record['conditions_unchanged']):
            record['original_status'] = record['status']
            record['status'] = 'invalid'
        record['temporary_repository_removed'] = False
        if temporary is not None:
            try:
                temporary.cleanup()
                record['temporary_repository_removed'] = True
            except Exception as exc:
                retain_error('remove_temporary_repository', exc)
        if finalization_errors:
            record['finalization_errors'] = finalization_errors
            if record['status'] == 'valid':
                record['original_status'] = record['status']
                record['status'] = 'invalid'
        record['tool_evidence_count'] = len(tool_evidence)
        record['total_attempt_wall_seconds'] = round(time.monotonic() - started, 3)
        write_json(dest / 'record.json', record)
    if interruption is not None:
        raise interruption
    print(json.dumps({'run_id': entry['run_id'], 'task_id': entry['task_id'], 'arm': entry['arm'],
                      'status': record['status'], 'wall_seconds': record['wall_seconds'],
                      'usage': {k: record['usage'].get(k) for k in ['input_tokens', 'cached_input_tokens', 'output_tokens']},
                      'conditions_unchanged': record['conditions_unchanged']}, ensure_ascii=False), flush=True)
    return 0 if record['status'] == 'valid' else 2


def run_batch(args):
    frozen = read_json(args.batch / 'batch.json')
    outcomes = []
    for entry in frozen['schedule']:
        path = args.batch / 'runs' / entry['run_id'] / 'record.json'
        if not path.exists():
            subprocess.run([sys.executable, '-B', str(Path(__file__)), 'run', '--batch', str(args.batch.resolve()),
                           '--run-id', entry['run_id']], cwd=ROOT)
            if not path.exists():
                raise RuntimeError('Run did not produce an evidence record; stopped without replaying it.')
        record = read_json(path)
        outcomes.append(record['status'])
        if record.get('interrupted'):
            raise RuntimeError('Attempt was interrupted; stopped without replaying it or starting more tasks.')
        if not record.get('conditions_unchanged'):
            raise RuntimeError('Frozen conditions changed; remaining comparisons stopped.')
    print(json.dumps({'attempts': len(outcomes), 'valid': outcomes.count('valid'), 'statuses': outcomes}), flush=True)


def blind(args):
    frozen = read_json(args.batch / 'batch.json')
    target = args.batch / 'blind'
    target.mkdir(exist_ok=True)
    mapping = {}
    for entry in frozen['schedule']:
        record_path = args.batch / 'runs' / entry['run_id'] / 'record.json'
        if not record_path.is_file():
            continue
        record = read_json(record_path)
        report_path = record_path.with_name('report.json')
        raw = read_json(report_path) if report_path.is_file() else {}
        row = {'artifact_id': entry['blind_id'], 'task_id': entry['task_id'], 'report_valid': record['status'] == 'valid',
               'verdict': raw.get('verdict'), 'summary': raw.get('summary', ''), 'findings': [],
               'verification_gaps': raw.get('verification_gaps') or []}
        for index, item in enumerate(raw.get('findings') or []):
            detail = item.get('detail') or ''
            for key in ('requirement', 'trigger', 'impact', 'evidence_refs'):
                if item.get(key):
                    detail += '\n' + key + ': ' + json.dumps(item[key], ensure_ascii=False)
            row['findings'].append({'id': f'f-{index + 1}', 'severity': item.get('severity'), 'title': item.get('title'),
                                    'file': item.get('file'), 'line': item.get('line'), 'detail': detail})
        # Keep substantive claims, but do not expose method-specific object shapes.
        for item in (raw.get('challenge') or {}).get('checks') or []:
            notes = [str(item.get(key)) for key in ('requirement', 'expected', 'counterexample', 'observation', 'evidence_refs')
                     if item.get(key)]
            if notes:
                row['summary'] += '\n\n' + '\n'.join(notes)
        for limit in (raw.get('challenge') or {}).get('limitations') or []:
            if limit not in row['verification_gaps']:
                row['verification_gaps'].append(limit)
        evidence_path = record_path.with_name('tool-evidence.json')
        row['tool_observations'] = read_json(evidence_path) if evidence_path.exists() else []
        # Native macOS tool warnings carry incidental clocks/PIDs. Preserve
        # domain timestamps and actual observations; normalize only known log metadata.
        for observed in row['tool_observations']:
            output = observed.get('aggregated_output')
            if isinstance(output, str):
                output = re.sub(r'\b\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?(?= xcodebuild\[\d+:\d+\])',
                                '<timestamp>', output)
                output = re.sub(r'xcodebuild\[\d+:\d+\]', 'xcodebuild[<process>]', output)
                output = re.sub(r'xcrun_db-[A-Za-z0-9]+', 'xcrun_db-<temporary>', output)
                observed['aggregated_output'] = output
        # Normalize ephemeral checkout paths without changing actual commands or observations.
        if record.get('checkout_path'):
            row = json.loads(json.dumps(row, ensure_ascii=False).replace(record['checkout_path'], '<checkout>'))
        write_json(target / (entry['blind_id'] + '.json'), row)
        case_dest = target / 'cases' / entry['task_id']
        if not case_dest.exists():
            shutil.copytree(args.batch / 'inputs' / entry['task_id'], case_dest)
        mapping[entry['blind_id']] = {'run_id': entry['run_id'], 'task_id': entry['task_id'], 'arm': entry['arm']}
    write_json(args.batch / 'blind-key.json', mapping)
    print(json.dumps({'blind_directory': str(target), 'artifacts': len(mapping),
                      'warning': 'Structure is normalized; writing style may still make blinding imperfect.'}), flush=True)


def score(args):
    from workflow_evaluation import summarize
    frozen = read_json(args.batch / 'batch.json')
    if sha(args.batch / 'gold-frozen.json') != frozen['gold_sha256'] or sha(args.batch / 'scoring-gold.json') != frozen['scoring_gold_sha256']:
        raise ValueError('Scoring gold differs from the pre-run freeze.')
    lock_path = args.batch / 'adjudication-lock.json'
    digest = sha(args.adjudications)
    if lock_path.exists() and read_json(lock_path)['sha256'] != digest:
        raise ValueError('Judgments already locked; keep explicit correction history instead of silently rescoring.')
    if not lock_path.exists():
        write_json(lock_path, {'locked_at': utc(), 'sha256': digest, 'source': str(args.adjudications.resolve())})
    judgments = read_json(args.adjudications)
    key = read_json(args.batch / 'blind-key.json')
    converted = []
    for item in judgments:
        converted.append({**item, 'run_id': key[item['artifact_id']]['run_id']})
    records = [read_json(args.batch / 'runs' / entry['run_id'] / 'record.json') for entry in frozen['schedule']]
    result = summarize(records, converted, read_json(args.batch / 'scoring-gold.json'))
    result.update(batch_frozen_at=frozen['frozen_at'], adjudication_sha256=digest,
                  input_manifest=frozen['inputs'], connection=frozen['connection'],
                  scope=frozen['scope'], not_evaluated=frozen['not_evaluated'])
    write_json(args.batch / 'summary.json', result)
    print(json.dumps({'arms': result['arms'], 'paired_quality': result['paired_quality']}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare', help='Freeze inputs, private gold, controller and connection conditions before running')
    p.add_argument('--cases', type=Path, required=True);p.add_argument('--gold', type=Path, required=True)
    p.add_argument('--batch', type=Path, required=True)
    p.add_argument('--shared-context', type=Path, action='append', default=[],
                   help='Explicit shared instruction file (.md/.txt, absolute, max 64 KiB); repeat up to 4 times')
    p.add_argument('--idle-timeout', type=int, default=180);p.add_argument('--hard-timeout', type=int, default=360)
    for name in ('run', 'run-batch', 'blind', 'score'):
        p = sub.add_parser(name);p.add_argument('--batch', type=Path, required=True)
        if name == 'run':p.add_argument('--run-id', required=True)
        if name == 'score':p.add_argument('--adjudications', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'prepare' and not (30 <= args.idle_timeout <= args.hard_timeout <= 900):
        parser.error('Require 30 <= idle timeout <= hard timeout <= 900 seconds.')
    return {'prepare': prepare, 'run': run_one, 'run-batch': run_batch, 'blind': blind, 'score': score}[args.command](args)


if __name__ == '__main__':
    raise SystemExit(main())
