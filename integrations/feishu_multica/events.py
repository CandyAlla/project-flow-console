"""Official CLI event stream. Readiness is observed, not guessed using sleeps."""
from __future__ import annotations

import json
import queue
import re
import subprocess
import threading


VERSION = re.compile(r'(?:请)?\s*(?:审核|审查)\s*[vV]?(\d+\.\d+(?:\.\d+)?)\s*(?:版本)?\s*(?:的)?\s*PRD[。.!！]?\s*$', re.I)


def command_from_event(event, config):
    if not isinstance(event, dict) or event.get('sender_type') != 'user':
        return None
    if event.get('sender_id') not in config['allowed_sender_ids']:
        return None
    if event.get('message_type') != 'text':
        return None
    if not all(isinstance(event.get(k), str) and event[k] for k in ('message_id', 'chat_id', 'content')):
        return None
    if event.get('update_time'):
        return None  # Editing a sent command must not start a second batch.
    text = event['content'].strip()
    if event.get('chat_type') == 'group':
        if event['chat_id'] not in config.get('allowed_chat_ids', []):
            return None
        bot = config.get('bot_open_id')
        mentions = [m for m in event.get('mentions', []) if isinstance(m, dict) and m.get('id') == bot and bot]
        if not mentions:
            return None
        for m in mentions:
            key = m.get('key', '')
            if key:
                text = text.replace(key, '').strip()
            name = m.get('name', '')
            if isinstance(name, str) and name:
                # CLI may render mentions to human-readable @names instead of keys.
                text = re.sub(r'^@' + re.escape(name) + r'\s*', '', text).strip()
    elif event.get('chat_type') != 'p2p':
        return None
    if text in {'帮助', 'help', '测试连接'}:
        return ('help', '')
    if text in {'状态', '进度'}:
        return ('status', '')
    match = VERSION.fullmatch(text)
    return ('review', match.group(1)) if match else ('invalid', '')


class EventStream:
    def __init__(self, config, output_queue):
        self.config = config
        self.queue = output_queue
        self.process = None
        self.ready = threading.Event()
        self.error = None
        self.stopping = False

    def start(self):
        argv = [*self.config.get('lark_command', ['lark-cli']), '--profile', self.config['lark_profile'],
                'event', 'consume', 'im.message.receive_v1', '--as', 'bot']
        # Keep stdin open: EOF terminates unbounded CLI event subscriptions.
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, bufsize=1)
        for stream, is_error in [(self.process.stderr, True), (self.process.stdout, False)]:
            threading.Thread(target=self._read, args=(stream, is_error), daemon=True).start()

    def _read(self, stream, is_error):
        try:
            for line in stream:
                if is_error:
                    if '[event] ready event_key=im.message.receive_v1' in line:
                        self.ready.set()
                    elif 'WARN' in line or '"ok":false' in line or '"ok": false' in line:
                        self.error = '飞书事件流报告错误或丢失警告，请检查 CLI 和应用事件配置。'
                else:
                    if len(line) > 1024 * 1024:
                        self.error = '飞书事件超过大小限制。'
                        break
                    try:
                        event = json.loads(line)
                    except ValueError:
                        self.error = '飞书事件未返回有效 JSON。'
                        break
                    self.queue.put(event, timeout=5)
        except (OSError, queue.Full):
            if not self.stopping:
                self.error = '飞书事件消费失败或队列已满。'

    def close(self):
        self.stopping = True
        if self.process and self.process.poll() is None:
            if self.process.stdin:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=10)
        if self.process:
            for stream in (self.process.stdout, self.process.stderr):
                if stream:
                    stream.close()
