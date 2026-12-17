from __future__ import annotations

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import queue
import signal
import sys
import time

from .clients import CliClients, CommandError
from .events import EventStream
from .service import Bridge
from .store import Store


def load_config(path):
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    required = ('lark_profile', 'expected_app_id', 'server_url', 'workspace_id',
                'agent_conflict_id', 'agent_prd_id', 'runtime_id', 'source_url',
                'table_id', 'view_id', 'state_dir','reader_profile','expected_reader_app_id','base_token')
    if any(not isinstance(config.get(k), str) or not config[k] for k in required):
        raise ValueError('配置缺少必填字段；请使用 config.example.json。')
    if not config.get('allowed_sender_ids') or not all(isinstance(x, str) and x.startswith('ou_') for x in config['allowed_sender_ids']):
        raise ValueError('必须配置此入口应用下允许下发任务的用户 open_id。')
    for key in ('lark_command', 'multica_command'):
        value = config.get(key, ['lark-cli' if key == 'lark_command' else 'multica'])
        if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
            raise ValueError(f'{key} 必须是非空命令参数数组。')
    if not 5 <= config.get('poll_seconds', 20) <= 300:
        raise ValueError('poll_seconds 必须在 5 到 300 之间。')
    config['state_dir'] = str(Path(config['state_dir']).expanduser().resolve())
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description='Feishu → Multica PRD bridge')
    parser.add_argument('--config', required=True)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor', help='只读检查身份、机器人事件、Multica 和审核 Agent')
    sub.add_parser('serve', help='运行消息接入与审核编排')
    sub.add_parser('status', help='查询本地执行状态，不联网')
    probe = sub.add_parser('probe', help='短时接收测试连接并回复，不创建任何审核任务')
    probe.add_argument('--timeout', type=int, default=120)
    resume = sub.add_parser('resume', help='修复故障后显式恢复已有任务；不重复创建')
    resume.add_argument('review_id')
    bind = sub.add_parser('bind-issue', help='核对不确定提交后绑定实际已创建的工单，不创建新工单')
    bind.add_argument('review_id')
    bind.add_argument('issue_id')
    retire = sub.add_parser('retire', help='人工核对后结束失败批次，保留证据；不取消远端任务或重发')
    retire.add_argument('review_id')
    retire.add_argument('--reason', required=True)
    retire.add_argument('--remote-checked', action='store_true', required=True)
    retire.add_argument('--comments-checked', action='store_true', required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    config = load_config(args.config)
    with ExitStack() as resources:
        return run_command(args, config, resources)


def run_command(args, config, resources):
    store = Store(config['state_dir'])
    resources.callback(store.close)
    clients = CliClients(config, store.root)
    if args.command == 'status':
        print(json.dumps([{k:j[k] for k in ('review_id','version','state','error','conflict_issue','prd_issue')} for j in store.all()], ensure_ascii=False, indent=2))
        store.close()
        return 0
    lock = (store.root / 'service.lock').open('a+')
    resources.callback(lock.close)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError('接入服务正在运行；修改或恢复任务前请先停止服务。')
    if args.command == 'retire':
        job = store.get(args.review_id)
        if not job or job['state'] not in {'halted','uncertain'} or not args.reason.strip():
            raise ValueError('只能结束已暂停/不确定的批次，必须保留人工核对原因。')
        known = [job[k] for k in ('conflict_issue','prd_issue') if job.get(k)]
        if known:
            clients.preflight()
            for issue_id in known:
                runs = clients.issue_runs(issue_id)
                if any(run.get('status') not in {'completed','failed','cancelled','canceled','timed_out'} for run in runs):
                    raise ValueError('远端仍存在未结束运行，请先在 Multica 处理，不能释放本地批次。')
        store.update(job['review_id'],state='retired',error='人工结束（不代表审核通过）：'+args.reason[:1200])
        print('已保留原批次记录并释放队列；没有新建任务或发布评论。')
        store.close()
        return 0
    if args.command == 'bind-issue':
        job = store.get(args.review_id)
        if not job or job['state'] != 'uncertain' or job.get('resume_state') not in {'conflict_submitting','prd_submitting'}:
            raise ValueError('只能绑定处于提交不确定状态的批次。')
        stage = job['resume_state'].split('_')[0]
        clients.preflight()
        issue = clients.get_issue(args.issue_id)
        if (issue.get('workspace_id') != config['workspace_id']
                or issue.get('assignee_id') != config[f'agent_{stage}_id']
                or job['review_id'] not in issue.get('title','')
                or job['review_id'] not in issue.get('description','')):
            raise ValueError('工单的工作区、Agent 或批次标识不匹配，拒绝绑定。')
        store.update(job['review_id'], state=f'{stage}_running', error=None,
                     **{f'{stage}_issue':issue['id']})
        print('已绑定实际工单；服务恢复后仅查询原运行，不重复提交。')
        store.close()
        return 0
    if args.command == 'resume':
        job = store.get(args.review_id)
        if not job or job['state'] != 'halted' or job.get('resume_state') not in {'queued','conflict_running', 'prd_running'}:
            raise ValueError('只能恢复已绑定远端工单的暂停任务；不确定提交须先核对工单，不能重发。')
        store.update(args.review_id, state=job['resume_state'], error=None)
        print('已恢复批次。已绑定工单只查询原运行；尚未提交的批次从资料读取继续。')
        store.close()
        return 0
    report = clients.preflight()
    print(json.dumps({'preflight':report}, ensure_ascii=False), flush=True)
    if args.command == 'doctor':
        store.close()
        return 0
    store.recover()
    bridge = Bridge(config, store, clients)
    pending = queue.Queue(maxsize=1000)
    stream = EventStream(config, pending)
    stop = False
    def shutdown(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        stream.start()
        startup_deadline = time.monotonic() + 45
        while not stream.ready.wait(timeout=0.2):
            if stop:
                return 0
            if stream.error or stream.process.poll() is not None or time.monotonic() > startup_deadline:
                raise ValueError(stream.error or '飞书事件流未就绪，请检查 CLI 的消息事件配置。')
        print('READY: Feishu PRD bridge is listening', flush=True)
        probe_deadline = time.monotonic() + getattr(args, 'timeout', 120)
        poll_at = 0
        while not stop:
            if stream.error or stream.process.poll() is not None:
                raise ValueError(stream.error or '飞书事件流已退出；服务停止，未静默重连。')
            try:
                event = pending.get(timeout=0.2)
            except queue.Empty:
                event = None
            if event is not None:
                if args.command != 'probe':
                    bridge.receive(event)
                else:
                    from .events import command_from_event
                    command = command_from_event(event, config)
                    if command == ('help', ''):
                        bridge.receive(event)
                        bridge.flush_notifications()
                        if bridge.fatal_error:
                            raise ValueError(bridge.fatal_error)
                        print('PROBE_OK: received allowed user message and bot reply receipt', flush=True)
                        return 0
            bridge.flush_notifications()
            if args.command == 'probe' and time.monotonic() >= probe_deadline:
                print('PROBE_TIMEOUT: no authorized test message received', flush=True)
                return 2
            if args.command != 'probe' and time.monotonic() >= poll_at and not bridge.fatal_error:
                bridge.tick()
                bridge.flush_notifications()
                poll_at = time.monotonic() + config.get('poll_seconds', 20)
            if bridge.fatal_error:
                raise ValueError(bridge.fatal_error)
    finally:
        stream.close()
        store.close()
        lock.close()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, CommandError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        sys.exit(1)
