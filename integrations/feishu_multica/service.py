"""Persistent orchestration, using Multica CLI exclusively."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from .clients import CommandError
from .contracts import validate_conflict, validate_prd, result_summary
from .events import command_from_event
from .prompts import conflict_prompt, prd_prompt


def result_receipt(messages, review_id, stage, final_output=None):
    # CLI streams assistant text in chunks. Never parse tool outputs or reasoning.
    segments, chunk = [], []
    for message in messages:
        if message.get('type') == 'text':
            chunk.append(str(message.get('content', '')))
        elif chunk:
            segments.append(''.join(chunk))
            chunk = []
    if chunk:
        segments.append(''.join(chunk))
    if isinstance(final_output, str):
        segments.append(final_output)
    content = '\n'.join(segments)
    receipts = []
    for line in content.splitlines():
        if not line.startswith('BRIDGE_RESULT_V1 '):
            continue
        try:
            item = json.loads(line[len('BRIDGE_RESULT_V1 '):])
            if item.get('review_id') != review_id or item.get('stage') != stage:
                continue
            uuid.UUID(item['attachment_id'])
            if item.get('filename') != f'bridge-{stage}-result.json':
                continue
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        receipts.append(item)
    unique = {r['attachment_id']: r for r in receipts}
    if len(unique) != 1:
        raise ValueError('任务未提供唯一、有效的审核结果附件回执；不按口头完成声明继续。')
    return next(iter(unique.values()))


class Bridge:
    def __init__(self, config, store, clients):
        self.config = config
        self.store = store
        self.clients = clients
        self.fatal_error = None

    def _notice(self, job, suffix, body, message_id=None):
        key = hashlib.sha256(f"{job['review_id']}:{suffix}".encode()).hexdigest()[:40]
        self.store.notify(key, message_id or job['message_id'], body)

    def receive(self, event):
        command = command_from_event(event, self.config)
        if command is None:
            return
        kind, version = command
        if kind == 'review':
            job, disposition = self.store.accept(event, version)
            if disposition == 'created':
                self._notice(job, 'accepted', f'已接收 {version} 版本 PRD 审核。先检查需求之间及与现有代码的冲突，再审核全部 PRD 并汇总评论。\n批次：{job["review_id"]}')
            elif disposition == 'active_duplicate':
                self._notice(job, 'duplicate:' + event['message_id'],
                             f'{version} 已有审核批次：{job["review_id"]}，状态：{self.state_name(job["state"])}。未重复下发。',
                             event['message_id'])
            return
        key = hashlib.sha256(('command:' + event['message_id']).encode()).hexdigest()[:40]
        if kind == 'status':
            jobs = [j for j in self.store.all() if j['sender_id'] == event['sender_id'] and j['chat_id'] == event['chat_id']][-5:]
            body = '\n'.join(f'{j["version"]}：{self.state_name(j["state"])}\n{j["review_id"]}' for j in jobs) or '这个会话还没有审核任务。'
        else:
            body = '发送「审核 2.4.0 版本 PRD」开始审核（版本号按实际填写）。发送「进度」查看状态。每批先审核冲突，再完整审核 PRD，汇总问题后自动评论。'
        self.store.notify(key, event['message_id'], body)

    @staticmethod
    def state_name(state):
        return {'queued': '等待开始', 'conflict_submitting': '正在下发冲突审核',
                'conflict_running': '冲突审核中', 'prd_submitting': '正在下发逐篇审核',
                'prd_running': '逐篇审核与汇总评论中', 'complete': '审核已结束',
                'halted': '已暂停，等待处理', 'uncertain': '提交结果不确定，等待核对',
                'retired': '人工结束，未完成验收'}.get(state, state)

    def _folder(self, job):
        path = self.store.root / 'jobs' / job['review_id']
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    def _submit(self, job, stage):
        if stage == 'conflict':
            from .snapshot import read_snapshot
            snapshot = read_snapshot(self.config, job['version'], self._folder(job) / 'source', self.clients._execute)
            attachment = self._folder(job) / 'bridge-source-snapshot.json'
            attachment.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
            if not snapshot['requirements']:
                key = hashlib.sha256(f"{job['review_id']}:empty-source".encode()).hexdigest()[:40]
                self.store.finish_empty_source(job['review_id'], attachment, key, job['message_id'],
                    f'{job["version"]} 在指定视图及版本条件下没有匹配需求；没有创建审核任务或发布评论。\n'
                    f'已保存来源快照，查询revision：{snapshot["rev"]}。如需扩展范围，请先更新来源表或明确新的来源。\n批次：{job["review_id"]}')
                return
            body = conflict_prompt(job['review_id'], job['version'], self.config)
        else:
            attachment = self._folder(job) / 'bridge-conflict-result.json'
            body = prd_prompt(job['review_id'], job['version'], self.config, attachment.name)
        self.store.update(job['review_id'], state=f'{stage}_submitting', error=None)
        # Durable intent is saved before creation. Any error leaves an uncertain write.
        try:
            issue = self.clients.create_issue(
                self.config[f'agent_{stage}_id'],
                f'Pawdoku {job["version"]} {"冲突审核" if stage == "conflict" else "逐篇 PRD 审核及评论"} [{job["review_id"]}]',
                body, attachment=attachment,
            )
            issue_id = str(issue['id'])
            uuid.UUID(issue_id)
        except Exception:
            self.store.update(job['review_id'], state='uncertain', resume_state=f'{stage}_submitting',
                              error='任务提交未取得确定回执。请核对 Multica，绑定已创建工单；禁止自动重发。')
            raise
        self.store.update(job['review_id'], state=f'{stage}_running', **{f'{stage}_issue': issue_id})
        self._notice(job, stage + ':submitted',
                     f'{job["version"]}：{"冲突审核" if stage == "conflict" else "逐篇审核及汇总评论"}已开始。\nMultica 任务：{issue.get("identifier", issue_id)}')

    def _poll(self, job, stage):
        runs = self.clients.issue_runs(job[f'{stage}_issue'])
        bound = job.get(f'{stage}_run')
        if bound:
            run = next((r for r in runs if r.get('id') == bound), None)
            if not run:
                raise ValueError('此前绑定的审核运行已不可查询，等待人工核对。')
        else:
            candidates = [r for r in runs if r.get('agent_id') == self.config[f'agent_{stage}_id']
                          and r.get('kind') == 'direct']
            if not candidates:
                if time.time() - job['updated'] > self.config.get('result_wait_seconds', 300):
                    raise ValueError('工单已创建，但未出现对应审核运行。')
                return
            if len(candidates) != 1:
                raise ValueError('工单出现多个候选运行，须人工确认，不能自动选最新结果。')
            run = candidates[0]
            self.store.update(job['review_id'], **{f'{stage}_run': run['id']})
        status = run.get('status')
        if status in {'queued', 'pending', 'running', 'dispatching', 'retrying'}:
            return
        if status != 'completed':
            raise ValueError(f'审核运行状态为 {status}，未取得完成结果。')
        receipt = result_receipt(self.clients.run_messages(run['id'], job[f'{stage}_issue']), job['review_id'], stage,
                                 (run.get('result') or {}).get('output'))
        folder = self._folder(job)
        result = self.clients.download_result(receipt['attachment_id'], receipt['filename'], folder / ('download-' + stage))
        if stage == 'conflict':
            result = validate_conflict(result, job['review_id'], job['version'], self.config)
            from .snapshot import verify_snapshot
            snapshot = json.loads((folder / 'bridge-source-snapshot.json').read_text(encoding='utf-8'))
            verify_snapshot(result, snapshot)
            # Stage 2 must receive the exact full requirement set, not a partial sample.
            if not result['table_complete']:
                raise ValueError('需求表没有读完，暂不下发第二阶段；缺失项仍须补齐。')
            path = folder / receipt['filename']
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            self.store.update(job['review_id'], conflict_result=str(path))
            self._submit(self.store.get(job['review_id']), 'prd')
        else:
            conflict = json.loads(Path(job['conflict_result']).read_text(encoding='utf-8'))
            result = validate_prd(result, conflict)
            path = folder / receipt['filename']
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            key = hashlib.sha256(f"{job['review_id']}:result".encode()).hexdigest()[:40]
            self.store.finish(job['review_id'], path, key, job['message_id'],
                              f'{job["version"]} 版本审核结果\n{result_summary(result)}\n批次：{job["review_id"]}')

    def tick(self):
        if self.fatal_error:
            return
        # Serialize batches, to keep shared-document comment reconciliation ordered.
        all_jobs = self.store.all()
        if any(j['state'] in {'uncertain', 'halted'} for j in all_jobs):
            self.fatal_error = '存在未处理的暂停或不确定任务；修复并明确恢复后再启动新批次。'
            return
        runnable = [j for j in all_jobs if j['state'] in {'queued', 'conflict_running', 'prd_running'}]
        running = [j for j in runnable if j['state'] != 'queued']
        if not runnable:
            return
        job = (running or runnable)[0]
        try:
            if job['state'] == 'queued':
                self._submit(job, 'conflict')
            else:
                self._poll(job, job['state'].split('_')[0])
        except (CommandError, ValueError, KeyError, OSError) as exc:
            current = self.store.get(job['review_id'])
            message = str(exc)[:1200]
            if current['state'] != 'uncertain':
                self.store.update(job['review_id'], state='halted', resume_state=current['state'], error=message)
            self._notice(job, 'halt:' + current['state'],
                         f'{job["version"]} 审核暂停：{message}\n批次：{job["review_id"]}。已保存进度，不自动重复提交或发布评论。')
            # Preserve CLI policy: no retries after a Multica command failure.
            self.fatal_error = message

    def flush_notifications(self):
        for notice in self.store.pending_notifications():
            self.store.mark_notification(notice['key'], 'sending')
            try:
                receipt = self.clients.reply(notice['message_id'], notice['body'], notice['key'])
                self.store.mark_notification(notice['key'], 'sent', receipt=receipt)
            except (CommandError, ValueError, OSError) as exc:
                self.store.mark_notification(notice['key'], 'unknown', error=str(exc)[:1200])
                self.fatal_error = '飞书回传未取得确定回执，已保留记录，未自动重发。'
                break
